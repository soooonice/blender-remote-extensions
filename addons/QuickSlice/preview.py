# SPDX-License-Identifier: GPL-3.0-or-later
from .bambu import _heal_mesh
from .bambu import available_nozzles
from .bambu import available_printers
from .bambu import build_slice_files
from .bambu import check_model_fit
from .bambu import config_for_nozzle
from .bambu import config_for_printer
from .bambu import flatten_preset
from .bambu import preset_defaults
from .bambu import read_estimates
from .bambu import read_machine_limits
from .bambu import resolve_config
from .bambu import run_bambu_cli
from .common import CONFIG
from .common import FALLBACK_COLOR
from .common import FEATURE_COLORS
from .common import FILAMENT_COLOR
from .common import INFILL_PATTERNS
from .common import STATE
from .common import STATE_LOCK
from .common import SUPPORT_COLOR
from .common import SlicePreviewError
from .common import _LIGHT
from .common import _fmt_ms
from .common import _log
from .common import mm_per_bu
from .gcode import parse_gcode
from gpu_extras.batch import batch_for_shader
import bpy
import gpu
import math
import numpy as np
import os
import re
import shutil
import struct
import tempfile
import threading
import time
import traceback
import uuid


_TIMER_ON = False


_SHADER = None


def export_stl_mm(obj, stl_path, scene=None, target_xy=None, heal=False):
    """Write the evaluated mesh as binary STL, in mm, with min Z on the plate.

    The Blender object is never modified: the Z drop and the XY move happen only
    in the file.  ``target_xy`` is where the *footprint centre* is written in the
    STL (normally the plate centre) so that the CLI - which is run with
    ``--arrange 0`` - leaves the model exactly where we put it.
    """
    scene = scene or bpy.context.scene
    t0 = time.perf_counter()
    s = mm_per_bu(scene)

    depsgraph = bpy.context.evaluated_depsgraph_get()
    ev = obj.evaluated_get(depsgraph)
    me = ev.to_mesh()
    if me is None:
        raise SlicePreviewError("could not evaluate mesh for '%s'" % obj.name)
    try:
        if heal:
            try:
                _heal_mesh(me)
            except Exception:
                pass
        try:
            me.calc_loop_triangles()
        except Exception:
            pass
        nt = len(me.loop_triangles)
        if nt == 0:
            raise SlicePreviewError("evaluated mesh has no faces")
        if len(me.vertices) == 0:
            raise SlicePreviewError("evaluated mesh has no vertices")

        co = np.empty(len(me.vertices) * 3, dtype=np.float32)
        me.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3)

        idx = np.empty(nt * 3, dtype=np.int32)
        me.loop_triangles.foreach_get("vertices", idx)
        idx = idx.reshape(-1, 3)

        mat = np.array(ev.matrix_world, dtype=np.float64)
        world = co.astype(np.float64) @ mat[:3, :3].T + mat[:3, 3]
        world *= s  # Blender units -> millimetres

        tris = world[idx]  # (nt, 3, 3)
    finally:
        ev.to_mesh_clear()

    # world-space bounds, before the file is moved onto the plate
    world_bbox = {
        "xmin": float(tris[:, :, 0].min()), "xmax": float(tris[:, :, 0].max()),
        "ymin": float(tris[:, :, 1].min()), "ymax": float(tris[:, :, 1].max()),
        "zmin": float(tris[:, :, 2].min()), "zmax": float(tris[:, :, 2].max()),
    }
    size_mm = (world_bbox["xmax"] - world_bbox["xmin"],
               world_bbox["ymax"] - world_bbox["ymin"],
               world_bbox["zmax"] - world_bbox["zmin"])
    zmin = world_bbox["zmin"]

    # STL: drop to the plate and put the footprint centre where asked
    if target_xy is None:
        shift_x = -world_bbox["xmin"]
        shift_y = -world_bbox["ymin"]
    else:
        shift_x = target_xy[0] - (world_bbox["xmin"] + world_bbox["xmax"]) * 0.5
        shift_y = target_xy[1] - (world_bbox["ymin"] + world_bbox["ymax"]) * 0.5
    tris[:, :, 0] += shift_x
    tris[:, :, 1] += shift_y
    tris[:, :, 2] -= zmin

    a = tris[:, 0, :]
    b = tris[:, 1, :]
    c = tris[:, 2, :]
    n = np.cross(b - a, c - a)
    area2 = np.linalg.norm(n, axis=1)
    keep = area2 > 1e-10
    tris = tris[keep]
    n = n[keep]
    area2 = area2[keep]
    if len(tris) == 0:
        raise SlicePreviewError("evaluated mesh has only degenerate faces")

    def _signed_volume(t):
        return float(np.einsum("ij,ij->i", t[:, 0, :],
                               np.cross(t[:, 1, :], t[:, 2, :])).sum() / 6.0)

    # outward-facing winding: mirrored objects *and* inside-out meshes both give a
    # negative signed volume, which makes slicers treat the model as empty
    if _signed_volume(tris) < 0.0:
        tris = tris[:, [0, 2, 1], :]
        n = -n
    volume = abs(_signed_volume(tris))

    n = n / area2[:, None]

    count = len(tris)
    buf = np.zeros((count, 50), dtype=np.uint8)
    buf[:, 0:12] = n.astype(np.float32).view(np.uint8).reshape(count, 12)
    buf[:, 12:48] = tris.astype(np.float32).view(np.uint8).reshape(count, 36)
    header = b"SlicePreview binary STL" .ljust(80, b"\0") + struct.pack("<I", count)
    with open(stl_path, "wb") as fh:
        fh.write(header)
        fh.write(buf.tobytes())

    info = {
        "object": obj.name,
        "stl": stl_path,
        "mm_per_bu": s,
        "triangles": int(count),
        # bounds of the object in world space (before the file was moved)
        "bbox_mm": world_bbox,
        "size_mm": size_mm,
        "xy_shift": (shift_x, shift_y),
        "stl_bbox_mm": {
            "xmin": float(tris[:, :, 0].min()),
            "ymin": float(tris[:, :, 1].min()),
        },
        "volume_mm3": volume,
        "world_zmin_mm": zmin,          # where the object sits in world space
        "export_s": time.perf_counter() - t0,
    }
    return info


def _miter_extensions(ux, uy, half, x0, y0, x1, y1):
    """How far each segment end must extend to close the joint wedge.

    Consecutive segments of one path share their endpoint exactly.  Where the
    direction turns, butt-ended quads leave a wedge-shaped gap (the "broken"
    look on curved walls).  Extending both quads along their own axis by
    hw * tan(turn/2) fills it; collinear joins stay untouched so smooth paths
    do not get overlapping, z-fighting geometry.
    """
    n = len(ux)
    m0 = np.zeros(n)
    m1 = np.zeros(n)
    if n < 2:
        return m0, m1
    joined = ((np.abs(x0[1:] - x1[:-1]) < 1e-9) &
              (np.abs(y0[1:] - y1[:-1]) < 1e-9))
    dot = np.clip(ux[1:] * ux[:-1] + uy[1:] * uy[:-1], -1.0, 1.0)
    with np.errstate(divide="ignore", invalid="ignore"):
        tan_half = np.sqrt(np.clip((1.0 - dot) / (1.0 + dot), 0.0, 100.0))
    miter = np.where(joined, np.minimum(half[1:] * tan_half, 2.0 * half[1:]), 0.0)
    m1[:-1] = miter
    m0[1:] = miter
    return m0, m1


