#!/usr/bin/env python3
"""schcorpus.py -- measure how PROFESSIONALS draw the parts around an IC.

The owner, 2026-11-29: "download some open-source schematics that have been properly
designed by professionals ... understand how the schematics were made and how components
were placed." Every neatness rule this repo has was a guess until it was measured; the two
that were measured (LONG-WIRE 57 mm, label-vs-wire) came from ONE sheet. This reads a corpus
of KiCad sheets (`.tmp/schcorpus/<slug>/*.kicad_sch`, catalogued in `manifest.json`) and
reports, for every two-terminal part that serves an IC pin, the same quantities our solver
decides:

    role        pull (signal <-> rail), series (signal <-> signal), decap (rail <-> rail)
    link        how it reaches the pin it serves: WIRE (one wired island), LABEL (same name
                only), RAIL (decap: through the rail symbol / trunk)
    dist_mm     straight-line distance from its pin to the served IC pin
    along/across  that offset in the PIN's frame: along = out of the pin, across = sideways
    axis        PAR (the part's pin axis runs along the IC pin direction) or PERP
    bends       direction changes on the wire path from the served pin to the part
    rail_end    pull/decap only: OWN (its rail pin carries its own power symbol on a short
                stub), TRUNK (its rail pin is wired to other parts' rail pins), LABEL
    rail_dir    where that power symbol sits relative to the part's rail pin: up/down/side

and per sheet: power-symbol orientation (supply up, ground down?), wire crossings without a
junction, labels per net.

    python .claude/scripts/schcorpus.py                     # every project in the corpus
    python .claude/scripts/schcorpus.py --only rpi-cm5io    # one project
    python .claude/scripts/schcorpus.py --json out.json     # every row, for further analysis

Only reads files. The corpus is untrusted third-party data: it is parsed as s-expressions,
never executed.
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import re
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import kicaddoc as kd  # noqa: E402
from kicadsch import pin_world  # noqa: E402

REPO = HERE.parent.parent
CORPUS = REPO / ".tmp" / "schcorpus"
EPS = 0.02          # mm: two KiCad points closer than this are the same point
HOST_MIN_PINS = 5   # a part with at least this many pins is an IC / connector a satellite serves
GND_RE = re.compile(r"^(A|D|P|S|C)?GND|^VSS|^0V$|^EARTH|^CHASSIS", re.I)
# supplies drawn as LABELS (Raspberry Pi draws +5v, +3.3v as global labels, not power symbols)
RAIL_RE = re.compile(r"^[+-]\d|^\+|(^|_)V(CC|DD|EE|BUS|BAT|IN|SYS|REF|IO|CORE|DDIO|USB)|^\d+V\d*($|_)|\dV\d", re.I)


# --------------------------------------------------------------------------- parsing

def _key(x: float, y: float) -> tuple[int, int]:
    return (round(x / EPS), round(y / EPS))


def _unit_of(name: str) -> int | None:
    m = re.search(r"_(\d+)_(\d+)$", name)
    return int(m.group(1)) if m else None


def lib_pins(lsym: list, unit: int) -> list[dict]:
    """Pins of an embedded library symbol for one unit (unit 0 = shared by all units)."""
    out = []
    for p in kd.SymLib.pins(lsym):
        u = _unit_of(str(p["unit"]))
        if u in (0, unit, None):
            out.append(p)
    return out


def load_sheet(path: Path) -> dict:
    """One .kicad_sch -> parts (with world pins + outward directions), wires, labels, junctions."""
    root = kd.load(path)
    libs = {}
    ls = kd.first(root, "lib_symbols")
    for s in kd.all_(ls, "symbol") if ls else []:
        libs[str(s[1])] = s
    parts = []
    for inst in kd.all_(root, "symbol"):
        lid = kd.first(inst, "lib_name") or kd.first(inst, "lib_id")
        if lid is None:
            continue
        lsym = libs.get(str(lid[1]))
        if lsym is None:
            continue
        X, Y, rot = kd.at(inst)
        mir = kd.first(inst, "mirror")
        mirror = str(mir[1]) if mir else None
        un = kd.first(inst, "unit")
        unit = int(un[1]) if un else 1
        is_power = kd.first(lsym, "power") is not None
        ref = kd.prop(inst, "Reference") or "?"
        # a sub-sheet instance carries its real reference in (instances ... (reference ...))
        for r in kd.walk(inst, "reference"):
            ref = str(r[1])
            break
        value = kd.prop(inst, "Value") or ""
        pins = []
        for p in lib_pins(lsym, unit):
            wx, wy = pin_world(p["x"], p["y"], X, Y, rot, mirror)
            # library pin angle points from the connection point INTO the body; outward is opposite
            a = math.radians(p["rot"])
            bx, by = pin_world(p["x"] + math.cos(a), p["y"] + math.sin(a), X, Y, rot, mirror)
            ox, oy = wx - bx, wy - by
            n = math.hypot(ox, oy) or 1.0
            pins.append({"num": p["number"], "name": p["name"], "x": wx, "y": wy,
                         "dx": round(ox / n), "dy": round(oy / n), "type": p["type"]})
        # de-duplicate stacked pins (same number at the same place, e.g. alternate body styles)
        seen, uniq = set(), []
        for p in pins:
            k = (p["num"], _key(p["x"], p["y"]))
            if k not in seen:
                seen.add(k)
                uniq.append(p)
        parts.append({"ref": ref, "lib": str(kd.first(inst, "lib_id")[1]), "value": value,
                      "power": is_power, "x": X, "y": Y, "rot": rot, "mirror": mirror,
                      "pins": uniq})
    wires = []
    for w in kd.all_(root, "wire"):
        pts = kd.first(w, "pts")
        xy = [(float(q[1]), float(q[2])) for q in kd.all_(pts, "xy")]
        for a, b in zip(xy, xy[1:]):
            if _key(*a) != _key(*b):
                wires.append((a, b))
    labels = []
    for kind in ("label", "global_label", "hierarchical_label"):
        for lab in kd.all_(root, kind):
            x, y, r = kd.at(lab)
            labels.append({"name": str(lab[1]), "kind": kind, "x": x, "y": y})
    junctions = [kd.at(j)[:2] for j in kd.all_(root, "junction")]
    return {"path": str(path), "parts": parts, "wires": wires, "labels": labels,
            "junctions": junctions}


# --------------------------------------------------------------------------- connectivity

class DSU:
    def __init__(self):
        self.p = {}

    def find(self, a):
        self.p.setdefault(a, a)
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[ra] = rb


def _on_seg(pt, a, b) -> bool:
    (x, y), (x1, y1), (x2, y2) = pt, a, b
    if abs((x2 - x1) * (y - y1) - (y2 - y1) * (x - x1)) > EPS * max(1.0, math.dist(a, b)):
        return False
    return (min(x1, x2) - EPS <= x <= max(x1, x2) + EPS) and (min(y1, y2) - EPS <= y <= max(y1, y2) + EPS)


def connect(sh: dict) -> None:
    """Wire islands (geometry only) and nets (islands joined by label name / power value).
    Sets sh['island'][pin_id] and sh['net'][pin_id]; pin_id = (part index, pin index)."""
    d = DSU()
    W = sh["wires"]
    for i, (a, b) in enumerate(W):
        d.union(("w", i), ("p",) + _key(*a))
        d.union(("w", i), ("p",) + _key(*b))
    # a junction, label anchor or pin lying INSIDE a segment joins it (KiCad connects them)
    anchors = [("j", j) for j in sh["junctions"]]
    pin_pts = []
    for pi, part in enumerate(sh["parts"]):
        for qi, p in enumerate(part["pins"]):
            pin_pts.append(((pi, qi), (p["x"], p["y"])))
    lab_pts = [(li, (lab["x"], lab["y"])) for li, lab in enumerate(sh["labels"])]
    for i, (a, b) in enumerate(W):
        for _, pt in anchors:
            if _on_seg(pt, a, b):
                d.union(("w", i), ("p",) + _key(*pt))
        for pid, pt in pin_pts:
            if _on_seg(pt, a, b):
                d.union(("w", i), ("pin", pid))
        for li, pt in lab_pts:
            if _on_seg(pt, a, b):
                d.union(("w", i), ("lab", li))
    for pid, pt in pin_pts:
        d.union(("pin", pid), ("p",) + _key(*pt))
    for li, pt in lab_pts:
        d.union(("lab", li), ("p",) + _key(*pt))
    island = {pid: d.find(("pin", pid)) for pid, _ in pin_pts}
    # nets: islands joined by label names and power-symbol values
    n = DSU()
    for pid, isl in island.items():
        n.union(isl, isl)
    name_of = collections.defaultdict(set)
    for li, lab in enumerate(sh["labels"]):
        isl = d.find(("lab", li))
        n.union(isl, ("name", lab["name"]))
        name_of[isl].add(lab["name"])
    for pi, part in enumerate(sh["parts"]):
        if part["power"]:
            for qi, _ in enumerate(part["pins"]):
                isl = island[(pi, qi)]
                n.union(isl, ("name", part["value"]))
                name_of[isl].add(part["value"])
    sh["island"] = island
    sh["net"] = {pid: n.find(isl) for pid, isl in island.items()}
    names = collections.defaultdict(set)
    for isl, ns in name_of.items():
        names[n.find(isl)] |= ns
    sh["net_names"] = names
    sh["_dsu"] = d


def net_kind(sh: dict, net) -> str:
    """'gnd' / 'rail' (a power symbol sits on it) / 'sig'."""
    names = sh["net_names"].get(net, set())
    has_power = any(sh["net"][(pi, qi)] == net
                    for pi, part in enumerate(sh["parts"]) if part["power"]
                    for qi, _ in enumerate(part["pins"]))
    if any(GND_RE.search(x) for x in names):
        return "gnd"
    return "rail" if has_power or any(RAIL_RE.search(x) for x in names) else "sig"


# --------------------------------------------------------------------------- geometry helpers

def wire_path_bends(sh: dict, a: tuple, b: tuple) -> int | None:
    """Fewest direction changes on a wire path between two points (BFS over segment graph)."""
    W = sh["wires"]
    nodes = collections.defaultdict(list)
    pts = {}
    for i, (p, q) in enumerate(W):
        for e in (p, q):
            pts[_key(*e)] = e
    # split segments at every point that lies on them, so T-joins become graph nodes
    keys = list(pts.items())
    for i, (p, q) in enumerate(W):
        on = sorted([e for k, e in keys if _on_seg(e, p, q)], key=lambda e: math.dist(p, e))
        for u, v in zip(on, on[1:]):
            ku, kv = _key(*u), _key(*v)
            if ku != kv:
                nodes[ku].append(kv)
                nodes[kv].append(ku)
    ka, kb = _key(*a), _key(*b)
    if ka not in nodes or kb not in nodes:
        return None
    # 0-1 BFS on (node, incoming direction)
    def dirn(u, v):
        (x1, y1), (x2, y2) = pts.get(u) or (u[0] * EPS, u[1] * EPS), pts.get(v) or (v[0] * EPS, v[1] * EPS)
        return (int(math.copysign(1, x2 - x1)) if abs(x2 - x1) > EPS else 0,
                int(math.copysign(1, y2 - y1)) if abs(y2 - y1) > EPS else 0)
    best = {}
    dq = collections.deque([(0, ka, None)])
    while dq:
        c, u, du = dq.popleft()
        if best.get((u, du), 1e9) <= c:
            continue
        best[(u, du)] = c
        if u == kb:
            return c
        for v in nodes[u]:
            dv = dirn(u, v)
            nc = c + (1 if du is not None and dv != du else 0)
            if nc == c:
                dq.appendleft((nc, v, dv))
            else:
                dq.append((nc, v, dv))
    return None


def crossings_split(sh: dict) -> tuple[int, int]:
    """(signal-over-signal, involving a rail) crossings. Professionals run signal stubs straight
    across a connector's GND trunk (Raspberry Pi CM5 IO: ~100 per sheet), so a crossing of a RAIL
    island is an idiom, while two signals crossing is the defect a reader trips over."""
    W = sh["wires"]
    d = sh["_dsu"]
    isl = [d.find(("w", i)) for i in range(len(W))]
    kind_of: dict = {}
    for pid, i in sh["island"].items():
        if i not in kind_of:
            kind_of[i] = net_kind(sh, sh["net"][pid])
    hs = [(i, s) for i, s in enumerate(W) if abs(s[0][1] - s[1][1]) < EPS]
    vs = [(i, s) for i, s in enumerate(W) if abs(s[0][0] - s[1][0]) < EPS]
    sig = rail = 0
    for i, ((x1, y), (x2, _)) in hs:
        for j, ((x, y1), (_, y2)) in vs:
            if isl[i] == isl[j]:
                continue
            if min(x1, x2) + EPS < x < max(x1, x2) - EPS and min(y1, y2) + EPS < y < max(y1, y2) - EPS:
                if kind_of.get(isl[i], "sig") == "sig" and kind_of.get(isl[j], "sig") == "sig":
                    sig += 1
                else:
                    rail += 1
    return sig, rail


# per-satellite costs, calibrated 2026-11-29 so that EVERY professional project in the corpus
# scores better than our compute sheet (see style_score / --calibrate)
C_LABEL, C_RAIL, C_PER_MM, C_PER_BEND = 30.0, 8.0, 0.3, 3.0
C_FLAG_WRONG, C_X_SIG, C_X_RAIL = 20.0, 15.0, 1.0


def sat_cost(r: dict) -> float:
    if r["link"] == "LABEL":
        return C_LABEL
    if r["link"] == "RAIL":
        return C_RAIL
    return C_PER_MM * r["dist_mm"] + C_PER_BEND * (r["bends"] or 0)


def style_score(sh: dict, rows: list[dict] | None = None) -> dict:
    """One number per sheet (lower = neater), normalised PER SATELLITE so sheets of any size
    compare: mean satellite cost + wrong-way power symbols + crossings, each per satellite."""
    rows = census(sh) if rows is None else rows
    n = max(1, len(rows))
    wrong = 0
    for part in sh["parts"]:
        if part["power"] and part["pins"]:
            by = -part["pins"][0]["dy"]
            gnd = bool(GND_RE.search(part["value"]))
            wrong += (gnd and by < 0) or (not gnd and by > 0)
    xs, xr = crossings_split(sh)
    total = (sum(sat_cost(r) for r in rows) + C_FLAG_WRONG * wrong + C_X_SIG * xs + C_X_RAIL * xr)
    return {"n_sat": len(rows), "per_sat": round(total / n, 2), "wrong_symbols": wrong,
            "x_sig": xs, "x_rail": xr}


def crossings(sh: dict) -> int:
    """Wire segments of different islands crossing in their interiors (no shared point)."""
    W = sh["wires"]
    d = sh["_dsu"]
    isl = [d.find(("w", i)) for i in range(len(W))]
    hs = [(i, s) for i, s in enumerate(W) if abs(s[0][1] - s[1][1]) < EPS]
    vs = [(i, s) for i, s in enumerate(W) if abs(s[0][0] - s[1][0]) < EPS]
    n = 0
    for i, ((x1, y), (x2, _)) in hs:
        for j, ((x, y1), (_, y2)) in vs:
            if isl[i] == isl[j]:
                continue
            if min(x1, x2) + EPS < x < max(x1, x2) - EPS and min(y1, y2) + EPS < y < max(y1, y2) - EPS:
                n += 1
    return n


# --------------------------------------------------------------------------- the census

def census(sh: dict) -> list[dict]:
    parts = sh["parts"]
    real = [i for i, p in enumerate(parts) if not p["power"]]
    hosts = {i for i in real if len(parts[i]["pins"]) >= HOST_MIN_PINS}
    by_net = collections.defaultdict(list)
    for (pi, qi), net in sh["net"].items():
        by_net[net].append((pi, qi))
    by_island = collections.defaultdict(list)
    for (pi, qi), isl in sh["island"].items():
        by_island[isl].append((pi, qi))
    kinds = {}

    def kind(net):
        if net not in kinds:
            kinds[net] = net_kind(sh, net)
        return kinds[net]

    rows = []
    for si in real:
        S = parts[si]
        if len(S["pins"]) != 2 or si in hosts:
            continue
        pa, pb = S["pins"]
        na, nb = sh["net"][(si, 0)], sh["net"][(si, 1)]
        ka, kb = kind(na), kind(nb)
        axis_v = (pb["x"] - pa["x"], pb["y"] - pa["y"])
        if ka == "sig" or kb == "sig":
            role = "series" if (ka == "sig" and kb == "sig") else "pull"
        elif "gnd" in (ka, kb) and ka != kb:
            role = "decap"
        else:
            continue
        sig_pins = [q for q, k in ((0, ka), (1, kb)) if k == "sig"] if role != "decap" else \
                   [0 if ka == "rail" else 1]
        for q in sig_pins:
            net = sh["net"][(si, q)]
            sp = S["pins"][q]
            cands = [(pi, qi) for (pi, qi) in by_net[net] if pi in hosts]
            if not cands:
                continue
            # the served host pin: a wired one if any, else the nearest
            wired = [c for c in cands if sh["island"][c] == sh["island"][(si, q)]]
            pool = wired or cands
            hp_id = min(pool, key=lambda c: math.dist((sp["x"], sp["y"]),
                                                    (parts[c[0]]["pins"][c[1]]["x"], parts[c[0]]["pins"][c[1]]["y"])))
            hp = parts[hp_id[0]]["pins"][hp_id[1]]
            vx, vy = sp["x"] - hp["x"], sp["y"] - hp["y"]
            along = vx * hp["dx"] + vy * hp["dy"]
            across = -vx * hp["dy"] + vy * hp["dx"]
            par = abs(axis_v[0] * hp["dx"] + axis_v[1] * hp["dy"]) > abs(-axis_v[0] * hp["dy"] + axis_v[1] * hp["dx"])
            if role == "decap":
                link = "WIRE" if wired else "RAIL"
            else:
                link = "WIRE" if wired else "LABEL"
            row = {"sheet": Path(sh["path"]).name, "ref": S["ref"], "value": S["value"],
                   "host": parts[hp_id[0]]["ref"], "host_pin": hp["name"] or hp["num"],
                   "role": role, "link": link,
                   "dist_mm": round(math.dist((sp["x"], sp["y"]), (hp["x"], hp["y"])), 2),
                   "along_mm": round(along, 2), "across_mm": round(across, 2),
                   "axis": "PAR" if par else "PERP",
                   "bends": wire_path_bends(sh, (hp["x"], hp["y"]), (sp["x"], sp["y"])) if wired else None}
            # the other (rail) end of a pull / decap
            if role in ("pull", "decap"):
                rq = 1 - q
                rp = S["pins"][rq]
                isl = sh["island"][(si, rq)]
                mates = [c for c in by_island[isl] if c[0] != si]
                pw = [c for c in mates if parts[c[0]]["power"]]
                others = [c for c in mates if not parts[c[0]]["power"]]
                if pw and not others:
                    row["rail_end"] = "OWN"
                elif others:
                    row["rail_end"] = "TRUNK"
                else:
                    row["rail_end"] = "LABEL"
                if pw:
                    # which way the symbol's BODY points (from its pin into the glyph)
                    spin = parts[pw[0][0]]["pins"][pw[0][1]]
                    bx, by = -spin["dx"], -spin["dy"]
                    row["rail_dir"] = "up" if by < 0 else "down" if by > 0 else "side"
                    row["stub_mm"] = round(math.dist((rp["x"], rp["y"]), (spin["x"], spin["y"])), 2)
                row["rail_kind"] = kind(sh["net"][(si, rq)])
            rows.append(row)
    return rows


def power_symbol_dirs(sh: dict) -> collections.Counter:
    """Which way each power symbol's body points from its pin: supply 'up' and ground 'down' is
    the convention. Body direction = opposite of the pin's outward direction."""
    c = collections.Counter()
    for pi, part in enumerate(sh["parts"]):
        if not part["power"] or not part["pins"]:
            continue
        p = part["pins"][0]
        bx, by = -p["dx"], -p["dy"]     # from the pin into the symbol body
        d = "up" if by < 0 else "down" if by > 0 else "side"
        k = "gnd" if GND_RE.search(part["value"]) else "supply"
        c[(k, d)] += 1
    return c


