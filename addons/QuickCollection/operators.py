# SPDX-License-Identifier: GPL-3.0-or-later
"""QuickCollection commands. Only UID paths survive a change to the layer tree."""

import re
import string
from collections import defaultdict

import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty

from .collection_tree import (
    ancestor_paths,
    append_path,
    contains_collection,
    descendant_branch_paths,
    find_collection_paths,
    indexed_children,
    is_editable_data,
    layer_display_name,
    ordered_children,
    prune_redundant_descendants,
    remap_expanded_paths,
    resolve_branch,
    tree_rows,
)
from .state import (
    BROWSERS,
    DRAGS,
    branch_state_key,
    expanded_set,
    focused_branch,
    prune_session_state,
    selection_state,
)


_HIDDEN = {'HIDDEN', 'SKIP_SAVE'}


def _refresh_popup(key, browser):
    try:
        # Rebuild the popup's buttons so their depress state reflects selection.
        browser.region.tag_refresh_ui()
        browser.region.tag_redraw()
    except (ReferenceError, RuntimeError):
        BROWSERS.pop(key, None)


def refresh_selection(context):
    """Refresh the popups sharing this selection without redrawing the scene."""
    view_key = branch_state_key(context)
    for key, browser in tuple(BROWSERS.items()):
        if browser.view_key == view_key:
            _refresh_popup(key, browser)


def refresh_browser(context, *, custom_sort=False):
    """Refresh the keep-open popup as well as editors outside its region."""
    _refresh_editors(context, {'VIEW_3D', 'OUTLINER'}, popup=True, custom_sort=custom_sort)


def _refresh_editors(context, area_types, *, popup=False, custom_sort=False):
    for window in context.window_manager.windows:
        if window.scene != context.scene:
            continue
        key = window.as_pointer()
        browser = BROWSERS.get(key)
        if popup and browser:
            _refresh_popup(key, browser)
        for area in window.screen.areas:
            if area.type == 'OUTLINER' and custom_sort:
                for space in area.spaces:
                    if space.type == 'OUTLINER' and space.display_mode in {'VIEW_LAYER', 'SCENES'}:
                        space.sort_method = 'CUSTOM'
            if area.type in area_types:
                area.tag_redraw()
                for region in area.regions:
                    region.tag_redraw()


def _layer(context, path):
    layer = resolve_branch(context, path)
    if layer is None:
        raise ValueError("Collection branch no longer exists")
    return layer


def _editable(data):
    if not is_editable_data(data):
        raise ValueError(f"Cannot edit linked, read-only or overridden data: {data.name}")


def _focused_path(context):
    return focused_branch(context)[1]


def selected_rename_branches(context, paths):
    """Resolve selected non-root branches, once per collection datablock."""
    branches = {}
    for path in paths:
        layer = resolve_branch(context, path) if "/" in path else None
        if layer is not None:
            collection = layer.collection
            branches.setdefault(collection.session_uid, (path, collection))
    return list(branches.values())


def _can_rename(collection):
    return is_editable_data(collection) and not collection.is_property_readonly("name")


def _rename_collection(context, path):
    layer = _layer(context, path)
    if layer == context.view_layer.layer_collection:
        raise ValueError("Cannot rename Scene Collection")
    collection = layer.collection
    _editable(collection)
    if not _can_rename(collection):
        raise ValueError("Collection name is read-only")
    return collection


def _targets(context, operator):
    # Freeze the original selection for Adjust Last Operation. Popup state is
    # transient and may already point at copies or have been pruned on delete.
    paths = operator.paths.split(",") if operator.paths else selection_state(context).selected_paths
    operator.paths = ",".join(prune_redundant_descendants(sorted(p for p in paths if "/" in p)))
    if not operator.paths:
        raise ValueError("Select at least one collection below Scene Collection")
    targets = []
    for path in operator.paths.split(","):
        parent_path = path.rpartition("/")[0]
        parent = _layer(context, parent_path).collection
        child = _layer(context, path).collection
        _editable(parent)
        _editable(child)
        targets.append((parent_path, parent, child))
    return targets