def _layer_batch(layer, features, mode="line_type", sides=6, color=None):
    """Build one GPUBatch: every extrusion becomes a lit, N-sided bead.

    A flat quad has a single normal, so the whole part shades uniformly and the
    layers melt into one silhouette.  Each segment therefore gets a rounded bead
    cross-section whose facet count is ``sides``, the Lambert term is baked into
    the vertex colors and the ends are mitred so consecutive segments of a
    curved path meet without the wedge-shaped gaps a butt cap would leave.
    """
    segs = layer["seg"]
    if not segs:
        return None
    arr = np.asarray(segs, dtype=np.float64)
    x0, y0, x1, y1 = arr[:, 0], arr[:, 1], arr[:, 2], arr[:, 3]
    width = arr[:, 4]
    fid = arr[:, 5].astype(np.int64)

    dx, dy = x1 - x0, y1 - y0
    length = np.hypot(dx, dy)
    keep = (length > 1e-12) & (width > 1e-9)
    if not keep.all():
        x0, y0, x1, y1, width, fid = (v[keep] for v in
                                       (x0, y0, x1, y1, width, fid))
        dx, dy, length = dx[keep], dy[keep], length[keep]
        if len(x0) == 0:
            return None

    ux, uy = dx / length, dy / length
    px, py = -uy, ux                     # in-plane normal of the segment

    half = width * 0.5
    lh_bu = layer.get("lh_bu", layer.get("lh", 0.2))
    height = np.maximum(lh_bu, width * 0.25)   # bead is as tall as the layer

    # ---- mitre the ends -----------------------------------------------------
    m0, m1 = _miter_extensions(ux, uy, half, x0, y0, x1, y1)

    sx, sy = x0 - ux * m0, y0 - uy * m0
    ex, ey = x1 + ux * m1, y1 + uy * m1

    # ---- rounded cross-section ---------------------------------------------
    sides = max(3, min(16, int(sides)))
    ang = np.linspace(0.0, math.pi, sides + 1)      # 0 -> -hw, pi -> +hw
    prof_v = -half[:, None] * np.cos(ang)[None, :]          # (n, sides+1)
    prof_z = height[:, None] * np.sin(ang)[None, :]         # 0 at both ends
    ao = 0.60 + 0.40 * np.sin(ang)                          # contact shadow

    dv = prof_v[:, 1:] - prof_v[:, :-1]
    dz = prof_z[:, 1:] - prof_z[:, :-1]
    dn = np.hypot(dv, dz)
    dn[dn < 1e-12] = 1.0
    n_v = -dz / dn                     # outward normal of each facet
    n_z = dv / dn

    # feature -> colour lookup, built once per layer (no per-segment loop)
    nfeat = len(features)
    palette = np.empty((max(1, nfeat), 3), dtype=np.float64)
    is_support_feat = np.zeros(max(1, nfeat), dtype=bool)
    for i, name in enumerate(features):
        palette[i] = FEATURE_COLORS.get(name, FALLBACK_COLOR)
        is_support_feat[i] = str(name).lower().startswith("support")
    safe_fid = np.clip(fid, 0, max(0, nfeat - 1))

    if mode == "filament":
        color = color or STATE.get("filament_rgb") or FILAMENT_COLOR
        base = np.broadcast_to(np.asarray(color, dtype=np.float64),
                               (len(x0), 3)).copy()
    else:
        base = palette[safe_fid].copy()

    sup = is_support_feat[safe_fid]
    if sup.any():
        base[sup] = np.asarray(STATE.get("support_rgb") or SUPPORT_COLOR)

    # soft headlight-ish falloff: no facet goes black and the layer seams still
    # read thanks to the per-bead ambient occlusion
    in_plane = np.clip((px[:, None] * _LIGHT[0] + py[:, None] * _LIGHT[1]),
                       -1.0, 1.0)
    lam = np.clip(n_v * in_plane + n_z * _LIGHT[2], 0.0, 1.0)
    shade = np.clip(0.50 + 0.58 * lam, 0.45, 1.06)          # (n, sides)

    z_bot = layer["z_bu"] - lh_bu

    v_a, v_b = prof_v[:, :-1], prof_v[:, 1:]
    z_a, z_b = prof_z[:, :-1], prof_z[:, 1:]
    ao_a, ao_b = ao[None, :-1], ao[None, 1:]

    a0 = np.stack([sx[:, None] + px[:, None] * v_a,
                   sy[:, None] + py[:, None] * v_a,
                   z_bot + z_a], axis=2)
    b0 = np.stack([sx[:, None] + px[:, None] * v_b,
                   sy[:, None] + py[:, None] * v_b,
                   z_bot + z_b], axis=2)
    b1 = np.stack([ex[:, None] + px[:, None] * v_b,
                   ey[:, None] + py[:, None] * v_b,
                   z_bot + z_b], axis=2)
    a1 = np.stack([ex[:, None] + px[:, None] * v_a,
                   ey[:, None] + py[:, None] * v_a,
                   z_bot + z_a], axis=2)

    pos = np.stack([a0, b0, b1, a0, b1, a1], axis=2)        # (n, sides, 6, 3)
    pos = pos.reshape(-1, 3)

    st = shade[:, :, None, None] * base[:, None, None, :]
    ca = st * ao_a[:, :, None, None] * 1.0
    cb = st * ao_b[:, :, None, None] * 1.0
    col = np.stack([ca, cb, cb, ca, cb, ca], axis=2)        # (n, sides, 6, 3)
    col = col.reshape(-1, 3)
    col = np.concatenate([col, np.ones((len(col), 1))], axis=1)

    return batch_for_shader(_get_shader(), "TRIS",
                            {"pos": pos.tolist(), "color": col.tolist()})


def _ensure_gpu():
    """Make sure the gpu module has a context (headless needs an explicit init)."""
    try:
        gpu.platform.renderer_get()
        return True
    except Exception:
        pass
    try:
        gpu.init()
        return True
    except Exception:
        return False


def _get_shader():
    global _SHADER
    if _SHADER is None:
        _ensure_gpu()
        _SHADER = gpu.shader.from_builtin("SMOOTH_COLOR")
    return _SHADER


def build_batches(parsed, start=0, count=None, mode=None, sides=None):
    """(Re)build per-layer batches; returns the number built in this call."""
    _ensure_gpu()
    mode = mode or STATE.get("color_mode", "line_type")
    sides = sides or STATE.get("sides", 6)
    layers = parsed["layers"]
    features = parsed["features"]
    end = len(layers) if count is None else min(len(layers), start + count)
    if start == 0:
        STATE["batches"] = []
    for i in range(start, end):
        ly = layers[i]
        ly["z_bu"] = (ly["z_mm"] - parsed["offset_mm"][2] +
                      parsed["z_offset_mm"]) / parsed["mm_per_bu"]
        ly["lh_bu"] = ly["lh"] / parsed["mm_per_bu"]
        STATE["batches"].append(_layer_batch(ly, features, mode, sides))
    STATE["built"] = end
    return end - start


def _draw_rect(points, border, fill=None):
    shader = gpu.shader.from_builtin("UNIFORM_COLOR")
    shader.bind()
    if fill:
        shader.uniform_float("color", fill)
        batch_for_shader(shader, "TRIS", {"pos": points},
                         indices=((0, 1, 2), (0, 2, 3))).draw(shader)
    shader.uniform_float("color", border)
    batch_for_shader(shader, "LINE_STRIP", {"pos": (*points, points[0])}).draw(shader)


