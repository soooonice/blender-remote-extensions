# SPDX-License-Identifier: GPL-3.0-or-later
"""Lightweight native Outliner-style UI for QuickCollection."""

import math
from functools import lru_cache

import blf
import bpy

from .collection_tree import (
    is_branch_or_descendant,
    is_editable_data,
    is_editable_non_root_branch,
    layer_display_name,
    resolve_branch,
    resolve_branch_from_root,
    tree_rows,
)
from .operators import refresh_selection
from .state import (
    BROWSERS,
    DRAGS,
    BrowserState,
    branch_state_key,
    expanded_set,
    focused_branch,
    select_for_context_menu,
    selection_state,
)

# Shared layout geometry (in UI units) used by both drawing and drag hit-testing.
INDENT_STEP = 0.75
TOGGLE_WIDTH = 1.0
ROW_TOOL_WIDTH = 1.0
ROW_TOOLS_WIDTH = 3.0 * ROW_TOOL_WIDTH
NAME_CHROME_UNITS = 2.0
MIN_WIDTH = 12.0
MAX_WIDTH = 36.0

ICONS = frozenset(
    bpy.types.UILayout.bl_rna.functions["operator"].parameters["icon"].enum_items.keys()
)


def collection_icon(collection) -> str:
    icon = collection.color_tag.replace("COLOR_", "COLLECTION_COLOR_", 1)
    return icon if icon in ICONS and icon != "NONE" else "OUTLINER_COLLECTION"


def ui_scale_factor(context) -> float:
    """Return effective UI scale factor in both GUI and headless sessions."""
    system = context.preferences.system
    scale = getattr(system, "ui_scale", 0.0) or 0.0
    if scale > 0.0:
        return scale
    dpi = getattr(system, "dpi", 72) or 72
    pixel_size = getattr(system, "pixel_size", 1.0) or 1.0
    return max(0.1, (dpi * pixel_size) / 72.0)


def selected_object_collection_counts(context) -> tuple[int, dict[int, int]]:
    """Return (total_selected_objects, {collection_session_uid: selected_count_in_collection})."""
    selected = getattr(context, "selected_objects", None) or ()
    total = len(selected)
    if not total:
        return 0, {}
    counts: dict[int, int] = {}
    for obj in selected:
        for collection in obj.users_collection:
            uid = collection.session_uid
            counts[uid] = counts.get(uid, 0) + 1
    return total, counts


def membership_dot_icon(
    collection_uid: int,
    selected_count: int,
    col_counts: dict[int, int],
) -> str:
    """Return dot icon reflecting whether all, some, or none of selected objects belong here."""
    if selected_count <= 0:
        return 'RADIOBUT_OFF'
    count = col_counts.get(collection_uid, 0)
    if count >= selected_count:
        return 'RADIOBUT_ON'
    if count > 0:
        return 'LAYER_USED' if 'LAYER_USED' in ICONS else 'DOT'
    return 'RADIOBUT_OFF'


def row_label(layer, depth: int) -> str:
    return (
        layer.collection.name
        if depth
        else bpy.app.translations.pgettext_iface("Scene Collection")
    )


def row_indent(depth: int, tree_width: float) -> float:
    if depth <= 1:
        return 0.0
    max_indent = max(INDENT_STEP, tree_width - TOGGLE_WIDTH - 5.0)
    return min((depth - 1) * INDENT_STEP, max_indent)


def row_prefix_width(depth: int, panel_width: float) -> float:
    if depth == 0:
        return 0.0
    return row_indent(depth, panel_width - ROW_TOOLS_WIDTH) + TOGGLE_WIDTH


def row_split_factor(panel_width: float) -> float:
    return 1.0 - ROW_TOOLS_WIDTH / panel_width


@lru_cache(maxsize=1024)
def _measure_label_units_cached(label: str, scale_key: int, points_key: int) -> float:
    """Measure rendered label width in UI units via blf, cached by font size."""
    if not label:
        return 0.0
    scale = scale_key * 0.01
    points = points_key * 0.1
    unit = 20.0 * scale
    try:
        blf.size(0, points * scale)
        width_px = blf.dimensions(0, label)[0]
        if width_px > 0.0:
            return width_px / unit
    except (RuntimeError, ValueError, TypeError):
        pass
    return sum(0.85 if ord(ch) > 127 else 0.45 for ch in label)