def _set_order(parent, children):
    indices = {child: i for i, child in enumerate(children)}
    for child, link in indexed_children(parent):
        link.sort_index = indices[child]


class _Command:
    custom_sort = False

    @classmethod
    def poll(cls, context):
        return context.view_layer is not None and context.mode == 'OBJECT'

    def execute(self, context):
        try:
            self.run(context)
        except (ValueError, RuntimeError, TypeError, AttributeError) as error:
            self.report({'WARNING'}, str(error))
            return {'CANCELLED'}
        self.refresh(context)
        return {'FINISHED'}

    def refresh(self, context):
        refresh_browser(context, custom_sort=self.custom_sort)


def sync_active_collection(context):
    view = context.view_layer
    path = selection_state(context).active_path
    layer = resolve_branch(context, path) if path else None
    if layer is None or layer.exclude or view.is_property_readonly("active_layer_collection"):
        return
    if view.active_layer_collection == layer:
        return
    view.active_layer_collection = layer
    if view.active_layer_collection == layer:
        view.update()
        bpy.msgbus.publish_rna(key=(bpy.types.ViewLayer, "active_layer_collection"))
        _refresh_editors(context, {'OUTLINER'})


class QUICKCOLLECTION_OT_select_item(_Command, bpy.types.Operator):
    bl_idname = "quickcollection.select_item"
    bl_label = "Select Collection"
    bl_description = "Ctrl-click to toggle selection, Shift-click to select a range"
    bl_options = {'INTERNAL'}

    path: StringProperty(options=_HIDDEN)
    extend: BoolProperty(options=_HIDDEN)
    range_select: BoolProperty(options=_HIDDEN)

    def refresh(self, context):
        refresh_selection(context)

    def invoke(self, context, event):
        drag = DRAGS.get(context.window.as_pointer()) if context.window else None
        modifiers = drag.click_modifiers if drag else None
        if modifiers is not None:
            drag.click_modifiers = None
            if drag.suppress_click:
                return {'CANCELLED'}
        self.extend, self.range_select = modifiers or (event.ctrl, event.shift)
        return self.execute(context)

    def run(self, context):
        _layer(context, self.path)
        state = selection_state(context)
        if self.range_select:
            rows = tree_rows(context.view_layer.layer_collection, expanded_set(context))
            state.select_range((path for _, path, _, _ in rows), self.path)
        elif self.extend:
            state.toggle_select(self.path)
        else:
            state.select_single(self.path)
        sync_active_collection(context)


def _selectable_layers(root, target_paths):
    """Yield visible, selectable branches below the requested layer paths."""
    pending = [(root, append_path("", root.collection), False)]
    while pending:
        layer, path, inside = pending.pop()
        collection = layer.collection
        # The root can report is_visible=False after Undo while its branches
        # are visible. Follow the explicit restrictions down the branch.
        if layer.exclude or layer.hide_viewport or collection.hide_viewport or collection.hide_select:
            continue
        inside = inside or path in target_paths
        if inside:
            yield layer
        pending.extend(
            (child, append_path(path, child.collection), inside)
            for child in reversed(list(layer.children))
        )


class QUICKCOLLECTION_OT_select_objects(_Command, bpy.types.Operator):
    bl_idname = "quickcollection.select_objects"
    bl_label = "Select Objects"
    bl_description = "Add visible, selectable objects in these collections and their children to the selection"
    bl_options = {'UNDO', 'INTERNAL'}

    paths: StringProperty(options=_HIDDEN)

    def run(self, context):
        view = context.view_layer
        paths = self.paths.split(",") if self.paths else selection_state(context).selected_paths
        targets = {path for path in paths if resolve_branch(context, path) is not None}
        if not targets:
            raise ValueError("Select at least one existing collection")

        viewport = context.space_data
        if not isinstance(viewport, bpy.types.SpaceView3D):
            viewport = None
        members = set(view.objects)
        candidates = dict.fromkeys(
            obj
            for layer in _selectable_layers(view.layer_collection, targets)
            for obj in layer.collection.objects
        )
        active = view.objects.active
        first_selected = None
        active_is_target = False
        for obj in candidates:
            if obj not in members or obj.hide_select:
                continue
            if not obj.visible_get(view_layer=view, viewport=viewport):
                continue
            if not obj.select_get(view_layer=view):
                obj.select_set(True, view_layer=view)
            if obj.select_get(view_layer=view):
                if first_selected is None:
                    first_selected = obj
                active_is_target |= obj == active

        if first_selected is not None and not active_is_target:
            view.objects.active = first_selected
        view.update()