def net_naming(sh: dict) -> collections.Counter:
    """How professionals NAME a small wired net. For every net that is ONE wire island with 2-3
    part pins, no power symbol and no other island sharing its name: does it carry a label, and
    where does the label sit -- 'none', 'on-wire' (anchor on a segment carrying the net's pins),
    or 'stub' (anchor at the free end of a wire that leads nowhere else, i.e. a spur)?"""
    d = sh["_dsu"]
    W = sh["wires"]
    isl_pins = collections.defaultdict(list)
    for pid, isl in sh["island"].items():
        isl_pins[isl].append(pid)
    isl_labels = collections.defaultdict(list)
    for li, lab in enumerate(sh["labels"]):
        isl_labels[d.find(("lab", li))].append(li)
    net_islands = collections.defaultdict(set)
    for pid, net in sh["net"].items():
        net_islands[net].add(sh["island"][pid])
    # endpoint degree per point, for spotting a dangling end
    deg = collections.Counter()
    for a, b in W:
        deg[_key(*a)] += 1
        deg[_key(*b)] += 1
    pin_keys = {_key(p["x"], p["y"]) for part in sh["parts"] for p in part["pins"]}
    c = collections.Counter()
    for isl, pids in isl_pins.items():
        parts = {pi for pi, _ in pids}
        if any(sh["parts"][pi]["power"] for pi in parts):
            continue
        real = [p for p in pids if not sh["parts"][p[0]]["power"]]
        if not 2 <= len(real) <= 3 or len(parts) < 2:
            continue
        net = sh["net"][real[0]]
        if len(net_islands[net]) != 1:
            continue                      # joined to another island by name: a label link
        if not any(d.find(("w", i)) == isl for i in range(len(W))):
            continue                      # pins touching directly, no wire
        labs = isl_labels.get(isl, [])
        if not labs:
            c["none"] += 1
            continue
        lab = sh["labels"][labs[0]]
        k = _key(lab["x"], lab["y"])
        c["stub" if deg[k] == 1 and k not in pin_keys else "on-wire"] += 1
    return c


