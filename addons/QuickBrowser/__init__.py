# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
from . import feature

_enabled = False


class QUICKBROWSER_OT_sidebar_toggle(bpy.types.Operator):
    bl_idname = "quicknice.quickbrowser_toggle"
    bl_label = "启用或关闭 QuickBrowser"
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


class QUICKBROWSER_PT_quick_nice(bpy.types.Panel):
    'QuickBrowser 1.0.9 · 打开内容浏览器，浏览场景资产、预览数据并拖放对象。'
    bl_label = "QuickBrowser"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'Quick Nice'
    bl_options = {'DEFAULT_CLOSED'}

    def draw_header(self, context):
        self.layout.operator(QUICKBROWSER_OT_sidebar_toggle.bl_idname, text="", emboss=False,
                             icon='CHECKBOX_HLT' if _enabled else 'CHECKBOX_DEHLT')

    def draw(self, context):
        if not _enabled:
            return
        col = self.layout.column()
        col.operator('scb.open_browser', text='在此区域打开 QuickBrowser')



_classes = (QUICKBROWSER_OT_sidebar_toggle,QUICKBROWSER_PT_quick_nice)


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