def estimate_panel_width(context, rows) -> float:
    """Size the popup in UI units to fit visible indents, names and row tools."""
    scale = ui_scale_factor(context)
    unit = 20.0 * scale
    ui_styles = getattr(context.preferences, "ui_styles", None)
    points = ui_styles[0].widget.points if ui_styles else 11.0
    scale_key = max(10, round(scale * 100))
    points_key = max(10, round(points * 10))

    area = getattr(context, "area", None)
    if area is not None and area.width > 0:
        area_max = max(MIN_WIDTH, area.width / unit - 2.0)
        cap = min(MAX_WIDTH, area_max)
    else:
        cap = MAX_WIDTH

    widest_name = 0.0
    for layer, _, depth, _ in rows:
        label = row_label(layer, depth)
        text_units = _measure_label_units_cached(label, scale_key, points_key)
        prefix = row_prefix_width(depth, cap) if depth else 0.0
        widest_name = max(widest_name, prefix + text_units + NAME_CHROME_UNITS)

    wanted = widest_name + ROW_TOOLS_WIDTH + 0.6
    return min(cap, max(MIN_WIDTH, math.ceil(wanted * 2.0) / 2.0))


def _has_editable_non_root_selection(context) -> bool:
    sel = selection_state(context)
    return any(
        is_editable_non_root_branch(context, path)
        for path in sel.selected_paths
    )


def draw_collection_context_menu(layout, context, *, target_path=""):
    """Draw Outliner-style collection management actions."""
    if target_path:
        target_layer = resolve_branch(context, target_path)
    else:
        target_layer, target_path = focused_branch(context)
    can_create = target_layer is not None and is_editable_data(target_layer.collection)
    has_sel = _has_editable_non_root_selection(context)

    col = layout.column()
    col.enabled = can_create
    col.operator_context = 'EXEC_DEFAULT'
    op = col.operator(
        "quickcollection.create",
        text="New Collection",
        icon='COLLECTION_NEW',
    )
    op.parent_path = target_path
    op.move_selected = False

    layout.separator()

    col = layout.column()
    col.enabled = has_sel
    col.operator_context = 'EXEC_DEFAULT'
    op = col.operator(
        "quickcollection.duplicate",
        text="Duplicate Collection",
        icon='DUPLICATE',
    )
    op.linked = False

    col = layout.column()
    col.enabled = has_sel
    col.operator_context = 'EXEC_DEFAULT'
    op = col.operator(
        "quickcollection.duplicate",
        text="Duplicate Linked",
        icon='LINKED',
    )
    op.linked = True

    layout.separator()

    col = layout.column()
    col.enabled = has_sel
    col.operator_context = 'EXEC_DEFAULT'
    op = col.operator(
        "quickcollection.delete",
        text="Delete",
        icon='X',
    )
    op.delete_hierarchy = False

    col = layout.column()
    col.enabled = has_sel
    col.operator_context = 'EXEC_DEFAULT'
    op = col.operator(
        "quickcollection.delete",
        text="Delete Hierarchy",
        icon='TRASH',
    )
    op.delete_hierarchy = True

    layout.separator()

    col = layout.column()
    col.enabled = target_layer is not None
    col.operator_context = 'EXEC_DEFAULT'
    op = col.operator("quickcollection.select_objects", icon='RESTRICT_SELECT_OFF')
    selected = selection_state(context).selected_paths
    paths = selected if target_path in selected else (target_path,)
    op.paths = ",".join(sorted(paths))


def draw_button_context_menu(self, context):
    """Prepend collection actions when Blender opens its native button context menu."""
    btn_op = getattr(context, "button_operator", None)
    if btn_op is None:
        return
    rna = getattr(btn_op, "bl_rna", None)
    if rna is None:
        return
    if rna.identifier == "QUICKCOLLECTION_OT_select_item":
        target_path = getattr(btn_op, "path", "")
    elif rna.identifier == "QUICKCOLLECTION_OT_move_objects":
        target_path = getattr(btn_op, "target_path", "")
    else:
        return
    if not select_for_context_menu(context, target_path):
        return
    refresh_selection(context)
    draw_collection_context_menu(self.layout, context, target_path=target_path)
    self.layout.separator()