def _label_plate(x, y, width, height):
    left, right = x - 6, x + width + 6
    bottom, top = y - 5, y + height + 4
    blend = gpu.state.blend_get()
    line_width = gpu.state.line_width_get()
    try:
        gpu.state.blend_set("ALPHA")
        gpu.state.line_width_set(1.0)
        _draw_rect(((left, bottom), (right, bottom), (right, top), (left, top)),
                   (0.75, 0.82, 0.9, 0.5), (0.015, 0.02, 0.03, 0.78))
    finally:
        gpu.state.line_width_set(line_width)
        gpu.state.blend_set(blend)


def _draw_labels():
    """Time / filament label floating above every previewed object."""
    if bpy.app.background or not PREVIEWS:
        return
    ctx = bpy.context
    region = getattr(ctx, "region", None)
    rv3d = getattr(ctx, "region_data", None)
    if region is None or rv3d is None:
        return
    import blf
    from mathutils import Vector
    font = 0
    for name, pv in PREVIEWS.items():
        if pv.get("hidden"):
            continue
        anchor = pv.get("anchor")
        est = pv.get("estimate") or {}
        if not anchor or not est.get("time"):
            continue
        try:
            clip = rv3d.perspective_matrix @ Vector((anchor[0], anchor[1], anchor[2], 1.0))
        except Exception:
            continue
        if clip.w <= 0.001:
            continue
        x = (clip.x / clip.w * 0.5 + 0.5) * region.width
        y = (clip.y / clip.w * 0.5 + 0.5) * region.height
        if not (-60 <= x <= region.width + 60):
            continue
        if not (-20 <= y <= region.height + 20):
            continue
        parsed = pv.get("parsed") or {}
        bits = []
        if est.get("time"):
            bits.append(str(est["time"]))
        if parsed:
            bits.append(_fmt_usage(parsed))
        elif est.get("weight_g"):
            bits.append("%.1f g" % float(est["weight_g"]))
        text = "  |  ".join(bits)
        blf.size(font, 12)
        width, height = blf.dimensions(font, text)
        x = max(7, min(x - width / 2, region.width - width - 7))
        y = max(6, min(y + 10, region.height - height - 5))
        _label_plate(x, y, width, height)
        blf.color(font, 1.0, 1.0, 1.0, 0.95)
        blf.position(font, x, y, 0)
        blf.draw(font, text)


def _bed_outline(info, limits):
    """Undo STL centering so each independent job has its own plate."""
    area = (limits or {}).get("area")
    if not info or not area:
        return None
    xmin, ymin, xmax, ymax = area
    bounds = info["bbox_mm"]
    dx = (xmin + xmax - bounds["xmin"] - bounds["xmax"]) / 2
    dy = (ymin + ymax - bounds["ymin"] - bounds["ymax"]) / 2
    scale = info["mm_per_bu"]
    z = info["world_zmin_mm"] / scale
    points = tuple(((x - dx) / scale, (y - dy) / scale, z)
                   for x, y in ((xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax)))
    w, d, h = info["size_mm"]
    over = (w > xmax - xmin + 0.01 or d > ymax - ymin + 0.01 or
            (limits.get("height") and h > limits["height"] + 0.01))
    return points, (1.0, 0.04, 0.02, 1.0) if over else (0.2, 0.8, 1.0, 0.85)


def _ensure_preview_handler():
    if not bpy.app.background and not STATE.get("draw_handle"):
        STATE["draw_handle"] = bpy.types.SpaceView3D.draw_handler_add(
            _draw_preview, (), "WINDOW", "POST_VIEW")


def _draw_preview():
    """Draw every preview: beads first, then the translucent model shells."""
    if not PREVIEWS:
        return
    ctx = bpy.context
    region = getattr(ctx, "region_data", None)
    if region is None:
        return
    shader = _get_shader()
    gpu.state.depth_test_set("LESS_EQUAL")
    gpu.state.depth_mask_set(True)
    gpu.state.blend_set("ALPHA")
    gpu.state.face_culling_set("NONE")
    shader.bind()
    shader.uniform_float("ModelViewProjectionMatrix", region.perspective_matrix)

    for name, pv in PREVIEWS.items():
        if pv.get("hidden"):
            continue
        batches = pv.get("batches") or []
        if not batches:
            continue
        try:
            glob = int(ctx.scene.slice_preview_layer)
        except Exception:
            glob = 10 ** 6
        own = int(pv.get("layer") or len(batches))
        shown = max(1, min(glob, own))
        last = max(0, min(shown - 1, len(batches) - 1))
        for i in range(last + 1):
            b = batches[i]
            if b is not None:
                b.draw(shader)

    # translucent surface of the printed model, like the Bambu preview skin
    gpu.state.depth_mask_set(False)
    for pv in PREVIEWS.values():
        if pv.get("hidden"):
            continue
        ghost = pv.get("ghost")
        if ghost is not None:
            ghost.draw(shader)

    if ctx.scene.slice_preview_bed:
        for pv in PREVIEWS.values():
            if not pv.get("hidden"):
                outline = _bed_outline(pv.get("bed_info"), STATE.get("bed_limits"))
                if outline:
                    _draw_rect(*outline)

    gpu.state.depth_mask_set(True)
    gpu.state.depth_test_set("NONE")
    gpu.state.blend_set("NONE")
    gpu.state.face_culling_set("NONE")


PREVIEWS = {}


def _tag_redraw():
    wm = bpy.context.window_manager
    for window in getattr(wm, "windows", []):
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


def _find_object(name):
    obj = bpy.data.objects.get(name) if name else None
    if obj is not None and obj.type == "MESH":
        return obj
    return None


def _new_preview(name):
    return {"name": name, "batches": [], "ghost": None, "parsed": None,
            "cfg": None, "timings": {}, "estimate": None,
            "repaired": 0, "state": "queued",
            "layer": 0, "healed": False,
            "color": tuple(STATE.get("filament_rgb") or FILAMENT_COLOR),
            "anchor": None}


def clear_object(name, restore=True):
    """Drop one object's preview; the others stay untouched."""
    pv = PREVIEWS.pop(name, None)
    if pv is None:
        return False
    if restore:
        obj = _find_object(name)
        if obj is not None:
            try:
                obj.hide_viewport = pv.get("hidden_before", False)
            except Exception:
                pass
    _release_slot(name)
    pv["batches"] = []
    pv["ghost"] = None
    if STATE.get("active") == name:
        STATE["active"] = next(iter(PREVIEWS), None)
    return True


def clear_all(restore=True):
    for name in list(PREVIEWS):
        clear_object(name, restore=restore)
    STATE["active"] = None


