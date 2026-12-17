# SPDX-License-Identifier: GPL-3.0-or-later
"""Popup entry, drag-and-drop listener, keymap and module lifecycle for QuickCollection."""

import math

import bpy

from . import operators, state, ui
from .collection_tree import (
    find_layer_paths,
    is_editable_non_root_branch,
    layer_display_name,
    prune_redundant_descendants,
    resolve_branch,
)

# Measured Blender 5.x wm.call_panel vertical chrome (shadow + inner padding +
# 1-row header + header gap) expressed in row-pitch multiples, and the fraction
# of that chrome lying below the last tree row.
POPUP_CHROME_ROWS = 3.35
POPUP_BOTTOM_RATIO = 0.33
_IDLE_EVENTS = frozenset({'LEFTMOUSE', 'RIGHTMOUSE', 'ESC', 'Z'})


def hit_test_popup(
    left: float,
    bottom: float,
    width: float,
    height: float,
    panel_width: float,
    name_column_fraction: float,
    rows: tuple[tuple[str, int], ...],
    x: float,
    y: float,
    scale: float,
) -> tuple[bool, int, str, int, bool, str]:
    """Map window coordinates onto popup rows using self-calibrating bounds.

    Returns (in_popup, row_index, target_path, depth, in_name_column, placement).
    Placement matches native Outliner zones: top 25% BEFORE, middle 50% INSIDE,
    bottom 25% AFTER (and always INSIDE on Scene Collection or below the last row).
    """
    in_popup = left <= x < left + width and bottom <= y < bottom + height
    row_count = len(rows)
    if not in_popup or row_count == 0:
        return in_popup, -1, "", 0, False, 'INSIDE'

    nominal_unit = 20.0 * max(0.1, scale)
    inferred_pitch = round(height / (row_count + POPUP_CHROME_ROWS))
    if abs(inferred_pitch - nominal_unit) <= max(2.0, nominal_unit * 0.08):
        row_pitch = float(inferred_pitch)
    else:
        row_pitch = nominal_unit

    extra_v = max(0.0, height - row_count * row_pitch)
    bottom_margin = extra_v * POPUP_BOTTOM_RATIO
    tree_top = bottom + bottom_margin + row_count * row_pitch
    row_position = (tree_top - y) / row_pitch
    row_index = math.floor(row_position)

    if 0 <= row_index < row_count:
        target, depth = rows[row_index]
        fraction = row_position - row_index
        if row_index == 0 or 0.25 <= fraction <= 0.75:
            placement = 'INSIDE'
        elif fraction < 0.25:
            placement = 'BEFORE'
        else:
            placement = 'AFTER'
    elif row_index >= row_count:
        # Dropping in the bottom margin below the last row moves into Scene Collection.
        target, depth = rows[0]
        placement = 'INSIDE'
    else:
        return True, row_index, "", 0, False, 'INSIDE'

    content_width = min(width, panel_width * row_pitch)
    h_margin = max(0.0, (width - content_width) * 0.5)
    content_left = left + h_margin
    name_left = content_left + ui.row_prefix_width(depth, panel_width) * row_pitch
    name_right = content_left + name_column_fraction * content_width
    name_column = 0 <= row_index < row_count and name_left <= x < name_right
    return True, row_index, target, depth, name_column, placement


def _resolve_drag_sources(context, browser, clicked_path: str) -> tuple[str, ...]:
    """Return ordered non-redundant paths to drag (supports multi-selection)."""
    if not is_editable_non_root_branch(context, clicked_path):
        return ()
    sel = state.selection_state(context)
    if clicked_path in sel.selected_paths and len(sel.selected_paths) > 1:
        visible_order = [path for path, _ in browser.rows if path in sel.selected_paths]
        remaining = [p for p in sel.selected_paths if p not in visible_order]
        candidates = [
            p for p in (*visible_order, *remaining)
            if is_editable_non_root_branch(context, p)
        ]
        return tuple(prune_redundant_descendants(candidates))
    return (clicked_path,)