class QUICKCOLLECTION_OT_toggle_expand(_Command, bpy.types.Operator):
    bl_idname = "quickcollection.toggle_expand"
    bl_label = "Toggle Collection Branch"
    bl_description = "Expand or collapse child collections (Shift-click for all levels)"
    bl_options = {'INTERNAL'}

    path: StringProperty(options=_HIDDEN)
    recursive: BoolProperty(options=_HIDDEN)

    def invoke(self, context, event):
        self.recursive = event.shift
        return self.execute(context)

    def run(self, context):
        layer = _layer(context, self.path)
        if not layer.children or layer == context.view_layer.layer_collection:
            raise ValueError("Choose a branch with child collections")
        expanded = expanded_set(context, create=True)
        paths = descendant_branch_paths(layer, self.path) if self.recursive else (self.path,)
        if self.path in expanded:
            expanded.difference_update(paths)
        else:
            expanded.update(paths)


def _check_move(context, target):
    _editable(target)
    if not context.selected_objects:
        raise ValueError("Select objects to move")
    for obj in context.selected_objects:
        _editable(obj)
        if obj.instance_collection and contains_collection(obj.instance_collection, target):
            raise ValueError(f"Moving {obj.name} here would create an instance cycle")
    if not bpy.ops.object.move_to_collection.poll():
        raise ValueError("Cannot move objects in the current context")


def _move(target):
    result = bpy.ops.object.move_to_collection('EXEC_DEFAULT', collection_uid=target.session_uid)
    if 'FINISHED' not in result:
        raise ValueError("Could not move selected objects")


class QUICKCOLLECTION_OT_rename(_Command, bpy.types.Operator):
    bl_idname = "quickcollection.rename"
    bl_label = "Rename Collection"
    bl_description = "Rename the selected collection"
    bl_options = {'REGISTER', 'UNDO'}

    path: StringProperty(options=_HIDDEN)
    name: StringProperty(name="Name", options={'SKIP_SAVE'})

    def invoke(self, context, event):
        if not self.path:
            self.path = _focused_path(context)
        try:
            collection = _rename_collection(context, self.path)
        except (ValueError, RuntimeError, TypeError, AttributeError) as error:
            self.report({'WARNING'}, str(error))
            return {'CANCELLED'}
        if not self.name:
            self.name = collection.name
        return context.window_manager.invoke_props_dialog(self, width=260)

    def draw(self, context):
        row = self.layout.row()
        row.activate_init = True
        row.prop(self, "name", text="")

    def run(self, context):
        if not self.path:
            self.path = _focused_path(context)
        collection = _rename_collection(context, self.path)
        new_name = self.name.strip()
        if not new_name:
            raise ValueError("Enter a collection name")
        collection.name = new_name


