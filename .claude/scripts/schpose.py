#!/usr/bin/env python3
"""schpose.py -- satellite POSES around an IC, searched and scored instead of templated.

Why (owner, 2026-11-29): "rethink the way in which we are doing the placement ... iterate over
component placement and orientation, as well as wiring, to figure out what is the most optimal
way". Measured with schcorpus.py on the same ruler, Raspberry Pi's sheets wire 47-80 % of their
pull resistors to the IC pin at a median 9-42 mm; our compute sheet wired 3 of 39, because the
column template parks every satellite 60-90 mm from the pin it serves, and the 57 mm wiring rule
then (correctly) turns the link into a label pair. The fix is placement, not wiring.

A POSE puts a two-terminal part on the straight line out of the IC pin it serves:

    perp+ / perp-   the part stands across that line (a pull-up stands, rail up; a pull-down or
                    a decoupler hangs, ground down); its pin touches the line one stub away
    par             the part continues the line (a series resistor, a sense resistor)
    keep            where the template put it (the label fallback stays available)

at slot k = STUB + k * SLOT (10) units out from the pin. For each block the search enumerates poses, prunes
them with a box model (bodies, the IC's own pin labels and flags, every other satellite's wire
corridor), keeps a beam of the cheapest consistent assignments, then ROUTES the best few with the
real solver and scores the drawing: wire length, bends, label links, crossings, power-symbol
direction, block area -- and schpreview's overlap lint as a hard gate.

    python .claude/scripts/schpose.py stratos2-compute --block usb1_mux          # search + gallery
    python .claude/scripts/schpose.py stratos2-compute --block usb1_mux --top 6

Writes .tmp/schlab/<board>/<block>/ (one PNG + SVG per candidate, index.html, candidates.json);
opened from disk (no server route yet). PLANNED: accepting a candidate writes boards/<b>/sch-poses.json
-- RELATIONAL (pin, pose, slot), never x/y -- applied in schlayout.lay_block and re-scored at page
level. STATUS 2026-11-29 (86cf067): work in progress. On usb1_mux, with net_names=on-wire, coordinate
descent on the calibrated score takes the block from 261 to 179 (0 overlaps, 0 label links, 0
wrong-way symbols, 1 crossing). Still open: captions colliding with pin-row labels, decaps and the
test pad not moved, the GND tie. The beam candidates alone do not beat the current layout.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import schgen  # noqa: E402
import schlayout  # noqa: E402
import schpreview  # noqa: E402
from schlayout import STUB, rot_point  # noqa: E402

REPO = HERE.parent.parent
SLOT = 10            # units between candidate slots along the pin line (the sheet grid)
# the router clusters pins single-linkage at schgen.GROUP_SPAN_SMALL (225 units = 57 mm, measured on
# Raspberry Pi's sheet) and LABELS anything further: a pose past that is a label link whatever
# the placement, so the search stops inside it (STUB + 16 * 10 = 190)
MAX_SLOT = 16
BEAM = 24
CLEAR = 10          # units of air between a satellite and any IC marker (the router nudges markers)
MM = 0.254

# scoring weights (mm-based; a bend costs what ~6 mm of wire costs, a label link between two
# parts of the same block what 30 mm does -- Raspberry Pi labels a satellite only past ~56 mm)
W_LEN, W_BEND, W_LABEL, W_CROSS, W_FLAGDIR, W_AREA = 1.0, 6.0, 30.0, 25.0, 40.0, 0.004


# --------------------------------------------------------------------------- geometry

def _unit(ang: float) -> tuple[int, int]:
    a = math.radians(ang)
    return (round(math.cos(a)), round(math.sin(a)))


def _sym_pins(cache: dict, p: dict, rot: int) -> dict:
    """pin -> (dx, dy, exit unit) for part p at rotation rot (offsets from the part origin)."""
    e = schlayout.sym(cache, {**p, "rot": rot})
    dirs = e.get("pindirs") or {}
    out = {}
    for num, pv in e["pins"].items():
        rx, ry = rot_point(pv[0], pv[1], rot)
        pd = dirs.get(num)
        out[num] = (rx, ry, _unit((pd - rot) % 360) if pd is not None else None)
    return out


def _rot_for(cache: dict, p: dict, sp: str, want: tuple[int, int]) -> int | None:
    """Rotation that makes the vector sp -> other pin point along `want`; for a one-pin part,
    the rotation whose pin EXITS opposite `want` (the body then lies along `want`)."""
    for rot in (0, 90, 180, 270):
        pins = _sym_pins(cache, p, rot)
        if len(pins) == 1:
            ex = pins[sp][2]
            if ex and (ex[0], ex[1]) == (-want[0], -want[1]):
                return rot
            continue
        other = next(k for k in pins if k != sp)
        vx, vy = pins[other][0] - pins[sp][0], pins[other][1] - pins[sp][1]
        n = math.hypot(vx, vy) or 1
        if abs(vx / n - want[0]) < 0.2 and abs(vy / n - want[1]) < 0.2:
            return rot
    return None


def _box_hit(a, b, m=0.0) -> bool:
    return a[0] - m < b[2] and b[0] - m < a[2] and a[1] - m < b[3] and b[1] - m < a[3]


def _seg_box(x0, y0, x1, y1, r=3.0):
    return (min(x0, x1) - r, min(y0, y1) - r, max(x0, x1) + r, max(y0, y1) + r)


def _marker_box(x, y, u, length, half):
    """Box of a marker hanging off point (x, y) in direction u."""
    x1, y1 = x + u[0] * length, y + u[1] * length
    if u[0]:
        return (min(x, x1), y - half, max(x, x1), y + half)
    return (x - half, min(y, y1), x + half, max(y, y1))


# --------------------------------------------------------------------------- the problem

def load(board: str):
    bd = REPO / "boards" / board
    ir = json.loads((bd / "ir.json").read_text(encoding="utf-8"))
    plan = json.loads((bd / "plan.json").read_text(encoding="utf-8"))
    return ir, plan, schpreview.load_cache()


def block_ir(ir: dict, blk: str) -> dict:
    """A standalone IR of one block: its parts at their sheet positions, nets that leave the
    block as ports, rails as flags."""
    parts = [dict(p) for p in ir["parts"] if p.get("block") == blk]
    where: dict = {}
    for p in ir["parts"]:
        for n in (p.get("nets") or {}).values():
            where.setdefault(n, set()).add(p.get("block"))
    flags = ir.get("auto_flags") or {}
    ports = sorted({n for p in parts for n in p["nets"].values()
                    if n not in flags and (len(where.get(n, ())) > 1 or n in (ir.get("auto_ports") or []))})
    frame = next((f for f in ir.get("frames") or [] if f["name"] == blk), None)
    return {"parts": parts, "auto_ports": ports, "auto_flags": flags, "auto_route": True,
            "frames": [dict(frame)] if frame else [], "pages": [],
            "net_names": ir.get("net_names") or "spur"}


def problem(bir: dict, plan: dict, blk: str, cache: dict) -> dict:
    """The IC, its pins (absolute, exit unit), and every satellite with the pin it serves."""
    pblk = next(b for b in plan["blocks"] if b["name"] == blk)
    ic_id = next((p["id"] for p in pblk["parts"] if p.get("side") == "ic"), pblk["parts"][0]["id"])
    parts = {p["id"]: p for p in bir["parts"]}
    ic = parts[ic_id]
    flags = bir["auto_flags"]
    placed = {q["id"]: q for q in schpreview.synth_placed(bir["parts"], cache)}
    icpins = {}
    for num, v in placed[ic_id]["pins"].items():
        if len(v) == 3:
            icpins[num] = (v[0], v[1], _unit(v[2]))
    ic_net = {n: [k for k, nn in ic["nets"].items() if nn == n] for n in set(ic["nets"].values())}
    sats = []
    for pid, p in parts.items():
        if pid == ic_id:
            continue
        pins = schlayout.sym(cache, p)["pins"]
        if len(pins) > 2:
            continue
        nets = p.get("nets") or {}
        best = None
        for sp, net in nets.items():
            if net in flags or net not in ic_net:
                continue
            for icp in ic_net[net]:
                if icp in icpins:
                    best = (sp, icp, net, "signal")
                    break
            if best:
                break
        if best is None:
            # a decoupler: both pins rails -- serve the IC pin on its non-ground rail
            for sp, net in nets.items():
                if net in flags and not schlayout.net_is_gnd(net, flags) and net in ic_net:
                    icp = next((k for k in ic_net[net] if k in icpins), None)
                    if icp:
                        best = (sp, icp, net, "rail")
                        break
        if best is None:
            continue
        sp, icp, net, how = best
        other = next((k for k in nets if k != sp), None)
        onet = nets.get(other) if other else None
        if onet is None:
            role = "tp"
        elif how == "rail":
            role = "decap"
        elif onet in flags:
            role = "pull_gnd" if schlayout.net_is_gnd(onet, flags) else "pull_up"
        else:
            role = "series"
        sats.append({"id": pid, "sp": sp, "op": other, "icpin": icp, "net": net, "onet": onet,
                     "role": role, "orig": (p["x"], p["y"], p.get("rot", 0))})
    return {"ic": ic_id, "icpins": icpins, "sats": sats, "placed": placed}


# --------------------------------------------------------------------------- candidate poses

def poses(cache: dict, part: dict, s: dict, icpin) -> list[dict]:
    px, py, d = icpin
    n_plus = (-d[1], d[0])            # +90 deg from the pin direction
    out = [{"kind": "keep", "slot": 0, "x": s["orig"][0], "y": s["orig"][1], "rot": s["orig"][2]}]
    kinds = []
    if s["role"] in ("pull_up", "pull_gnd", "decap", "tp"):
        kinds += [("perp+", n_plus), ("perp-", (-n_plus[0], -n_plus[1]))]
    if s["role"] in ("series", "pull_up", "pull_gnd"):
        kinds += [("par", d)]
    for kind, u in kinds:
        # the far pin's rail decides which way a standing/hanging part may point: a supply
        # symbol stands UP, ground and a test pad hang DOWN -- never the reverse (Raspberry Pi:
        # 111 of 111 power symbols). On a top/bottom pin (u horizontal) either side is legal.
        if kind != "par" and u[1] != 0:
            up = u[1] > 0
            if s["role"] == "pull_up" and not up:
                continue
            if s["role"] in ("pull_gnd", "decap", "tp") and up:
                continue
        rot = _rot_for(cache, part, s["sp"], u)
        if rot is None:
            continue
        pins = _sym_pins(cache, part, rot)
        spx, spy, _ = pins[s["sp"]]
        for k in range(1, MAX_SLOT + 1):
            L = STUB + k * SLOT
            rx, ry = px + d[0] * L, py + d[1] * L          # the point on the pin line
            if kind == "par":
                tx, ty = rx, ry
            else:                                          # pin one stub off the line
                tx, ty = rx + u[0] * STUB, ry + u[1] * STUB
            out.append({"kind": kind, "slot": k, "u": u, "rot": rot, "out": d,
                        "x": tx - spx, "y": ty - spy, "line": (px, py, rx, ry)})
    return out


def footprint(cache: dict, part: dict, pose: dict, s: dict, flags: dict) -> list[tuple]:
    """Boxes a pose occupies: body + its far-end marker (rail flag / port)."""
    q = {**part, "x": pose["x"], "y": pose["y"], "rot": pose["rot"]}
    bc = schpreview.body_corners(q, cache)
    body = (min(x for x, _ in bc) - 4, min(y for _, y in bc) - 4,
            max(x for x, _ in bc) + 4, max(y for _, y in bc) + 4)
    w = 7.0 * len(part["id"]) + 10
    cx, cy = (body[0] + body[2]) / 2, (body[1] + body[3]) / 2
    out_x = pose.get("out", (0, 0))[0]
    if body[3] - body[1] >= body[2] - body[0]:      # standing part: name on its OUTER side
        boxes = [body, (body[0] - w, cy - 12, body[0], cy + 12) if out_x < 0
                 else (body[2], cy - 12, body[2] + w, cy + 12)]
    else:                                           # lying part: name above it
        boxes = [body, (cx - w / 2, body[3], cx + w / 2, body[3] + 24)]
    if s["op"]:
        pins = _sym_pins(cache, part, pose["rot"])
        ox, oy, ex = pins[s["op"]]
        if ex:
            boxes.append(_marker_box(pose["x"] + ox, pose["y"] + oy, ex, STUB + 40, 14))
    return boxes


def obstacles(prob: dict, bir: dict, cache: dict) -> list[tuple]:
    """The IC body and the REAL markers the router hangs on IC pins whose nets no satellite
    serves -- taken from one route of the block as it is, measured with schgen.marker_box.
    A guessed box (half-height 10 against a 10-unit pin pitch) blocked every corridor on the
    first run: each pin's line ran through both neighbours' labels."""
    ic = prob["placed"][prob["ic"]]
    obs = [tuple(ic["body"])]
    served_nets = {s["net"] for s in prob["sats"]}
    with contextlib.redirect_stdout(io.StringIO()):
        _w, ports, flags, _l = schgen.build_routed_wires(
            bir["parts"], list(prob["placed"].values()), bir["auto_ports"], bir["auto_flags"])
    for m, kind in [(p, "port") for p in ports] + [(f, "flag") for f in flags]:
        if m.get("pid") != prob["ic"] or m["net"] in served_nets:
            continue
        obs.append(tuple(schgen.marker_box(m, kind)))
    # wires of nets no satellite serves (the GND tie of pins 12/13 ran left through the DIR
    # satellites on the second run) -- a body must not sit on them
    for w in _w:
        if w["net"] in served_nets or w.get("pid") != prob["ic"]:
            continue
        for s in schgen._segs_of(w["line"]):
            obs.append(_seg_box(*s, r=4))
    return obs


def search(prob: dict, bir: dict, cache: dict, beam: int = BEAM) -> list[list[dict]]:
    """Beam search over one pose per satellite; returns complete assignments, cheapest first."""
    parts = {p["id"]: p for p in bir["parts"]}
    obs = obstacles(prob, bir, cache)
    sats = sorted(prob["sats"], key=lambda s: (prob["icpins"][s["icpin"]][2],
                                               -prob["icpins"][s["icpin"]][1]))
    cand = {s["id"]: poses(cache, parts[s["id"]], s, prob["icpins"][s["icpin"]]) for s in sats}

    def pose_cost(s, pz):
        if pz["kind"] == "keep":
            return 40.0
        c = pz["slot"] * SLOT * MM
        r = s["role"]
        u = pz.get("u", (0, 0))
        if r == "pull_up" and pz["kind"] != "par" and u[1] <= 0:
            c += 30                                    # a pull-up stands: rail UP
        if r in ("pull_gnd", "decap", "tp") and pz["kind"] != "par" and u[1] >= 0:
            c += 30                                    # hangs: ground / pad DOWN
        if r == "series" and pz["kind"] != "par":
            c += 15
        return c

    states = [(0.0, [], [])]          # cost, chosen poses, occupied (boxes, corridors)
    for s in sats:
        nxt = []
        for cost, chosen, occ in states:
            for pz in cand[s["id"]]:
                fp = footprint(cache, parts[s["id"]], pz, s, bir["auto_flags"])
                if pz["kind"] != "keep":
                    lx0, ly0, lx1, ly1 = pz["line"]
                    corr = _seg_box(lx0, ly0, lx1, ly1)
                else:
                    corr = None
                bad = False
                for b in fp:
                    # 'keep' is the status quo: judged only against the satellites already placed
                    if pz["kind"] != "keep" and any(_box_hit(b, o, CLEAR) for o in obs):
                        bad = True
                        break
                    if any(_box_hit(b, ob) for ob in occ[0::2] if ob is not None):
                        bad = True
                        break
                if not bad and corr is not None:
                    # my wire must not run through anything already placed, nor through a
                    # labelled IC pin's marker
                    if any(_box_hit(corr, ob) for ob in occ[0::2] if ob is not None):
                        bad = True
                    if any(_box_hit(corr, o) for o in obs[1:]):
                        bad = True
                if not bad:
                    # ...and nothing already placed may sit on MY body
                    for oc in occ[1::2]:
                        if oc is not None and any(_box_hit(b, oc) for b in fp):
                            bad = True
                            break
                if bad:
                    continue
                new_occ = list(occ)
                for b in fp:
                    new_occ += [b, None]
                new_occ += [None, corr]
                nxt.append((cost + pose_cost(s, pz), chosen + [(s["id"], pz)], new_occ))
        nxt.sort(key=lambda t: t[0])
        # diversity: at most 3 states per identical prefix-of-kinds signature
        seen: dict = {}
        states = []
        for t in nxt:
            sig = tuple((i, p["kind"]) for i, p in t[1])
            if seen.get(sig, 0) < 3:
                states.append(t)
                seen[sig] = seen.get(sig, 0) + 1
            if len(states) >= beam:
                break
        if not states:
            return []
    return [[dict(pz, id=i) for i, pz in st[1]] for st in states]


def descend(prob: dict, bir: dict, cache: dict, k: int = 6, passes: int = 2, log=print):
    """Coordinate descent on the ROUTED score, from the current layout: one satellite at a time,
    its k cheapest box-legal poses (given every other satellite where it now is) are routed and
    the best is kept if it beats the incumbent. Returns [(label, assignment, metrics)] for every
    accepted step."""
    parts = {p["id"]: p for p in bir["parts"]}
    obs = obstacles(prob, bir, cache)
    sats = prob["sats"]
    cur = {s["id"]: {"kind": "keep", "slot": 0, "x": s["orig"][0], "y": s["orig"][1],
                     "rot": s["orig"][2], "id": s["id"]} for s in sats}

    def occupied(skip):
        boxes, corrs = [], []
        for s in sats:
            if s["id"] == skip:
                continue
            pz = cur[s["id"]]
            boxes += footprint(cache, parts[s["id"]], pz, s, bir["auto_flags"])
            if pz["kind"] != "keep":
                corrs.append(_seg_box(*pz["line"]))
        return boxes, corrs

    best = score(apply(bir, list(cur.values())), cache)
    steps = [("current", list(cur.values()), best)]
    log(f"  descend start {best['score']}")
    for it in range(passes):
        moved = False
        for s in sats:
            boxes, corrs = occupied(s["id"])
            legal = []
            for pz in poses(cache, parts[s["id"]], s, prob["icpins"][s["icpin"]])[1:]:
                fp = footprint(cache, parts[s["id"]], pz, s, bir["auto_flags"])
                corr = _seg_box(*pz["line"])
                if any(_box_hit(b, o, CLEAR) for b in fp for o in obs):
                    continue
                if any(_box_hit(b, o) for b in fp for o in boxes + corrs):
                    continue
                if any(_box_hit(corr, o) for o in boxes) or any(_box_hit(corr, o) for o in obs[1:]):
                    continue
                legal.append(pz)
            legal.sort(key=lambda z: z["slot"])
            for pz in legal[:k]:
                trial = dict(cur)
                trial[s["id"]] = dict(pz, id=s["id"])
                m = score(apply(bir, list(trial.values())), cache)
                if m["lint"] == 0 and m["score"] < best["score"] - 0.5:
                    best, cur, moved = m, trial, True
                    log(f"  {s['id']:10} -> {pz['kind']} slot {pz['slot']}: {m['score']}")
                    steps.append((f"step{len(steps)}", list(cur.values()), m))
        if not moved:
            break
    return steps


# --------------------------------------------------------------------------- route + score

def apply(bir: dict, assignment: list[dict]) -> dict:
    new = json.loads(json.dumps(bir))
    by = {p["id"]: p for p in new["parts"]}
    for pz in assignment:
        p = by[pz["id"]]
        p["x"], p["y"], p["rot"] = round(pz["x"], 3), round(pz["y"], 3), pz["rot"]
    return new


def score(sub: dict, cache: dict) -> dict:
    """Route the block with the real solver and measure the drawing."""
    import schcorpus as sc
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        svg = schpreview.render(sub, cache, {})
        sh = sc.sheet_from_ir(sub, cache)
    log = buf.getvalue()
    lint = 0
    for line in log.splitlines():
        if line.startswith("OVERLAP LINT ("):
            lint = int(line.split("(")[1].split(")")[0])
    sc.connect(sh)
    rows = sc.census(sh)
    intra = {p["id"] for p in sub["parts"]}
    label_links = sum(1 for r in rows if r["link"] == "LABEL" and r["host"] in intra)
    flags_bad = 0
    for pi, part in enumerate(sh["parts"]):
        if part["power"] and part["pins"]:
            pin = part["pins"][0]
            body_dy = -pin["dy"]
            gnd = bool(sc.GND_RE.search(part["value"]))
            if (gnd and body_dy <= 0) or (not gnd and body_dy >= 0):
                flags_bad += 1
    length = sum(math.dist(a, b) for a, b in sh["wires"])
    bends = 0
    pts: dict = {}
    for a, b in sh["wires"]:
        for e in (a, b):
            k = sc._key(*e)
            pts.setdefault(k, []).append((a, b))
    for k, segs in pts.items():
        if len(segs) == 2:
            (a1, b1), (a2, b2) = segs
            h1 = abs(a1[1] - b1[1]) < sc.EPS
            h2 = abs(a2[1] - b2[1]) < sc.EPS
            if h1 != h2:
                bends += 1
    xs, xr = sc.crossings_split(sh)
    xy = [(q["x"], q["y"]) for part in sh["parts"] for q in part["pins"]]
    area = ((max(x for x, _ in xy) - min(x for x, _ in xy)) *
            (max(y for _, y in xy) - min(y for _, y in xy))) if xy else 0
    fallback = sum(1 for line in log.splitlines() if "label fallback" in line)
    # the CALIBRATED terms (schcorpus.style_score: 13 of 14 professional projects score
    # neater than our compute sheet on them), totalled -- every candidate of a block has the
    # same satellites -- plus a small area term so equal drawings prefer the compact one
    total = (sum(sc.sat_cost(r) for r in rows) + sc.C_FLAG_WRONG * flags_bad
             + sc.C_X_SIG * xs + sc.C_X_RAIL * xr + W_AREA * area)
    return {"score": round(total, 1), "lint": lint, "wire_mm": round(length, 1), "bends": bends,
            "label_links": label_links, "crossings": xs, "x_rail": xr, "flags_wrong_way": flags_bad,
            "area_mm2": round(area), "fallback_lines": fallback, "svg": svg, "log": log}


# --------------------------------------------------------------------------- gallery

def gallery(board: str, blk: str, title: str, cands: list[dict], out: Path) -> Path:
    rows = []
    for i, c in enumerate(cands):
        m = c["metrics"]
        badge = "BEST" if i == 0 else ("CURRENT" if c["name"] == "current" else "")
        rows.append(f"""<figure class="{'lint' if m['lint'] else ''}">