class QUICKCOLLECTION_OT_drag_watch(bpy.types.Operator):
    bl_idname = "quickcollection.drag_watch"
    bl_label = "Drag Collection"
    bl_options = {'INTERNAL'}

    def invoke(self, context, event):
        if context.window is None:
            return {'CANCELLED'}
        self.key = context.window.as_pointer()
        prev = state.DRAGS.get(self.key)
        if prev is not None:
            prev.clear()
        self.drag = state.DragState(
            workspace=context.workspace,
            window=context.window,
        )
        state.DRAGS[self.key] = self.drag
        self.area = context.area
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _clear_drag(self, context):
        had_source = bool(self.drag.source)
        self.drag.clear()
        if had_source:
            operators.refresh_browser(context)

    def cancel(self, context):
        self._clear_drag(context)
        if state.DRAGS.get(self.key) is self.drag:
            state.DRAGS.pop(self.key, None)
            state.BROWSERS.pop(self.key, None)

    def _update_preview(self, context, target: str, placement: str, *, force: bool = False):
        sources = self.drag.sources or ((self.drag.source,) if self.drag.source else ())
        valid = bool(target) and bool(sources) and operators.valid_drop_many(
            context, sources, target, placement
        )
        layer = resolve_branch(context, target) if valid else None
        preview = (target, placement) if layer is not None else None
        if force or preview != self.drag.preview:
            self.drag.preview = preview
            if self.drag.workspace is not None:
                try:
                    if layer is not None:
                        root = (
                            context.view_layer.layer_collection
                            if context.view_layer is not None
                            else None
                        )
                        target_name = layer_display_name(layer, root)
                        verb = {
                            'BEFORE': "Insert Before",
                            'INSIDE': "Move Into",
                            'AFTER': "Insert After",
                        }.get(placement, placement.title())
                        self.drag.workspace.status_text_set(
                            f"{verb}: {target_name}  |  LMB: Drop  |  RMB / Esc: Cancel"
                        )
                    else:
                        self.drag.workspace.status_text_set(
                            "Drag over a collection  |  RMB / Esc: Cancel"
                        )
                except (ReferenceError, RuntimeError):
                    pass
            operators.refresh_browser(context)

    def _run_history_step(self, context, *, redo: bool):
        self._clear_drag(context)
        try:
            region = next(
                (r for r in self.area.regions if r.type == 'WINDOW'), None
            )
            if region is not None:
                op = bpy.ops.ed.redo if redo else bpy.ops.ed.undo
                with context.temp_override(area=self.area, region=region):
                    if op.poll() and 'FINISHED' in op():
                        state.prune_session_state(
                            context,
                            live_scene_uids=(s.session_uid for s in bpy.data.scenes),
                        )
                        operators.refresh_browser(context)
        except (ReferenceError, RuntimeError):
            self.cancel(context)
            return False
        return True

    def _record_button_release(self, event):
        # Blender can invoke the button after processing another event, so its
        # invoke event can already reflect a subsequent Ctrl or Shift release.
        drag = self.drag
        modifiers = (event.ctrl, event.shift)
        drag.click_modifiers = modifiers

        def clear_modifiers():
            if drag.click_modifiers is modifiers:
                drag.click_modifiers = None
            return None

        bpy.app.timers.register(clear_modifiers, first_interval=0.0)

    def _invoke_rename(self, context):
        if self.drag.pending is not None:
            self.drag.suppress_click = True
        self._clear_drag(context)
        paths = sorted(state.selection_state(context).selected_paths)
        branches = operators.selected_rename_branches(context, paths)
        if len(branches) > 1:
            bpy.ops.quickcollection.batch_rename('INVOKE_DEFAULT', paths=",".join(paths))
        elif branches:
            bpy.ops.quickcollection.rename('INVOKE_DEFAULT', path=branches[0][0])
        else:
            self.report({'WARNING'}, "Select a collection below Scene Collection")

    def modal(self, context, event):
        browser = state.BROWSERS.get(self.key)
        if state.DRAGS.get(self.key) is not self.drag or browser is None:
            self.cancel(context)
            return {'FINISHED', 'PASS_THROUGH'}

        # A keep-open popover can survive deactivation. Reset the gesture
        # even if the region has not finished layout, then let Blender handle focus.
        if event.type == 'WINDOW_DEACTIVATE':
            self._clear_drag(context)
            self.drag.click_modifiers = None
            self.drag.suppress_click = False
            return {'PASS_THROUGH'}

        try:
            left = browser.region.x
            bottom = browser.region.y
            width = browser.region.width
            height = browser.region.height
        except (ReferenceError, RuntimeError):
            self.cancel(context)
            return {'FINISHED', 'PASS_THROUGH'}

        if width <= 0 or height <= 0:
            self.cancel(context)
            return {'FINISHED', 'PASS_THROUGH'}

        if event.type == 'F2':
            if event.value == 'PRESS' and not event.is_repeat:
                self._invoke_rename(context)
            return {'RUNNING_MODAL'}

        if (
            not self.drag.source
            and self.drag.pending is None
            and event.type not in _IDLE_EVENTS
        ):
            return {'PASS_THROUGH'}

        scale = ui.ui_scale_factor(context)
        x, y = event.mouse_x, event.mouse_y
        in_popup, row_index, target, _depth, name_column, placement = hit_test_popup(
            left, bottom, width, height,
            browser.panel_width, browser.name_column_fraction,
            browser.rows, x, y, scale,
        )

        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            if name_column or self.drag.pending is not None or self.drag.suppress_click:
                self._record_button_release(event)

        if (
            event.type == 'Z'
            and event.ctrl
            and not (event.alt or event.oskey)
        ):
            if event.value == 'PRESS' and not event.is_repeat:
                if not self._run_history_step(context, redo=bool(event.shift)):
                    return {'FINISHED'}
            return {'RUNNING_MODAL'}

        if self.drag.source:
            if event.type in {'ESC', 'RIGHTMOUSE'}:
                self._clear_drag(context)
                return {'RUNNING_MODAL'}
            if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                sources = self.drag.sources or (self.drag.source,)
                valid = bool(target) and operators.valid_drop_many(
                    context, sources, target, placement
                )
                self._clear_drag(context)
                if valid:
                    bpy.ops.quickcollection.reorder(
                        'EXEC_DEFAULT',
                        True,
                        source_path=sources[0],
                        source_paths=",".join(sources),
                        target_path=target,
                        placement=placement,
                        direction='DROP',
                    )
                # Let Blender release its pressed button. select_item ignores
                # the activation from this drag's release.
                return {'PASS_THROUGH'}
            if event.type in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}:
                self._update_preview(context, target, placement)
            return {'RUNNING_MODAL'}

        if self.drag.pending is not None:
            if event.type == 'ESC':
                self.cancel(context)
                return {'FINISHED', 'PASS_THROUGH'}
            if event.type == 'RIGHTMOUSE' and event.value == 'PRESS':
                self.drag.pending = None
            if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                self.drag.pending = None
                return {'PASS_THROUGH'}
            if event.type in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'} or (
                event.type == 'LEFTMOUSE' and event.value == 'CLICK_DRAG'
            ):
                path, start_x, start_y = self.drag.pending
                threshold = max(
                    4.0,
                    getattr(context.preferences.inputs, "drag_threshold_mouse", 3) * scale,
                )
                if (
                    event.value != 'CLICK_DRAG'
                    and math.hypot(x - start_x, y - start_y) < threshold
                ):
                    return {'PASS_THROUGH'}
                sources = _resolve_drag_sources(context, browser, path)
                self.drag.pending = None
                if not sources:
                    return {'PASS_THROUGH'}
                self.drag.sources = sources
                self.drag.source = sources[0]
                self.drag.suppress_click = True
                if self.drag.window is not None:
                    try:
                        self.drag.window.cursor_modal_set('HAND')
                    except (ReferenceError, RuntimeError):
                        pass
                self._update_preview(context, target, placement, force=True)
                return {'RUNNING_MODAL'}
            return {'PASS_THROUGH'}

        if event.type == 'ESC' and event.value == 'PRESS':
            self.cancel(context)
            return {'FINISHED', 'PASS_THROUGH'}

        if event.type == 'RIGHTMOUSE' and event.value == 'PRESS':
            if not 0 <= row_index < len(browser.rows):
                return {'PASS_THROUGH'}
            self.drag.pending = None
            if target and state.select_for_context_menu(context, target):
                operators.refresh_selection(context)
                bpy.ops.wm.call_menu(
                    'INVOKE_DEFAULT',
                    name="QUICKCOLLECTION_MT_context_menu",
                )
                return {'RUNNING_MODAL'}
            return {'PASS_THROUGH'}

        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            self.drag.click_modifiers = None
            self.drag.suppress_click = False
            if not in_popup:
                return {'PASS_THROUGH'}
            if (
                name_column
                and target
                and row_index > 0
                and not (event.ctrl or event.shift or event.alt or event.oskey)
            ):
                # A regular click is executed by the native popup button.
                self.drag.pending = (target, x, y)

        return {'PASS_THROUGH'}