class QUICKCOLLECTION_OT_batch_rename(_Command, bpy.types.Operator):
    bl_idname = "quickcollection.batch_rename"
    bl_label = "Batch Rename"
    bl_description = "Rename the selected editable collections"
    bl_options = {'REGISTER', 'UNDO'}

    paths: StringProperty(options=_HIDDEN)
    operation: EnumProperty(
        name="Type",
        items=(
            ('REPLACE', "Find/Replace", "Replace text in the name"),
            ('SET', "Set Name", "Set a new name or add a prefix or suffix"),
            ('STRIP', "Strip Characters", "Remove leading or trailing characters"),
            ('CASE', "Change Case", "Convert the name to a different case"),
        ),
        options={'SKIP_SAVE'},
    )
    find_text: StringProperty(name="Find", options={'SKIP_SAVE'})
    replace_text: StringProperty(name="Replace", options={'SKIP_SAVE'})
    use_regex: BoolProperty(name="Use Regular Expressions", options={'SKIP_SAVE'})
    case_sensitive: BoolProperty(name="Case Sensitive", options={'SKIP_SAVE'})
    set_name: StringProperty(name="Name", options={'SKIP_SAVE'})
    set_method: EnumProperty(
        name="Method",
        items=(('NEW', "New", ""), ('PREFIX', "Prefix", ""), ('SUFFIX', "Suffix", "")),
        default='SUFFIX',
        options={'SKIP_SAVE'},
    )
    strip_chars: EnumProperty(
        name="Characters",
        items=(('SPACE', "Spaces", ""), ('DIGIT', "Digits", ""), ('PUNCT', "Punctuation", "")),
        options={'ENUM_FLAG', 'SKIP_SAVE'},
    )
    strip_part: EnumProperty(
        name="Strip From",
        items=(('START', "Start", ""), ('END', "End", "")),
        options={'ENUM_FLAG', 'SKIP_SAVE'},
    )
    case_method: EnumProperty(
        name="Convert To",
        items=(('UPPER', "Upper Case", ""), ('LOWER', "Lower Case", ""), ('TITLE', "Title Case", "")),
        options={'SKIP_SAVE'},
    )

    def _targets(self, context):
        paths = self.paths.split(",") if self.paths else sorted(selection_state(context).selected_paths)
        return [
            (path, collection)
            for path, collection in selected_rename_branches(context, paths)
            if _can_rename(collection)
        ]

    def invoke(self, context, event):
        targets = self._targets(context)
        if not targets:
            self.report({'WARNING'}, "No editable collections selected")
            return {'CANCELLED'}
        self.paths = ",".join(path for path, _ in targets)
        return context.window_manager.invoke_props_dialog(self, width=292)

    def check(self, context):
        return True

    def draw(self, context):
        layout = self.layout
        count = len(self._targets(context))
        layout.label(
            text=bpy.app.translations.pgettext_iface("Rename {:d} Collection(s)").format(count),
            icon='OUTLINER_COLLECTION',
            translate=False,
        )
        box = layout.box()
        box.use_property_split = False
        box.use_property_decorate = False

        def field(label, property_name):
            split = box.split(factor=0.25)
            caption = split.row()
            caption.alignment = 'RIGHT'
            caption.label(text=label)
            split.prop(self, property_name, text="")

        def options(label, property_name):
            column = box.column(align=True)
            column.label(text=label)
            column.prop(self, property_name, text="", expand=True)

        field("Type", "operation")
        if self.operation == 'REPLACE':
            field("Find", "find_text")
            field("Replace", "replace_text")
            split = box.split(factor=0.25)
            split.column()
            column = split.column()
            column.prop(self, "use_regex")
            column.prop(self, "case_sensitive")
            if self.use_regex:
                try:
                    self._name_transform()("")
                except (re.error, IndexError) as error:
                    row = box.row()
                    row.alert = True
                    row.label(text=str(error), icon='ERROR', translate=False)
        elif self.operation == 'SET':
            options("Method", "set_method")
            field("Name", "set_name")
        elif self.operation == 'STRIP':
            options("Characters", "strip_chars")
            options("Strip From", "strip_part")
        elif self.operation == 'CASE':
            options("Convert To", "case_method")

    def _name_transform(self):
        if self.operation == 'REPLACE':
            pattern = self.find_text if self.use_regex else re.escape(self.find_text)
            flags = 0 if self.case_sensitive else re.IGNORECASE
            regex = re.compile(pattern, flags)
            replacement = self.replace_text
            if self.use_regex:
                return lambda name: regex.sub(replacement, name)
            return lambda name: regex.sub(lambda _match: replacement, name)
        if self.operation == 'SET':
            if self.set_method == 'PREFIX':
                return lambda name: self.set_name + name
            if self.set_method == 'SUFFIX':
                return lambda name: name + self.set_name
            return lambda _name: self.set_name
        if self.operation == 'STRIP':
            chars = "".join(
                group
                for key, group in (
                    ('SPACE', " "),
                    ('DIGIT', string.digits),
                    ('PUNCT', string.punctuation),
                )
                if key in self.strip_chars
            )

            def strip(name):
                if 'START' in self.strip_part:
                    name = name.lstrip(chars)
                if 'END' in self.strip_part:
                    name = name.rstrip(chars)
                return name

            return strip
        return {'UPPER': str.upper, 'LOWER': str.lower, 'TITLE': str.title}[self.case_method]

    def run(self, context):
        targets = self._targets(context)
        if not targets:
            raise ValueError("No editable collections selected")
        self.paths = ",".join(path for path, _ in targets)
        try:
            transform = self._name_transform()
            changes = [(collection, transform(collection.name)) for _, collection in targets]
        except (re.error, IndexError) as error:
            raise ValueError(f"Invalid regular expression: {error}") from error
        for collection, name in changes:
            if name != collection.name:
                collection.name = name