def aggregate(summaries_rows: dict) -> dict:
    """Corpus-level numbers, every PROJECT weighted equally (one big board must not drown the
    small ones): per role the wired share, wired distance, axis, bends; power-symbol direction."""
    out = {}
    for role in ("pull", "series", "decap"):
        per = []
        dists, perp, n_axis, bends, own, trunk = [], 0, 0, collections.Counter(), 0, 0
        for proj, rows in summaries_rows.items():
            rr = [r for r in rows if r["role"] == role]
            if not rr:
                continue
            per.append(sum(r["link"] == "WIRE" for r in rr) / len(rr))
            w = [r for r in rr if r["link"] == "WIRE"]
            dists += [statistics.median([r["dist_mm"] for r in w])] if w else []
            perp += sum(r["axis"] == "PERP" for r in w)
            n_axis += len(w)
            bends.update(min(r["bends"], 3) for r in w if r["bends"] is not None)
            own += sum(r.get("rail_end") == "OWN" for r in rr)
            trunk += sum(r.get("rail_end") == "TRUNK" for r in rr)
        out[role] = {"projects": len(per),
                     "wired_share_median": round(statistics.median(per), 2) if per else None,
                     "wired_share_range": (round(min(per), 2), round(max(per), 2)) if per else None,
                     "wired_dist_mm_median_of_project_medians": round(statistics.median(dists), 1) if dists else None,
                     "perp_share_of_wired": round(perp / n_axis, 2) if n_axis else None,
                     "bends_of_wired(3=3+)": dict(sorted(bends.items())),
                     "rail_own_vs_trunk": (own, trunk)}
    return out


