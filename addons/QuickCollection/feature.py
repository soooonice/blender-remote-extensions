import math
from .collection_tree import append_path, resolve_branch, indexed_children, ordered_children, contains_collection, tree_rows
import blf
import bpy
from bpy.props import EnumProperty, StringProperty

ACTION_WIDTH = 1.2
TOOLS_WIDTH = 3 * ACTION_WIDTH
BOX_PADDING = .2
NAME_PADDING = 2.2
MIN_WIDTH, MAX_WIDTH = 10, 32
ICONS = set(bpy.types.UILayout.bl_rna.functions["operator"].parameters["icon"].enum_items.keys())


def collection_icon(collection):
    icon = collection.color_tag.replace("COLOR_", "COLLECTION_COLOR_", 1)
    return icon if icon in ICONS and icon != "NONE" else "OUTLINER_COLLECTION"


def selected_collection_uids(context):
    return {collection.session_uid
            for obj in context.selected_objects
            for collection in obj.users_collection}


ACTIONS = (
    ("RENAME", "Rename", "Rename this collection"),
    ("EXCLUDE", "Exclude", "Toggle exclusion for this branch in the current View Layer"),
    ("SELECT", "Selectable", "Toggle object selection for this collection"),
)
FLAGS = {"EXCLUDE": "exclude", "SELECT": "hide_select"}


class QUICKCOLLECTION_OT_manage(bpy.types.Operator):
    bl_idname = "quickcollection.manage"
    bl_label = "Manage Collection"
    bl_options = {'UNDO', 'INTERNAL'}

    path: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    action: EnumProperty(items=ACTIONS, options={'HIDDEN', 'SKIP_SAVE'})
    new_name: StringProperty(name="Name", options={'SKIP_SAVE'})

    @classmethod
    def description(cls, context, properties):
        return next(description for key, label, description in ACTIONS if key == properties.action)

    def target(self, context):
        layer = resolve_branch(context, self.path)
        if layer is None or layer == context.view_layer.layer_collection:
            return None
        return layer if self.action == 'EXCLUDE' else layer.collection

    def invoke(self, context, event):
        if self.action != 'RENAME':
            return self.execute(context)
        target = self.target(context)
        if target is None or target.is_property_readonly("name"):
            return {'CANCELLED'}
        self.new_name = target.name
        if context.window:
            RENAME_WINDOWS.add(context.window.as_pointer())
        return context.window_manager.invoke_props_dialog(
            self, width=280, title="Rename Collection", confirm_text="Rename")

    def cancel(self, context):
        if context.window:
            RENAME_WINDOWS.discard(context.window.as_pointer())

    def draw(self, context):
        self.layout.prop(self, "new_name")

    def execute(self, context):
        self.cancel(context)
        target = self.target(context)
        field = "name" if self.action == 'RENAME' else FLAGS[self.action]
        if target is None or target.is_property_readonly(field):
            self.report({'WARNING'}, "This collection branch can no longer be edited")
            return {'CANCELLED'}
        if self.action == 'RENAME':
            value = self.new_name.strip()
            if not value:
                self.report({'WARNING'}, "Enter a collection name")
                return {'CANCELLED'}
        else:
            value = not getattr(target, field)
        try:
            setattr(target, field, value)
        except (AttributeError, RuntimeError, TypeError) as error:
            self.report({'WARNING'}, str(error))
            return {'CANCELLED'}
        refresh_browser(context)
        return {'FINISHED'}


