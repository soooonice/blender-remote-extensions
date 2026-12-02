# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
import blf
import gpu
import numpy as np

from collections import OrderedDict, defaultdict, deque
from gpu_extras.batch import batch_for_shader
from bpy_extras.view3d_utils import location_3d_to_region_2d
from .common import (pointer, matrix_key, depth_alpha, redraw_viewports, safe_free, get_max_depth, DASH_START_DEPTH, DASH_LENGTH, DASH_GAP, MAX_MESH_CACHE, MAX_OFFSCREEN_CACHE)
from .shaders import create_outline_shader, create_relation_shader

class ViewportResources:

    def __init__(self, width, height):
        self.width = width
        self.height = height
        self.offscreen = None
        self.mask_key = None
        self.relation_key = None
        self.relation_batch = None

    def ensure_offscreen(self):
        if self.offscreen is None:
            self.offscreen = gpu.types.GPUOffScreen(
                self.width,
                self.height,
                format='RGBA8'
            )
        return self.offscreen

    def invalidate(self):
        self.mask_key = None
        self.relation_key = None
        self.relation_batch = None

    def free(self):
        if self.offscreen is not None:
            safe_free(self.offscreen)
        self.offscreen = None
        self.invalidate()


# ============================================================
# QUICK FAMILY CONTROLLER
# ============================================================