def cleanup(restore_visibility=True, remove_files=True):
    """Full reset: stop the pipeline, drop every preview, remove temp files."""
    global _TIMER_ON
    STATE["generation"] += 1
    STATE["queue"] = []
    STATE["pending"] = None

    if STATE.get("draw_handle") is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(STATE["draw_handle"], "WINDOW")
        except Exception:
            pass
        STATE["draw_handle"] = None

    if STATE.get("sync_timer"):
        try:
            bpy.app.timers.unregister(_sync_active_layer)
        except Exception:
            pass
        STATE["sync_timer"] = False
    if STATE.get("label_handle") is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(STATE["label_handle"],
                                                      "WINDOW")
        except Exception:
            pass
        STATE["label_handle"] = None

    clear_all(restore=restore_visibility)

    STATE["batches"] = []
    STATE["stage_batches"] = []
    STATE["parsed"] = None
    STATE["phase"] = "idle"
    STATE["error"] = None
    STATE["built"] = 0
    STATE["layer_count"] = 0
    STATE["current"] = None
    STATE["timings"] = {}
    STATE["extras"] = None
    STATE["build_start"] = None

    if remove_files and STATE.get("tmpdir") and not CONFIG.get("keep_files"):
        shutil.rmtree(STATE["tmpdir"], ignore_errors=True)
    if remove_files:
        STATE["tmpdir"] = None
    _update_layer_range(1)

    try:
        if _TIMER_ON:
            bpy.app.timers.unregister(_tick)
    except Exception:
        pass
    _TIMER_ON = False
    _tag_redraw()


def mesh_defects(obj):
    """Count open / non-manifold edges on the evaluated mesh."""
    import bmesh
    try:
        depsgraph = bpy.context.evaluated_depsgraph_get()
        ev = obj.evaluated_get(depsgraph)
        me = ev.to_mesh()
    except Exception:
        return None
    if me is None:
        return None
    try:
        bm = bmesh.new()
        bm.from_mesh(me)
        open_edges = sum(1 for e in bm.edges if len(e.link_faces) == 1)
        non_manifold = sum(1 for e in bm.edges if len(e.link_faces) > 2)
        loose = sum(1 for v in bm.verts if not v.link_edges)
        bm.free()
    except Exception:
        return None
    finally:
        ev.to_mesh_clear()
    return {"open_edges": open_edges, "non_manifold_edges": non_manifold,
            "loose_verts": loose}


def _ghost_from_stl(stl_path, offset_mm, zmin_mm, s):
    """Shell built from the exact STL that was sliced (mm -> Blender units)."""
    try:
        import struct
        with open(stl_path, "rb") as fh:
            head = fh.read(84)
            if len(head) < 84:
                return None
            count = struct.unpack("<I", head[80:84])[0]
            raw = fh.read(count * 50)
        arr = np.frombuffer(raw, dtype=np.uint8)
        if arr.size < count * 50:
            return None
        arr = arr[:count * 50].reshape(count, 50)
        tri = arr[:, 12:48].view(np.float32).reshape(count, 3, 3).astype(np.float64)
        tri[:, :, 0] -= offset_mm[0]
        tri[:, :, 1] -= offset_mm[1]
        tri[:, :, 2] += zmin_mm
        tri /= s
        pos = tri.reshape(-1, 3)
        rgba = (0.86, 0.88, 0.92, 0.10)
        return batch_for_shader(_get_shader(), "TRIS",
                                {"pos": pos.tolist(), "color": [rgba] * len(pos)})
    except Exception:
        return None


def _ghost_batch(obj):
    """Translucent shell of the model, in world space (Blender units)."""
    if obj is None:
        return None
    dg = bpy.context.evaluated_depsgraph_get()
    ev = obj.evaluated_get(dg)
    me = ev.to_mesh()
    if me is None:
        return None
    try:
        try:
            me.calc_loop_triangles()
        except Exception:
            pass
        if len(me.loop_triangles) == 0 or len(me.vertices) == 0:
            return None
        co = np.empty(len(me.vertices) * 3, dtype=np.float32)
        me.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3)
        idx = np.empty(len(me.loop_triangles) * 3, dtype=np.int32)
        me.loop_triangles.foreach_get("vertices", idx)
        idx = idx.reshape(-1, 3)
        mat = np.array(ev.matrix_world, dtype=np.float64)
        # keep Blender units: the beads are rebuilt in BU as well, so the shell
        # must not be converted to millimetres here
        world = co.astype(np.float64) @ mat[:3, :3].T + mat[:3, 3]
        pos = world[idx].reshape(-1, 3)
    finally:
        ev.to_mesh_clear()
    if len(pos) == 0:
        return None
    rgba = (0.86, 0.88, 0.92, 0.10)
    cols = [rgba] * len(pos)
    return batch_for_shader(_get_shader(), "TRIS",
                            {"pos": pos.tolist(), "color": cols})


def _worker(gen, cfg, stl_path, outdir, export_info):
    """Background: CLI + G-code parse for one object. Never touches bpy data."""
    st = STATE
    try:
        context = " | exported '%s' at %.1f x %.1f x %.1f mm" % (
            export_info["object"], export_info["size_mm"][0],
            export_info["size_mm"][1], export_info["size_mm"][2])
        used = export_info
        healed = export_info.get("healed_stl")
        has_heal = bool(healed) and os.path.isfile(healed)
        if export_info.get("prefer_heal") and has_heal:
            attempts = [(healed, " (healed mesh)", True), (stl_path, "", False)]
        else:
            attempts = [(stl_path, "", False), (healed, " (healed mesh)", True)]

        meta = None
        last_exc = None
        for path, note, is_heal in attempts:
            if not path or not os.path.isfile(path):
                continue
            try:
                meta = run_bambu_cli(cfg, path, outdir, context=context + note)
                if is_heal:
                    export_info["used_heal"] = True
                    used = export_info.get("healed_info") or export_info
                break
            except SlicePreviewError as exc:
                last_exc = exc
                _log("slice attempt failed%s: %s" % (note, str(exc)[:120]))
        if meta is None:
            raise last_exc or SlicePreviewError("slicing failed")
        with STATE_LOCK:
            if st["generation"] != gen:
                return
            st["timings"]["cli"] = meta["elapsed_s"]
            st["extras"] = {"cli": meta, "export": export_info}
            st["phase"] = "parsing"

        placed = meta.get("placed_bbox")
        bbox = used["bbox_mm"]
        if placed:
            dx = float(placed["x"]) - bbox["xmin"]
            dy = float(placed["y"]) - bbox["ymin"]
            dz = float(placed["z"])
            if (abs(float(placed["width"]) - (bbox["xmax"] - bbox["xmin"])) > 0.5 or
                    abs(float(placed["depth"]) - (bbox["ymax"] - bbox["ymin"])) > 0.5):
                raise SlicePreviewError(
                    "CLI rotated/re-scaled the model (bbox mismatch); "
                    "preview offset cannot be inverted safely")
        else:
            dx, dy = used["xy_shift"]
            dz = 0.0

        parsed = parse_gcode(
            meta["gcode"], (dx, dy, dz), used["mm_per_bu"],
            used["world_zmin_mm"])
        parsed["mm_per_bu"] = used["mm_per_bu"]
        parsed["estimate"] = meta.get("estimate") or read_estimates(meta["gcode"])
        parsed["params"] = st.get("params")
        with STATE_LOCK:
            if st["generation"] != gen:
                return
            st["timings"]["parse"] = parsed["parse_s"]
            st["parsed"] = parsed
            st["layer_count"] = parsed["layer_count"]
            _begin_build(parsed, True)
    except Exception as exc:
        with STATE_LOCK:
            if st["generation"] != gen:
                return
            st["error"] = "%s: %s" % (type(exc).__name__, exc)
            st["phase"] = "error"
            try:
                st["traceback"] = traceback.format_exc()
            except Exception:
                pass


