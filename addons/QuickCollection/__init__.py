# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
from . import feature

_enabled = False


class QUICKCOLLECTION_OT_sidebar_toggle(bpy.types.Operator):
    bl_idname = "quicknice.quickcollection_toggle"
    bl_label = "启用或关闭 Quick Collection"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        global _enabled
        if _enabled:
            feature.unregister()
        else:
            feature.register()
        _enabled = not _enabled
        for window in context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == 'VIEW_3D':
                    area.tag_redraw()
        return {'FINISHED'}


class QUICKCOLLECTION_PT_quick_nice(bpy.types.Panel):
    'Quick Collection 1.1.1 · 在物体模式按 M 打开大纲风格集合树：多选、右键菜单管理、拖拽排序、重命名与移动物体。'
    bl_label = "Quick Collection"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'Quick Nice'
    bl_options = {'DEFAULT_CLOSED'}

    def draw_header(self, context):
        self.layout.operator(
            QUICKCOLLECTION_OT_sidebar_toggle.bl_idname,
            text="",
            emboss=False,
            icon='CHECKBOX_HLT' if _enabled else 'CHECKBOX_DEHLT',
        )

    def draw(self, context):
        if not _enabled:
            return
        col = self.layout.column()
        col.operator('quickcollection.popup', text='打开集合浏览器')


_classes = (QUICKCOLLECTION_OT_sidebar_toggle, QUICKCOLLECTION_PT_quick_nice)


def register():
    global _enabled
    feature.register()
    _enabled = True
    try:
        for cls in _classes:
            bpy.utils.register_class(cls)
    except Exception:
        for cls in reversed(_classes):
            if cls.is_registered:
                bpy.utils.unregister_class(cls)
        feature.unregister()
        _enabled = False
        raise


def unregister():
    global _enabled
    for cls in reversed(_classes):
        if cls.is_registered:
            bpy.utils.unregister_class(cls)
    if _enabled:
        feature.unregister()
    _enabled = False
