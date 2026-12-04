# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
from . import feature

_enabled = False
_expanded = False


class QUICKFAMILY_OT_sidebar_toggle(bpy.types.Operator):
    bl_idname = "quicknice.quickfamily_toggle"
    bl_label = "启用或关闭 Quick Family"
    def execute(self, context):
        global _enabled, _expanded
        if _enabled:
            feature.unregister()
            _expanded = False
        else:
            feature.register()
        _enabled = not _enabled
        for window in context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == 'VIEW_3D': area.tag_redraw()
        return {'FINISHED'}


class QUICKFAMILY_OT_sidebar_fold(bpy.types.Operator):
    bl_idname = "quicknice.quickfamily_fold"
    bl_label = "Quick Family"
    bl_description = "Quick Family 1.0.5 · 选中对象后显示父子层级轮廓、名称和关系线。"

    def execute(self, context):
        global _expanded
        if _enabled: _expanded = not _expanded
        context.area.tag_redraw()
        return {'FINISHED'}


class QUICKFAMILY_PT_quick_nice(bpy.types.Panel):
    bl_label = "Quick Family"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'Quick Nice'
    bl_options = {'HIDE_HEADER'}

    def draw(self, context):
        row = self.layout.row(align=True)
        row.operator(QUICKFAMILY_OT_sidebar_toggle.bl_idname,text="",icon='CHECKBOX_HLT' if _enabled else 'CHECKBOX_DEHLT')
        row.operator(QUICKFAMILY_OT_sidebar_fold.bl_idname,text="Quick Family",emboss=False,icon='TRIA_DOWN' if _expanded else 'TRIA_RIGHT')
        if _enabled and _expanded:
            col = self.layout.column()
            feature.VIEW3D_PT_quick_family.draw(self, context)


_classes = (QUICKFAMILY_OT_sidebar_toggle,QUICKFAMILY_OT_sidebar_fold,QUICKFAMILY_PT_quick_nice)


def register():
    global _enabled
    feature.register()
    _enabled = True
    for cls in _classes: bpy.utils.register_class(cls)


def unregister():
    global _enabled, _expanded
    for cls in reversed(_classes): bpy.utils.unregister_class(cls)
    if _enabled: feature.unregister()
    _enabled = _expanded = False
