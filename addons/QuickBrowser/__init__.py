# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
from . import feature

_enabled = False
_expanded = False


class QUICKBROWSER_OT_sidebar_toggle(bpy.types.Operator):
    bl_idname = "quicknice.quickbrowser_toggle"
    bl_label = "启用或关闭 QuickBrowser"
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


class QUICKBROWSER_OT_sidebar_fold(bpy.types.Operator):
    bl_idname = "quicknice.quickbrowser_fold"
    bl_label = "QuickBrowser"
    bl_description = "QuickBrowser 1.0.8 · 打开内容浏览器，浏览场景资产、预览数据并拖放对象。"

    def execute(self, context):
        global _expanded
        if _enabled: _expanded = not _expanded
        context.area.tag_redraw()
        return {'FINISHED'}


class QUICKBROWSER_PT_quick_nice(bpy.types.Panel):
    bl_label = "QuickBrowser"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'Quick Nice'
    bl_options = {'HIDE_HEADER'}

    def draw(self, context):
        row = self.layout.row(align=True)
        row.operator(QUICKBROWSER_OT_sidebar_toggle.bl_idname,text="",icon='CHECKBOX_HLT' if _enabled else 'CHECKBOX_DEHLT')
        row.operator(QUICKBROWSER_OT_sidebar_fold.bl_idname,text="QuickBrowser",emboss=False,icon='TRIA_DOWN' if _expanded else 'TRIA_RIGHT')
        if _enabled and _expanded:
            col = self.layout.column()
            col.operator('scb.open_browser', text='在此区域打开 QuickBrowser')


_classes = (QUICKBROWSER_OT_sidebar_toggle,QUICKBROWSER_OT_sidebar_fold,QUICKBROWSER_PT_quick_nice)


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