class QUICKCOLLECTION_MT_context_menu(bpy.types.Menu):
    bl_label = "Collection"

    def draw(self, context):
        draw_collection_context_menu(self.layout, context)


def _draw_collection_row(
    column,
    layer,
    path: str,
    depth: int,
    has_children: bool,
    is_expanded: bool,
    is_selected: bool,
    label: str,
    selected_count: int,
    col_counts: dict[int, int],
    tree_width: float,
    split_factor: float,
    drag_sources: tuple[str, ...],
    marker,
):
    collection = layer.collection
    split = column.split(factor=split_factor, align=True)

    # Left: strictly left-aligned indentation + disclosure triangle + selectable name.
    left = split.row(align=True)
    left.alignment = 'LEFT'
    if depth:
        indent = row_indent(depth, tree_width)
        if indent > 0.0:
            spacer = left.row(align=True)
            spacer.ui_units_x = indent
            spacer.label(text="")

        toggle = left.row(align=True)
        toggle.ui_units_x = TOGGLE_WIDTH
        if has_children:
            toggle.operator_context = 'INVOKE_DEFAULT'
            op = toggle.operator(
                "quickcollection.toggle_expand",
                text="",
                icon='DISCLOSURE_TRI_DOWN' if is_expanded else 'DISCLOSURE_TRI_RIGHT',
                emboss=False,
            )
            op.path = path
        else:
            toggle.label(text="", icon='BLANK1')

    icon = collection_icon(collection) if depth else 'SCENE_DATA'
    position = marker[1] if marker and marker[0] == path else None
    if position in {'BEFORE', 'AFTER'}:
        drop_box = left.row(align=True)
        drop_box.alignment = 'EXPAND'
        indicator = drop_box.column(align=True)
        if position == 'BEFORE':
            line = indicator.row()
            line.scale_y = 0.16
            line.progress(factor=1.0)
        caption = indicator.row()
        caption.scale_y = 0.84
        caption.label(text=label, icon=icon)
        if position == 'AFTER':
            line = indicator.row()
            line.scale_y = 0.16
            line.progress(factor=1.0)
    else:
        is_inside_target = position == 'INSIDE'
        highlighted = is_selected or is_inside_target
        name_row = left.row(align=True)
        name_row.alignment = 'LEFT'
        in_dragged_branch = bool(drag_sources) and any(
            is_branch_or_descendant(path, src) for src in drag_sources
        )
        if depth and not is_inside_target and (
            layer.exclude or not layer.is_visible or in_dragged_branch
        ):
            name_row.active = False
        name_row.operator_context = 'INVOKE_DEFAULT'
        op = name_row.operator(
            "quickcollection.select_item",
            text=label,
            icon=icon,
            emboss=highlighted,
            depress=highlighted,
            translate=False,
        )
        op.path = path

    # Right: fixed column order [Move Selected Dot | Exclude | Selectable].
    controls = split.row(align=True)
    controls.alignment = 'RIGHT'

    editable = is_editable_data(collection)

    dot = controls.row(align=True)
    dot.ui_units_x = ROW_TOOL_WIDTH
    dot.enabled = selected_count > 0 and editable
    dot.operator_context = 'EXEC_DEFAULT'
    op = dot.operator(
        "quickcollection.move_objects",
        text="",
        icon=membership_dot_icon(collection.session_uid, selected_count, col_counts),
        emboss=False,
    )
    op.target_path = path

    if depth:
        excl = controls.row(align=True)
        excl.ui_units_x = ROW_TOOL_WIDTH
        excl.prop(layer, "exclude", text="", emboss=False)

        sel_btn = controls.row(align=True)
        sel_btn.ui_units_x = ROW_TOOL_WIDTH
        sel_btn.prop(collection, "hide_select", text="", emboss=False)

    else:
        for _ in range(2):
            pad = controls.row(align=True)
            pad.ui_units_x = ROW_TOOL_WIDTH
            pad.label(text="", icon='BLANK1')


