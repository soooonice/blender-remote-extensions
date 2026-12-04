# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty
from .common import redraw_viewports, INSTANCE_KEY

def update_settings(self, context):

    redraw_viewports()


def update_enabled(self, context):

    overlay = bpy.app.driver_namespace.get(INSTANCE_KEY)
    if overlay is not None: overlay.sync_relationships()
    if not self.enabled and overlay is not None:
        # Release cached GPU resources when all scenes
        # have QuickFamily disabled.
        if not any(
            scene.quick_family.enabled
            for scene in bpy.data.scenes
            if hasattr(scene, "quick_family")
        ):
            overlay.release_caches()

    redraw_viewports()


# ============================================================
# PROPERTY GROUP
# ============================================================

class QUICKFAMILY_PG_settings(bpy.types.PropertyGroup):

    enabled: BoolProperty(
        name="Enable QuickFamily",
        description="Display object hierarchy outlines and relationship lines",
        default=True,
        update=update_enabled,
    )

    quick_select: BoolProperty(name="Quick Select", default=False, description="Ctrl Shift [ selects ancestors; Ctrl Shift ] selects descendants")

    show_names: BoolProperty(
        name="Show Names", description="Color the names of parents and children of the selected active object",
        default=True, update=update_settings,
    )

    depth: EnumProperty(
        name="Depth",
        description="Maximum parent and child hierarchy depth",
        items=(
            ('1', "1", "Direct parents and children"),
            ('2', "2", "Show two hierarchy levels"),
            ('ALL', "All", "Show all hierarchy levels"),
        ),
        default='ALL',
        update=update_settings,
    )

    # --------------------------------------------------------
    # Outline
    # --------------------------------------------------------

    parent_color: FloatVectorProperty(
        name="Parent Outline",
        description="Parent object outline color",
        subtype='COLOR',
        size=4,
        min=0.0,
        max=1.0,
        default=(0.15, 0.55, 1.00, 1.0),
        update=update_settings,
    )

    child_color: FloatVectorProperty(
        name="Child Outline",
        description="Child object outline color",
        subtype='COLOR',
        size=4,
        min=0.0,
        max=1.0,
        default=(0.15, 1.00, 0.40, 1.0),
        update=update_settings,
    )

    outline_width: FloatProperty(
        name="Outline Width",
        description="Outline width in screen pixels",
        default=1.0,
        min=0.1,
        max=8.0,
        soft_max=4.0,
        step=10,
        precision=2,
        update=update_settings,
    )

    # --------------------------------------------------------
    # Relationship Lines
    # --------------------------------------------------------

    parent_line_color: FloatVectorProperty(
        name="Parent Relation",
        description="Parent relationship line color",
        subtype='COLOR',
        size=4,
        min=0.0,
        max=1.0,
        default=(0.405, 0.685, 1.0, 1.0),
        update=update_settings,
    )

    child_line_color: FloatVectorProperty(
        name="Child Relation",
        description="Child relationship line color",
        subtype='COLOR',
        size=4,
        min=0.0,
        max=1.0,
        default=(0.405, 1.0, 0.58, 1.0),
        update=update_settings,
    )

    relation_width: FloatProperty(
        name="Relation Width",
        description="Relationship line width in screen pixels",
        default=0.7,
        min=0.1,
        max=8.0,
        soft_max=4.0,
        step=10,
        precision=2,
        update=update_settings,
    )

    # --------------------------------------------------------
    # Hierarchy Decay
    # --------------------------------------------------------

    decay: FloatProperty(
        name="Decay",
        description="Opacity retained at each additional hierarchy level",
        default=0.55,
        min=0.0,
        max=1.0,
        step=5,
        precision=2,
        update=update_settings,
    )


# ============================================================
# N PANEL
# ============================================================

class VIEW3D_PT_quick_family(bpy.types.Panel):

    bl_label = "Quick Family"
    bl_idname = "VIEW3D_PT_quick_family"

    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "View"

    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        settings = context.scene.quick_family
        layout.use_property_split = False
        layout.use_property_decorate = False
        # ----------------------------------------------------
        # Row 1: Enable
        # ----------------------------------------------------
        layout.prop(
            settings,
            "enabled",
            text="Enable QuickFamily"
        )
        col = layout.column(align=True)
        col.active = settings.enabled
        row = col.row(align=True)
        row.prop(settings, "show_names")
        row.prop(settings, "quick_select")
        # ----------------------------------------------------
        # Row 2: Depth
        # ----------------------------------------------------
        row = col.row(align=True)
        split = row.split(factor=0.32, align=True)
        split.label(text="Depth")
        controls = split.row(align=True)
        controls.prop(
            settings,
            "depth",
            expand=True
        )
        # ----------------------------------------------------
        # Row 3: Outline
        # ----------------------------------------------------
        row = col.row(align=True)
        split = row.split(factor=0.32, align=True)
        split.label(text="Outline")
        controls = split.row(align=True)
        controls.prop(
            settings,
            "parent_color",
            text=""
        )
        controls.prop(
            settings,
            "child_color",
            text=""
        )
        controls.prop(
            settings,
            "outline_width",
            text=""
        )
        # ----------------------------------------------------
        # Row 4: Relationship Lines
        # ----------------------------------------------------
        row = col.row(align=True)
        split = row.split(factor=0.32, align=True)
        split.label(text="Relation")
        controls = split.row(align=True)
        controls.prop(
            settings,
            "parent_line_color",
            text=""
        )
        controls.prop(
            settings,
            "child_line_color",
            text=""
        )
        controls.prop(
            settings,
            "relation_width",
            text=""
        )
        # ----------------------------------------------------
        # Row 5: Decay
        # ----------------------------------------------------
        row = col.row(align=True)
        split = row.split(factor=0.32, align=True)
        split.label(text="Decay")
        split.prop(
            settings,
            "decay",
            text="",
            slider=True
        )

class QuickFamilyPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    def draw(self, context):
        from pathlib import Path
        col = self.layout.column(align=True)
        col.label(text="3D 视图 → N 侧栏 → Quick Nice → Quick Family")
        col.label(text="启用层级显示后，选择有父子关系的对象查看轮廓和关系线。")
        col.label(text="安装目录：" + str(Path(__file__).resolve().parent), icon='FILE_FOLDER')