def _begin_build(parsed, is_new):
    st = STATE
    st["build_parsed"] = parsed
    st["stage_batches"] = []
    st["built"] = 0
    st["build_total"] = len(parsed["layers"])
    st["building_new"] = is_new
    st["build_start"] = time.perf_counter() if is_new else st.get("build_start")
    st["phase"] = "building"
    _ensure_timer()


def _tick():
    """Main-thread timer entry; never let an exception escape into Blender."""
    global _TIMER_ON
    try:
        return _tick_impl()
    except Exception as exc:
        STATE["error"] = "%s: %s" % (type(exc).__name__, exc)
        STATE["phase"] = "error"
        try:
            STATE["traceback"] = traceback.format_exc()
        except Exception:
            pass
        _TIMER_ON = False
        _tag_redraw()
        return None


def _tick_impl():
    global _TIMER_ON
    st = STATE
    phase = st["phase"]

    if phase in ("slicing", "parsing"):
        return 0.05

    if phase == "error":
        _TIMER_ON = False
        _log("ERROR " + str(st["error"]))
        if st.get("traceback"):
            print(st["traceback"])
        _tag_redraw()
        return None

    if phase == "building":
        parsed = st.get("build_parsed")
        if parsed is None:
            return 0.05
        total = st["build_total"]
        mode = st.get("color_mode", "filament")
        sides = int(st.get("sides", 6))
        t0 = time.perf_counter()
        done = 0
        while st["built"] < total and done < 12 and (time.perf_counter() - t0) < 0.012:
            i = st["built"]
            ly = parsed["layers"][i]
            ly["z_bu"] = (ly["z_mm"] - parsed["offset_mm"][2] +
                          parsed["z_offset_mm"]) / parsed["mm_per_bu"]
            ly["lh_bu"] = ly["lh"] / parsed["mm_per_bu"]
            st["stage_batches"].append(
                _layer_batch(ly, parsed["features"], mode, sides,
                             st.get("build_color")))
            st["built"] = i + 1
            done += 1
        _tag_redraw()
        if st["built"] >= total:
            _TIMER_ON = False
            _commit_build()
            return None
        return 0.01

    _TIMER_ON = False
    return None


def _sync_active_layer():
    """Keep the layer slider bound to the selected object (timers may write)."""
    st = STATE
    if not PREVIEWS:
        return None
    act = bpy.context.active_object
    if act is not None and act.name in PREVIEWS:
        st["active"] = act.name
    name = st.get("active")
    pv = PREVIEWS.get(name)
    if pv is not None and st.get("_slider_for") != name:
        st["_slider_for"] = name
        _tag_redraw()
    return 0.25


def _commit_build():
    st = STATE
    name = st.get("current")
    parsed = st.get("build_parsed")
    if st.get("building_new"):
        pv = PREVIEWS.get(name) or _new_preview(name)
        pv["state"] = "ready"
        pv["batches"] = st["stage_batches"]
        st["stage_batches"] = []      # drop our own reference to the GPU buffers
        pv["parsed"] = parsed
        pv["cfg"] = st.get("cfg")
        pv["timings"] = dict(st.get("timings") or {})
        pv["estimate"] = parsed.get("estimate")
        pv["repaired"] = st.get("repaired_open_edges", 0)
        obj = _find_object(name)
        info = (st.get("extras") or {}).get("export") or {}
        if obj is not None:
            pv.setdefault("hidden_before", bool(obj.hide_viewport))
            obj.hide_viewport = True
            used_info = (info.get("healed_info") if info.get("used_heal")
                         else info) or info
            stl_used = used_info.get("stl")
            off = (used_info.get("xy_shift") or (0.0, 0.0))
            ghost = None
            if stl_used and os.path.isfile(stl_used):
                ghost = _ghost_from_stl(stl_used, (off[0], off[1]),
                                        used_info["world_zmin_mm"],
                                        used_info["mm_per_bu"])
            pv["ghost"] = ghost if ghost is not None else _ghost_batch(obj)
        if info:
            b = info["bbox_mm"]
            s = info["mm_per_bu"]
            pv["anchor"] = ((b["xmin"] + b["xmax"]) * 0.5 / s,
                            (b["ymin"] + b["ymax"]) * 0.5 / s,
                            (info["world_zmin_mm"] + info["size_mm"][2]) / s)
        pv["color"] = tuple(st.get("build_color") or pv.get("color")
                             or FILAMENT_COLOR)
        pv["layer"] = parsed["layer_count"]
        pv["healed"] = bool((st.get("extras") or {}).get("export", {})
                            .get("used_heal"))
        pv["timings"]["gpu"] = (time.perf_counter() - st["build_start"]
                                if st.get("build_start") else 0.0)
        PREVIEWS[name] = pv
        st["active"] = name
        st["parsed"] = parsed
        st["timings"] = dict(pv["timings"])
        _log("%d layers | %d segments | gpu %s" % (
            parsed["layer_count"], parsed["segments"],
            _fmt_ms(pv["timings"].get("gpu"))))
        if not bpy.app.background:
            # draw handlers only make sense with a real UI; registering them in
            # background mode can crash Blender on exit
            if not st.get("sync_timer"):
                bpy.app.timers.register(_sync_active_layer, first_interval=0.5)
                st["sync_timer"] = True
            if not st.get("label_handle"):
                st["label_handle"] = bpy.types.SpaceView3D.draw_handler_add(
                    _draw_labels, (), "WINDOW", "POST_PIXEL")
        # object colour/layer, per-object slider range and the global slider
        _sync_preview_props(name)
        st["phase"] = "slicing"
        _queue_next()
    else:
        pv = PREVIEWS.get(name)
        if pv is not None:
            pv["batches"] = st["stage_batches"]
            if len(pv["batches"]) != pv.get("layer"):
                pv["layer"] = len(pv["batches"])
            _sync_preview_props(name)
        st["stage_batches"] = []
        if st.get("rebuild_queue"):
            _rebuild_next()
        else:
            st["phase"] = "ready"
    _tag_redraw()


def _ensure_timer():
    global _TIMER_ON
    if not _TIMER_ON:
        bpy.app.timers.register(_tick, first_interval=0.02)
        _TIMER_ON = True


def request_rebuild_all():
    """Re-shade every preview (shading / bead sides are global)."""
    st = STATE
    if st["phase"] != "ready" or not PREVIEWS:
        return False
    st["rebuild_queue"] = [n for n, p in PREVIEWS.items()
                           if p.get("batches")]
    return _rebuild_next()


def _rebuild_next():
    st = STATE
    queue = st.get("rebuild_queue") or []
    while queue:
        name = queue.pop(0)
        pv = PREVIEWS.get(name)
        if pv is None or not pv.get("batches") or not pv.get("parsed"):
            continue
        st["current"] = name
        st["parsed"] = pv["parsed"]
        st["cfg"] = pv.get("cfg")
        st["build_color"] = tuple(pv.get("color") or FILAMENT_COLOR)
        st["build_start"] = time.perf_counter()
        _begin_build(pv["parsed"], False)
        _tag_redraw()
        return True
    st["rebuild_queue"] = []
    st["phase"] = "ready"
    _tag_redraw()
    return False