class QUICKCOLLECTION_OT_create(bpy.types.Operator):
    bl_idname = "quickcollection.create"
    bl_label = "New Collection"
    bl_description = "Create a collection under this parent"
    bl_options = {'UNDO', 'INTERNAL'}

    path: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    new_name: StringProperty(name="Name", default="Collection", options={'SKIP_SAVE'})

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(
            self, width=240, title="New Collection", confirm_text="Create")

    def execute(self, context):
        layer = resolve_branch(context, self.path)
        name = self.new_name.strip()
        if layer is None or not layer.collection.is_editable or not name:
            self.report({'WARNING'}, "Choose an editable parent and enter a name")
            return {'CANCELLED'}
        parent = layer.collection
        if context.selected_objects:
            return bpy.ops.object.move_to_collection(
                'EXEC_DEFAULT', collection_uid=parent.session_uid,
                is_new=True, new_collection_name=name)
        child = bpy.data.collections.new(name)
        try:
            parent.children.link(child)
        except (RuntimeError, TypeError) as error:
            bpy.data.collections.remove(child)
            self.report({'WARNING'}, str(error))
            return {'CANCELLED'}
        return {'FINISHED'}


PENDING_DIALOGS = set()
BROWSERS = {}
DRAGS = {}
RENAME_WINDOWS = set()


class QUICKCOLLECTION_OT_open_create(bpy.types.Operator):
    bl_idname = "quickcollection.open_create"
    bl_label = "New Collection"
    bl_options = {'INTERNAL'}

    path: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, context):
        window, area = context.window, context.area
        path = self.path
        if window is None or area is None:
            return {'CANCELLED'}
        BROWSERS.pop(window.as_pointer(), None)

        # Let the native confirmation button finish closing its popup before
        # opening a dialog in the original editor's WINDOW region.
        def open_dialog():
            PENDING_DIALOGS.discard(open_dialog)
            try:
                if window not in tuple(bpy.context.window_manager.windows) or area not in tuple(window.screen.areas):
                    return None
                region = next((item for item in area.regions if item.type == 'WINDOW'), None)
                if region is not None:
                    with bpy.context.temp_override(window=window, area=area, region=region):
                        if resolve_branch(bpy.context, path) is not None:
                            bpy.ops.quickcollection.create('INVOKE_DEFAULT', path=path)
            except (ReferenceError, RuntimeError):
                pass
            return None

        PENDING_DIALOGS.add(open_dialog)
        bpy.app.timers.register(open_dialog, first_interval=0.0)
        return {'FINISHED'}


def refresh_browser(context):
    saved = BROWSERS.get(context.window.as_pointer()) if context.window else None
    if saved:
        try:
            saved[0].tag_refresh_ui()
            saved[0].tag_redraw()
        except ReferenceError:
            BROWSERS.pop(context.window.as_pointer(), None)


