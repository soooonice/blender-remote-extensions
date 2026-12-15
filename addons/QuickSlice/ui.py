# SPDX-License-Identifier: GPL-3.0-or-later
from .common import FEATURE_COLORS, FALLBACK_COLOR, FILAMENT_COLOR
from .common import INFILL_PATTERNS
from .common import STATE
from .common import SUPPORT_COLOR
from .common import SUPPORT_MODES
from .preview import PREVIEWS
from .preview import SLOT_COUNT
from .preview import _SYNC_GUARD
from .preview import _assign_slot
from .preview import _find_object
from .preview import _fmt_est
from .preview import _fmt_sec
from .preview import _g
from .preview import _nozzle_items
from .preview import _on_global_color
from .preview import _on_layer_change
from .preview import _on_nozzle_change
from .preview import _on_object_color
from .preview import _on_object_layer
from .preview import _on_object_layer_frac
from .preview import _on_printer_change
from .preview import _on_settings_change
from .preview import _on_shading
from .preview import _on_sides_change
from .preview import _on_support_color
from .preview import _printer_items
from .preview import _register_slot
from .preview import _selected_names
from .preview import _selected_previews
from .preview import _slot_name
from .preview import _slot_of
from .preview import _start_queue
from .preview import _tag_redraw
from .preview import _time_to_sec
from .preview import _usage_split
from .preview import cleanup
from .preview import clear_object
from .preview import start_slice
from .preview import sync_settings_from_presets
import bpy


_UI_REGISTERED = False


_UI_CLASSES = []


class SLICEPREVIEW_OT_expand(bpy.types.Operator):
    bl_idname = "slicepreview.expand"
    bl_label = "Expand"
    bl_description = "Show or hide this object's own settings"
    bl_options = {"REGISTER", "INTERNAL"}

    name: bpy.props.StringProperty()

    def execute(self, context):
        expanded = STATE.setdefault("expanded", set())
        if self.name in expanded:
            expanded.discard(self.name)
            if STATE.get("edit_target") == self.name:
                STATE["edit_target"] = None
        else:
            expanded.add(self.name)          # several rows may stay open
            STATE["edit_target"] = self.name
            _assign_slot(self.name)
            pv = PREVIEWS.get(self.name)
            obj = _find_object(self.name)
            total = len((pv or {}).get("batches") or [])
            if pv is not None and obj is not None and total:
                layer = max(1, min(int(pv.get("layer") or total), total))
                _SYNC_GUARD["busy"] = True
                try:
                    obj.slice_preview_color = tuple(
                        pv.get("color") or FILAMENT_COLOR)
                    obj.slice_preview_layer = layer
                finally:
                    _SYNC_GUARD["busy"] = False
        _tag_redraw()
        return {"FINISHED"}


class SLICEPREVIEW_OT_visibility(bpy.types.Operator):
    bl_idname = "slicepreview.visibility"
    bl_label = "Toggle Preview Visibility"
    bl_description = "Show or hide this preview while keeping its slice data"
    bl_options = {"INTERNAL"}

    name: bpy.props.StringProperty()

    def execute(self, context):
        pv = PREVIEWS.get(self.name)
        if pv is None:
            return {"CANCELLED"}
        pv["hidden"] = not pv.get("hidden")
        _tag_redraw()
        return {"FINISHED"}


class SLICEPREVIEW_OT_obj_update(bpy.types.Operator):
    bl_idname = "slicepreview.obj_update"
    bl_label = "Update"
    bl_description = "Re-slice only this object with the current settings"
    bl_options = {"REGISTER", "UNDO"}

    name: bpy.props.StringProperty()

    def execute(self, context):
        obj = _find_object(self.name)
        if obj is None:
            self.report({"ERROR"}, "object not found")
            return {"CANCELLED"}
        if STATE["phase"] in ("slicing", "parsing", "building"):
            self.report({"ERROR"}, "a slice is already running")
            return {"CANCELLED"}
        start_slice([obj])          # start_slice replaces that preview itself
        return {"FINISHED"}