def prepare_popup_state(context) -> list[str]:
    """Prune stale state, expand deep target ancestors, and ensure active selection."""
    state.prune_session_state(
        context,
        live_scene_uids=(scene.session_uid for scene in bpy.data.scenes),
    )
    targets = state.expand_to_targets(context)

    sel = state.selection_state(context)
    if not sel.selected_paths:
        view_layer = context.view_layer
        active_paths = (
            find_layer_paths(
                view_layer.layer_collection, view_layer.active_layer_collection
            )
            if view_layer is not None
            else []
        )
        if active_paths:
            sel.select_single(active_paths[0])
        elif targets:
            sel.select_single(targets[0])

    return targets


class QUICKCOLLECTION_OT_popup(bpy.types.Operator):
    bl_idname = "quickcollection.popup"
    bl_label = "Quick Collection"

    @classmethod
    def poll(cls, context):
        return (
            context.window is not None
            and context.view_layer is not None
            and context.mode == 'OBJECT'
            and context.area is not None
            and context.area.type == 'VIEW_3D'
        )

    def invoke(self, context, event):
        key = context.window.as_pointer()
        state.BROWSERS.pop(key, None)
        prepare_popup_state(context)
        result = bpy.ops.wm.call_panel(
            'INVOKE_DEFAULT', name="QUICKCOLLECTION_PT_browser", keep_open=True
        )
        if 'INTERFACE' in result:
            bpy.ops.quickcollection.drag_watch('INVOKE_DEFAULT')
        return result