class QUICKCOLLECTION_OT_move_objects(_Command, bpy.types.Operator):
    bl_idname = "quickcollection.move_objects"
    bl_label = "Move Selected Objects Here"
    bl_description = "Move selected objects to this collection"
    bl_options = {'REGISTER', 'UNDO'}

    target_path: StringProperty(options=_HIDDEN)

    @classmethod
    def description(cls, context, properties):
        target_path = getattr(properties, "target_path", "") if properties is not None else ""
        layer = resolve_branch(context, target_path) if target_path else None
        if layer is not None:
            root = context.view_layer.layer_collection if context.view_layer is not None else None
            label = layer_display_name(layer, root)
            if not is_editable_data(layer.collection):
                return f"Move Selected Objects Here ({label} is read-only or overridden)"
            if not getattr(context, "selected_objects", None):
                return f"Move Selected Objects Here ({label} — select objects first)"
            return f"Move Selected Objects Here ({label})"
        if not getattr(context, "selected_objects", None):
            return "Move Selected Objects Here (select objects first)"
        return cls.bl_description

    def run(self, context):
        if not self.target_path:
            self.target_path = _focused_path(context)
        target = _layer(context, self.target_path).collection
        _check_move(context, target)
        _move(target)
        if context.view_layer is not None:
            context.view_layer.update()
        bpy.msgbus.publish_rna(key=(bpy.types.Collection, "objects"))


class QUICKCOLLECTION_OT_create(_Command, bpy.types.Operator):
    bl_idname = "quickcollection.create"
    bl_label = "New Collection"
    bl_options = {'REGISTER', 'UNDO'}

    parent_path: StringProperty(options=_HIDDEN)
    name: StringProperty(name="Name", default="Collection", options={'SKIP_SAVE'})
    move_selected: BoolProperty(name="Move Selected Objects", options={'SKIP_SAVE'})

    def run(self, context):
        if not self.parent_path:
            self.parent_path = _focused_path(context)
        parent = _layer(context, self.parent_path).collection
        _editable(parent)
        if not self.name.strip():
            raise ValueError("Enter a collection name")
        move = self.move_selected and context.selected_objects
        if move:
            _check_move(context, parent)
        order = ordered_children(parent)
        child = bpy.data.collections.new(self.name.strip())
        try:
            parent.children.link(child)
            if move:
                _move(child)
        except Exception:
            bpy.data.collections.remove(child)
            raise
        _set_order(parent, [*order, child])
        path = append_path(self.parent_path, child)
        expanded_set(context, create=True).update(ancestor_paths(path)[1:])
        selection_state(context).select_single(path)


def _check_shared_parents(context, targets):
    # Two visible paths through a shared parent can denote the *same* RNA
    # edge. Unlinking that edge would also remove the unselected branch.
    selected = {append_path(path, child) for path, _, child in targets}
    by_parent = defaultdict(set)
    for path, parent, child in targets:
        # A unique chain to this scene cannot also occur in another tree.
        if parent.users > 1 or any(
            _layer(context, ancestor).collection.users > 1 for ancestor in ancestor_paths(path)[1:]
        ):
            by_parent[parent.session_uid].add(child)
    if not by_parent:
        return
    for scene in bpy.data.scenes:
        root = scene.view_layers[0].layer_collection
        for path in find_collection_paths(root, by_parent):
            for child in by_parent[int(path.rpartition("/")[2])]:
                branch = append_path(path, child)
                if branch not in selected and selected.isdisjoint(ancestor_paths(branch)):
                    raise ValueError(
                        f"Cannot delete {child.name} through a shared parent without affecting another branch")