class QUICKCOLLECTION_OT_drag_watch(bpy.types.Operator):
    bl_idname = "quickcollection.drag_watch"
    bl_label = "Drag Collection"
    bl_options = {'INTERNAL'}

    def invoke(self, context, event):
        self.key = context.window.as_pointer()
        DRAGS[self.key] = self
        self.source = ""
        self.pending = None
        self.preview = None
        self.workspace = context.workspace
        self.area = context.area
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def clear_drag(self, context):
        self.pending = None
        if self.source:
            self.workspace.status_text_set(None)
            self.source = ""
            self.preview = None
            refresh_browser(context)

    def cancel(self, context):
        self.clear_drag(context)
        if DRAGS.get(self.key) is self:
            DRAGS.pop(self.key, None)
            BROWSERS.pop(self.key, None)

    def modal(self, context, event):
        saved = BROWSERS.get(self.key)
        if DRAGS.get(self.key) is not self or saved is None:
            self.cancel(context)
            return {'FINISHED', 'PASS_THROUGH'}
        if self.key in RENAME_WINDOWS:
            return {'PASS_THROUGH'}
        if event.type == 'Z' and event.ctrl and not (event.shift or event.alt or event.oskey):
            if event.value == 'PRESS' and not event.is_repeat:
                self.clear_drag(context)
                region = next((region for region in self.area.regions if region.type == 'WINDOW'), None)
                if region is not None:
                    with context.temp_override(area=self.area, region=region):
                        if bpy.ops.ed.undo.poll() and 'FINISHED' in bpy.ops.ed.undo():
                            refresh_browser(context)
            return {'RUNNING_MODAL'}
        region, rows, panel_width = saved
        try:
            left, bottom, width, height = region.x, region.y, region.width, region.height
        except ReferenceError:
            self.cancel(context)
            return {'FINISHED', 'PASS_THROUGH'}
        x, y = event.mouse_x, event.mouse_y
        unit = 20 * context.preferences.system.ui_scale
        # Popup region includes Blender's shadow, title and New Collection row.
        right = left + width
        row_position = (bottom + height - y) / unit - 3.85
        row_index = math.floor(row_position)
        in_popup = left <= x < right and bottom <= y < bottom + height
        target, depth = rows[row_index] if in_popup and 0 <= row_index < len(rows) else ("", 0)
        indent = row_indent(depth, panel_width)
        name_column = left + (1.35 + indent) * unit <= x < right - (TOOLS_WIDTH + 1.5) * unit
        fraction = row_position - row_index
        position = ('INSIDE' if row_index == 0 or .27 <= fraction <= .73
                    else 'BEFORE' if fraction < .27 else 'AFTER')

        if self.source:
            if event.type in {'ESC', 'RIGHTMOUSE', 'WINDOW_DEACTIVATE'}:
                self.clear_drag(context)
                return {'RUNNING_MODAL'}
            if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                source = self.source
                valid = valid_drop(context, source, target, position)
                self.clear_drag(context)
                if valid:
                    bpy.ops.quickcollection.reorder('EXEC_DEFAULT', True, source=source, target=target, position=position)
                return {'RUNNING_MODAL'}
            if event.type == 'MOUSEMOVE':
                self.update_preview(context, target, position)
            return {'RUNNING_MODAL'}
        if event.type == 'WINDOW_DEACTIVATE' or (
            event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS'
        ):
            self.cancel(context)
            return {'FINISHED', 'PASS_THROUGH'}
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            if not in_popup:
                self.cancel(context)
                return {'FINISHED', 'PASS_THROUGH'}
            if name_column and target and row_index > 0:
                self.pending = (target, x, y)
        elif event.type in {'MOUSEMOVE', 'LEFTMOUSE'} and self.pending:
            if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                self.pending = None
            elif event.type == 'MOUSEMOVE' or event.value == 'CLICK_DRAG':
                path, start_x, start_y = self.pending
                if math.hypot(x - start_x, y - start_y) < 5 * context.preferences.system.ui_scale:
                    return {'PASS_THROUGH'}
                self.source = path
                self.pending = None
                self.update_preview(context, target, position, force=True)
                return {'RUNNING_MODAL'}
        return {'PASS_THROUGH'}

    def update_preview(self, context, target, position, *, force=False):
        layer = resolve_branch(context, target) if valid_drop(context, self.source, target, position) else None
        preview = (target, position) if layer else None
        if force or preview != self.preview:
            self.preview = preview
            self.workspace.status_text_set(
                f"{position.title()} · {layer.collection.name}" if layer else "Drag over another collection")
            refresh_browser(context)


def valid_drop(context, source_path, target_path, position):
    if not target_path or source_path == target_path:
        return False
    source = resolve_branch(context, source_path)
    target = resolve_branch(context, target_path)
    old = resolve_branch(context, source_path.rpartition("/")[0])
    parent_path = target_path if position == 'INSIDE' else target_path.rpartition("/")[0]
    new = resolve_branch(context, parent_path)
    return bool(
        source and target and old and new and source.collection != target.collection
        and old.collection.is_editable and new.collection.is_editable
        and not contains_collection(source.collection, new.collection)
        and (old.collection == new.collection or all(child != source.collection for child in new.collection.children))
    )

