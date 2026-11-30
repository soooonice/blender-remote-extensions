# SPDX-License-Identifier: GPL-3.0-or-later
from .common import BAMBU_EXE_HINTS
from .common import CLI_TIMEOUT
from .common import CONFIG
from .common import PRESET_FALLBACK
from .common import STATE
from .common import SlicePreviewError
from .common import _log
import json
import os
import re
import shutil
import subprocess
import time


def _file_version(path):
    """Windows file version of an exe via the version resource (ctypes)."""
    try:
        import ctypes
        from ctypes import wintypes

        size = ctypes.windll.version.GetFileVersionInfoSizeW(path, None)
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        if not ctypes.windll.version.GetFileVersionInfoW(path, 0, size, buf):
            return None
        ptr = ctypes.c_void_p()
        length = wintypes.UINT()
        if not ctypes.windll.version.VerQueryValueW(
                buf, "\\", ctypes.byref(ptr), ctypes.byref(length)):
            return None

        class VS_FIXEDFILEINFO(ctypes.Structure):
            _fields_ = [
                ("dwSignature", wintypes.DWORD),
                ("dwStrucVersion", wintypes.DWORD),
                ("dwFileVersionMS", wintypes.DWORD),
                ("dwFileVersionLS", wintypes.DWORD),
                ("dwProductVersionMS", wintypes.DWORD),
                ("dwProductVersionLS", wintypes.DWORD),
            ]

        info = ctypes.cast(ptr, ctypes.POINTER(VS_FIXEDFILEINFO)).contents
        ms, ls = info.dwFileVersionMS, info.dwFileVersionLS
        return "%d.%02d.%02d.%d" % (
            ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF)
    except Exception:
        return None


def find_bambu_exe():
    """Locate bambu-studio.exe (env override, CONFIG, known paths, PATH)."""
    cand = CONFIG.get("exe") or os.environ.get("BAMBU_STUDIO_EXE")
    if cand and os.path.isfile(cand):
        return cand
    for p in BAMBU_EXE_HINTS:
        if os.path.isfile(p):
            return p
    found = shutil.which("bambu-studio") or shutil.which("BambuStudio")
    if found:
        return found
    for root in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                 os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                 r"D:\software"):
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            if dirpath.count(os.sep) - root.count(os.sep) > 2:
                dirnames[:] = []
                continue
            if "bambu-studio.exe" in [f.lower() for f in filenames]:
                return os.path.join(dirpath, "bambu-studio.exe")
    raise SlicePreviewError(
        "bambu-studio.exe not found. Set CONFIG['exe'] or the BAMBU_STUDIO_EXE "
        "environment variable.")


def _profiles_root(exe):
    return os.path.join(os.path.dirname(exe), "resources", "profiles")


def read_bambu_presets():
    """Last used machine/process/filament presets, from BambuStudio.conf."""
    conf = os.path.join(os.environ.get("APPDATA", ""), "BambuStudio",
                        "BambuStudio.conf")
    presets = dict(PRESET_FALLBACK)
    source = "built-in fallback"
    try:
        with open(conf, "r", encoding="utf-8", errors="replace") as fh:
            raw = fh.read()
        i = raw.find('"presets"')
        if i >= 0:
            block = raw[i:i + 6000]
            m = re.search(r'"machine"\s*:\s*"([^"]+)"', block)
            if m:
                presets["machine"] = m.group(1)
            m = re.search(r'"process"\s*:\s*"([^"]+)"', block)
            if m:
                presets["process"] = m.group(1)
            m = re.search(r'"filaments"\s*:\s*\[\s*"([^"]+)"', block)
            if m:
                presets["filament"] = m.group(1)
            source = conf
    except Exception:
        pass
    return presets, source


def resolve_preset_file(exe, kind, name):
    """Find the .json profile for a preset name (user presets first)."""
    filename = name if name.lower().endswith(".json") else name + ".json"
    user_root = os.path.join(os.environ.get("APPDATA", ""), "BambuStudio", "user")
    if os.path.isdir(user_root):
        for entry in os.listdir(user_root):
            p = os.path.join(user_root, entry, kind, filename)
            if os.path.isfile(p):
                return p
    root = _profiles_root(exe)
    p = os.path.join(root, "BBL", kind, filename)
    if os.path.isfile(p):
        return p
    if os.path.isdir(root):
        for vendor in os.listdir(root):
            p = os.path.join(root, vendor, kind, filename)
            if os.path.isfile(p):
                return p
    raise SlicePreviewError("preset file not found: %s/%s" % (kind, filename))