# --------------------------------------------------------------------------- our own sheets

MM_PER_UNIT = 0.254  # EasyEDA schematic unit (10 mil)


def sheet_from_ir(sub: dict, cache: dict, name: str = "ir") -> dict:
    """Our routed IR page -> the same sheet model load_sheet() builds, so census() measures our
    drawing with exactly the ruler it uses on the professionals'. The IR is y-UP in 10-mil
    units; the model is KiCad's y-DOWN mm. Net ports become labels, net flags power symbols."""
    import schgen
    import schpreview
    schgen.configure(sub)
    parts = sub["parts"]
    placed = schpreview.synth_placed(parts, cache)
    build = schgen.build_routed_wires if sub.get("auto_route") else schgen.build_wires
    wires, ports, flags, captions = build(parts, placed, sub.get("auto_ports") or [],
                                          sub.get("auto_flags") or {})

    def P(x, y):
        return (round(x * MM_PER_UNIT, 4), round(-y * MM_PER_UNIT, 4))

    out_parts = []
    by_id = {q["id"]: q for q in placed}
    for p in parts:
        pl = by_id.get(p["id"])
        if not pl:
            continue
        names = (cache.get(p.get("lcsc")) or {}).get("pinnames") or {}
        pins = []
        for num, (x, y, ang) in pl["pins"].items():
            a = math.radians(ang)
            wx, wy = P(x, y)
            pins.append({"num": str(num), "name": names.get(str(num), ""), "x": wx, "y": wy,
                         "dx": round(math.cos(a)), "dy": -round(math.sin(a)), "type": ""})
        out_parts.append({"ref": p["id"], "lib": p.get("lcsc", ""), "value": "", "power": False,
                          "x": 0, "y": 0, "rot": p.get("rot", 0), "mirror": None, "pins": pins})
    for f in flags:
        # body direction at rot 0 (y-up): Ground hangs down, Power stands up; rot is CCW
        by = -1 if f.get("kind") == "Ground" else 1
        a = math.radians(int(f.get("rot", 0)))
        bx_up, by_up = -by * math.sin(a), by * math.cos(a)
        wx, wy = P(f["x"], f["y"])
        out_parts.append({"ref": "#FLG", "lib": "flag", "value": f["net"], "power": True,
                          "x": wx, "y": wy, "rot": 0, "mirror": None,
                          "pins": [{"num": "1", "name": "", "x": wx, "y": wy,
                                    "dx": -round(bx_up), "dy": round(by_up), "type": "power_in"}]})
    segs = []
    for w in wires:
        ln = w["line"]
        for i in range(0, len(ln) - 2, 2):
            a, b = P(ln[i], ln[i + 1]), P(ln[i + 2], ln[i + 3])
            if _key(*a) != _key(*b):
                segs.append((a, b, w["net"]))
    # EasyEDA joins a wire END landing inside a same-net wire; KiCad needs a junction there
    junctions = []
    for a, b, net in segs:
        for e in (a, b):
            if any(n2 == net and _on_seg(e, p2, q2) and _key(*e) not in (_key(*p2), _key(*q2))
                   for p2, q2, n2 in segs):
                junctions.append(e)
    # a CAPTION names a wire end just as a port does: it is how the router shows a link it
    # could not draw (a skipped MST edge gets a caption at BOTH ends). Leaving captions out made
    # such a link vanish from the census instead of counting as a label link (2026-11-29: pin 4
    # of U8 unwired to R_PORT_1 scored as clean).
    labels = [{"name": pt["net"], "kind": "label", "x": P(pt["x"], pt["y"])[0],
               "y": P(pt["x"], pt["y"])[1]} for pt in list(ports) + list(captions)]
    return {"path": name, "parts": out_parts, "wires": [(a, b) for a, b, _ in segs],
            "labels": labels, "junctions": junctions}


