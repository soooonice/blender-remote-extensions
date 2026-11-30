# SPDX-License-Identifier: GPL-3.0-or-later
import bpy

MIN_ALPHA = 0.20

DASH_START_DEPTH = 2
DASH_LENGTH = 5.0
DASH_GAP = 4.0

MAX_MESH_CACHE = 256
MAX_OFFSCREEN_CACHE = 4

INSTANCE_KEY = "quick_family_instance"
CLEANUP_KEY = "quick_family_cleanup"

LEGACY_CLEANUP_KEY = "hierarchy_overlay_cleanup"

def pointer(obj):
    return obj.as_pointer() if obj is not None else 0


def matrix_key(matrix):
    return tuple(v for row in matrix for v in row)


def depth_alpha(depth, decay):
    return max(
        MIN_ALPHA,
        decay ** max(0, depth - 1)
    )


def redraw_viewports():

    wm = bpy.context.window_manager
    if wm is None:
        return
    for window in wm.windows:
        if window.screen is None:
            continue
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def safe_free(resource):
    try:
        resource.free()
    except (ReferenceError, RuntimeError):
        pass


def get_max_depth(settings):
    if settings.depth == 'ALL':
        return -1
    return int(settings.depth)