class SLICEPREVIEW_OT_obj_clear(bpy.types.Operator):
    bl_idname = "slicepreview.obj_clear"
    bl_label = "Clear"
    bl_description = "Remove this object's preview and restore it"
    bl_options = {"REGISTER", "UNDO"}

    name: bpy.props.StringProperty()

    def execute(self, context):
        name = self.name
        clear_object(name, restore=True)
        expanded = STATE.setdefault("expanded", set())
        expanded.discard(name)
        if STATE.get("edit_target") == name:
            STATE["edit_target"] = None
        if not PREVIEWS and STATE["phase"] == "ready":
            STATE["phase"] = "idle"
        _tag_redraw()
        return {"FINISHED"}


class SLICEPREVIEW_OT_clear(bpy.types.Operator):
    bl_idname = "slicepreview.clear"
    bl_label = "Clear"
    bl_description = "Remove the preview of the selected object(s); keep the rest"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        names = [n for n in _selected_names(context) if n in PREVIEWS]
        if not names and STATE.get("active") in PREVIEWS:
            names = [STATE["active"]]
        for name in names:
            clear_object(name, restore=True)
        if not names:
            self.report({"INFO"}, "no preview to clear")
        else:
            self.report({"INFO"}, "cleared %d preview(s)" % len(names))
        if not PREVIEWS:
            STATE["phase"] = "idle"
        _tag_redraw()
        return {"FINISHED"}


class SLICEPREVIEW_OT_clear_all(bpy.types.Operator):
    bl_idname = "slicepreview.clear_all"
    bl_label = "Clear All"
    bl_description = "Remove every preview, restore all objects and delete temp files"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        cleanup(restore_visibility=True, remove_files=True)
        return {"FINISHED"}


class SLICEPREVIEW_OT_reslice(bpy.types.Operator):
    bl_idname = "slicepreview.reslice"
    bl_label = "Slice Selected"
    bl_description = "Slice the selected mesh(es); existing previews are kept"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return any(o.type == "MESH" for o in context.selected_objects) or \
            (context.active_object is not None and
             context.active_object.type == "MESH")

    def execute(self, context):
        objs = [o for o in context.selected_objects if o.type == "MESH"]
        if not objs and context.active_object is not None:
            obj = context.active_object
            objs = [obj] if obj.type == "MESH" else []
        if not objs:
            self.report({"ERROR"}, "select a mesh object first")
            return {"CANCELLED"}
        ok = start_slice(objs)
        self.report({"INFO" if ok else "ERROR"},
                    "slice started" if ok else "could not start")
        return {"FINISHED"}


class SLICEPREVIEW_OT_repair(bpy.types.Operator):
    bl_idname = "slicepreview.repair"
    bl_label = "Repair & Slice"
    bl_description = "Let Bambu Studio repair the open edges while loading, then slice"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        pending = STATE.get("pending") or {}
        names = pending.get("objects") or []
        objs = [o for o in (_find_object(n) for n in names) if o is not None]
        if not objs:
            self.report({"ERROR"}, "nothing to slice")
            return {"CANCELLED"}
        STATE["repair_confirmed"] = True
        STATE["repaired_open_edges"] = sum(
            d.get("open_edges", 0) for d in pending.get("defects", {}).values())
        STATE["pending"] = None
        _start_queue(objs, pending.get("defects"))
        return {"FINISHED"}


class SLICEPREVIEW_OT_slice_anyway(bpy.types.Operator):
    bl_idname = "slicepreview.slice_anyway"
    bl_label = "Slice Anyway"
    bl_description = "Slice without the repair notice (Bambu still repairs on load)"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        pending = STATE.get("pending") or {}
        names = pending.get("objects") or []
        objs = [o for o in (_find_object(n) for n in names) if o is not None]
        STATE["pending"] = None
        if not objs:
            return {"CANCELLED"}
        _start_queue(objs, None)
        return {"FINISHED"}


class SLICEPREVIEW_OT_cancel(bpy.types.Operator):
    bl_idname = "slicepreview.cancel"
    bl_label = "Cancel"
    bl_description = "Dismiss the repair notice"

    def execute(self, context):
        STATE["pending"] = None
        _tag_redraw()
        return {"FINISHED"}