class QuickFamilyOverlay:

    def __init__(self):
        self.handler = None
        self.owner = object()
        self.mesh_cache = OrderedDict()
        self.viewport_cache = OrderedDict()
        self.children_map = defaultdict(list)
        self.parent_signature = {}
        self.hierarchy_dirty = True
        self.hierarchy_key = None
        self.targets = ()
        self.relations = ()
        self.geometry_revision = 0
        self.mask_shader = None
        self.outline_shader = None
        self.relation_shader = None
        self.screen_batch = None
        self.last_error = None
        self.name_handler = None
        self.native_names = {}
        self.relationships = {}
        self.name_timer = self.sync_names

    # ========================================================
    # GPU INITIALIZATION
    # ========================================================

    def ensure_shaders(self):
        if self.screen_batch is not None:
            return
        self.mask_shader = gpu.shader.from_builtin(
            'UNIFORM_COLOR'
        )
        self.outline_shader = create_outline_shader()
        self.relation_shader = create_relation_shader()
        self.screen_batch = batch_for_shader(
            self.outline_shader,
            'TRIS',
            {
                "position": (
                    (-1.0, -1.0),
                    ( 3.0, -1.0),
                    (-1.0,  3.0)
                )
            }
        )

    # ========================================================
    # HIERARCHY
    # ========================================================

    def mark_hierarchy_dirty(self):
        self.hierarchy_dirty = True
        self.hierarchy_key = None

    def rebuild_hierarchy_map(self):
        children = defaultdict(list)
        signatures = {}
        for obj in bpy.data.objects:
            key = pointer(obj)
            parent = obj.parent
            signatures[key] = pointer(parent)
            if parent is not None:
                children[pointer(parent)].append(
                    obj
                )
        self.children_map = children
        self.parent_signature = signatures
        self.hierarchy_dirty = False
        self.hierarchy_key = None

    def get_hierarchy(self, active, max_depth):
        if self.hierarchy_dirty:
            self.rebuild_hierarchy_map()
        key = (
            pointer(active),
            max_depth
        )
        if key == self.hierarchy_key:
            return self.targets, self.relations
        targets = []
        relations = []
        visited = {pointer(active)}
        # ----------------------------------------------------
        # Ancestors
        # ----------------------------------------------------
        current = active
        depth = 1
        while current.parent is not None:
            if (
                max_depth >= 0
                and depth > max_depth
            ):
                break
            parent = current.parent
            parent_key = pointer(parent)
            if parent_key in visited:
                break
            visited.add(parent_key)
            targets.append(
                (parent, True, depth)
            )
            relations.append(
                (current, parent, True, depth)
            )
            current = parent
            depth += 1
        # ----------------------------------------------------
        # Descendants
        # ----------------------------------------------------
        queue = deque([(active, 0)])
        while queue:
            parent, parent_depth = queue.popleft()
            depth = parent_depth + 1
            if (
                max_depth >= 0
                and depth > max_depth
            ):
                continue
            for child in self.children_map.get(
                pointer(parent), ()
            ):
                child_key = pointer(child)
                if child_key in visited:
                    continue
                visited.add(child_key)
                targets.append(
                    (child, False, depth)
                )
                relations.append(
                    (parent, child, False, depth)
                )
                queue.append(
                    (child, depth)
                )
        self.hierarchy_key = key
        self.targets = tuple(targets)
        self.relations = tuple(relations)
        return self.targets, self.relations

    # ========================================================
    # CACHE INVALIDATION
    # ========================================================

    def invalidate_all(self):
        self.mark_hierarchy_dirty()
        self.mesh_cache.clear()
        self.parent_signature.clear()
        self.children_map.clear()
        self.targets = ()
        self.relations = ()
        self.geometry_revision += 1
        for resource in self.viewport_cache.values():
            resource.invalidate()

    def release_caches(self):
        self.invalidate_all()
        for resource in self.viewport_cache.values():
            resource.free()
        self.viewport_cache.clear()

    def depsgraph_update(self, scene, depsgraph):
        if not scene.quick_family.enabled:
            self.mark_hierarchy_dirty()
            # Geometry may change while disabled.
            self.mesh_cache.clear()
            self.geometry_revision += 1
            return
        if (
            len(self.parent_signature)
            != len(bpy.data.objects)
        ):
            self.mark_hierarchy_dirty()
        geometry_changed = False
        for update in depsgraph.updates:
            datablock = update.id
            if isinstance(
                datablock,
                bpy.types.Object
            ):
                obj = datablock.original
                key = pointer(obj)
                if (
                    self.parent_signature.get(key, -1)
                    != pointer(obj.parent)
                ):
                    self.mark_hierarchy_dirty()
                if update.is_updated_geometry:
                    for cache_key in tuple(
                        self.mesh_cache
                    ):
                        if cache_key[0] == key:
                            self.mesh_cache.pop(
                                cache_key,
                                None
                            )
                    geometry_changed = True
            elif isinstance(
                datablock,
                bpy.types.Mesh
            ):
                if update.is_updated_geometry:
                    self.mesh_cache.clear()
                    geometry_changed = True
            elif isinstance(
                datablock,
                bpy.types.Collection
            ):
                self.mark_hierarchy_dirty()
        if geometry_changed:
            self.geometry_revision += 1

    # ========================================================
    # MESSAGE BUS
    # ========================================================

    def subscribe(self):
        bpy.msgbus.clear_by_owner(self.owner)
        bpy.msgbus.subscribe_rna(
            key=(bpy.types.Object, "parent"),
            owner=self.owner,
            args=(self,),
            notify=notify_parent_changed
        )

    # ========================================================
    # VIEWPORT CACHE
    # ========================================================

    def get_viewport_resource(
        self,
        ctx,
        width,
        height
    ):
        key = (
            pointer(ctx.window),
            pointer(ctx.area),
            pointer(ctx.region)
        )
        resource = self.viewport_cache.get(key)
        if resource is not None:
            if (
                resource.width != width
                or resource.height != height
            ):
                resource.free()
                resource = None
        if resource is None:
            resource = ViewportResources(
                width,
                height
            )
            self.viewport_cache[key] = resource
        self.viewport_cache.move_to_end(key)
        while (
            len(self.viewport_cache)
            > MAX_OFFSCREEN_CACHE
        ):
            _, old = self.viewport_cache.popitem(
                last=False
            )
            old.free()
        return resource

    # ========================================================
    # EVALUATED MESH CACHE
    # ========================================================

    def get_mesh_batch(
        self,
        obj,
        evaluated,
        depsgraph
    ):
        if evaluated.type != 'MESH':
            return None
        mesh = evaluated.data
        if not mesh.vertices or not mesh.polygons:
            return None
        key = (
            pointer(obj),
            pointer(depsgraph)
        )
        signature = (
            pointer(mesh),
            len(mesh.vertices),
            len(mesh.edges),
            len(mesh.polygons)
        )
        cached = self.mesh_cache.get(key)
        if cached is not None:
            if cached[0] == signature:
                self.mesh_cache.move_to_end(key)
                return cached[1]
        mesh.calc_loop_triangles()
        triangle_count = len(mesh.loop_triangles)
        if triangle_count == 0:
            return None
        vertices = np.empty(
            len(mesh.vertices) * 3,
            dtype=np.float32
        )
        indices = np.empty(
            triangle_count * 3,
            dtype=np.int32
        )
        mesh.vertices.foreach_get(
            "co",
            vertices
        )
        mesh.loop_triangles.foreach_get(
            "vertices",
            indices
        )
        batch = batch_for_shader(
            self.mask_shader,
            'TRIS',
            {
                "pos": vertices.reshape(-1, 3)
            },
            indices=indices.reshape(-1, 3)
        )
        self.mesh_cache[key] = (
            signature,
            batch
        )
        self.mesh_cache.move_to_end(key)
        while len(self.mesh_cache) > MAX_MESH_CACHE:
            self.mesh_cache.popitem(
                last=False
            )
        return batch

    # ========================================================
    # FRAME DATA
    # ========================================================

    def collect_frame_data(
        self,
        ctx,
        depsgraph,
        active,
        targets
    ):
        frame = {}
        def add_object(obj):
            key = pointer(obj)
            if key in frame:
                return
            try:
                visible = obj.visible_get(
                    view_layer=ctx.view_layer,
                    viewport=ctx.space_data
                )
            except (ReferenceError, RuntimeError):
                return
            if not visible:
                return
            evaluated = obj.evaluated_get(
                depsgraph
            )
            matrix = evaluated.matrix_world.copy()
            frame[key] = (
                obj,
                evaluated,
                matrix,
                matrix_key(matrix)
            )
        add_object(active)
        for obj, _, _ in targets:
            add_object(obj)
        return frame

    # ========================================================
    # MASK RENDERING
    # ========================================================

    def render_mask(
        self,
        resource,
        ctx,
        depsgraph,
        targets,
        frame,
        decay
    ):
        buffer = resource.ensure_offscreen()
        with buffer.bind():
            gpu.state.viewport_set(
                0,
                0,
                resource.width,
                resource.height
            )
            framebuffer = (
                gpu.state.active_framebuffer_get()
            )
            framebuffer.clear(
                color=(0.0, 0.0, 0.0, 0.0),
                depth=1.0
            )
            gpu.state.blend_set('NONE')
            gpu.state.depth_test_set('LESS_EQUAL')
            gpu.state.depth_mask_set(True)
            try:
                with gpu.matrix.push_pop():
                    with gpu.matrix.push_pop_projection():
                        gpu.matrix.load_matrix(
                            ctx.region_data.view_matrix
                        )
                        gpu.matrix.load_projection_matrix(
                            ctx.region_data.window_matrix
                        )
                        self.mask_shader.bind()
                        for obj, is_parent, depth in targets:
                            data = frame.get(
                                pointer(obj)
                            )
                            if data is None:
                                continue
                            _, evaluated, matrix, _ = data
                            batch = self.get_mesh_batch(
                                obj,
                                evaluated,
                                depsgraph
                            )
                            if batch is None:
                                continue
                            color = (
                                1.0 if is_parent else 0.0,
                                0.0 if is_parent else 1.0,
                                depth_alpha(depth, decay),
                                1.0
                            )
                            self.mask_shader.uniform_float(
                                "color",
                                color
                            )
                            with gpu.matrix.push_pop():
                                gpu.matrix.multiply_matrix(
                                    matrix
                                )
                                batch.draw(
                                    self.mask_shader
                                )
            finally:
                gpu.state.depth_mask_set(False)
                gpu.state.depth_test_set('NONE')

    # ========================================================
    # OUTLINE COMPOSITE
    # ========================================================

    def draw_outline(
        self,
        resource,
        viewport,
        settings
    ):
        shader = self.outline_shader
        gpu.state.depth_test_set('NONE')
        gpu.state.depth_mask_set(False)
        gpu.state.blend_set('ALPHA')
        shader.bind()
        shader.uniform_sampler(
            "maskTex",
            resource.offscreen.texture_color
        )
        shader.uniform_float(
            "outlineWidth",
            settings.outline_width
        )
        shader.uniform_float(
            "viewportOrigin",
            (
                float(viewport[0]),
                float(viewport[1])
            )
        )
        shader.uniform_float(
            "parentColor",
            tuple(settings.parent_color)
        )
        shader.uniform_float(
            "childColor",
            tuple(settings.child_color)
        )
        self.screen_batch.draw(shader)

    # ========================================================
    # RELATION BATCH
    # ========================================================

    def build_relation_batch(
        self,
        ctx,
        relations,
        frame,
        width,
        height,
        settings
    ):
        positions = []
        arc_lengths = []
        sides = []
        colors = []
        dashed_flags = []
        indices = []
        projected = {}
        region = ctx.region
        rv3d = ctx.region_data
        half_width = (
            settings.relation_width * 0.5 + 0.5
        )
        scale_x = width / max(1, region.width)
        scale_y = height / max(1, region.height)
        parent_color = tuple(
            settings.parent_line_color
        )
        child_color = tuple(
            settings.child_line_color
        )
        decay = settings.decay
        def project(obj):
            key = pointer(obj)
            if key in projected:
                return projected[key]
            data = frame.get(key)
            if data is None:
                projected[key] = None
                return None
            point = location_3d_to_region_2d(
                region,
                rv3d,
                data[2].translation
            )
            if point is not None:
                point.x *= scale_x
                point.y *= scale_y
            projected[key] = point
            return point
        for source, target, is_parent, depth in relations:
            p0 = project(source)
            p1 = project(target)
            if p0 is None or p1 is None:
                continue
            dx = p1.x - p0.x
            dy = p1.y - p0.y
            length = (
                dx * dx + dy * dy
            ) ** 0.5
            if length < 0.001:
                continue
            nx = -dy / length * half_width
            ny =  dx / length * half_width
            base_color = (
                parent_color
                if is_parent
                else child_color
            )
            color = (
                base_color[0],
                base_color[1],
                base_color[2],
                base_color[3] * depth_alpha(
                    depth,
                    decay
                )
            )
            dashed = float(
                depth >= DASH_START_DEPTH
            )
            index = len(positions)
            positions.extend((
                (p0.x + nx, p0.y + ny),
                (p0.x - nx, p0.y - ny),
                (p1.x + nx, p1.y + ny),
                (p1.x - nx, p1.y - ny)
            ))
            arc_lengths.extend((
                0.0,
                0.0,
                length,
                length
            ))
            sides.extend((
                 half_width,
                -half_width,
                 half_width,
                -half_width
            ))
            colors.extend(
                (color,) * 4
            )
            dashed_flags.extend(
                (dashed,) * 4
            )
            indices.extend((
                (
                    index,
                    index + 1,
                    index + 2
                ),
                (
                    index + 2,
                    index + 1,
                    index + 3
                )
            ))
        if not positions:
            return None
        return batch_for_shader(
            self.relation_shader,
            'TRIS',
            {
                "position": positions,
                "arcLength": arc_lengths,
                "side": sides,
                "color": colors,
                "dashed": dashed_flags
            },
            indices=indices
        )

    # ========================================================
    # DRAW RELATIONS
    # ========================================================

    def draw_relations(
        self,
        resource,
        settings
    ):
        batch = resource.relation_batch
        if batch is None:
            return
        shader = self.relation_shader
        gpu.state.depth_test_set('NONE')
        gpu.state.depth_mask_set(False)
        gpu.state.blend_set('ALPHA')
        shader.bind()
        shader.uniform_float(
            "viewportSize",
            (
                float(resource.width),
                float(resource.height)
            )
        )
        shader.uniform_float(
            "lineWidth",
            settings.relation_width
        )
        shader.uniform_float(
            "dashLength",
            DASH_LENGTH
        )
        shader.uniform_float(
            "dashGap",
            DASH_GAP
        )
        batch.draw(shader)

    # ========================================================
    # MAIN DRAW CALLBACK
    # ========================================================

    def draw(self):
        ctx = bpy.context
        # ----------------------------------------------------
        # Fast early exit
        # ----------------------------------------------------
        if ctx.scene is None:
            return
        settings = getattr(
            ctx.scene,
            "quick_family",
            None
        )
        if settings is None:
            return
        if not settings.enabled:
            return
        if ctx.mode != 'OBJECT':
            return
        if ctx.area is None:
            return
        if ctx.area.type != 'VIEW_3D':
            return
        if ctx.region_data is None:
            return
        if not ctx.space_data.overlay.show_overlays:
            return
        active = ctx.active_object
        if active is None:
            return
        if not active.select_get():
            return
        viewport = gpu.state.viewport_get()
        width, height = viewport[2:]
        if width <= 0 or height <= 0:
            return
        old_blend = gpu.state.blend_get()
        old_depth = gpu.state.depth_test_get()
        old_depth_mask = gpu.state.depth_mask_get()
        try:
            max_depth = get_max_depth(settings)
            targets, relations = self.get_hierarchy(
                active,
                max_depth
            )
            if not targets:
                return
            self.ensure_shaders()
            depsgraph = ctx.evaluated_depsgraph_get()
            frame = self.collect_frame_data(
                ctx,
                depsgraph,
                active,
                targets
            )
            if not frame:
                return
            resource = self.get_viewport_resource(
                ctx,
                width,
                height
            )
            view_key = (
                matrix_key(
                    ctx.region_data.view_matrix
                ),
                matrix_key(
                    ctx.region_data.window_matrix
                ),
                width,
                height
            )
            mesh_targets = tuple(
                (obj, is_parent, depth)
                for obj, is_parent, depth in targets
                if (
                    obj.type == 'MESH'
                    and pointer(obj) in frame
                )
            )
            # ------------------------------------------------
            # Outline Cache
            # ------------------------------------------------
            if mesh_targets:
                mask_key = (
                    pointer(ctx.scene),
                    pointer(ctx.view_layer),
                    pointer(depsgraph),
                    pointer(active),
                    max_depth,
                    view_key,
                    self.geometry_revision,
                    settings.decay,
                    tuple(
                        (
                            pointer(obj),
                            is_parent,
                            depth,
                            frame[pointer(obj)][3]
                        )
                        for obj, is_parent, depth
                        in mesh_targets
                    )
                )
                if resource.mask_key != mask_key:
                    resource.mask_key = None
                    self.render_mask(
                        resource,
                        ctx,
                        depsgraph,
                        mesh_targets,
                        frame,
                        settings.decay
                    )
                    resource.mask_key = mask_key
                gpu.state.viewport_set(
                    *viewport
                )
                self.draw_outline(
                    resource,
                    viewport,
                    settings
                )
            else:
                resource.mask_key = None
            # ------------------------------------------------
            # Relation Cache
            # ------------------------------------------------
            relation_key = (
                pointer(ctx.scene),
                pointer(ctx.view_layer),
                pointer(active),
                max_depth,
                view_key,
                ctx.region.width,
                ctx.region.height,
                tuple(settings.parent_line_color),
                tuple(settings.child_line_color),
                settings.relation_width,
                settings.decay,
                tuple(
                    (
                        pointer(source),
                        pointer(target),
                        is_parent,
                        depth
                    )
                    for source, target, is_parent, depth
                    in relations
                ),
                tuple(
                    (key, data[3])
                    for key, data in frame.items()
                )
            )
            if resource.relation_key != relation_key:
                resource.relation_key = None
                resource.relation_batch = (
                    self.build_relation_batch(
                        ctx,
                        relations,
                        frame,
                        width,
                        height,
                        settings
                    )
                )
                resource.relation_key = relation_key
            self.draw_relations(
                resource,
                settings
            )
            self.last_error = None
        except (ReferenceError, RuntimeError) as error:
            message = str(error)
            if message != self.last_error:
                print(
                    "[Quick Family]",
                    message
                )
                self.last_error = message
            self.invalidate_all()
        finally:
            gpu.state.viewport_set(
                *viewport
            )
            gpu.state.blend_set(
                old_blend
            )
            gpu.state.depth_test_set(
                old_depth
            )
            gpu.state.depth_mask_set(
                old_depth_mask
            )

    # ========================================================
    # START / STOP
    # ========================================================

    def name_targets(self, ctx):
        settings = getattr(ctx.scene, "quick_family", None)
        active = ctx.active_object
        if not (settings and settings.enabled and settings.show_names and ctx.mode == 'OBJECT'
                and active and active.select_get(view_layer=ctx.view_layer)
                and ctx.space_data.overlay.show_overlays and ctx.space_data.overlay.show_text):
            return ()
        targets, _ = self.get_hierarchy(active, get_max_depth(settings))
        theme = ctx.preferences.themes[0].view_3d
        labels = [(active, (*theme.object_active[:3], 1.0))]
        for obj, is_parent, depth in targets:
            if obj.visible_get(view_layer=ctx.view_layer, viewport=ctx.space_data):
                color = settings.parent_color if is_parent else settings.child_color
                labels.append((obj, (*color[:3], color[3] * depth_alpha(depth, settings.decay))))
        return labels

    def restore_names(self):
        for obj in self.native_names.values():
            try: obj.show_name = True
            except (ReferenceError, RuntimeError): pass
        self.native_names.clear()

    def restore_relationships(self):
        for space, original in self.relationships.values():
            try: space.overlay.show_relationship_lines = original
            except ReferenceError: pass
        self.relationships.clear()

    def sync_relationships(self):
        for win in bpy.context.window_manager.windows:
            for area in win.screen.areas:
                if area.type != 'VIEW_3D': continue
                space = area.spaces.active
                key = space.as_pointer()
                if win.scene.quick_family.enabled:
                    if key not in self.relationships:
                        self.relationships[key] = (space, space.overlay.show_relationship_lines)
                        space.overlay.show_relationship_lines = False
                elif key in self.relationships:
                    space.overlay.show_relationship_lines = self.relationships.pop(key)[1]

    def sync_names(self):
        self.sync_relationships()
        wanted = {}
        ctx = bpy.context
        for win in ctx.window_manager.windows:
            for area in win.screen.areas:
                if area.type != 'VIEW_3D': continue
                with ctx.temp_override(window=win, area=area):
                    for obj, _ in self.name_targets(ctx):
                        if obj.show_name or obj.session_uid in self.native_names:
                            wanted[obj.session_uid] = obj
        changed = False
        for uid in self.native_names.keys() - wanted.keys():
            obj = self.native_names.pop(uid)
            try: obj.show_name = True
            except (ReferenceError, RuntimeError): pass
            changed = True
        for uid, obj in wanted.items():
            if obj.show_name and obj.is_editable:
                self.native_names[uid] = obj
                obj.show_name = False
                changed = True
        if changed: redraw_viewports()
        return .15

    def draw_names(self):
        ctx = bpy.context
        if not ctx.region_data or not ctx.space_data.overlay.show_overlays or not ctx.space_data.overlay.show_text: return
        labels = {obj.session_uid:(obj,color) for obj,color in self.name_targets(ctx)}
        for uid,obj in self.native_names.items():
            if uid not in labels:
                try:
                    if obj.visible_get(view_layer=ctx.view_layer, viewport=ctx.space_data):
                        labels[uid]=(obj,(*ctx.preferences.themes[0].view_3d.space.text,1))
                except ReferenceError: pass
        blf.size(0, 12 * ctx.preferences.system.ui_scale)
        for obj,color in labels.values():
            pt=location_3d_to_region_2d(ctx.region, ctx.region_data, obj.matrix_world.translation)
            if pt is None: continue
            blf.color(0,*color)
            blf.position(0,pt.x+4,pt.y+3,0)
            blf.draw(0,obj.name)

    def start(self):
        if self.handler is None:
            self.handler = (
                bpy.types.SpaceView3D.draw_handler_add(
                    self.draw,
                    (),
                    'WINDOW',
                    'POST_VIEW'
                )
            )
        self.subscribe()
        if self.name_handler is None:
            self.name_handler=bpy.types.SpaceView3D.draw_handler_add(self.draw_names,(), 'WINDOW','POST_PIXEL')
        if not bpy.app.timers.is_registered(self.name_timer):
            bpy.app.timers.register(self.name_timer, first_interval=.15)

    def stop(self):
        self.restore_relationships()
        if bpy.app.timers.is_registered(self.name_timer): bpy.app.timers.unregister(self.name_timer)
        if self.name_handler is not None:
            bpy.types.SpaceView3D.draw_handler_remove(self.name_handler,'WINDOW')
            self.name_handler=None
        self.restore_names()
        if self.handler is not None:
            try:
                bpy.types.SpaceView3D.draw_handler_remove(
                    self.handler,
                    'WINDOW'
                )
            except (
                ReferenceError,
                RuntimeError,
                ValueError
            ):
                pass
            self.handler = None
        bpy.msgbus.clear_by_owner(
            self.owner
        )
        self.release_caches()
        self.screen_batch = None
        self.mask_shader = None
        self.outline_shader = None
        self.relation_shader = None


# ============================================================
# CALLBACKS
# ============================================================

def notify_parent_changed(overlay):

    overlay.mark_hierarchy_dirty()

    redraw_viewports()