def request_rebuild(name=None):
    """Re-shade one preview (or the active one) without slicing again."""
    st = STATE
    if st["phase"] != "ready" or not PREVIEWS:
        return False
    name = name or st.get("active") or next(iter(PREVIEWS), None)
    pv = PREVIEWS.get(name)
    if pv is None or not pv.get("parsed"):
        return False
    st["current"] = name
    st["parsed"] = pv["parsed"]
    st["cfg"] = pv.get("cfg")
    st["build_color"] = tuple(pv.get("color") or FILAMENT_COLOR)
    st["build_start"] = time.perf_counter()
    _begin_build(pv["parsed"], False)
    _tag_redraw()
    return True


def read_params(scene=None):
    """The compact slice-setting set shown in the panel."""
    scene = scene or bpy.context.scene

    def _get(attr, default):
        try:
            return getattr(scene, attr)
        except Exception:
            return default

    return {
        "printer": str(_get("slice_preview_printer", "")),
        "nozzle": float(_get("slice_preview_nozzle", "0.4")),
        "layer_height": float(_get("slice_preview_layer_height", 0.2)),
        "walls": int(_get("slice_preview_walls", 2)),
        "support_angle": int(_get("slice_preview_support_angle", 30)),
        "support_iface": float(_get("slice_preview_support_iface", 0.5)),
        "support_small": bool(_get("slice_preview_support_small", False)),
        "support_branch": float(_get("slice_preview_support_branch", 5.0)),

        "support_top_z": float(_get("slice_preview_support_z", 0.2)),
        "support_xy": float(_get("slice_preview_support_xy", 0.35)),
        "infill_density": int(_get("slice_preview_infill_density", 20)),
        "infill_pattern": str(_get("slice_preview_infill_pattern", "grid")),
        "support": str(_get("slice_preview_support", "none")),
        "color": tuple(_get("slice_preview_color", (1.0, 1.0, 1.0))),
    }


def _queue_next():
    st = STATE
    if not st["queue"]:
        st["current"] = None
        st["phase"] = "ready"
        st["repair_confirmed"] = False   # ask again next time
        st["defects"] = {}
        _tag_redraw()
        return
    name = st["queue"].pop(0)
    obj = _find_object(name)
    if obj is None:
        _queue_next()
        return
    st["current"] = name
    pv = PREVIEWS.get(name)
    if pv is None:
        pv = _new_preview(name)
        PREVIEWS[name] = pv
    pv.setdefault("hidden_before", bool(obj.hide_viewport))
    pv["state"] = "slicing"
    st["build_color"] = tuple(pv.get("color") or st.get("filament_rgb")
                               or FILAMENT_COLOR)
    try:
        stl_path = os.path.join(st["tmpdir"], "model_%s.stl" % len(PREVIEWS))
        info = export_stl_mm(obj, stl_path, target_xy=st["target_xy"])
    except Exception as exc:
        st["error"] = "%s: %s" % (type(exc).__name__, exc)
        st["phase"] = "error"
        _log("ERROR " + st["error"])
        return
    st["timings"] = {"export": info["export_s"]}
    # Install before fit validation so even the first rejected job can warn.
    pv["bed_info"] = info
    _ensure_preview_handler()
    dims = info["size_mm"]
    _log("exported '%s': %d tris, %.2f x %.2f x %.2f mm" % (
        info["object"], info["triangles"], dims[0], dims[1], dims[2]))
    try:
        if min(dims) < 0.01:
            raise SlicePreviewError(
                "'%s' is flat (smallest dimension %.4f mm): no printable "
                "thickness." % (info["object"], min(dims)))
        if max(dims) < 0.5:
            raise SlicePreviewError(
                "'%s' is only %.3f mm across, smaller than one extrusion line."
                % (info["object"], max(dims)))
        fit = check_model_fit(dims, st["limits"], info["mm_per_bu"])
        if fit:
            raise SlicePreviewError("'%s': %s" % (info["object"], fit))
    except Exception as exc:
        pv = PREVIEWS.get(st.get("current"))
        if pv is not None:
            pv["state"] = "error"
        st["error"] = "%s: %s" % (type(exc).__name__, exc)
        st["phase"] = "error"
        _log("ERROR " + st["error"])
        return

    healed = None
    if (st.get("defects") or {}).get(obj.name):
        try:
            healed = os.path.join(st["tmpdir"], "model_healed.stl")
            info["healed_info"] = export_stl_mm(
                obj, healed, target_xy=st["target_xy"], heal=True)
        except Exception:
            healed = None
        info["healed_stl"] = healed
        # an open mesh makes Bambu's silent load-time repair produce a different
        # solid depending on the support settings, so prefer our explicit heal
        info["prefer_heal"] = bool(healed)

    outdir = os.path.join(st["tmpdir"], "out_%d" % len(PREVIEWS))
    st["phase"] = "slicing"
    thread = threading.Thread(
        target=_worker,
        args=(st["generation"], st["cfg"], stl_path, outdir, info), daemon=True)
    st["thread"] = thread
    thread.start()
    _ensure_timer()
    _tag_redraw()


def start_slice(objects):
    """Slice one or more meshes; existing previews are left alone."""
    st = STATE
    if st["phase"] in ("slicing", "parsing", "building"):
        _log("a slice is already running")
        return False
    if objects is None:
        objects = []
    elif not isinstance(objects, (list, tuple, set)):
        objects = [objects]
    objs = [o for o in objects if o is not None and o.type == "MESH"]
    if not objs:
        _log("select a mesh object first")
        return False

    defects = {}
    for ob in objs:
        d = mesh_defects(ob)
        if d and (d["open_edges"] or d["non_manifold_edges"] or d["loose_verts"]):
            defects[ob.name] = d
    st["defects"] = defects
    if defects and not st.get("repair_confirmed"):
        st["pending"] = {"objects": [o.name for o in objs], "defects": defects}
        _tag_redraw()
        return True
    st["pending"] = None
    return _start_queue(objs, defects)


def _start_queue(objs, defects=None):
    st = STATE
    if st.get("tmpdir") is None:
        tmpdir = os.path.join(tempfile.gettempdir(),
                              "slice_preview_%s" % uuid.uuid4().hex[:8])
        os.makedirs(tmpdir, exist_ok=True)
        st["tmpdir"] = tmpdir
    try:
        cfg = resolve_config()
        params = read_params()
        st["params"] = params
        st["filament_rgb"] = tuple(params["color"])
        cfg = config_for_printer(cfg, params.get("printer") or "", params["nozzle"])
        cfg = config_for_nozzle(cfg, params["nozzle"])
        cfg = build_slice_files(cfg, params, st["tmpdir"])
        st["cfg"] = cfg
        st["dirty"] = False
        st["limits"] = read_machine_limits(cfg["machine_json"])
        st["bed_limits"] = st["limits"]
        area = st["limits"].get("area")
        st["target_xy"] = ((area[0] + area[2]) * 0.5, (area[1] + area[3]) * 0.5) \
            if area else (0.0, 0.0)
    except Exception as exc:
        st["error"] = "%s: %s" % (type(exc).__name__, exc)
        st["phase"] = "error"
        _log("ERROR " + st["error"])
        return False

    _log("presets: %s | %s | %s" % (cfg["machine"], cfg["process"],
                                    cfg["filament"]))
    _log("slice params: printer %s | nozzle %g | layer %.3f | walls %d"
         " | infill %s %d%% | support %s"
         % (params.get("printer") or "-", params["nozzle"],
            params["layer_height"], params.get("walls", 2),
            params["infill_pattern"], params["infill_density"],
            params["support"]))
    if defects:
        for name, d in defects.items():
            _log("'%s' has %d open edges, %d non-manifold edges - Bambu repairs "
                 "them while loading" % (name, d["open_edges"],
                                         d["non_manifold_edges"]))

    st["generation"] += 1
    for o in objs:
        # re-slicing an object replaces its preview: restore its visibility first
        # so the "was hidden" flag reflects the scene, not our own ghost state
        if o.name in PREVIEWS:
            clear_object(o.name, restore=True)
    st["queue"] = [o.name for o in objs]
    st["phase"] = "slicing"
    st["report"] = st.get("report") or []
    _queue_next()
    return True


