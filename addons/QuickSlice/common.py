# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
import numpy as np
import threading


VERSION = "1.0.4"


CLI_TIMEOUT = 300.0


BAMBU_EXE_HINTS = (
    r"D:\software\Bambu Studio\bambu-studio.exe",
    r"C:\Program Files\Bambu Studio\bambu-studio.exe",
    r"C:\Program Files (x86)\Bambu Studio\bambu-studio.exe",
)


PRESET_FALLBACK = {
    "machine": "Bambu Lab P2S 0.4 nozzle",
    "process": "0.20mm Standard @BBL P2S",
    "filament": "Bambu PLA Basic @BBL P2S",
}


FEATURE_COLORS = {
    "Outer wall": (1.00, 0.55, 0.10),
    "Inner wall": (1.00, 0.80, 0.25),
    "Overhang wall": (0.15, 0.55, 1.00),
    "Floating vertical shell": (0.55, 0.35, 0.95),
    "Sparse infill": (0.92, 0.22, 0.18),
    "Internal solid infill": (0.85, 0.10, 0.45),
    "Top surface": (0.30, 0.85, 0.45),
    "Bottom surface": (0.20, 0.60, 0.95),
    "Bridge": (0.60, 0.35, 0.95),
    "Support": (0.45, 0.85, 0.30),
    "Support interface": (0.70, 0.95, 0.55),
    "Skirt": (0.55, 0.55, 0.60),
    "Brim": (0.45, 0.45, 0.50),
    "Custom": (0.85, 0.85, 0.85),
}


FALLBACK_COLOR = (0.70, 0.70, 0.72)


INFILL_PATTERNS = [
    ("grid", "Grid", "Crossed lines, the Bambu default", "MESH_GRID", 0),
    ("gyroid", "Gyroid", "Smooth 3D infill", "MESH_ICOSPHERE", 1),
    ("cubic", "Cubic", "Cubic cells", "MESH_CUBE", 2),
    ("honeycomb", "Honeycomb", "Hexagonal cells", "MESH_CYLINDER", 3),
    ("line", "Line", "Parallel lines, fast", "MESH_PLANE", 4),
    ("concentric", "Concentric", "Follows the walls", "MESH_CIRCLE", 5),
    ("lightning", "Lightning", "Minimal infill", "LIGHT", 6),
    ("triangles", "Triangles", "Triangular lattice", "MESH_UVSPHERE", 7),
    ("crosshatch", "Crosshatch", "Two-direction hatch", "MESH_GRID", 8),
    ("3dhoneycomb", "3D Honeycomb", "Thick 3D honeycomb", "MESH_TORUS", 9),
]


SUPPORT_MODES = [
    ("auto", "Preset", "Keep the Bambu preset's own support settings"),
    ("none", "None", "No support"),
    ("tree", "Tree (auto)", "Organic tree support where needed"),
    ("normal", "Normal (auto)", "Classic support where needed"),
]


SUPPORT_COLOR = (0.55, 0.85, 0.35)


FILAMENT_COLOR = (0.82, 0.83, 0.84)


_LIGHT = np.array([-0.35, -0.25, 0.90], dtype=np.float64)


_LIGHT /= np.linalg.norm(_LIGHT)


CONFIG = {
    "exe": None,          # explicit override
    "machine": None,      # explicit preset name override
    "process": None,
    "filament": None,
    "keep_files": False,  # keep the temp STL/G-code after Clear
}


STATE = {
    "phase": "idle",          # idle | slicing | parsing | building | ready | error
    "generation": 0,
    "thread": None,
    "parsed": None,
    "batches": [],
    "draw_handle": None,
    "label_handle": None,
    "layer_count": 0,
    "built": 0,
    "build_total": 0,
    "build_parsed": None,
    "stage_batches": [],
    "building_new": False,
    "queue": [],
    "current": None,
    "active": None,
    "pending": None,
    "target_xy": (0.0, 0.0),
    "repair_confirmed": False,
    "repaired_open_edges": 0,
    "error": None,
    "traceback": None,
    "report": [],
    "timings": {},
    "tmpdir": None,
    "cfg": None,
    "limits": None,
    "extras": None,
    "build_start": None,
    "color_mode": "filament",
    "sides": 6,
    "params": None,
    "dirty": False,
    "filament_rgb": FILAMENT_COLOR,
    "support_rgb": SUPPORT_COLOR,
    "expanded": set(),
    "defects": {},
    "rebuild_queue": [],
    "restyle_target": None,
    "restyle_timer": False,
    "_slider_for": None,
    "edit_target": None,
}


STATE_LOCK = threading.Lock()


class SlicePreviewError(RuntimeError):
    pass


def _log(msg):
    line = "[SlicePreview] %s" % msg
    print(line)
    STATE["report"].append(line)


def _fmt_ms(sec):
    if sec is None:
        return "-"
    return "%.0f ms" % (sec * 1000.0)


def mm_per_bu(scene=None):
    """Millimetres per Blender unit, from the scene unit settings."""
    scene = scene or bpy.context.scene
    scale = scene.unit_settings.scale_length or 1.0
    return float(scale) * 1000.0