def _deletion_plan(targets, hierarchy):
    """Only descend through IDs losing their last user, counting each edge once."""
    parents = defaultdict(set)
    pending = [(parent, child) for _, parent, child in targets]
    removed = set()
    while pending:
        parent, child = pending.pop()
        if parent in parents[child]:
            continue
        parents[child].add(parent)
        # Other branches, instancers and fake users keep the whole subtree.
        if len(parents[child]) == child.users:
            _editable(child)
            removed.add(child)
            if hierarchy:
                pending.extend((child, sub) for sub in child.children)

    # Each object losing all collection links needs one surviving destination
    # unless it can safely be removed with its hierarchy.
    owners = defaultdict(set)
    for child in removed:
        for obj in child.objects:
            owners[obj].add(child)
    orphaned = {
        obj for obj, links in owners.items()
        if obj.users == len(links) or set(obj.users_collection) <= links
    }
    delete_objects = set()
    if hierarchy and orphaned:
        # Parent pointers and constraints can be non-counting ID references.
        # Keep dependencies of surviving objects, including transitive parents.
        users = bpy.data.user_map(subset=orphaned)
        protected = set()
        dependents = defaultdict(set)
        for obj in orphaned:
            if obj.users > len(owners[obj]) or not is_editable_data(obj):
                protected.add(obj)
            for user in users[obj]:
                if isinstance(user, bpy.types.Scene):
                    # View layer bases reference every visible object.
                    if user.camera == obj:
                        protected.add(obj)
                elif user in orphaned:
                    dependents[user].add(obj)
                elif user not in removed:
                    protected.add(obj)
        pending = list(protected)
        while pending:
            for obj in dependents[pending.pop()] - protected:
                protected.add(obj)
                pending.append(obj)
        delete_objects = orphaned - protected

    destinations = {}
    for obj in orphaned - delete_objects:
        parent = min(owners[obj], key=lambda item: item.session_uid)
        while parent in removed:
            parent = min(parents[parent], key=lambda item: item.session_uid)
        destinations[obj] = parent
    return removed, delete_objects, destinations


class QUICKCOLLECTION_OT_delete(_Command, bpy.types.Operator):
    bl_idname = "quickcollection.delete"
    bl_label = "Delete Collections"
    bl_description = "Delete selected collections, keeping their contents in the parent by default"
    bl_options = {'REGISTER', 'UNDO'}

    paths: StringProperty(options=_HIDDEN)
    delete_hierarchy: BoolProperty(name="Delete Hierarchy", options={'SKIP_SAVE'})

    def run(self, context):
        targets = _targets(context, self)
        _check_shared_parents(context, targets)
        removed, objects, destinations = _deletion_plan(targets, self.delete_hierarchy)
        edges = {(parent, child) for _, parent, child in targets}
        # Link all survivors first. Blender's collections.remove() alone
        # orphans both direct objects and child collections.
        added = []
        try:
            if not self.delete_hierarchy:
                for parent, child in edges:
                    if child in removed:
                        for sub in ordered_children(child):
                            if sub not in parent.children.values():
                                parent.children.link(sub)
                                added.append((parent.children, sub))
            for obj, parent in destinations.items():
                parent.objects.link(obj)
                added.append((parent.objects, obj))
        except Exception:
            for links, item in reversed(added):
                links.unlink(item)
            raise

        for parent, child in edges:
            if child not in removed:
                parent.children.unlink(child)
        for obj in objects:
            bpy.data.objects.remove(obj, do_unlink=True)
        for child in removed:
            bpy.data.collections.remove(child, do_unlink=True)
        prune_session_state(context)


def _replace_links(source, target, links, copies):
    """Rebuild the shallow copy's links, preserving per-link RNA settings."""
    for item in list(target):
        target.unlink(item)
    for item, link in zip(source, links, strict=True):
        target.link(copies[item])
        yield link