class SLICEPREVIEW_OT_report(bpy.types.Operator):
    bl_idname = "slicepreview.report"
    bl_label = "Print Report"
    bl_description = "Print the timing/error report to the system console"

    def execute(self, context):
        for line in STATE["report"]:
            print(line)
        if STATE.get("traceback"):
            print(STATE["traceback"])
        return {"FINISHED"}


class SLICEPREVIEW_PT_panel(bpy.types.Panel):
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "View"
    bl_label = "QuickSlice"

    def draw(self, context):
        layout = self.layout
        st = STATE
        scene = context.scene
        expanded = st.setdefault("expanded", set())
        act_obj = context.active_object
        if act_obj is not None and act_obj.name in PREVIEWS:
            st["active"] = act_obj.name
        busy = st["phase"] in ("slicing", "parsing", "building")
        actions = layout.row(align=True)
        actions.enabled = not busy
        actions.scale_y = 1.25
        primary = actions.row(align=True)
        primary.alert = bool(st.get("dirty")) and not busy
        primary.operator("slicepreview.reslice", icon="RENDER_STILL")
        clear = actions.row(align=True)
        clear.enabled = bool(PREVIEWS)
        clear.operator("slicepreview.clear_all", text="", icon="TRASH")

        # ---- status -----------------------------------------------------
        if st["phase"] == "error":
            box = layout.box()
            box.alert = True
            box.label(text=str(st["error"])[:80], icon="ERROR")
        elif st["phase"] in ("slicing", "parsing"):
            layout.label(text="Slicing %s" % (st.get("current") or "?"),
                         icon="TIME")
        elif st["phase"] == "building":
            layout.label(text="Building %d/%d" % (st.get("built", 0),
                                                  st.get("build_total", 0)),
                         icon="MOD_BUILD")
        elif PREVIEWS:
            layout.label(text="%d preview(s)" % len(PREVIEWS), icon="CHECKMARK")
        else:
            layout.label(text="No preview", icon="INFO")

        # ---- repair notice ---------------------------------------------
        pending = st.get("pending")
        if pending:
            warn = layout.box()
            warn.alert = True
            warn.label(text="Open edges detected", icon="ERROR")
            for name, d in list(pending.get("defects", {}).items())[:3]:
                warn.label(text="%s: %d open / %d non-manifold"
                           % (name[:16], d.get("open_edges", 0),
                              d.get("non_manifold_edges", 0)))
            row = warn.row(align=True)
            row.operator("slicepreview.repair", icon="MODIFIER")
            row.operator("slicepreview.slice_anyway", text="Anyway")
            warn.operator("slicepreview.cancel", text="Cancel")

        # ---- global layer slider ----------------------------------------
        if PREVIEWS:
            max_layers = max((len(p.get("batches") or []) or 1)
                             for p in PREVIEWS.values())
            glob = max(1, min(int(scene.slice_preview_layer), max_layers))
            box = layout.box()
            row = box.row(align=True)
            row.label(text="Global layer")
            row.label(text="%d / %d" % (glob, max_layers))
            box.prop(scene, "slice_preview_layer", text="", slider=True)


        # ---- global slice settings --------------------------------------
        settings = layout.box()
        settings.label(text="Slice settings", icon="SETTINGS")
        col = settings.column()
        col.use_property_split = True
        col.use_property_decorate = False
        col.prop(scene, "slice_preview_printer", text="Printer")
        col.prop(scene, "slice_preview_nozzle", text="Nozzle")
        col.prop(scene, "slice_preview_layer_height", text="Layer height")
        presets = settings.row(align=True)
        for height in (0.12, 0.16, 0.20, 0.28):
            op = presets.operator("wm.context_set_float", text=f"{height:.2f}",
                                  depress=abs(scene.slice_preview_layer_height - height) < 1e-5)
            op.data_path = "scene.slice_preview_layer_height"
            op.value = height
        col = settings.column()
        col.use_property_split = True
        col.use_property_decorate = False
        col.prop(scene, "slice_preview_support", text="Support")
        if scene.slice_preview_support != "none":
            opened = scene.slice_preview_advanced
            header = col.row()
            header.use_property_split = False
            header.prop(scene, "slice_preview_advanced", text="Support Advanced",
                        icon="TRIA_DOWN" if opened else "TRIA_RIGHT", emboss=False, toggle=True)
            if opened:
                for key, title in (("angle", "Angle"), ("z", "Top gap"),
                                   ("xy", "XY gap"), ("iface", "Interface gap"),
                                   ("branch", "Branch"), ("small", "Drop small")):
                    col.prop(scene, "slice_preview_support_" + key, text=title)

        col.prop(scene, "slice_preview_walls", text="Walls")
        col.separator()
        col.prop(scene, "slice_preview_infill_pattern", text="Infill")
        col.prop(scene, "slice_preview_infill_density", text="Density")
        col.separator()
        col.prop(scene, "slice_preview_color", text="Color")
        col.prop(scene, "slice_preview_support_color", text="Support color")

        if not PREVIEWS:
            return

        row = layout.row(align=True)
        row.prop(scene, "slice_preview_shading", text="")
        row.prop(scene, "slice_preview_sides", text="")
        row.operator("slicepreview.report", text="", icon="CONSOLE")

        layout.prop(scene, "slice_preview_bed")
        if scene.slice_preview_shading == "line_type":
            legend = layout.box()
            legend.label(text="Line Type")
            features = {key for p in PREVIEWS.values()
                        for key in (p.get("parsed") or {}).get("features", ())}
            for key in sorted(features):
                item = legend.row(align=True)
                item.template_node_socket(color=(*FEATURE_COLORS.get(key, FALLBACK_COLOR), 1.0))
                item.label(text=key)

        # Each preview is a separate print job.
        sel = _selected_previews(context) or list(PREVIEWS.values())
        total_time = 0
        weight = support = 0.0
        for p in sel:
            estimate = p.get("estimate") or {}
            total_time += _time_to_sec(estimate.get("time"))
            if p.get("parsed"):
                grams, _, sup, _, _ = _usage_split(p["parsed"])
                weight += grams
                support += sup
            else:
                weight += float(estimate.get("weight_g") or 0)
        box = layout.box()
        box.label(text=f"Separate jobs ({len(sel)})")
        split = box.split(factor=0.5)
        split.label(text=_fmt_sec(total_time) if total_time else "?", icon="TIME")
        split.label(text=f"{_g(weight)} g")
        share = f"{support / weight:.1%}" if weight else "-"
        box.label(text=f"Support: {_g(support)} g ({share})")

        # ---- object list ---------------------------------------------------
        box = layout.box()
        box.label(text="Objects (%d)" % len(PREVIEWS), icon="OUTLINER_OB_MESH")
        for name, p in PREVIEWS.items():
            row = box.row(align=True)
            is_open = name in expanded
            op = row.operator("slicepreview.expand", text="",
                              icon="DISCLOSURE_TRI_DOWN" if is_open
                              else "DISCLOSURE_TRI_RIGHT", emboss=False)
            op.name = name
            row.label(text=name)
            row.operator("slicepreview.visibility", text="",
                         icon="HIDE_ON" if p.get("hidden") else "HIDE_OFF").name = name
            controls = row.row(align=True)
            controls.enabled = not busy
            controls.operator("slicepreview.obj_update", text="", icon="FILE_REFRESH").name = name
            controls.operator("slicepreview.obj_clear", text="", icon="X").name = name
            if is_open:
                box.label(text=_fmt_est(p))
                row_obj = _find_object(name)
                if row_obj is not None:
                    head = box.row(align=True)
                    head.label(text="Layer")
                    head.label(text="%d / %d"
                               % (int(p.get("layer") or 0),
                                  len(p.get("batches") or [])))
                    slot = _slot_of(name)
                    box.row().prop(row_obj, _slot_name(slot), text="",
                                   slider=True)
                    sub = box.column()
                    sub.use_property_split = True
                    sub.use_property_decorate = False
                    sub.prop(row_obj, "slice_preview_color", text="Color")


class QuickSlicePreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    def draw(self, context):
        from pathlib import Path
        col = self.layout.column(align=True)
        col.label(text="3D 视图 → N 侧栏 → Quick Nice → QuickSlice")
        col.label(text="需要 Bambu Studio。选择网格，点击 Slice Selected，再拖动层滑块查看刀路。")
        col.label(text="安装目录：" + str(Path(__file__).resolve().parent), icon='FILE_FOLDER')


def register_ui():
    global _UI_REGISTERED, _UI_CLASSES
    _UI_CLASSES = [
        QuickSlicePreferences,        SLICEPREVIEW_OT_clear,
        SLICEPREVIEW_OT_clear_all,
        SLICEPREVIEW_OT_expand,
        SLICEPREVIEW_OT_visibility,
        SLICEPREVIEW_OT_obj_update,
        SLICEPREVIEW_OT_obj_clear,
        SLICEPREVIEW_OT_reslice,
        SLICEPREVIEW_OT_repair,
        SLICEPREVIEW_OT_slice_anyway,
        SLICEPREVIEW_OT_cancel,
        SLICEPREVIEW_OT_report,
    ]
    for cls in _UI_CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.slice_preview_advanced = bpy.props.BoolProperty(
        name="Support Advanced", default=False, options={"SKIP_SAVE"})
    bpy.types.Scene.slice_preview_bed = bpy.props.BoolProperty(
        name="Show Print Bed", description="Show the plate centered under each job. Red indicates oversize",
        default=False)
    bpy.types.Scene.slice_preview_layer = bpy.props.IntProperty(
        name="Layer",
        description="Topmost layer shown in the preview",
        default=1, min=0, max=1000000,
        update=_on_layer_change)
    bpy.types.Scene.slice_preview_shading = bpy.props.EnumProperty(
        name="Shading",
        description="Filament = one color like the Bambu default preview; "
                    "Line type = color per print feature",
        items=[("filament", "Filament", "Single filament color, shaded beads"),
               ("line_type", "Line type", "One color per print feature")],
        default="filament",
        update=_on_shading)
    bpy.types.Scene.slice_preview_sides = bpy.props.IntProperty(
        name="Bead sides",
        description="Facets around each extrusion bead: 3 is angular, 6-8 looks "
                    "round, more costs GPU memory",
        default=6, min=3, max=16,
        update=_on_sides_change)

    # ---- compact slice settings (the only slicing parameters exposed) ----
    bpy.types.Scene.slice_preview_printer = bpy.props.EnumProperty(
        name="Printer",
        description="Printer model; switches the machine/process presets",
        items=_printer_items(),
        update=_on_printer_change)
    bpy.types.Scene.slice_preview_nozzle = bpy.props.EnumProperty(
        name="Nozzle",
        description="Nozzle size; switches to the matching machine/process preset",
        items=_nozzle_items(),
        update=_on_nozzle_change)
    bpy.types.Scene.slice_preview_layer_height = bpy.props.FloatProperty(
        name="Layer height",
        description="Layer height in mm",
        default=0.2, min=0.04, max=0.8, precision=3,
        update=_on_settings_change)
    bpy.types.Scene.slice_preview_walls = bpy.props.IntProperty(
        name="Walls",
        description="Wall loops (perimeters) around the part",
        default=2, min=1, max=20,
        update=_on_settings_change)
    bpy.types.Scene.slice_preview_infill_density = bpy.props.IntProperty(
        name="Infill density",
        description="Sparse infill density in percent",
        default=20, min=0, max=100, subtype="PERCENTAGE",
        update=_on_settings_change)
    bpy.types.Scene.slice_preview_infill_pattern = bpy.props.EnumProperty(
        name="Infill pattern",
        description="Sparse infill pattern",
        items=INFILL_PATTERNS, default="grid",
        update=_on_settings_change)
    bpy.types.Scene.slice_preview_support_iface = bpy.props.FloatProperty(
        name="Interface gap", description="Support interface spacing (0 = solid)",
        default=0.5, min=0.0, max=2.0, precision=2, update=_on_settings_change)
    bpy.types.Scene.slice_preview_support_branch = bpy.props.FloatProperty(
        name="Branch dist", description="Tree support branch distance",
        default=5.0, min=0.5, max=30.0, precision=1, update=_on_settings_change)
    bpy.types.Scene.slice_preview_support_small = bpy.props.BoolProperty(
        name="Drop small",
        description="Remove supports for small overhangs",
        default=False, update=_on_settings_change)
    bpy.types.Scene.slice_preview_support_angle = bpy.props.IntProperty(
        name="Angle", description="Overhang angle that needs support",
        default=30, min=0, max=90, update=_on_settings_change)
    bpy.types.Scene.slice_preview_support_z = bpy.props.FloatProperty(
        name="Top gap", description="Support top Z distance",
        default=0.2, min=0.0, max=1.0, precision=2, update=_on_settings_change)
    bpy.types.Scene.slice_preview_support_xy = bpy.props.FloatProperty(
        name="XY gap", description="Support object XY distance",
        default=0.35, min=0.0, max=2.0, precision=2, update=_on_settings_change)
    bpy.types.Scene.slice_preview_support = bpy.props.EnumProperty(
        name="Support",
        description="Support generation mode",
        items=SUPPORT_MODES, default="auto",
        update=_on_settings_change)
    for _i in range(SLOT_COUNT):
        _register_slot(_i, 1000000)
    bpy.types.Object.slice_preview_layer_frac = bpy.props.FloatProperty(
        name="Layer",
        description="Layer shown for this object, as a fraction of its layers",
        default=1.0, min=0.0, max=1.0, subtype="FACTOR",
        update=_on_object_layer_frac)
    bpy.types.Object.slice_preview_color = bpy.props.FloatVectorProperty(
        name="Color",
        description="Filament color of this object's preview",
        subtype="COLOR_GAMMA", size=3, min=0.0, max=1.0,
        default=FILAMENT_COLOR,
        update=_on_object_color)
    bpy.types.Object.slice_preview_layer = bpy.props.IntProperty(
        name="Layer",
        description="Layer shown for this object",
        default=0, min=0, max=1000000,
        update=_on_object_layer)
    bpy.types.Scene.slice_preview_support_color = bpy.props.FloatVectorProperty(
        name="Support color",
        description="Color used for support material in the preview",
        subtype="COLOR_GAMMA", size=3, min=0.0, max=1.0,
        default=SUPPORT_COLOR,
        update=_on_support_color)
    bpy.types.Scene.slice_preview_color = bpy.props.FloatVectorProperty(
        name="Color",
        description="Filament color, used by the preview and by the slicer",
        subtype="COLOR_GAMMA", size=3, min=0.0, max=1.0,
        default=(0.95, 0.95, 0.95),
        update=_on_global_color)

    bpy.app.timers.register(sync_settings_from_presets, first_interval=0.1)
    _UI_REGISTERED = True


