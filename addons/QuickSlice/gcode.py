# SPDX-License-Identifier: GPL-3.0-or-later
import math
import re
import time


_PARAM_RE = re.compile(r"([A-Z])(-?\d*\.?\d+(?:[eE][-+]?\d+)?)")


def _num(tokens, key, default=None):
    v = tokens.get(key)
    return float(v) if v is not None else default


def _arc_points(x0, y0, x1, y1, cx, cy, clockwise, chord=0.05):
    """Linearise a G2/G3 arc into (px, py) points, excluding the start point."""
    r = math.hypot(x0 - cx, y0 - cy)
    if r < 1e-9:
        return [(x1, y1)]
    a0 = math.atan2(y0 - cy, x0 - cx)
    a1 = math.atan2(y1 - cy, x1 - cx)
    if clockwise:
        while a1 >= a0:
            a1 -= 2.0 * math.pi
    else:
        while a1 <= a0:
            a1 += 2.0 * math.pi
    sweep = a1 - a0
    # chord tolerance -> angular step
    if r <= chord:
        step = math.pi / 8.0
    else:
        step = 2.0 * math.acos(max(-1.0, min(1.0, 1.0 - chord / r)))
    step = max(step, math.radians(0.5))
    n = max(1, int(abs(sweep) / step + 0.5))
    pts = []
    for i in range(1, n + 1):
        a = a0 + sweep * (i / float(n))
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    pts[-1] = (x1, y1)
    return pts


