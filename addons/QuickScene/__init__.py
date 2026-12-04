# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
from . import feature

_enabled = False
_expanded = False


class QUICKSCENE_OT_sidebar_toggle(bpy.types.Operator):
    bl_idname = "quicknice.quickscene_toggle"
    bl_label = "启用或关闭 QuickScene"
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


class QUICKSCENE_OT_sidebar_fold(bpy.types.Operator):
    bl_idname = "quicknice.quickscene_fold"
    bl_label = "QuickScene"
    bl_description = "QuickScene 1.2.6 · 按 V 打开场景与视图层浏览器，可切换、重命名或新建场景。"

    def execute(self, context):
        global _expanded
        if _enabled: _expanded = not _expanded
        context.area.tag_redraw()
        return {'FINISHED'}


class QUICKSCENE_PT_quick_nice(bpy.types.Panel):
    bl_label = "QuickScene"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'Quick Nice'
    bl_options = {'HIDE_HEADER'}

    def draw(self, context):
        row = self.layout.row(align=True)
        row.operator(QUICKSCENE_OT_sidebar_toggle.bl_idname,text="",icon='CHECKBOX_HLT' if _enabled else 'CHECKBOX_DEHLT')
        row.operator(QUICKSCENE_OT_sidebar_fold.bl_idname,text="QuickScene",emboss=False,icon='TRIA_DOWN' if _expanded else 'TRIA_RIGHT')
        if _enabled and _expanded:
            col = self.layout.column()
            col.operator('quickscene.open', text='打开场景浏览器')


_classes = (QUICKSCENE_OT_sidebar_toggle,QUICKSCENE_OT_sidebar_fold,QUICKSCENE_PT_quick_nice)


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
