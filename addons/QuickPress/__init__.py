# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
from . import feature

_enabled = False


class QUICKPRESS_OT_sidebar_toggle(bpy.types.Operator):
    bl_idname = "quicknice.quickpress_toggle"
    bl_label = "启用或关闭 Quick Press"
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


class QUICKPRESS_PT_quick_nice(bpy.types.Panel):
    'Quick Press 1.0.4 · 保存当前工程，在原目录创建并校验压缩副本。'
    bl_label = "Quick Press"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'Quick Nice'
    bl_options = {'DEFAULT_CLOSED'}

    def draw_header(self, context):
        self.layout.operator(QUICKPRESS_OT_sidebar_toggle.bl_idname, text="", emboss=False,
                             icon='CHECKBOX_HLT' if _enabled else 'CHECKBOX_DEHLT')

    def draw(self, context):
        if not _enabled:
            return
        col = self.layout.column()
        col.operator('wm.blendcompact_copy', text='保存压缩副本')



_classes = (QUICKPRESS_OT_sidebar_toggle,QUICKPRESS_PT_quick_nice)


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
