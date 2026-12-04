# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
from . import feature

_enabled = False


class QUICKREMAPUSERS_OT_sidebar_toggle(bpy.types.Operator):
    bl_idname = "quicknice.quickremapusers_toggle"
    bl_label = "启用或关闭 QuickRemapUsers"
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


class QUICKREMAPUSERS_OT_open_outliner(bpy.types.Operator):
    bl_idname = 'quicknice.remap_outliner'
    bl_label = '打开 Blender File 大纲'
    def execute(self, context):
        context.area.type = 'OUTLINER'
        context.area.spaces.active.display_mode = 'LIBRARIES'
        return {'FINISHED'}


class QUICKREMAPUSERS_PT_quick_nice(bpy.types.Panel):
    'QuickRemapUsers 1.0.4 · 在大纲视图的 Blender File 模式选择同类型数据块，按 R 重映射引用。'
    bl_label = "QuickRemapUsers"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'Quick Nice'
    bl_options = {'DEFAULT_CLOSED'}

    def draw_header(self, context):
        self.layout.operator(QUICKREMAPUSERS_OT_sidebar_toggle.bl_idname, text="", emboss=False,
                             icon='CHECKBOX_HLT' if _enabled else 'CHECKBOX_DEHLT')

    def draw(self, context):
        if not _enabled:
            return
        col = self.layout.column()
        col.operator('quicknice.remap_outliner')
        col.label(text='在 Blender File 大纲中选择数据块，按 R 打开重映射。')



_classes = (QUICKREMAPUSERS_OT_open_outliner,QUICKREMAPUSERS_OT_sidebar_toggle,QUICKREMAPUSERS_PT_quick_nice)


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