CLASSES = (
    QUICKCOLLECTION_OT_drag_watch,
    QUICKCOLLECTION_OT_popup,
)

_keymaps = []
_registered = []


def _remove_keymaps():
    for keymap, item in reversed(_keymaps):
        try:
            keymap.keymap_items.remove(item)
        except (ReferenceError, RuntimeError):
            pass
    _keymaps.clear()
    config = bpy.context.window_manager.keyconfigs.addon
    if config is None:
        return
    for keymap in config.keymaps:
        for item in list(keymap.keymap_items):
            if item.idname == "quickcollection.popup":
                try:
                    keymap.keymap_items.remove(item)
                except (ReferenceError, RuntimeError):
                    pass


def register():
    try:
        state.register()
        operators.register()
        ui.register()
        for cls in CLASSES:
            bpy.utils.register_class(cls)
            _registered.append(cls)
        config = bpy.context.window_manager.keyconfigs.addon
        if config:
            keymap = config.keymaps.new(name="Object Mode", space_type='EMPTY')
            item = keymap.keymap_items.new(
                "quickcollection.popup", 'M', 'PRESS', head=True
            )
            _keymaps.append((keymap, item))
    except Exception:
        unregister()
        raise


def unregister():
    _remove_keymaps()
    for cls in reversed(_registered):
        if cls.is_registered:
            bpy.utils.unregister_class(cls)
    _registered.clear()
    ui.unregister()
    operators.unregister()
    state.unregister()