def _copy_tree(source, linked, collections, objects, created):
    if source in collections:
        return collections[source]
    _editable(source)
    # ID.copy preserves collection flags, instance offset, custom properties,
    # animation, etc. Its shallow child/object links must all be replaced.
    clone = source.copy()
    created.append(clone)
    collections[source] = clone
    for child in source.children:
        _copy_tree(child, linked, collections, objects, created)
    for obj in source.objects:
        if obj in objects:
            continue
        _editable(obj)
        copy = obj.copy()
        created.append(copy)
        objects[obj] = copy
        if not linked and obj.data is not None:
            data = obj.data.copy()
            created.append(data)
            copy.data = data

    for link in _replace_links(source.children, clone.children, source.collection_children, collections):
        new = clone.collection_children[-1]
        new.sort_index = link.sort_index
        new.light_linking.link_state = link.light_linking.link_state
    for link in _replace_links(source.objects, clone.objects, source.collection_objects, objects):
        new = clone.collection_objects[-1]
        new.sort_index = link.sort_index
        new.parented_sort_index = link.parented_sort_index
        new.light_linking.link_state = link.light_linking.link_state
    return clone


class QUICKCOLLECTION_OT_duplicate(_Command, bpy.types.Operator):
    bl_idname = "quickcollection.duplicate"
    bl_label = "Duplicate Collections"
    bl_description = "Duplicate selected collections and their contents"
    bl_options = {'REGISTER', 'UNDO'}
    custom_sort = True

    paths: StringProperty(options=_HIDDEN)
    linked: BoolProperty(name="Linked Object Data", options={'SKIP_SAVE'})

    def run(self, context):
        targets = _targets(context, self)
        collections, objects, created = {}, {}, []
        additions = defaultdict(dict)
        paths = []
        try:
            for parent_path, parent, source in targets:
                clone = _copy_tree(source, self.linked, collections, objects, created)
                additions[parent][source] = clone
                paths.append(append_path(parent_path, clone))
            for obj, copy in objects.items():
                if obj.parent in objects:
                    copy.parent = objects[obj.parent]
                    copy.matrix_parent_inverse = obj.matrix_parent_inverse.copy()
            orders = {}
            for parent, copies in additions.items():
                order = orders[parent] = []
                for child in ordered_children(parent):
                    order.append(child)
                    if child in copies:
                        parent.children.link(copies[child])
                        order.append(copies[child])
        except Exception:
            if created:
                bpy.data.batch_remove(ids=created)
            raise
        for parent, order in orders.items():
            _set_order(parent, order)
        state = selection_state(context)
        state.select_single(paths[0])
        state.selected_paths.update(paths)
        expanded = expanded_set(context, create=True)
        for path in paths:
            expanded.update(ancestor_paths(path)[1:])


def _drop(context, source_path, target_path, placement):
    child = _layer(context, source_path).collection
    anchor = _layer(context, target_path).collection
    old_parent = _layer(context, source_path.rpartition("/")[0]).collection
    parent_path = target_path if placement == 'INSIDE' else target_path.rpartition("/")[0]
    new_parent = _layer(context, parent_path).collection
    _editable(old_parent)
    _editable(new_parent)
    _editable(child)
    if child == anchor or contains_collection(child, new_parent):
        raise ValueError("Cannot move a collection into itself or a descendant")
    if old_parent != new_parent and child in new_parent.children.values():
        raise ValueError("Collection is already linked to this parent")
    return child, anchor, old_parent, new_parent, parent_path


def _drop_many(context, source_paths, target_path, placement):
    clean_sources = prune_redundant_descendants(p for p in source_paths if "/" in p)
    if not clean_sources:
        raise ValueError("Select at least one collection below Scene Collection")
    items = []
    seen_children = set()
    anchor = None
    new_parent = None
    parent_path = ""
    for src in clean_sources:
        child, anchor, old_parent, new_parent, parent_path = _drop(
            context, src, target_path, placement
        )
        if child in seen_children:
            raise ValueError("Cannot drop multiple links of the same collection into one parent")
        seen_children.add(child)
        items.append((src, child, old_parent))
    return items, anchor, new_parent, parent_path