_LAYER_RANGE = {"max": 1000000}


def _update_layer_range(max_layers):
    """Re-register the layer property so its slider spans 1..max_layers."""
    max_layers = max(1, int(max_layers))
    if _LAYER_RANGE["max"] == max_layers:
        return
    _LAYER_RANGE["max"] = max_layers
    try:
        del bpy.types.Scene.slice_preview_layer
    except Exception:
        pass
    bpy.types.Scene.slice_preview_layer = bpy.props.IntProperty(
        name="Layer",
        description="Layer shown in the preview (1 = first layer)",
        default=1, min=1, max=max_layers,
        update=_on_layer_change)
    try:
        scene = bpy.context.scene
        if scene.slice_preview_layer > max_layers:
            scene.slice_preview_layer = max_layers
    except Exception:
        pass


def _on_layer_change(self, context):
    _tag_redraw()


_STYLE_GUARD = {"busy": False}


def _apply_style(owner, attr, state_key, default):
    """Shading is global: every preview is re-shaded when it changes."""
    if _STYLE_GUARD["busy"]:
        return
    STATE[state_key] = getattr(owner, attr)
    if not request_rebuild_all():
        _tag_redraw()


def _on_shading(self, context):
    _apply_style(self, "slice_preview_shading", "color_mode", "filament")


def _on_sides_change(self, context):
    _apply_style(self, "slice_preview_sides", "sides", 6)


_SYNC_GUARD = {"busy": False}


def _printer_items():
    try:
        printers = available_printers()
    except Exception:
        printers = []
    if not printers:
        return [("", "None", "")]
    return [(p, p.replace("Bambu Lab ", ""), "") for p in printers]


def _nozzle_items(cfg=None):
    try:
        cfg = cfg or resolve_config()
        nozzles = available_nozzles(cfg["machine"])
    except Exception:
        nozzles = [0.4]
    return [("%g" % n, "%g mm" % n, "") for n in (nozzles or [0.4])]


def _mark_dirty():
    STATE["dirty"] = True
    _tag_redraw()


def _on_settings_change(self, context):
    if _SYNC_GUARD["busy"]:
        return
    _mark_dirty()


def _seed_from_cfg(cfg):
    """Copy the preset defaults into the panel properties."""
    d = preset_defaults(cfg)
    STATE["bed_limits"] = read_machine_limits(cfg["machine_json"])
    scene = bpy.context.scene
    _SYNC_GUARD["busy"] = True
    try:
        model = re.sub(r"\s+\d+(?:\.\d+)?\s*nozzle$", "", cfg["machine"])
        if model in [i[0] for i in _printer_items()]:
            scene.slice_preview_printer = model
        key = "%g" % d["nozzle"]
        if key in [i[0] for i in _nozzle_items(cfg)]:
            scene.slice_preview_nozzle = key
        scene.slice_preview_layer_height = d["layer_height"]
        scene.slice_preview_walls = d["walls"]
        scene.slice_preview_support_angle = d["support_angle"]
        scene.slice_preview_support_iface = d["support_iface"]
        scene.slice_preview_support_small = d["support_small"]
        scene.slice_preview_support_branch = d["support_branch"]
        scene.slice_preview_support_z = d["support_top_z"]
        scene.slice_preview_support_xy = d["support_xy"]
        scene.slice_preview_infill_density = d["infill_density"]
        if d["infill_pattern"] in [k for k, *_ in INFILL_PATTERNS]:
            scene.slice_preview_infill_pattern = d["infill_pattern"]
        scene.slice_preview_support = d["support"]
        scene.slice_preview_color = d["color"]
    finally:
        _SYNC_GUARD["busy"] = False
    STATE["filament_rgb"] = tuple(d["color"])


def _on_nozzle_change(self, context):
    if _SYNC_GUARD["busy"]:
        return
    try:
        cfg = config_for_nozzle(resolve_config(), float(self.slice_preview_nozzle))
        _seed_from_cfg(cfg)
    except Exception:
        pass
    _mark_dirty()


def _on_printer_change(self, context):
    if _SYNC_GUARD["busy"]:
        return
    try:
        nozzles = available_nozzles(self.slice_preview_printer)
        cur = float(self.slice_preview_nozzle)
        if not any(abs(n - cur) < 1e-6 for n in nozzles):
            _SYNC_GUARD["busy"] = True
            try:
                self.slice_preview_nozzle = "0.4"
            finally:
                _SYNC_GUARD["busy"] = False
        cfg = config_for_printer(resolve_config(), self.slice_preview_printer,
                                 float(self.slice_preview_nozzle))
        _seed_from_cfg(cfg)
    except Exception:
        pass
    _mark_dirty()


def _on_global_color(self, context):
    """Default colour for objects that have not set their own yet."""
    if _SYNC_GUARD["busy"]:
        return
    STATE["filament_rgb"] = tuple(self.slice_preview_color)


def _on_support_color(self, context):
    if _SYNC_GUARD["busy"]:
        return
    STATE["support_rgb"] = tuple(self.slice_preview_support_color)
    if not request_rebuild():
        _tag_redraw()


def _schedule_restyle(name):
    """Re-shade one preview a moment after the last colour change."""
    STATE["restyle_target"] = name
    if STATE.get("restyle_timer"):
        return
    STATE["restyle_timer"] = True
    bpy.app.timers.register(_restyle_tick, first_interval=0.15)


def _restyle_tick():
    STATE["restyle_timer"] = False
    name = STATE.get("restyle_target")
    if not name or name not in PREVIEWS:
        return None
    if STATE["phase"] == "ready":
        request_rebuild(name)
    else:
        _schedule_restyle(name)
    return None


SLOT_COUNT = 6


SLOTS = {}


def _slot_name(i):
    return "slice_preview_layer_slot%d" % i


def _make_slot_cb(idx):
    def _cb(self, context):
        if _SYNC_GUARD["busy"]:
            return
        name = SLOTS.get(idx)
        pv = PREVIEWS.get(name)
        if pv is None:
            return
        total = len(pv.get("batches") or [])
        if not total:
            return
        layer = max(1, min(int(getattr(self, _slot_name(idx))), total))
        pv["layer"] = layer
        _SYNC_GUARD["busy"] = True
        try:
            self.slice_preview_layer = layer
            setattr(self, _slot_name(idx), layer)
        finally:
            _SYNC_GUARD["busy"] = False
        _tag_redraw()
    return _cb


def _register_slot(i, max_layers):
    attr = _slot_name(i)
    try:
        delattr(bpy.types.Object, attr)
    except Exception:
        pass
    setattr(bpy.types.Object, attr, bpy.props.IntProperty(
        name="Layer", default=1, min=1, max=max(1, int(max_layers)),
        update=_make_slot_cb(i)))