class QUICKCOLLECTION_PT_browser(bpy.types.Panel):
    bl_label = "Quick Collection"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'WINDOW'
    bl_ui_units_x = 0

    @classmethod
    def poll(cls, context):
        return context.window is not None and context.view_layer is not None

    def draw(self, context):
        if context.window is None or context.view_layer is None:
            return

        view_layer = context.view_layer
        root = view_layer.layer_collection
        expanded = expanded_set(context)
        sel = selection_state(context)
        rows = list(tree_rows(root, expanded))
        if not rows:
            return

        selected_count, col_counts = selected_object_collection_counts(context)
        width = estimate_panel_width(context, rows)
        tree_width = width - ROW_TOOLS_WIDTH
        split_factor = row_split_factor(width)
        visible_layers = {path: layer for layer, path, _, _ in rows}

        win_key = context.window.as_pointer()
        popup = getattr(context, "region_popup", None)
        view_key = branch_state_key(context)
        if popup is not None and view_key is not None:
            BROWSERS[win_key] = BrowserState(
                region=popup,
                rows=tuple((path, depth) for _, path, depth, _ in rows),
                panel_width=width,
                name_column_fraction=split_factor,
                view_key=view_key,
            )

        drag = DRAGS.get(win_key)
        drag_sources = (
            drag.sources
            if drag and drag.sources
            else ((drag.source,) if drag and drag.source else ())
        )
        drag_source = (
            visible_layers.get(drag_sources[0])
            or resolve_branch_from_root(root, drag_sources[0])
            if drag_sources
            else None
        )
        target_layer, target_path = focused_branch(context, visible_layers=visible_layers)

        layout = self.layout
        layout.ui_units_x = width

        # Header row (strictly 1 UI row tall to keep drag hit-testing aligned).
        header = layout.row(align=True)
        title = header.row(align=True)
        if drag_source is not None:
            preview = drag.preview if drag else None
            preview_layer = (
                visible_layers.get(preview[0])
                or resolve_branch_from_root(root, preview[0])
                if preview
                else None
            )
            if preview and preview_layer is not None:
                preview_name = layer_display_name(preview_layer, root)
                prefix_symbol = {
                    'BEFORE': "▲ Before",
                    'INSIDE': "Into",
                    'AFTER': "▼ After",
                }.get(preview[1], preview[1])
                title.label(text=f"{prefix_symbol}: {preview_name}")
            elif len(drag_sources) > 1:
                title.label(text=f"Dragging {len(drag_sources)} collections")
            else:
                title.label(text=f"Dragging: {drag_source.collection.name}")
        elif len(sel.selected_paths) > 1:
            title.label(text=f"{self.bl_label} ({len(sel.selected_paths)} selected)")
        else:
            title.label(text=self.bl_label)

        can_create = target_layer is not None and is_editable_data(target_layer.collection)
        add_btn = header.row(align=True)
        add_btn.alignment = 'RIGHT'
        add_btn.enabled = can_create
        add_btn.operator_context = 'EXEC_DEFAULT'
        op = add_btn.operator(
            "quickcollection.create",
            text="",
            icon='ADD',
            emboss=False,
        )
        op.parent_path = target_path
        op.move_selected = False

        marker = drag.preview if drag else None
        if marker and marker[1] == 'AFTER':
            target_marker_path = marker[0]
            last_path = next(
                (
                    path
                    for _, path, _, _ in reversed(rows)
                    if is_branch_or_descendant(path, target_marker_path)
                ),
                target_marker_path,
            )
            marker = (last_path, 'AFTER')

        # Main body: clean Outliner-style collection tree.
        tree_col = layout.column(align=True)
        for layer, path, depth, has_children in rows:
            _draw_collection_row(
                tree_col,
                layer,
                path,
                depth,
                has_children,
                path in expanded,
                path in sel.selected_paths,
                row_label(layer, depth),
                selected_count,
                col_counts,
                tree_width,
                split_factor,
                drag_sources,
                marker,
            )


CLASSES = (
    QUICKCOLLECTION_MT_context_menu,
    QUICKCOLLECTION_PT_browser,
)


def register():
    try:
        for cls in CLASSES:
            bpy.utils.register_class(cls)
        if hasattr(bpy.types, "UI_MT_button_context_menu"):
            bpy.types.UI_MT_button_context_menu.prepend(draw_button_context_menu)
    except Exception:
        unregister()
        raise


def unregister():
    if hasattr(bpy.types, "UI_MT_button_context_menu"):
        try:
            bpy.types.UI_MT_button_context_menu.remove(draw_button_context_menu)
        except ValueError:
            pass
    for cls in reversed(CLASSES):
        if cls.is_registered:
            bpy.utils.unregister_class(cls)