def measure_board(board: str) -> tuple[list[dict], dict]:
    """census() over every page of boards/<board>/ir.json; rows carry the page as 'sheet'
    and the plan block as 'block'."""
    import schpreview
    import schreview
    ir = json.loads((REPO / "boards" / board / "ir.json").read_text(encoding="utf-8"))
    cache = schpreview.load_cache()
    blk = {p["id"]: p.get("block") for p in ir["parts"]}
    rows, psd, xs, nw, npart = [], collections.Counter(), 0, 0, 0
    for key, sub in schreview.page_irs(ir):
        sh = sheet_from_ir(sub, cache, name=str(key))
        connect(sh)
        r = census(sh)
        for x in r:
            x["project"] = board
            x["block"] = blk.get(x["ref"])
        rows += r
        psd += power_symbol_dirs(sh)
        xs += crossings(sh)
        nw += len(sh["wires"])
        npart += sum(1 for p in sh["parts"] if not p["power"])
    return rows, summarise(board, rows, psd, xs, nw, npart)


# --------------------------------------------------------------------------- report

def _q(vals, qs=(0.25, 0.5, 0.75, 0.9)):
    if not vals:
        return "-"
    s = sorted(vals)
    return "/".join(f"{s[min(len(s) - 1, int(q * len(s)))]:.1f}" for q in qs)