<figcaption><b>#{i} {c['name']}</b> {badge} &nbsp; score <b>{m['score']}</b>
 &middot; wire {m['wire_mm']} mm &middot; {m['bends']} bends &middot; {m['label_links']} label links
 &middot; {m['crossings']} crossings &middot; {m['flags_wrong_way']} symbols wrong way
 {'&middot; <span class=bad>OVERLAP ' + str(m['lint']) + '</span>' if m['lint'] else ''}
</figcaption>
<img src="{c['png']}" loading="lazy"></figure>""")
    html = f"""<!doctype html><meta charset="utf-8"><title>Lab {blk}</title>
<style>
:root{{--bg:#f6f7fb;--fg:#1d2433;--card:#fff;--line:#d5dae5;--bad:#c62828;--acc:#2f5bd3}}
@media (prefers-color-scheme:dark){{:root{{--bg:#141821;--fg:#e4e8f1;--card:#1c2230;--line:#2c3446;--bad:#ff6b6b;--acc:#7da2ff}}}}
body{{background:var(--bg);color:var(--fg);font:14px system-ui;margin:16px}}
h1{{font-size:18px;margin:0 0 4px}} p{{margin:0 0 14px;opacity:.8}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(520px,1fr));gap:14px}}
figure{{margin:0;background:var(--card);border:1px solid var(--line);border-radius:8px;padding:8px}}
figure.lint{{border-color:var(--bad)}} figcaption{{font-size:13px;margin-bottom:6px}}
img{{width:100%;background:#fff;border-radius:4px}} .bad{{color:var(--bad);font-weight:600}}
button{{margin-left:8px;background:var(--acc);color:#fff;border:0;border-radius:4px;padding:3px 10px;cursor:pointer}}
#msg{{position:fixed;top:10px;right:16px;background:var(--card);border:1px solid var(--line);padding:6px 10px;border-radius:6px;display:none}}
</style>
<h1>{title}</h1>
<p>{board} / {blk} &mdash; {len(cands)} layouts, every one routed by the real solver and scored
(lower is better). WORK IN PROGRESS: choosing a candidate is not wired up yet (no server route,
and schlayout does not read sch-poses.json yet).</p>
<div id="msg"></div><div class="grid">{''.join(rows)}</div>
<script>
async function accept(name){{
  const m=document.getElementById('msg'); m.style.display='block'; m.textContent='saving '+name+'...';
  try{{const r=await fetch('/api/lab/accept',{{method:'POST',headers:{{'Content-Type':'application/json'}},
    body:JSON.stringify({{board:'{board}',block:'{blk}',candidate:name}})}});
    const j=await r.json(); m.textContent=j.ok?('saved: '+name):('error: '+(j.error||r.status));}}
  catch(e){{m.textContent='error: '+e}}
}}
</script>"""
    p = out / "index.html"
    p.write_text(html, encoding="utf-8")
    return p


def run(board: str, blk: str, top: int, net_names: str = "") -> int:
    import schreview
    ir, plan, cache = load(board)
    bir = block_ir(ir, blk)
    if net_names:
        bir["net_names"] = net_names
    prob = problem(bir, plan, blk, cache)
    out = REPO / ".tmp" / "schlab" / board / blk
    out.mkdir(parents=True, exist_ok=True)
    print(f"{blk}: IC {prob['ic']}, {len(prob['sats'])} satellites: "
          + ", ".join(f"{s['id']}({s['role']}@{s['icpin']})" for s in prob["sats"]))
    t = time.time()
    assigns = search(prob, bir, cache)
    print(f"search: {len(assigns)} consistent assignments in {time.time() - t:.1f}s")
    cands = [{"name": "current", "assign": []}]
    seen = set()
    for a in assigns:
        sig = tuple((p["id"], p["kind"], p["slot"]) for p in a)
        if sig in seen:
            continue
        seen.add(sig)
        cands.append({"name": f"c{len(cands)}", "assign": a})
        if len(cands) > top:
            break
    frame = (bir["frames"] or [{}])[0]
    t = time.time()
    steps = descend(prob, bir, cache)
    print(f"descent: {len(steps) - 1} accepted move(s) in {time.time() - t:.0f}s")
    if len(steps) > 1:
        cands.insert(1, {"name": "descent", "assign": steps[-1][1]})
    for c in cands:
        sub = apply(bir, c["assign"])
        m = score(sub, cache)
        svg = m.pop("svg")
        m.pop("log")
        c["metrics"] = m
        fb = _fit(sub, cache, frame)
        png = out / f"{c['name']}.png"
        schreview.rasterise(schreview.crop(svg, fb, pad=40), png, 110)
        c["png"] = png.name
        print(f"  {c['name']:8} score {m['score']:7} lint {m['lint']} wire {m['wire_mm']} mm "
              f"bends {m['bends']} labels {m['label_links']} x {m['crossings']} "
              f"flags-wrong {m['flags_wrong_way']}")
    ranked = sorted(cands, key=lambda c: (c["metrics"]["lint"] > 0, c["metrics"]["score"]))
    (out / "candidates.json").write_text(json.dumps(
        {"board": board, "block": blk, "ic": prob["ic"],
         "sats": prob["sats"],
         "candidates": [{"name": c["name"], "metrics": c["metrics"],
                         "poses": [{k: v for k, v in p.items() if k in
                                    ("id", "kind", "slot", "rot", "x", "y")} for p in c["assign"]]}
                        for c in ranked]}, indent=1, default=str), encoding="utf-8")
    page = gallery(board, blk, frame.get("title", blk), ranked, out)
    print(f"best: {ranked[0]['name']} (score {ranked[0]['metrics']['score']}); "
          f"current scores {next(c for c in cands if c['name'] == 'current')['metrics']['score']}")
    print(f"gallery: {page}\n  http://localhost:3737/lab?board={board}&block={blk}")
    return 0


def _fit(sub: dict, cache: dict, frame: dict):
    """Crop box: the union of every part body in the block (frames are refitted by the router)."""
    xs, ys = [], []
    for q in schpreview.synth_placed(sub["parts"], cache):
        b = q["body"]
        xs += [b[0], b[2]]
        ys += [b[1], b[3]]
    return [min(xs) - 120, min(ys) - 120, max(xs) + 120, max(ys) + 120]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("board")
    ap.add_argument("--block", required=True)
    ap.add_argument("--top", type=int, default=8)
    ap.add_argument("--net-names", default="", help="override the IR's naming mode: spur | on-wire")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    return run(a.board, a.block, a.top, a.net_names)


if __name__ == "__main__":
    raise SystemExit(main())