def _machine_chain(machine_json, max_depth=6):
    """Load a machine profile and everything it inherits from."""
    chain = []
    cur = machine_json
    for _ in range(max_depth):
        try:
            with open(cur, "r", encoding="utf-8", errors="replace") as fh:
                data = json.load(fh)
        except Exception:
            break
        chain.append(data)
        nxt = data.get("inherits")
        if not nxt:
            break
        cur = os.path.join(os.path.dirname(machine_json), nxt + ".json")
    return chain


def read_machine_limits(machine_json):
    """Printable area (xmin, ymin, xmax, ymax) and height, from the profile chain."""
    area = None
    height = None
    for data in _machine_chain(machine_json):
        if area is None and data.get("printable_area"):
            xs, ys = [], []
            for item in data["printable_area"]:
                try:
                    sx, sy = str(item).lower().split("x")
                    xs.append(float(sx))
                    ys.append(float(sy))
                except Exception:
                    pass
            if len(xs) >= 3:
                area = (min(xs), min(ys), max(xs), max(ys))
        if height is None and data.get("printable_height"):
            try:
                height = float(data["printable_height"])
            except Exception:
                pass
    return {"area": area, "height": height}


def check_model_fit(dims_mm, limits, mm_per_bu_):
    """Return an actionable error string when the export cannot fit the plate."""
    area = limits.get("area")
    height = limits.get("height")
    if not area or not height:
        return None
    size_x = area[2] - area[0]
    size_y = area[3] - area[1]
    over = []
    if dims_mm[0] > size_x + 0.01:
        over.append("X %.1f > %.0f" % (dims_mm[0], size_x))
    if dims_mm[1] > size_y + 0.01:
        over.append("Y %.1f > %.0f" % (dims_mm[1], size_y))
    if dims_mm[2] > height + 0.01:
        over.append("Z %.1f > %.0f" % (dims_mm[2], height))
    if not over:
        return None
    return (
        "model is %.1f x %.1f x %.1f mm, the plate only holds %.0f x %.0f x %.0f mm "
        "(%s). Scene unit conversion is 1 BU = %.3f mm right now. If the part should "
        "be smaller, set Scene > Units > Scale Length so 1 BU is your modelling unit "
        "(0.001 when you model in mm)." % (
            dims_mm[0], dims_mm[1], dims_mm[2], size_x, size_y, height,
            ", ".join(over), mm_per_bu_))


def resolve_config():
    """Resolve exe + the three preset JSONs; records what was actually chosen."""
    exe = find_bambu_exe()
    presets, source = read_bambu_presets()
    machine = CONFIG.get("machine") or presets["machine"]
    process = CONFIG.get("process") or presets["process"]
    filament = CONFIG.get("filament") or presets["filament"]
    cfg = {
        "exe": exe,
        "version": _file_version(exe),
        "machine": machine,
        "process": process,
        "filament": filament,
        "preset_source": source,
        "machine_json": resolve_preset_file(exe, "machine", machine),
        "process_json": resolve_preset_file(exe, "process", process),
        "filament_json": resolve_preset_file(exe, "filament", filament),
    }
    return cfg


_NOZZLE_RE = re.compile(r"\s+\d+(?:\.\d+)?\s*nozzle$", re.IGNORECASE)


def flatten_preset(path, limit=8):
    """Merge a Bambu preset with its whole ``inherits`` chain.

    The CLI only resolves ``inherits`` for files that sit inside its own preset
    folders, so anything written to a temp dir has to be flattened first.
    Child values win; the ``inherits`` key itself is dropped.
    """
    merged = {}
    cur = path
    for _ in range(limit):
        try:
            with open(cur, "r", encoding="utf-8", errors="replace") as fh:
                data = json.load(fh)
        except Exception:
            break
        for key, value in data.items():
            merged.setdefault(key, value)
        nxt = data.get("inherits")
        if not nxt:
            break
        cur = os.path.join(os.path.dirname(cur), nxt + ".json")
        if not os.path.isfile(cur):
            break
    merged.pop("inherits", None)
    return merged