def summarise(name: str, rows: list[dict], psd: collections.Counter, xs: int, nwires: int,
              nparts: int) -> dict:
    out = {"project": name, "parts": nparts, "wires": nwires, "crossings": xs,
           "power_dirs": {f"{k}:{d}": v for (k, d), v in sorted(psd.items())}}
    for role in ("pull", "series", "decap"):
        rr = [r for r in rows if r["role"] == role]
        if not rr:
            continue
        links = collections.Counter(r["link"] for r in rr)
        out[role] = {
            "n": len(rr),
            "link": dict(links),
            "dist_mm_q25/50/75/90_wired": _q([r["dist_mm"] for r in rr if r["link"] == "WIRE"]),
            "dist_mm_q25/50/75/90_label": _q([r["dist_mm"] for r in rr if r["link"] != "WIRE"]),
            "axis": dict(collections.Counter(r["axis"] for r in rr if r["link"] == "WIRE")),
            "bends": dict(collections.Counter(r["bends"] for r in rr if r["link"] == "WIRE")),
            "rail_end": dict(collections.Counter(r.get("rail_end") for r in rr if "rail_end" in r)),
            "rail_dir": dict(collections.Counter(f"{r.get('rail_kind')}:{r.get('rail_dir')}"
                                                 for r in rr if r.get("rail_dir"))),
        }
    return out