def valid_drop(context, source_path, target_path, placement):
    """Use the same validation during drag preview and on release."""
    try:
        _drop(context, source_path, target_path, placement)
    except ValueError:
        return False
    return True


def valid_drop_many(context, source_paths, target_path, placement):
    """Validate single or multi-selection drag-and-drop with the same rules as execution."""
    try:
        _drop_many(context, source_paths, target_path, placement)
    except ValueError:
        return False
    return True


def _reparent(child, old_parent, new_parent):
    old_link = next(link for item, link in indexed_children(old_parent) if item == child)
    light_state = old_link.light_linking.link_state
    new_parent.children.link(child)
    try:
        new_link = next(link for item, link in indexed_children(new_parent) if item == child)
        new_link.light_linking.link_state = light_state
        old_parent.children.unlink(child)
    except Exception:
        new_parent.children.unlink(child)
        raise


class QUICKCOLLECTION_OT_reorder(_Command, bpy.types.Operator):
    bl_idname = "quickcollection.reorder"
    bl_label = "Reorder Collections"
    bl_options = {'UNDO', 'INTERNAL'}
    custom_sort = True

    source_path: StringProperty(options=_HIDDEN)
    source_paths: StringProperty(options=_HIDDEN)
    target_path: StringProperty(options=_HIDDEN)
    placement: EnumProperty(items=[
        ('BEFORE', "Before", ""), ('AFTER', "After", ""), ('INSIDE', "Inside", ""),
    ], options=_HIDDEN)
    direction: EnumProperty(items=[
        ('DROP', "Drag", ""), ('UP', "Move Up", ""), ('DOWN', "Move Down", ""),
    ], options=_HIDDEN)

    def run(self, context):
        if self.direction != 'DROP':
            if not self.source_path:
                self.source_path = _focused_path(context)
            parent_path = self.source_path.rpartition("/")[0]
            parent = _layer(context, parent_path).collection
            _editable(parent)
            child = _layer(context, self.source_path).collection
            _editable(child)
            order = ordered_children(parent)
            index = order.index(child)
            other = index + (-1 if self.direction == 'UP' else 1)
            if not 0 <= other < len(order):
                raise ValueError("Collection is already at the end of this list")
            order[index], order[other] = order[other], order[index]
            _set_order(parent, order)
            return

        raw_sources = (
            [p for p in self.source_paths.split(",") if p]
            if self.source_paths
            else ([self.source_path] if self.source_path else [_focused_path(context)])
        )
        items, anchor, new, parent_path = _drop_many(
            context, raw_sources, self.target_path, self.placement
        )
        moving_children = [child for _, child, _ in items]
        moving_set = set(moving_children)
        order = [item for item in ordered_children(new) if item not in moving_set]
        index = (
            len(order)
            if self.placement == 'INSIDE'
            else order.index(anchor) + (self.placement == 'AFTER')
        )
        for offset, child in enumerate(moving_children):
            order.insert(index + offset, child)

        for _, child, old in items:
            if old != new:
                _reparent(child, old, new)
        _set_order(new, order)

        expanded = expanded_set(context, create=True)
        sel = selection_state(context)
        for src, child, _ in items:
            new_path = append_path(parent_path, child)
            remap_expanded_paths(expanded, src, new_path)
            sel.remap_paths(src, new_path)
            expanded.update(ancestor_paths(new_path)[1:])
        prune_session_state(context)


CLASSES = (
    QUICKCOLLECTION_OT_select_objects,
    QUICKCOLLECTION_OT_select_item,
    QUICKCOLLECTION_OT_toggle_expand,
    QUICKCOLLECTION_OT_create,
    QUICKCOLLECTION_OT_rename,
    QUICKCOLLECTION_OT_batch_rename,
    QUICKCOLLECTION_OT_delete,
    QUICKCOLLECTION_OT_duplicate,
    QUICKCOLLECTION_OT_reorder,
    QUICKCOLLECTION_OT_move_objects,
)


def register():
    try:
        for cls in CLASSES:
            bpy.utils.register_class(cls)
    except Exception:
        unregister()
        raise


def unregister():
    for cls in reversed(CLASSES):
        if cls.is_registered:
            bpy.utils.unregister_class(cls)
