# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
from . import feature

_enabled = False


class QUICKSLICE_OT_sidebar_toggle(bpy.types.Operator):
    bl_idname = "quicknice.quickslice_toggle"
    bl_label = "启用或关闭 QuickSlice"
    def execute(self, context):
        global _enabled
        if _enabled:
            feature.unregister()
        else:
            feature.register()
        _enabled = not _enabled
        for window in context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == 'VIEW_3D': area.tag_redraw()
        return {'FINISHED'}


class QUICKSLICE_PT_quick_nice(bpy.types.Panel):
    'QuickSlice 1.0.3 · 选择网格并点击 Slice Selected，使用 Bambu Studio 生成逐层打印预览。'
    bl_label = "QuickSlice"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'Quick Nice'
    bl_options = {'DEFAULT_CLOSED'}

    def draw_header(self, context):
        self.layout.operator(QUICKSLICE_OT_sidebar_toggle.bl_idname, text="", emboss=False,
                             icon='CHECKBOX_HLT' if _enabled else 'CHECKBOX_DEHLT')

    def draw(self, context):
        if not _enabled:
            return
        col = self.layout.column()
        feature.ui.SLICEPREVIEW_PT_panel.draw(self, context)



_classes = (QUICKSLICE_OT_sidebar_toggle,QUICKSLICE_PT_quick_nice)


def register():
    global _enabled
    feature.register()
    _enabled = True
    for cls in _classes: bpy.utils.register_class(cls)


def unregister():
    global _enabled
    for cls in reversed(_classes): bpy.utils.unregister_class(cls)
    if _enabled: feature.unregister()
    _enabled = False