def preset_nozzle(machine_json):
    """Nozzle diameter of a machine preset (first element of the chain value)."""
    for data in _machine_chain(machine_json):
        val = data.get("nozzle_diameter")
        if val:
            if isinstance(val, (list, tuple)):
                try:
                    return float(val[0])
                except Exception:
                    continue
            try:
                return float(val)
            except Exception:
                continue
    return 0.4


def available_nozzles(machine_name):
    """Nozzle sizes that have a machine preset for this printer."""
    model = _NOZZLE_RE.sub("", machine_name)
    found = []
    try:
        base = os.path.join(_profiles_root(find_bambu_exe()), "BBL", "machine")
    except Exception:
        return [0.4]
    if not os.path.isdir(base):
        return [0.4]
    for name in os.listdir(base):
        if not name.endswith(".json"):
            continue
        stem = name[:-5]
        if _NOZZLE_RE.sub("", stem) != model:
            continue
        m = re.search(r"(\d+(?:\.\d+)?)\s*nozzle$", stem, re.IGNORECASE)
        if m:
            try:
                found.append(float(m.group(1)))
            except Exception:
                pass
    return sorted(set(found)) or [0.4]


def available_printers():
    """Printer models that have machine presets (and a 0.4 mm one) installed."""
    try:
        base = os.path.join(_profiles_root(find_bambu_exe()), "BBL", "machine")
    except Exception:
        return []
    if not os.path.isdir(base):
        return []
    models = []
    for name in os.listdir(base):
        if not name.endswith(".json"):
            continue
        m = re.match(r"(.+?)\s+\d+(?:\.\d+)?\s*nozzle$", name[:-5], re.IGNORECASE)
        if not m:
            continue
        model = m.group(1)
        if model in models:
            continue
        if os.path.isfile(os.path.join(base, "%s 0.4 nozzle.json" % model)):
            models.append(model)
    return sorted(models)


def process_tag_for(exe, model):
    """The ``@BBL P2S`` style tag used by this printer's process presets."""
    root = os.path.join(_profiles_root(exe), "BBL", "process")
    short = model.replace("Bambu Lab ", "").strip()
    if not os.path.isdir(root):
        return None
    for name in os.listdir(root):
        if "@" not in name:
            continue
        tag = _NOZZLE_RE.sub("", name.split("@", 1)[1][:-5]).strip()
        if tag.endswith(short):
            return tag
    return None


def config_for_printer(cfg, model, nozzle):
    """Point cfg at ``model`` + ``nozzle`` machine/process presets."""
    out = dict(cfg)
    if not model:
        return out
    nozzle = float(nozzle)
    d_str = "%g" % round(nozzle, 2)
    machine_name = "%s %s nozzle" % (model, d_str)
    path = os.path.join(_profiles_root(cfg["exe"]), "BBL", "machine",
                        machine_name + ".json")
    if not os.path.isfile(path):
        # this printer has no such nozzle: fall back to 0.4
        nozzle = 0.4
        d_str = "0.4"
        machine_name = "%s 0.4 nozzle" % model
        path = os.path.join(_profiles_root(cfg["exe"]), "BBL", "machine",
                            machine_name + ".json")
    if os.path.isfile(path):
        out["machine_json"] = path
        out["machine"] = machine_name

    tag = process_tag_for(cfg["exe"], model)
    if not tag:
        return out
    prefix = {0.2: "0.10mm", 0.4: "0.20mm", 0.6: "0.30mm", 0.8: "0.40mm"}.get(
        round(nozzle, 1), "0.20mm")
    suffix = "" if abs(nozzle - 0.4) < 1e-6 else " %s nozzle" % d_str
    root = os.path.join(_profiles_root(cfg["exe"]), "BBL", "process")
    for cand in ("%s Standard @%s%s" % (prefix, tag, suffix),
                 "0.20mm Standard @%s%s" % (tag, suffix)):
        p = os.path.join(root, cand + ".json")
        if os.path.isfile(p):
            out["process"] = cand
            out["process_json"] = p
            break
    return out