def parse_gcode(gcode_path, offset_mm, mm_per_bu_, world_zmin_mm,
                max_layers=None):
    """Parse Bambu/Orca G-code into per-layer world-space segments.

    Geometry is returned in Blender units, already translated by the inverse of
    the CLI's plate offset (offset_mm = placed_min - exported_min).
    """
    t0 = time.perf_counter()
    s = float(mm_per_bu_)
    dx, dy, dz = (float(offset_mm[0]), float(offset_mm[1]),
                  float(offset_mm[2]) if len(offset_mm) > 2 else 0.0)
    zoff = float(world_zmin_mm)

    layers = []          # [{"z_mm", "lh", "seg": [(x0,y0,x1,y1,w,feat)]}]
    layer = None
    features = []        # ordered feature names
    feat_index = {}

    cur_x = cur_y = cur_z = 0.0
    abs_xyz = True
    rel_e = True
    retract_debt = 0.0
    e_state = 0.0
    feature = "Custom"

    width = 0.4
    layer_h = 0.2
    total_lines = 0
    arc_count = 0
    cmd_counts = {}

    def feature_id(name):
        if name not in feat_index:
            feat_index[name] = len(features)
            features.append(name)
        return feat_index[name]

    usage = {}

    # start-up purge / machine start-stop moves consume filament but are not
    # part of the model, so they must not be drawn as toolpaths
    # bed-adhesion helpers, purge blocks and machine start/stop moves are not
    # part of the model: they are counted in the usage stats, never drawn
    no_draw = {"flush", "custom", "skirt", "brim", "prime tower", "wipe tower"}

    def emit(x0, y0, x1, y1, w, fid, de=0.0):
        if de:
            usage[fid] = usage.get(fid, 0.0) + de
        name = features[fid].lower() if 0 <= fid < len(features) else ""
        if name in no_draw:
            return
        layer["seg"].append((
            (x0 - dx) / s, (y0 - dy) / s,
            (x1 - dx) / s, (y1 - dy) / s,
            w / s, fid))

    with open(gcode_path, "r", encoding="utf-8", errors="replace",
              newline="") as fh:
        for raw in fh:
            total_lines += 1
            line = raw.strip()
            if not line:
                continue
            if line[0] == ";":
                if line.startswith("; CHANGE_LAYER") or line.startswith(";CHANGE_LAYER"):
                    if max_layers is not None and len(layers) >= max_layers:
                        break
                    layer = {"z_mm": cur_z, "lh": None, "seg": []}
                    layers.append(layer)
                elif line.startswith("; Z_HEIGHT:"):
                    z = _num({"Z": line.split(":", 1)[1].strip()}, "Z")
                    if z is not None:
                        cur_z = z
                        if layer is not None:
                            layer["z_mm"] = z
                elif line.startswith("; LAYER_HEIGHT:"):
                    h = _num({"H": line.split(":", 1)[1].strip()}, "H")
                    # only the marker right after CHANGE_LAYER is the layer height;
                    # Bridges emit their own ; LAYER_HEIGHT (e.g. 0.4) that must not
                    # overwrite the layer's real height.
                    if h is not None and layer is not None and layer["lh"] is None:
                        layer["lh"] = h
                        layer_h = h
                elif line.startswith("; FEATURE:"):
                    feature = line.split(":", 1)[1].strip()
                    feature_id(feature)
                elif line.startswith("; LINE_WIDTH:"):
                    w = _num({"W": line.split(":", 1)[1].strip()}, "W")
                    if w and w > 0:
                        width = w
                continue

            head = line.split(None, 1)[0].upper()
            cmd_counts[head] = cmd_counts.get(head, 0) + 1

            if head == "G90":
                abs_xyz = True
                continue
            if head == "G91":
                abs_xyz = False
                continue
            if head == "M82":
                rel_e = False
                continue
            if head == "M83":
                rel_e = True
                continue
            if head == "G92":
                toks = dict(_PARAM_RE.findall(line[3:]))
                if "E" in toks:
                    e_state = float(toks["E"])
                if "Z" in toks:
                    cur_z = float(toks["Z"])
                continue
            if head not in ("G0", "G1", "G2", "G3"):
                continue

            toks = dict(_PARAM_RE.findall(line[len(head):]))
            nx = _num(toks, "X", 0.0)
            ny = _num(toks, "Y", 0.0)
            nz = _num(toks, "Z", 0.0)
            if abs_xyz:
                tx = nx if "X" in toks else cur_x
                ty = ny if "Y" in toks else cur_y
                tz = nz if "Z" in toks else cur_z
            else:
                tx = cur_x + (nx if "X" in toks else 0.0)
                ty = cur_y + (ny if "Y" in toks else 0.0)
                tz = cur_z + (nz if "Z" in toks else 0.0)

            de = 0.0
            has_e = "E" in toks
            if has_e:
                ev = float(toks["E"])
                if rel_e:
                    de = ev
                    e_state += ev
                else:
                    de = ev - e_state
                    e_state = ev

            if de < 0:
                retract_debt -= de
            elif de > 0 and retract_debt:
                recovered = min(de, retract_debt)
                de -= recovered
                retract_debt -= recovered

            if head in ("G0", "G1"):
                if layer is not None and de > 1e-9:
                    if (abs(tx - cur_x) > 1e-9 or abs(ty - cur_y) > 1e-9):
                        emit(cur_x, cur_y, tx, ty, width,
                             feature_id(feature), de)
                    else:
                        # in-place extrusion: purges and flush volumes have no
                        # XY move, but they still consume filament
                        fid = feature_id(feature)
                        usage[fid] = usage.get(fid, 0.0) + de
            else:  # G2 / G3 arc
                arc_count += 1
                if layer is not None and de > 1e-9:
                    cx = cur_x + _num(toks, "I", 0.0)
                    cy = cur_y + _num(toks, "J", 0.0)
                    pts = _arc_points(cur_x, cur_y, tx, ty, cx, cy,
                                      head == "G2")
                    px, py = cur_x, cur_y
                    share = de / max(1, len(pts))
                    for qx, qy in pts:
                        emit(px, py, qx, qy, width, feature_id(feature), share)
                        px, py = qx, qy

            cur_x, cur_y, cur_z = tx, ty, tz

    layers = [ly for ly in layers if ly["seg"]]
    for ly in layers:
        if ly["lh"] is None:
            ly["lh"] = 0.2
    seg_total = sum(len(ly["seg"]) for ly in layers)

    widths = {}
    for ly in layers:
        for seg in ly["seg"]:
            wmm = round(seg[4] * s, 3)
            widths[wmm] = widths.get(wmm, 0) + 1

    parsed = {
        "layers": layers,
        "features": features,
        "segments": seg_total,
        "line_count": total_lines,
        "arc_moves": arc_count,
        "layer_count": len(layers),
        "offset_mm": (dx, dy, dz),
        "z_offset_mm": zoff,
        "modes": {
            "xyz": "G90 absolute" if abs_xyz else "G91 relative",
            "extrusion": "M83 relative" if rel_e else "M82 absolute",
        },
        "widths_mm": dict(sorted(widths.items())),
        "layer_heights_mm": sorted({round(ly["lh"], 3) for ly in layers}),
        "usage_mm": {features[k]: round(v, 3) for k, v in usage.items()
                     if k < len(features)},
        "parse_s": time.perf_counter() - t0,
    }
    return parsed