def _assign_slot(name):
    """Give this preview a slot whose slider range matches its layer count."""
    for i, owner in SLOTS.items():
        if owner == name:
            return i
    for i in range(SLOT_COUNT):
        if i not in SLOTS:
            break
    else:
        i = next(iter(SLOTS))          # recycle the oldest slot
        SLOTS.pop(i, None)
    total = len((PREVIEWS.get(name) or {}).get("batches") or [1]) or 1
    _register_slot(i, total)
    SLOTS[i] = name
    obj = _find_object(name)
    pv = PREVIEWS.get(name)
    if obj is not None and pv is not None:
        _SYNC_GUARD["busy"] = True
        try:
            setattr(obj, _slot_name(i),
                    max(1, min(int(pv.get("layer") or total), total)))
        finally:
            _SYNC_GUARD["busy"] = False
    return i


def _slot_of(name):
    for i, owner in SLOTS.items():
        if owner == name:
            return i
    return _assign_slot(name)


def _release_slot(name):
    for i, owner in list(SLOTS.items()):
        if owner == name:
            SLOTS.pop(i, None)


def _align_global_layer():
    """Global slider spans - and sits at - the tallest preview."""
    total = max([len(p.get("batches") or []) for p in PREVIEWS.values()] + [1])
    _update_layer_range(total)
    for pv in PREVIEWS.values():
        n = len(pv.get("batches") or [])
        if n:
            pv["layer"] = max(1, min(int(pv.get("layer") or n), n))
    try:
        bpy.context.scene.slice_preview_layer = total
    except Exception:
        pass


def _sync_preview_props(name):
    """Push a preview's layer/color onto its object and realign the ranges."""
    pv = PREVIEWS.get(name)
    obj = _find_object(name)
    if pv is None or obj is None:
        return
    total = len(pv.get("batches") or [])
    if total:
        target = max(1, min(int(pv.get("layer") or total), total))
        pv["layer"] = target
        _SYNC_GUARD["busy"] = True
        try:
            obj.slice_preview_color = tuple(pv.get("color") or FILAMENT_COLOR)
            obj.slice_preview_layer = target
            for i, owner in SLOTS.items():
                if owner == name:
                    setattr(obj, _slot_name(i), target)
        finally:
            _SYNC_GUARD["busy"] = False
    _align_global_layer()


def _on_object_color(self, context):
    """Color of one object; only that object's preview is re-shaded."""
    if _SYNC_GUARD["busy"]:
        return
    pv = PREVIEWS.get(self.name)
    if pv is None:
        return
    color = tuple(self.slice_preview_color)
    if tuple(pv.get("color") or ()) == color:
        return
    pv["color"] = color
    _schedule_restyle(self.name)


def _on_object_layer_frac(self, context):
    """0..1 slider of one row; maps onto that object's own layer count."""
    if _SYNC_GUARD["busy"]:
        return
    pv = PREVIEWS.get(self.name)
    if pv is None:
        return
    total = len(pv.get("batches") or [])
    if not total:
        return
    layer = int(round(float(self.slice_preview_layer_frac) * (total - 1))) + 1
    layer = max(1, min(layer, total))
    if pv.get("layer") == layer:
        return
    pv["layer"] = layer
    _SYNC_GUARD["busy"] = True
    try:
        self.slice_preview_layer = layer
    finally:
        _SYNC_GUARD["busy"] = False
    _tag_redraw()


def _on_object_layer(self, context):
    if _SYNC_GUARD["busy"]:
        return
    pv = PREVIEWS.get(self.name)
    if pv is None:
        return
    pv["layer"] = max(1, int(self.slice_preview_layer))
    _tag_redraw()


def sync_settings_from_presets():
    """Seed the panel from the presets Bambu Studio is currently using."""
    try:
        _seed_from_cfg(resolve_config())
    except Exception as exc:
        print("[SlicePreview] preset sync skipped: %s" % exc)


def _time_to_sec(text):
    if not text:
        return 0
    total = 0
    for value, unit in re.findall(r"(\d+)\s*([dhms])", str(text)):
        total += int(value) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[unit]
    return total


def _fmt_sec(sec):
    sec = int(round(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h:
        return "%dh %02dm" % (h, m)
    if m:
        return "%dm %02ds" % (m, s)
    return "%ds" % s


def _usage_split(parsed):
    if '_usage_summary' not in parsed:
        parsed['_usage_summary'] = _calculate_usage(parsed)
    return parsed['_usage_summary']


def _calculate_usage(parsed):
    """(total_g, main_g, support_g).

    The total comes from the slicer's own header (it also counts the start-up
    purge, which our per-segment sum misses by 0.5-2.5%).  The support share is
    the ratio of the per-feature extrusion lengths, so the split stays exact
    even for a support that only shows up on one or two layers.
    """
    est = parsed.get("estimate") or {}
    header = float(est.get("weight_g") or 0.0)
    use = parsed.get("usage_mm") or {}
    total_mm = 0.0
    sup_mm = 0.0
    flush_mm = 0.0
    tower_mm = 0.0
    for name, mm in use.items():
        total_mm += mm
        low = str(name).lower()
        if low.startswith("support"):
            sup_mm += mm
        elif "flush" in low:
            flush_mm += mm
        elif "tower" in low or "prime" in low:
            tower_mm += mm

    header_mm = float(est.get("length_mm") or 0)
    if header > 0 and header_mm > 0:
        grams_per_mm = header / header_mm
        sup, flush, tower = (mm * grams_per_mm for mm in (sup_mm, flush_mm, tower_mm))
        return header, max(0,header-sup-flush-tower), sup, flush, tower

    density = 1.24
    try:
        fil = flatten_preset(STATE["cfg"]["filament_json"])
        d = fil.get("filament_density")
        if isinstance(d, (list, tuple)):
            d = d[0] if d else None
        if d:
            density = float(d)
    except Exception:
        pass
    area = math.pi * (1.75 * 0.5) ** 2

    def to_g(mm):
        return mm * area * density / 1000.0

    total = header or to_g(total_mm)
    return (total, max(0,total - to_g(sup_mm + flush_mm + tower_mm)),
            to_g(sup_mm), to_g(flush_mm), to_g(tower_mm))


def _has_support(parsed):
    return any(str(k).lower().startswith("support")
               for k in (parsed.get("usage_mm") or {}))


def _g(value):
    """Grams with enough digits to stay visible on tiny amounts."""
    return ("%.2f" if value < 0.1 else "%.1f") % value


def _fmt_usage(parsed):
    total, main, sup, flush, tower = _usage_split(parsed)
    if sup > 0.0:
        return "%.1f g (Other %s g + Sup %s g)" % (total, _g(main), _g(sup))
    return "%.1f g" % total


def _fmt_est(pv):
    est = (pv or {}).get("estimate") or {}
    parsed = (pv or {}).get("parsed")
    bits = []
    if est.get("time"):
        bits.append(str(est["time"]))
    if parsed:
        bits.append(_fmt_usage(parsed))
    elif est.get("weight_g"):
        bits.append("%.1f g" % est["weight_g"])
    return "  |  ".join(bits) or "-"


def _selected_names(context):
    names = [o.name for o in context.selected_objects
             if o is not None and o.type == "MESH"]
    if not names and context.active_object is not None:
        if context.active_object.type == "MESH":
            names = [context.active_object.name]
    return names


def _selected_previews(context):
    """Previews whose object is currently selected in the viewport."""
    return [PREVIEWS[n] for n in _selected_names(context) if n in PREVIEWS]