def config_for_nozzle(cfg, nozzle):
    """Return a cfg whose machine/process presets match ``nozzle``."""
    out = dict(cfg)
    nozzle = float(nozzle)
    if abs(nozzle - preset_nozzle(cfg["machine_json"])) < 1e-6:
        return out                      # already on that nozzle: keep presets

    d_str = ("%g" % round(nozzle, 2))
    model = _NOZZLE_RE.sub("", cfg["machine"])
    machine_name = "%s %s nozzle" % (model, d_str)
    try:
        out["machine_json"] = resolve_preset_file(cfg["exe"], "machine", machine_name)
        out["machine"] = machine_name
    except SlicePreviewError:
        pass  # keep the original preset

    tag = cfg["process"].split("@", 1)[-1] if "@" in cfg["process"] else ""
    base_tag = _NOZZLE_RE.sub("", tag).strip()
    suffix = "" if abs(nozzle - 0.4) < 1e-6 else " %s nozzle" % d_str
    # the standard layer height that ships with each nozzle
    prefix = {0.2: "0.10mm", 0.4: "0.20mm", 0.6: "0.30mm", 0.8: "0.40mm"}.get(
        round(nozzle, 1), "0.20mm")
    candidates = [
        "%s Standard @%s%s" % (prefix, base_tag, suffix),
        "0.20mm Standard @%s%s" % (base_tag, suffix),
    ]
    root = os.path.join(_profiles_root(cfg["exe"]), "BBL", "process")
    for name in candidates:
        path = os.path.join(root, name + ".json")
        if os.path.isfile(path):
            out["process"] = name
            out["process_json"] = path
            break
    return out