def sync_outliners(context):
    for window in context.window_manager.windows:
        if window.scene != context.scene:
            continue
        for area in window.screen.areas:
            for space in area.spaces:
                if space.type == 'OUTLINER' and space.display_mode in {'VIEW_LAYER', 'SCENES'}:
                    space.sort_method = 'CUSTOM'
            if area.type == 'OUTLINER':
                area.tag_redraw()


class QUICKCOLLECTION_OT_reorder(bpy.types.Operator):
    bl_idname = "quickcollection.reorder"
    bl_label = "Reorder Collections"
    bl_options = {'UNDO', 'INTERNAL'}

    source: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    target: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    position: EnumProperty(items=[
        ('BEFORE', "Before", ""), ('INSIDE', "Inside", ""), ('AFTER', "After", "")])

    def execute(self, context):
        source = resolve_branch(context, self.source)
        target = resolve_branch(context, self.target)
        old_layer = resolve_branch(context, self.source.rpartition("/")[0])
        new_path = self.target if self.position == 'INSIDE' else self.target.rpartition("/")[0]
        new_layer = resolve_branch(context, new_path)
        if not all((source, target, old_layer, new_layer)) or source == target:
            return {'CANCELLED'}

        child, anchor = source.collection, target.collection
        old_parent, new_parent = old_layer.collection, new_layer.collection
        if (not old_parent.is_editable or not new_parent.is_editable
                or contains_collection(child, new_parent)):
            self.report({'WARNING'}, "Cannot move to this parent")
            return {'CANCELLED'}
        if old_parent != new_parent and any(item == child for item in new_parent.children):
            self.report({'WARNING'}, "This collection is already linked to that parent")
            return {'CANCELLED'}

        order = [item for item in ordered_children(new_parent) if item != child]
        index = len(order)
        if self.position != 'INSIDE':
            if anchor not in order:
                return {'CANCELLED'}
            index = order.index(anchor) + (self.position == 'AFTER')
        order.insert(index, child)
        if old_parent != new_parent:
            # Move only the parent's link. Existing links to all descendants,
            # and the descendant sort indices, belong to the collection itself.
            old_link = next(link for item, link in indexed_children(old_parent) if item == child)
            light_state = old_link.light_linking.link_state
            try:
                new_parent.children.link(child)
                try:
                    new_link = next(link for item, link in indexed_children(new_parent) if item == child)
                    if new_link.light_linking.link_state != light_state:
                        new_link.light_linking.link_state = light_state
                    old_parent.children.unlink(child)
                except (RuntimeError, TypeError):
                    new_parent.children.unlink(child)
                    raise
            except (RuntimeError, TypeError) as error:
                self.report({'WARNING'}, str(error))
                return {'CANCELLED'}

        indices = {item.session_uid: index for index, item in enumerate(order)}
        for item, link in indexed_children(new_parent):
            link.sort_index = indices[item.session_uid]
        sync_outliners(context)
        refresh_browser(context)
        return {'FINISHED'}


def collection_name(layer, depth, selected):
    label = layer.collection.name if depth else bpy.app.translations.pgettext_iface("Scene Collection")
    return f"{label}  •" if layer.collection.session_uid in selected else label


def row_indent(depth, width):
    return min(depth * .65, max(.65, width - TOOLS_WIDTH - 5))


def measure_labels(context, rows, selected):
    """Measure the actual text in UI units, using QuickScene's capped width approach."""
    scale = max(.1, context.preferences.system.ui_scale)
    blf.size(0, context.preferences.ui_styles[0].widget.points * scale)
    unit = 20 * scale
    labels = {path: collection_name(layer, depth, selected) for layer, path, depth in rows}
    measured = {path: blf.dimensions(0, label)[0] / unit for path, label in labels.items()}
    chrome = TOOLS_WIDTH + BOX_PADDING + NAME_PADDING
    maximum = max(8, min(MAX_WIDTH, context.area.width / unit - 1))
    widest = max(measured[path] + row_indent(depth, maximum) for _, path, depth in rows)
    wanted = widest + chrome + .35
    width = min(maximum, max(MIN_WIDTH, math.ceil(wanted * 2) / 2))
    return width, labels, measured, unit