def unregister_ui():
    global _UI_REGISTERED, _UI_CLASSES
    for cls in reversed(_UI_CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
    _UI_CLASSES = []
    try:
        del bpy.types.Scene.slice_preview_layer
    except Exception:
        pass
    try:
        del bpy.types.Scene.slice_preview_shading
    except Exception:
        pass
    try:
        del bpy.types.Scene.slice_preview_sides
    except Exception:
        pass
    for attr in ("slice_preview_color", "slice_preview_layer",
                 "slice_preview_layer_frac") + tuple(
                     _slot_name(i) for i in range(SLOT_COUNT)):
        try:
            delattr(bpy.types.Object, attr)
        except Exception:
            pass
    for attr in ("slice_preview_advanced", "slice_preview_bed", "slice_preview_sides",
                 "slice_preview_printer", "slice_preview_nozzle",
                 "slice_preview_layer_height", "slice_preview_walls",
                 "slice_preview_support_angle", "slice_preview_support_z",
                 "slice_preview_support_xy", "slice_preview_support_iface",
                 "slice_preview_support_branch", "slice_preview_support_small",
                 "slice_preview_infill_density", "slice_preview_infill_pattern",
                 "slice_preview_support", "slice_preview_color",
                 "slice_preview_support_color", "slice_preview_shading",
                 # leftovers from older versions
                 "slice_preview_edit_color", "slice_preview_edit_colour",
                 "slice_preview_edit_layer", "slice_preview_colour",
                 "slice_preview_support_colour"):
        try:
            delattr(bpy.types.Scene, attr)
        except Exception:
            pass
    _UI_REGISTERED = False
