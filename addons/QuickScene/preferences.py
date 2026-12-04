import bpy

class QUICKSCENE_AP_preferences(bpy.types.AddonPreferences):
    bl_idname = __package__ or __name__

    def draw(self, context):
        layout = self.layout
        layout.label(text='QuickScene 1.2.6')
        box = layout.box()
        box.label(text='功能说明')
        col = box.column(align=True)
        col.label(text='快速切换场景和视图层；两列分别自适应名称宽度。')
        col.label(text='支持重命名、新建、删除，以及菜单位置记忆。')
        col.label(text='选中活动对象时显示 Link 按钮，标识使用同一对象的场景。')
        col.label(text='Link 菜单可将目标场景中的对象、数据、材质设为单用户。')
        box = layout.box()
        box.label(text='使用方法')
        col = box.column(align=True)
        col.label(text='1. 鼠标移到编辑区域，按 V 打开菜单。')
        col.label(text='2. 点击名称切换；右侧按钮依次为重命名、新建、删除。')
        col.label(text='3. 选中活动对象，点击目标场景右侧可用的 Link 按钮。')
        col.label(text='4. 选择 Object / Object&Data / Object&Data&Materials。')
        col.label(text='5. 菜单内按 Ctrl+Z 撤销最近一步操作，列表自动刷新。')
        box = layout.box()
        box.label(text='使用提示')
        col = box.column(align=True)
        col.label(text='未选中活动对象时不显示 Link 按钮；多选时仅判断活动对象。')
        col.label(text='Link 表示同一个对象，不包括仅共用网格的不同对象。')
        col.label(text='单用户分离仅针对目标场景；库覆盖对象暂不支持。')
        col.label(text='快捷键可能与其他操作冲突，可在偏好设置的键位映射中调整。')
        layout.operator("wm.url_open", text="项目说明 / 更新记录", icon="URL").url = 'https://github.com/soooonice/blender-remote-extensions/tree/main/addons/QuickScene'