def measure_names(context, rows, selected):
    width, labels, measured, unit = measure_labels(context, rows, selected)
    chrome = TOOLS_WIDTH + BOX_PADDING + NAME_PADDING
    space_width = max(blf.dimensions(0, " ")[0] / unit, .001)
    padded = {}
    for _, path, depth in rows:
        available = width - chrome - row_indent(depth, width)
        padding = max(0, int((available - measured[path]) / space_width))
        text = labels[path]
        while padding and blf.dimensions(0, text + " " * padding)[0] > available * unit:
            padding -= 1
        padded[path] = text + " " * padding
    return width, labels, padded


def draw_create(layout, layer, path):
    row = layout.row()
    row.enabled = layer.collection.is_editable
    row.operator_context = 'EXEC_DEFAULT'
    button = row.template_popup_confirm(
        "quickcollection.open_create", text="New Collection", icon='ADD',
        cancel_text='', cancel_default=True)
    button.path = path


def draw_move(layout, has_selection, collection, label, icon='NONE'):
    layout.operator_context = 'EXEC_DEFAULT'
    if has_selection:
        button = layout.template_popup_confirm(
            "quickcollection.move_objects", text=label, icon=icon, cancel_text='', cancel_default=True)
    else:
        button = layout.operator("quickcollection.move_objects", text=label, icon=icon, translate=False)
    button.collection_uid = collection.session_uid


class QUICKCOLLECTION_OT_move_objects(bpy.types.Operator):
    bl_idname = "quickcollection.move_objects"
    bl_label = "Move to Collection"
    bl_options = {'INTERNAL'}

    collection_uid: bpy.props.IntProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, context):
        if not context.selected_objects:
            return {'CANCELLED'}
        if context.window:
            BROWSERS.pop(context.window.as_pointer(), None)
        return bpy.ops.object.move_to_collection('EXEC_DEFAULT', collection_uid=self.collection_uid)


def draw_collection_row(column, has_selection, layer, path, depth, label, padded, width, drag, marker):
    collection = layer.collection
    split = column.split(factor=1 - TOOLS_WIDTH / (width - BOX_PADDING), align=True)
    name = split.row(align=True)
    if depth:
        spacer = name.row()
        spacer.ui_units_x = row_indent(depth, width)
        spacer.label(text="")
    icon = collection_icon(collection) if depth else 'SCENE_DATA'
    if marker and marker[0] == path:
        position = marker[1]
        if position == 'INSIDE':
            name.progress(factor=1, text=label)
        else:
            marker = name.column(align=True)
            line = marker.row() if position == 'BEFORE' else None
            caption = marker.row()
            caption.scale_y = .8
            caption.label(text=label, icon=icon)
            if line is None:
                line = marker.row()
            line.scale_y = .2
            line.progress(factor=1)
    else:
        move = name.row(align=True)
        in_dragged_branch = drag and drag.source and (path == drag.source or path.startswith(drag.source + "/"))
        if depth and (layer.exclude or not layer.is_visible or in_dragged_branch):
            move.active = False
        draw_move(move, has_selection, collection, padded, icon)

    tools = split.row(align=True)
    if not depth:
        tools.label(text="")
        return

    tools.ui_units_x = TOOLS_WIDTH

    for action, target, field, icon in (
        ('RENAME', collection, 'name', 'BACK'),
        ('EXCLUDE', layer, 'exclude', 'CHECKBOX_DEHLT' if layer.exclude else 'CHECKBOX_HLT'),
        ('SELECT', collection, 'hide_select', 'RESTRICT_SELECT_ON' if collection.hide_select else 'RESTRICT_SELECT_OFF'),
    ):
        button = tools.row(align=True)
        button.ui_units_x = ACTION_WIDTH
        button.enabled = not target.is_property_readonly(field)
        button.operator_context = 'INVOKE_DEFAULT'
        op = button.operator("quickcollection.manage", text="", icon=icon)
        op.action, op.path = action, path