def _hex_to_rgb(text, default=(1.0, 1.0, 1.0)):
    try:
        t = str(text).strip().lstrip("#")
        if len(t) == 6:
            return tuple(int(t[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    except Exception:
        pass
    return default


def _rgb_to_hex(rgb):
    return "#%02X%02X%02X" % tuple(
        max(0, min(255, int(round(c * 255)))) for c in rgb[:3])


PROJECT_KEYS = {
    "support_threshold_angle", "support_top_z_distance",
    "support_bottom_z_distance", "support_object_xy_distance",
    "support_interface_spacing", "support_base_pattern_spacing",
    "support_remove_small_overhang", "support_critical_regions_only",
    "support_on_build_plate_only", "support_expansion",
    "support_interface_top_layers", "support_interface_bottom_layers",
    "tree_support_branch_distance", "tree_support_branch_diameter",
    "tree_support_branch_angle", "tree_support_wall_count",
}


def read_project_settings(path):
    """Process settings embedded in a Bambu project (.3mf).

    Bambu stores the settings actually used by the GUI in
    Metadata/project_settings.config, which can differ from the system preset
    (denser support interface, contact distance 0, ...).
    """
    if not path or not os.path.isfile(path):
        return {}
    try:
        import zipfile
        with zipfile.ZipFile(path) as zf:
            names = [n for n in zf.namelist()
                     if n.replace("\\", "/").endswith(
                         "Metadata/project_settings.config")]
            if not names:
                return {}
            raw = zf.read(names[0]).decode("utf-8", "replace")
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        _log("project settings not readable: %s" % exc)
        return {}


def preset_defaults(cfg, project=None):
    """The handful of values the panel shows, read from the current presets."""
    proc = flatten_preset(cfg["process_json"])
    proc.update(project or {})
    fil = flatten_preset(cfg["filament_json"])

    def _first(value, default):
        if isinstance(value, (list, tuple)):
            value = value[0] if value else None
        return value if value not in (None, "") else default

    density = str(_first(proc.get("sparse_infill_density"), "20%")).strip("%")
    color = _first(fil.get("filament_color"), "#FFFFFF")
    enabled = str(_first(proc.get("enable_support"), "0")).lower() in ("1", "true")
    if not enabled:
        support = "none"
    elif "tree" in str(proc.get("support_type", "")).lower():
        support = "tree"
    else:
        support = "normal"
    return {
        "nozzle": preset_nozzle(cfg["machine_json"]),
        "layer_height": float(_first(proc.get("layer_height"), 0.2)),
        "walls": int(float(_first(proc.get("wall_loops"), 2))),
        "support_angle": int(float(_first(proc.get("support_threshold_angle"), 30))),
        "support_iface": float(_first(proc.get("support_interface_spacing"), 0.5)),
        "support_small": bool(int(float(_first(
            proc.get("support_remove_small_overhang"), 0)))),
        "support_branch": float(_first(
            proc.get("tree_support_branch_distance"), 5.0)),
        "support_top_z": float(_first(proc.get("support_top_z_distance"), 0.2)),
        "support_xy": float(_first(proc.get("support_object_xy_distance"), 0.35)),
        "infill_density": int(float(density or 20)),
        "infill_pattern": str(_first(proc.get("sparse_infill_pattern"), "grid")),
        "support": support,
        "color": _hex_to_rgb(color),
    }


def build_slice_files(cfg, params, tmpdir):
    """Write flattened machine/process/filament JSONs with the panel overrides."""
    machine = flatten_preset(cfg["machine_json"])
    proc = flatten_preset(cfg["process_json"])
    proc["layer_height"] = "%.3f" % float(params["layer_height"])
    proc["wall_loops"] = str(max(1, int(params.get("walls", 2))))

    project = read_project_settings(STATE.get("project"))
    for key, value in project.items():
        if key in PROJECT_KEYS or key.startswith(("support_", "tree_support_")) or key == "enable_support":
            if isinstance(value, (str, int, float)):
                proc[key] = value
    d = preset_defaults(cfg, project)
    support = params.get("support", "auto")
    if support == "none":
        proc["enable_support"] = "0"
    elif support in {"tree", "normal"}:
        proc["enable_support"] = "1"
        if support not in str(proc.get("support_type", "")):
            proc["support_type"] = support + "(auto)"
    for key, panel, factory in (
            ("support_interface_spacing", params.get("support_iface"),
             d.get("support_iface")),
            ("tree_support_branch_distance", params.get("support_branch"),
             d.get("support_branch")),
            ("support_threshold_angle", params.get("support_angle"),
             d.get("support_angle")),
            ("support_top_z_distance", params.get("support_top_z"),
             d.get("support_top_z")),
            ("support_object_xy_distance", params.get("support_xy"),
             d.get("support_xy"))):
        if panel is None or factory is None:
            continue
        if abs(float(panel) - float(factory)) > 1e-6:
            proc[key] = ("%d" % int(panel) if key.endswith("angle")
                         else "%.2f" % float(panel))
    proc["sparse_infill_density"] = "%d%%" % int(params["infill_density"])
    proc["sparse_infill_pattern"] = str(params["infill_pattern"])
    fil = flatten_preset(cfg["filament_json"])
    fil["filament_color"] = [_rgb_to_hex(params.get("color", (1, 1, 1)))]

    if params.get("support_small") is not None:
        proc["support_remove_small_overhang"] = "1" if params["support_small"] else "0"

    proc_path = os.path.join(tmpdir, "process_override.json")
    fil_path = os.path.join(tmpdir, "filament_override.json")
    mach_path = os.path.join(tmpdir, "machine_override.json")
    for path, data in ((proc_path, proc), (fil_path, fil), (mach_path, machine)):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)

    out = dict(cfg)
    out["machine_json"] = mach_path
    out["process_json"] = proc_path
    out["filament_json"] = fil_path

    return out


_TIME_RE = re.compile(r";\s*(?:model printing time|total estimated time):\s*([0-9dhms ]+)")


_LEN_RE = re.compile(r";\s*total filament length \[mm\]\s*:\s*([0-9.]+)")


_WGT_RE = re.compile(r";\s*total filament weight \[g\]\s*:\s*([0-9.]+)")


def read_estimates(gcode_path):
    """Print time / filament use from the G-code header."""
    est = {"time": None, "length_mm": None, "weight_g": None}
    try:
        with open(gcode_path, "r", encoding="utf-8", errors="replace") as fh:
            for _ in range(512):
                line = fh.readline()
                if not line or line.startswith("; CONFIG_BLOCK"):
                    break
                for label, duration in re.findall(r"(model printing time|total estimated time):\s*([0-9dhms ]+)", line, re.I):
                    est["model_time" if label.lower().startswith("model") else "total_time"] = duration.strip()
                est["time"] = est.get("total_time") or est.get("model_time")
                m = _LEN_RE.search(line)
                if m:
                    est["length_mm"] = float(m.group(1))
                m = _WGT_RE.search(line)
                if m:
                    est["weight_g"] = float(m.group(1))
    except Exception:
        pass
    return est


def _heal_mesh(me):
    """Merge doubles, fill boundary holes and fix normals on a mesh copy."""
    import bmesh
    bm = bmesh.new()
    bm.from_mesh(me)
    try:
        bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=1e-6)
        bmesh.ops.holes_fill(bm, edges=list(bm.edges), sides=0)
        bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    except Exception:
        pass
    bm.to_mesh(me)
    bm.free()


def run_bambu_cli(cfg, stl_path, outdir, timeout=CLI_TIMEOUT, context=""):
    """Slice in a child process. Returns result metadata (also raises on failure).

    ``--arrange 0`` keeps the model exactly where export_stl_mm() put it: the
    default arrange moves (and sometimes rotates) the part, which would make the
    preview alignment impossible.  The model is already centred on the plate.
    """
    os.makedirs(outdir, exist_ok=True)
    settings = "%s;%s" % (cfg["machine_json"], cfg["process_json"])
    argv = [
        cfg["exe"],
        "--slice", "0",
        "--outputdir", outdir,
        "--load-settings", settings,
        "--load-filaments", cfg["filament_json"],
        "--no-check",
        "--arrange", "0",
        stl_path,
    ]
    t0 = time.perf_counter()
    creationflags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, errors="replace",
            timeout=timeout, creationflags=creationflags)
        rc, out, err = proc.returncode, proc.stdout, proc.stderr
        timed_out = False
    except subprocess.TimeoutExpired as exc:
        rc, out, err, timed_out = -1, exc.stdout or "", exc.stderr or "", True
    elapsed = time.perf_counter() - t0

    gcodes = []
    if os.path.isdir(outdir):
        gcodes = sorted(
            os.path.join(outdir, f) for f in os.listdir(outdir)
            if f.lower().endswith(".gcode"))
    meta = {
        "argv": argv,
        "return_code": rc,
        "elapsed_s": elapsed,
        "timed_out": timed_out,
        "stdout": (out or "")[-1500:],
        "stderr": (err or "")[-1500:],
        "gcode": gcodes[0] if gcodes else None,
        "result_json": os.path.join(outdir, "result.json"),
    }

    if timed_out:
        raise SlicePreviewError(
            "Bambu Studio CLI timed out after %.0fs%s" % (timeout, context))
    if rc != 0 or not gcodes:
        detail = ""
        rj = meta["result_json"]
        if os.path.isfile(rj):
            try:
                with open(rj, "r", encoding="utf-8", errors="replace") as fh:
                    data = json.load(fh)
                detail = " | %s" % data.get("error_string", "")
            except Exception:
                pass
        hint = ""
        low = detail.lower()
        if "plate is empty" in low or "no object fully inside" in low:
            hint = (" | the slicer dropped the model: it is usually bigger than the "
                    "printable area or has no printable volume")
        raise SlicePreviewError(
            "Bambu Studio CLI produced no G-code (exit %s)%s%s%s"
            % (rc, detail, hint, context))

    # authoritative version of the binary that actually sliced, from the header
    try:
        with open(meta["gcode"], "r", encoding="utf-8", errors="replace") as fh:
            for _ in range(40):
                line = fh.readline()
                if not line:
                    break
                m = re.match(r";\s*BambuStudio\s+([0-9][0-9A-Za-z.\-]*)", line)
                if m:
                    meta["gcode_version"] = m.group(1)
                    break
    except Exception:
        pass

    if os.path.isfile(meta["result_json"]):
        try:
            with open(meta["result_json"], "r", encoding="utf-8",
                      errors="replace") as fh:
                rj = json.load(fh)
            meta["result"] = rj
            if rj.get("return_code") not in (0, None):
                raise SlicePreviewError(
                    "Bambu Studio reported failure: %s%s"
                    % (rj.get("error_string", "unknown"), context))
            plates = rj.get("sliced_plates") or []
            if plates and plates[0].get("objects"):
                meta["placed_bbox"] = plates[0]["objects"][0].get("bbox")
                meta["layer_height"] = rj.get("layer_height")
        except SlicePreviewError:
            raise
        except Exception:
            pass

    return meta