def projects(only: str = "") -> list[Path]:
    return sorted(p for p in CORPUS.iterdir() if p.is_dir() and only in p.name) if CORPUS.exists() else []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--json", default="", help="write every satellite row here")
    ap.add_argument("--board", default="", help="measure OUR boards/<b>/ir.json instead of the corpus")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    all_rows, summaries = [], []
    if a.board:
        rows, s = measure_board(a.board)
        all_rows, summaries = rows, [s]
        print(json.dumps(s, ensure_ascii=False))
    for proj in ([] if a.board else projects(a.only)):
        sheets = sorted(proj.rglob("*.kicad_sch"))
        rows, psd, xs, nw, npart = [], collections.Counter(), 0, 0, 0
        for sp in sheets:
            try:
                sh = load_sheet(sp)
                connect(sh)
            except Exception as e:  # noqa: BLE001 -- a corpus file we cannot read is reported, not fatal
                print(f"  skip {sp.relative_to(CORPUS)}: {type(e).__name__}: {e}")
                continue
            r = census(sh)
            for x in r:
                x["project"] = proj.name
            rows += r
            psd += power_symbol_dirs(sh)
            xs += crossings(sh)
            nw += len(sh["wires"])
            npart += sum(1 for p in sh["parts"] if not p["power"])
        all_rows += rows
        s = summarise(proj.name, rows, psd, xs, nw, npart)
        summaries.append(s)
        print(json.dumps(s, ensure_ascii=False))
    if a.json:
        Path(a.json).write_text(json.dumps({"summaries": summaries, "rows": all_rows}, indent=1,
                                           ensure_ascii=False), encoding="utf-8")
        print("wrote", a.json, len(all_rows), "rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