class QUICKCOLLECTION_PT_browser(bpy.types.Panel):
    bl_label = "Move to Collection"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'WINDOW'
    bl_ui_units_x = 13

    def draw(self, context):
        rows = list(tree_rows(context.view_layer.layer_collection))
        selected = selected_collection_uids(context)
        width, labels, padded = measure_names(context, rows, selected)
        popup = context.region_popup
        if popup is not None:
            BROWSERS[context.window.as_pointer()] = (
                popup, [(path, depth) for _, path, depth in rows], width)
        layout = self.layout
        layout.ui_units_x = width
        layout.operator_context = 'INVOKE_DEFAULT'
        drag = DRAGS.get(context.window.as_pointer())
        source = resolve_branch(context, drag.source) if drag and drag.source else None
        layout.label(text=f"Dragging: {source.collection.name}" if source else self.bl_label)
        root, path, _ = rows[0]
        draw_create(layout, root, path)
        marker = drag.preview if drag else None
        if marker and marker[1] == 'AFTER':
            target_path = marker[0]
            last_path = next((path for _, path, _ in reversed(rows)
                             if path == target_path or path.startswith(target_path + "/")), target_path)
            marker = (last_path, 'AFTER')
        column = layout.box().column(align=True)
        for layer, path, depth in rows:
            draw_collection_row(column, bool(selected), layer, path, depth,
                                labels[path], padded[path], width, drag, marker)


class QUICKCOLLECTION_OT_popup(bpy.types.Operator):
    bl_idname = "quickcollection.popup"
    bl_label = "Move to Collection"

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and context.area and context.area.type == 'VIEW_3D'

    def invoke(self, context, event):
        key = context.window.as_pointer()
        BROWSERS.pop(key, None)
        rows = list(tree_rows(context.view_layer.layer_collection))
        width, _, _, _ = measure_labels(context, rows, selected_collection_uids(context))
        QUICKCOLLECTION_PT_browser.bl_ui_units_x = math.ceil(width)
        result = bpy.ops.wm.call_panel('INVOKE_DEFAULT', name="QUICKCOLLECTION_PT_browser", keep_open=True)
        if 'INTERFACE' in result:
            bpy.ops.quickcollection.drag_watch('INVOKE_DEFAULT')
        return result


CLASSES = (QUICKCOLLECTION_OT_manage, QUICKCOLLECTION_OT_create, QUICKCOLLECTION_OT_open_create,
           QUICKCOLLECTION_OT_reorder, QUICKCOLLECTION_OT_drag_watch, QUICKCOLLECTION_OT_move_objects,
           QUICKCOLLECTION_PT_browser, QUICKCOLLECTION_OT_popup)

_keymaps = []
_registered = []


def unregister():
    for keymap, item in reversed(_keymaps):
        keymap.keymap_items.remove(item)
    _keymaps.clear()
    for callback in PENDING_DIALOGS:
        if bpy.app.timers.is_registered(callback):
            bpy.app.timers.unregister(callback)
    PENDING_DIALOGS.clear()
    for drag in DRAGS.values():
        if drag.source:
            drag.workspace.status_text_set(None)
    DRAGS.clear()
    BROWSERS.clear()
    RENAME_WINDOWS.clear()
    for cls in reversed(_registered):
        bpy.utils.unregister_class(cls)
    _registered.clear()


def register():
    try:
        for cls in CLASSES:
            bpy.utils.register_class(cls)
            _registered.append(cls)
        config = bpy.context.window_manager.keyconfigs.addon
        if config:
            keymap = config.keymaps.new(name="Object Mode", space_type='EMPTY')
            item = keymap.keymap_items.new("quickcollection.popup", 'M', 'PRESS', head=True)
            _keymaps.append((keymap, item))
    except Exception:
        unregister()
        raise

