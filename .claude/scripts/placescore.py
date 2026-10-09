#!/usr/bin/env python3
"""placescore.py -- score a PCB placement: is it legal, and is it routable?

Step 2 of knowledge/pcb-placement-pipeline.md Part 7, and the regression
harness every later step is judged by. Two kinds of number, kept apart because
they mean different things:

  HARD   courtyard overlap, parts outside the outline, edge clearance,
         locked-anchor displacement. Target is exactly 0; anything else is a
         defect, not a preference. Non-zero => exit 1.

  COST   HPWL, rat's-nest MST, net crossings, RUDY congestion, and the
         NET-SEPARATION MARGIN. Lower/higher is better, nothing is a failure.

The margin term is the one that matters most and the one the repo did not
have. NS-Place (Cheng/Ho/Holtz, UCSD, arXiv 2210.14259) measured, over 14 real
boards and an open-source router, that maximising the margin between the
CONVEX HULLS of different nets beat both manual and wirelength-minimal
placement by -79% DRVs, -50% vias and -25% routed length. Their Fig. 2 is the
point: rectilinear density metrics (RUDY and friends) are pessimistic, while
the hull-to-hull margin is a much better model of whether a router can get
through. So: **never rank a placement by HPWL alone** -- pure wirelength
minimisation is actively harmful on PCBs.

Ground and other plane nets are EXCLUDED from HPWL/MST/crossings/margin by
default. They are poured, not routed, so counting their ratlines drowns every
signal metric in noise. Detection is by name plus pin-count share; override
with --plane-net / --no-auto-plane, and the report always lists what it
excluded.

Usage:
    python .claude/scripts/placescore.py                       # live board
    python .claude/scripts/placescore.py --board n600-fan-controller --save
    python .claude/scripts/placescore.py --from snapshot.json  # offline
    python .claude/scripts/placescore.py --json

Reading the live board needs the bridge and an active PCB document; --from
needs nothing, which is what makes this usable as an offline regression test
over saved snapshots (the pcbcheck.py role).

Courtyards come from cache/footprint-metrics.json when pcbmetrics.py has
measured them, and fall back to the part's pad extent plus --courtyard-margin
otherwise. The report says which source was used for how many parts, because a
guessed courtyard turns "zero overlap" into an unearned pass.
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import os
import sys
import time

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = pathlib.Path(__file__).resolve().parent
CACHE_DIR = pathlib.Path(os.environ.get("AGENT_CACHE_DIR") or (HERE / "cache"))  # KiCad fork: AGENT_CACHE_DIR selects the cache set
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))

MM = 0.0254                 # API is mil; everything below is mm
BOARD_OUTLINE_LAYER = 11    # EPCB_LayerId.BOARD_OUTLINE (/execute has no enums)
BOTTOM = 2
# M3 screw head / standoff radius beyond the hole barrel. A part clear of the
# HOLE can still be crushed by the screw head or fouled by a standoff.
SCREW_HEAD_MM = 1.4
CACHE = CACHE_DIR / "footprint-metrics.json"

GROUND_HINTS = ("GND", "AGND", "DGND", "PGND", "VSS", "EARTH", "SGND")


# --------------------------------------------------------------------------
# geometry
# --------------------------------------------------------------------------
def hull(pts):
    """Andrew monotone chain. Returns CCW hull; 1-2 point inputs pass through."""
    pts = sorted(set(pts))
    if len(pts) <= 2:
        return pts
    def cross(o, a, b):
        return ((a[0] - o[0]) * (b[1] - o[1])
                - (a[1] - o[1]) * (b[0] - o[0]))
    lo = []
    for p in pts:
        while len(lo) >= 2 and cross(lo[-2], lo[-1], p) <= 0:
            lo.pop()
        lo.append(p)
    up = []
    for p in reversed(pts):
        while len(up) >= 2 and cross(up[-2], up[-1], p) <= 0:
            up.pop()
        up.append(p)
    return lo[:-1] + up[:-1]


def _seg_pt(a, b, p):
    """Distance from point p to segment ab."""
    ax, ay = a
    bx, by = b
    px, py = p
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return math.dist(a, p)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.dist(p, (ax + t * dx, ay + t * dy))


def _seg_seg(a, b, c, d):
    if _intersects(a, b, c, d):
        return 0.0
    return min(_seg_pt(a, b, c), _seg_pt(a, b, d),
               _seg_pt(c, d, a), _seg_pt(c, d, b))


def _orient(a, b, c):
    v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    return 0 if abs(v) < 1e-12 else (1 if v > 0 else -1)


def _on(a, b, p):
    return (min(a[0], b[0]) - 1e-12 <= p[0] <= max(a[0], b[0]) + 1e-12
            and min(a[1], b[1]) - 1e-12 <= p[1] <= max(a[1], b[1]) + 1e-12)


def _intersects(a, b, c, d):
    o1, o2, o3, o4 = (_orient(a, b, c), _orient(a, b, d),
                      _orient(c, d, a), _orient(c, d, b))
    if o1 != o2 and o3 != o4:
        return True
    return ((o1 == 0 and _on(a, b, c)) or (o2 == 0 and _on(a, b, d))
            or (o3 == 0 and _on(c, d, a)) or (o4 == 0 and _on(c, d, b)))


def _inside(poly, p):
    if len(poly) < 3:
        return False
    inside = False
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        if (y1 > p[1]) != (y2 > p[1]):
            xin = x1 + (p[1] - y1) * (x2 - x1) / (y2 - y1)
            if p[0] < xin:
                inside = not inside
    return inside


def hull_gap(A, B):
    """Minimum distance between two convex hulls; 0 if they touch/overlap.

    For separable point sets this IS the max-margin separator's margin (the
    SVM dual), which is the quantity NS-Place maximises -- so it needs no
    solver, just exact geometry on very small polygons.
    """
    if not A or not B:
        return None
    if len(A) == 1 and len(B) == 1:
        return math.dist(A[0], B[0])
    if len(A) >= 3 and any(_inside(A, p) for p in B):
        return 0.0
    if len(B) >= 3 and any(_inside(B, p) for p in A):
        return 0.0
    ea = [(A[i], A[(i + 1) % len(A)]) for i in range(len(A))] if len(A) > 1 \
        else [(A[0], A[0])]
    eb = [(B[i], B[(i + 1) % len(B)]) for i in range(len(B))] if len(B) > 1 \
        else [(B[0], B[0])]
    return min(_seg_seg(a1, a2, b1, b2) for a1, a2 in ea for b1, b2 in eb)


def mst_edges(pts):
    """Prim over pin coordinates -> [(i, j, length)] for the rat's nest."""
    n = len(pts)
    if n < 2:
        return []
    seen, out = {0}, []
    best = {i: (math.dist(pts[0], pts[i]), 0) for i in range(1, n)}
    while len(seen) < n:
        j = min(best, key=lambda k: best[k][0])
        d, i = best.pop(j)
        out.append((i, j, d))
        seen.add(j)
        for k in list(best):
            dk = math.dist(pts[j], pts[k])
            if dk < best[k][0]:
                best[k] = (dk, j)
    return out


def keepout_shapes(snap, margin, cys):
    """{designator: shapely keep-out} -- the REAL outline where we have one.

    `courtyards()` returns axis-aligned boxes, which is the right broad
    phase but the wrong verdict. A bbox is only the truth for a rectangular
    package: BT1's CR2032 holder is a 22.17 mm disc plus a tab, so its box
    claims ~2.5 mm of plastic in each corner that does not exist, and every
    gate then defended empty space.

    Parts with no measured outline fall back to their courtyard BOX, so the
    result is never less conservative than the broad phase -- a pair is only
    ever cleared by geometry we actually measured.

    Returns ({}, 0) when shapely is missing; callers keep the box verdict.
    """
    try:
        from shapely.geometry import box as _box
    except ImportError:
        return {}, 0
    cache = {}
    if CACHE.exists():
        cache = json.loads(CACHE.read_text(encoding="utf-8")).get(
            "footprints", {})
    import pcbmetrics as _pm
    cand = _pm.fitted_transform()
    out, exact = {}, 0
    for c in snap["components"]:
        des = c["des"]
        if des not in cys:
            continue
        entry = cache.get(c.get("footprint") or "")
        geom = None
        if entry:
            try:
                geom = _pm.keepout_world(entry, c["at_mm"], c["rot"],
                                         c["layer"] == BOTTOM, margin, cand)
            except Exception:                      # noqa: BLE001
                geom = None
        if geom is not None and geom.is_valid and not geom.is_empty:
            exact += 1
        else:
            bb = cys[des][0]
            geom = _box(bb[0], bb[1], bb[2], bb[3])
        out[des] = geom
    return out, exact


def rect_overlap(a, b):
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


def rect_gap(a, b):
    dx = max(a[0] - b[2], b[0] - a[2], 0.0)
    dy = max(a[1] - b[3], b[1] - a[3], 0.0)
    return math.hypot(dx, dy)


# --------------------------------------------------------------------------
def polygon_source_segments(src):
    """[x0,y0,'L',x1,y1,...,x0,y0] (EasyEDA polygon source, mil) -> segments.
    Only the 'L' form is handled; an 'ARC' or 'CARC' token ends the walk at
    that point (the outline generator never writes one, arc create lies on
    V3.2.149) and the ring is closed straight across it."""
    pts = []
    i = 0
    while i < len(src):
        v = src[i]
        if isinstance(v, str):
            if v == "L":
                i += 1
                continue
            break                       # ARC/CARC: stop, close straight
        if i + 1 < len(src) and not isinstance(src[i + 1], str):
            pts.append((float(v), float(src[i + 1])))
            i += 2
        else:
            i += 1
    segs = []
    for k in range(len(pts) - 1):
        a, b = pts[k], pts[k + 1]
        if a != b:
            segs.append([a[0], a[1], b[0], b[1]])
    if pts and (abs(pts[0][0] - pts[-1][0]) > 1e-6 or abs(pts[0][1] - pts[-1][1]) > 1e-6):
        segs.append([pts[-1][0], pts[-1][1], pts[0][0], pts[0][1]])
    return segs


def read_outline_live():
    """Board outline as [x1,y1,x2,y2] segments in MIL from the live PCB:
    polylines on layer 11 first (the app's own outline form), else the
    layer-11 LINE chain. Empty when neither exists (read_live then falls
    back to the BOARD record). Shared by placescore, dsngen and outlinegen
    so the three never disagree about what the outline is."""
    from edabridge import exj
    polys = exj(f"""
const ps = await eda.pcb_PrimitivePolyline.getAll().catch(() => []);
const out = [];
for (const p of (ps || [])) {{
  if (p.layer !== {BOARD_OUTLINE_LAYER}) continue;
  let src = null;
  try {{ src = (p.polygon && p.polygon.polygon) || (p.getState_Polygon && p.getState_Polygon().getSource()); }} catch (e) {{}}
  if (src) out.push(src);
}}
return out;""", timeout=60) or []
    segs = []
    for src in polys:
        segs += polygon_source_segments(src)
    if segs:
        return segs
    return exj(f"""
const ls = await eda.pcb_PrimitiveLine.getAll(undefined, {BOARD_OUTLINE_LAYER});
return (ls || []).map(l => [l.startX, l.startY, l.endX, l.endY]);""",
               timeout=60) or []


# snapshot: read the live board (P0) or load one from disk
# --------------------------------------------------------------------------
def _pad_mm(p, MM):
    """One pad as the AXIS-ALIGNED box every gate downstream assumes.

    `p["rot"]` is the pad's own absolute angle. At 90/270 the stored w/h are
    swapped relative to the board axes; at any other angle the rotated
    rectangle's bounding box is the honest over-estimate. Returning the raw
    w/h made fillcheck report two phantom SHORTs on 2026-09-20.
    """
    import math
    w = p["w"] * MM
    h = p["h"] * MM
    a = math.radians(float(p.get("rot") or 0.0))
    ca, sa = abs(math.cos(a)), abs(math.sin(a))
    return {"n": p["n"], "net": p["net"],
            "at_mm": [round(p["x"] * MM, 4), round(p["y"] * MM, 4)],
            "w_mm": round(w * ca + h * sa, 4),
            "h_mm": round(w * sa + h * ca, 4),
            "rot": round(float(p.get("rot") or 0.0), 3)}

def read_live():
    # KiCad fork: with KICAD_PCB set, "the live board" is that file (kicadsnap builds the same
    # snapshot dict the bridge path builds), so every script that calls read_live() -- pcbfloor,
    # pcbopt, silkname, learnplace, routability, viaspace, servescheck... -- runs on a KiCad
    # board unchanged. `kicadrun.py` sets it (plus AGENT_CACHE_DIR) for one command.
    kicad_pcb = os.environ.get("KICAD_PCB")
    if kicad_pcb:
        import kicadsnap
        return kicadsnap.snapshot(kicad_pcb)
    from edabridge import ex, exj, preflight, DOC_PCB
    preflight()
    # getCurrentDocumentInfo() returns documentType/uuid/tabId/
    # parentProjectUuid and NO name (verified 2026-08-16) -- do not ask for
    # one and print "?" when it comes back undefined.
    doc = ex("const i = await eda.dmt_SelectControl.getCurrentDocumentInfo();"
             " return i ? {type: i.documentType, uuid: i.uuid,"
             " project: i.parentProjectUuid} : null;")
    if not doc or doc.get("type") != DOC_PCB:
        sys.exit("active document is not a PCB -- activate the PCB tab first")

    comps = exj("""
const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
const out = [];
for (const id of ids) {
  const c = await eda.pcb_PrimitiveComponent.get(id);
  if (!c || !c.designator) continue;
  const fp = c.footprint || {};
  out.push({id, des: c.designator, x: c.x, y: c.y, rot: c.rotation || 0,
            layer: (c.layerId ?? c.layer), lock: !!c.primitiveLock,
            fp: fp.uuid || fp.name || null, fpName: fp.name || null});
}
return out;""", timeout=180) or []

    pads = {}
    ids = [c["id"] for c in comps]
    for i in range(0, len(ids), 25):
        chunk = json.dumps(ids[i:i + 25])
        pads.update(exj(f"""
const ids = {chunk};
const out = {{}};
for (const id of ids) {{
  const ps = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id);
  // p.pad is an ARRAY [shape, width, height, ...] in mil -- verified live
  // 2026-08-16 (["RECT", 19.7, 21.3, 0] on a 0402), NOT an object with
  // .width/.height. Reading it as an object silently yields 0x0 pads, which
  // turns every courtyard into a pad-CENTRE box and every overlap check
  // into a lie that reports zero.
  out[id] = (ps || []).map(p => {{
    const a = Array.isArray(p.pad) ? p.pad : [];
    return {{n: p.padNumber, x: p.x, y: p.y, net: p.net || "",
             shape: a[0] ?? null,
             // p.rotation is the pad's OWN absolute angle. Dropping it stores a
             // 90-turned pad with its w/h swapped: U5.36 (SIM800C, OVAL 76.1 x
             // 24.3 mil, rotation 90) came back 1.93 mm wide in X at a 1.1 mm
             // pitch -- adjacent pad boxes overlapping each other by 0.83 mm,
             // which no real footprint can be. fillcheck then reported it as a
             // SHORT onto the +4V0 fill (2026-09-20). Every gate here models a
             // pad as an axis-aligned box, so the extent is rotated ON THE WAY
             // OUT and the angle kept for anything that can do better.
             rot: typeof p.rotation === "number" ? p.rotation : 0,
             w: typeof a[1] === "number" ? a[1] : 0,
             h: typeof a[2] === "number" ? a[2] : 0}};
  }});
}}
return out;""", timeout=120) or {})

    # The outline has THREE live forms, read in this order: (1) a closed
    # pcb_PrimitivePolyline on layer 11 -- what the app's own Auto Routing
    # dialog demands ("Please draw a board outline first!" on a board whose
    # outline was only lines, 2026-09-18) and what outlinegen now draws;
    # (2) a chain of layer-11 LINE segments (outlinegen's output before
    # 2026-09-18, and hand-drawn outlines); (3) the BOARD record's rounded
    # rectangle. When a polyline exists the lines are NOT also read: during
    # the conversion both exist and a doubled ring makes every endpoint
    # degree 4, which no chainer closes.
    outline = read_outline_live()

    if not outline:
        # An outline drawn as a rounded rectangle is ONE POLY record of
        # polyType BOARD_OUTLINE, not a chain of lines, so the line query above
        # returns nothing and containment + edge clearance get reported
        # "UNMEASURED" forever -- which reads as "fine" at a glance. The BOARD
        # record carries the same path. Verified live 2026-08-23 on stratos2,
        # whose outline is ["R", -1475.88, 1475.88, 2951.76, 2951.76, 0, 200]
        # (mil, y measured DOWNWARD from the given corner).
        #
        # The corners are chamfered by the radius rather than arced: an
        # octagon INSIDE the true rounded rect, so containment stays strict.
        raw = exj("""
const NL = String.fromCharCode(10);
for (const L of (await eda.sys_FileManager.getDocumentSource()).split(NL)) {
  const k = L.indexOf('||'); if (k < 0) continue;
  let h = null; try { h = JSON.parse(L.slice(0, k)); } catch (e) { continue; }
  if (h.type !== 'BOARD') continue;
  let v = L.slice(k + 2); if (v.charAt(v.length - 1) === '|') v = v.slice(0, -1);
  return JSON.parse(v);
}
return null;""", timeout=60)
        path = ((raw or {}).get("path") or [None])[0]
        if path and path[0] == "R":
            x, y, w, h = path[1], path[2], path[3], path[4]
            r = path[6] if len(path) > 6 else 0
            x0, x1 = min(x, x + w), max(x, x + w)
            y0, y1 = min(y, y - h), max(y, y - h)
            r = max(0.0, min(r, (x1 - x0) / 2, (y1 - y0) / 2))
            ring = [(x0 + r, y0), (x1 - r, y0), (x1, y0 + r), (x1, y1 - r),
                    (x1 - r, y1), (x0 + r, y1), (x0, y1 - r), (x0, y0 + r)]
            outline = [[ring[i][0], ring[i][1],
                        ring[(i + 1) % len(ring)][0], ring[(i + 1) % len(ring)][1]]
                       for i in range(len(ring))]

    # Mounting holes are STANDALONE pads, not components (outlinegen.py draws
    # them with pcb_PrimitivePad.create). Nothing in courtyards() can see them,
    # because that only walks snap["components"] -- so until this was captured,
    # a part placed straight over an M3 screw hole passed every gate. Caught
    # 2026-08-23 while relocating U14: a candidate position scoring well on
    # thermal + net cost sat on the (-32.5,-32.5) hole.
    holes = exj("""
const ids = await eda.pcb_PrimitivePad.getAllPrimitiveId(); const MM = 0.0254;
const out = [];
for (const id of ids) {
  const p = await eda.pcb_PrimitivePad.get(id);
  if (!p || !Array.isArray(p.hole)) continue;
  const d = (typeof p.hole[1] === "number") ? p.hole[1] * MM : 0;
  // an NPTH with no net and a big barrel is a mounting hole, not a via or a
  // through-hole pin
  if (d < 2.0 || (p.net || "")) continue;
  out.push([+(p.x * MM).toFixed(4), +(p.y * MM).toFixed(4), +d.toFixed(4)]);
}
return out;""", timeout=180) or []

    snap = {"doc": doc, "captured": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "mounting_holes_mm": holes,
            "components": [], "outline_segments_mm": [
                [round(v * MM, 4) for v in seg] for seg in outline]}
    for c in comps:
        snap["components"].append({
            "des": c["des"], "at_mm": [round(c["x"] * MM, 4),
                                       round(c["y"] * MM, 4)],
            "rot": c["rot"], "layer": c["layer"], "lock": c["lock"],
            "footprint": c["fp"], "footprint_name": c["fpName"],
            "pads": [_pad_mm(p, MM) for p in pads.get(c["id"], [])]})
    return snap


def outline_polygon(segments):
    """Chain outline segments into a closed ring; None if they do not close."""
    if not segments:
        return None
    segs = [((round(s[0], 3), round(s[1], 3)),
             (round(s[2], 3), round(s[3], 3))) for s in segments]
    ring = [segs[0][0], segs[0][1]]
    used = {0}
    while len(used) < len(segs):
        tail = ring[-1]
        for i, (a, b) in enumerate(segs):
            if i in used:
                continue
            if math.dist(a, tail) < 0.01:
                ring.append(b)
                used.add(i)
                break
            if math.dist(b, tail) < 0.01:
                ring.append(a)
                used.add(i)
                break
        else:
            return None
    if math.dist(ring[0], ring[-1]) < 0.01:
        ring.pop()
    return ring if len(ring) >= 3 else None


# --------------------------------------------------------------------------
# scoring
# --------------------------------------------------------------------------
def courtyards(snap, margin):
    """{designator: ([x0,y0,x1,y1], source)} -- absolute, axis-aligned, mm."""
    cache = {}
    if CACHE.exists():
        cache = json.loads(CACHE.read_text(encoding="utf-8")).get(
            "footprints", {})
    import pcbmetrics as _pm
    # "measured" used to mean only that the PADS were measured, so a cache
    # with no `body_mm` still printed "132 measured, 0 unknown" while every
    # courtyard was copper-only. That label bought the reader's confidence
    # for a number that was wrong. Split it: a provenance label must name
    # the field it vouches for.
    out, sources = {}, {"measured": 0, "no-body": 0, "pad-extent": 0,
                        "none": 0}
    for c in snap["components"]:
        entry = cache.get(c.get("footprint") or "")
        local = None
        # `pad` is the margin still owed AFTER building the local box. The
        # measured branch folds the IPC excess in via outline_local, so it
        # owes nothing more; the fallback branch has to add it itself. This
        # must stay a per-part variable -- zeroing the shared `margin` here
        # silently un-margined every part processed after the first.
        pad = margin
        if entry:
            # copper+IPC excess UNION body. Neither half alone is right:
            # copper misses a CR2032 holder's 12.7x body, and the body bbox
            # (which carries silk) misses that U4's pads reach past its
            # package. See pcbmetrics.outline_local.
            local = _pm.outline_local(entry, margin)
            pad = 0.0
        if local is None:
            if not c["pads"]:
                sources["none"] += 1
                continue
            xs = [p["at_mm"][0] for p in c["pads"]]
            ys = [p["at_mm"][1] for p in c["pads"]]
            hw = [p["w_mm"] / 2 for p in c["pads"]]
            hh = [p["h_mm"] / 2 for p in c["pads"]]
            out[c["des"]] = ([min(x - w for x, w in zip(xs, hw)) - pad,
                              min(y - h for y, h in zip(ys, hh)) - pad,
                              max(x + w for x, w in zip(xs, hw)) + pad,
                              max(y + h for y, h in zip(ys, hh)) + pad],
                             "pad-extent")
            sources["pad-extent"] += 1
            continue
        # Rotate with the FITTED transform (pcbmetrics probe), never a
        # hand-written one: this block previously used the coppergen
        # y-down/x-mirror convention, which disagrees with the measured
        # mirror-y-before/math_ccw at 90/270 -- BT1's asymmetric body then
        # scored a 3.9 mm2 phantom overlap against a placement whose solver
        # boxes were provably 0.59 mm clear.
        cand = _pm.fitted_transform()
        cx, cy = c["at_mm"]
        pts = []
        for lx, ly in ((local[0], local[1]), (local[0], local[3]),
                       (local[2], local[1]), (local[2], local[3])):
            rx, ry = _pm.apply_transform((lx, ly), c["rot"],
                                         c["layer"] == BOTTOM, cand)
            pts.append((cx + rx, cy + ry))
        # Must agree with pcbmetrics.cache_coverage: body_source == "none"
        # means `bodies` examined this footprint and there is genuinely
        # nothing to find (a bare test-point pad), which is COVERED. Two
        # definitions of "has a body" that disagree make the gate contradict
        # itself -- edacheck said 38/38 while this said 3 missing.
        kind = ("measured"
                if (entry.get("body_mm") or entry.get("body_source") == "none")
                else "no-body")
        out[c["des"]] = ([min(p[0] for p in pts) - pad,
                          min(p[1] for p in pts) - pad,
                          max(p[0] for p in pts) + pad,
                          max(p[1] for p in pts) + pad], kind)
        sources[kind] += 1
    return out, sources


def collect_nets(snap):
    nets = {}
    for c in snap["components"]:
        for p in c["pads"]:
            if p["net"]:
                nets.setdefault(p["net"], []).append(
                    {"des": c["des"], "pad": p["n"], "at": tuple(p["at_mm"])})
    return nets


def classify_planes(nets, explicit, auto):
    total = sum(len(v) for v in nets.values()) or 1
    planes = set(explicit)
    if auto:
        for name, pins in nets.items():
            up = name.upper().lstrip("+")
            if any(up == g or up.startswith(g + "_") or up.endswith("_" + g)
                   for g in GROUND_HINTS):
                planes.add(name)
            elif len(pins) / total >= 0.15 and len(pins) >= 8:
                planes.add(name)
    return planes


# IPC-7351B courtyard excess. THE NUMBER IS A CHOICE, NOT A FACT, and the
# choice belongs to the board's density class -- not to whoever wrote the
# default. Printing a bare 0.25 made it look like physics; on a hand
# placement of a 0.4 mm-pitch board every one of 8 "hard violations" was a
# deliberately packed pair that clears at Level C.
IPC_LEVEL = {0.50: "Level A / Most (low density, hand assembly)",
             0.25: "Level B / Nominal (general)",
             0.15: "between Level B and Level C",
             0.10: "Level C / Least (high density)"}


def overlaps_at_levels(snap, overlaps, levels=(0.15, 0.10)):
    """How many of these pairs survive at a tighter courtyard excess.

    A courtyard overlap is not interpenetration -- it is two assembly
    envelopes touching. Whether that matters depends on which IPC density
    level the board is built to, so the report has to name the level and
    show what a tighter one would clear, or the reader cannot tell a real
    collision from a margin graze."""
    out = {}
    pairs = [tuple(o["pair"]) for o in overlaps]
    for lv in levels:
        try:
            cys, _ = courtyards(snap, lv)
            shapes, _n = keepout_shapes(snap, lv, cys)
        except Exception:                                   # noqa: BLE001
            continue
        still = []
        for a, b in pairs:
            sa, sb = shapes.get(a), shapes.get(b)
            if sa is None or sb is None:
                still.append([a, b])
                continue
            if sa.intersects(sb) and sa.intersection(sb).area > 1e-9:
                still.append([a, b])
        out[f"{lv:.2f}"] = {"level": IPC_LEVEL.get(lv, "-"),
                            "still_overlapping": len(still),
                            "cleared": len(pairs) - len(still),
                            "pairs": still[:10]}
    return out


def score(snap, args):
    rep = {"doc": snap.get("doc"), "captured": snap.get("captured"),
           "hard": {}, "cost": {}, "domain": {}, "notes": []}
    comps = snap["components"]
    cys, sources = courtyards(snap, args.courtyard_margin)
    rep["notes"].append(
        f"courtyard source: {sources['measured']} measured (copper+body), "
        f"{sources['no-body']} copper-only (NO BODY), "
        f"{sources['pad-extent']} from pad extent +{args.courtyard_margin} mm, "
        f"{sources['none']} unknown")
    if sources["pad-extent"] and not sources["measured"]:
        rep["notes"].append(
            "NO measured courtyards -- run pcbmetrics.py measure. Overlap "
            "results below are estimates from copper extent, not courtyards.")
    if sources["no-body"]:
        # Not a note -- a WARNING that must survive into the verdict. A
        # copper-only courtyard cannot see a package that overhangs its
        # pads, so "0 courtyard overlaps" below is UNPROVEN for these parts.
        rep["body_missing"] = sources["no-body"]
        rep["notes"].append(
            f"WARNING: {sources['no-body']} part(s) have NO package body -- "
            "their courtyard is copper only, so any overhanging plastic or "
            "metal is invisible here and the overlap count below is "
            "UNPROVEN. Run: pcbmetrics.py bodies")

    # ---- HARD -----------------------------------------------------------
    # Two phases, and the distinction matters: the BOX overlap is the broad
    # phase (fast, conservative, never misses), the real OUTLINE is the
    # verdict. Keeping only the box turns every round or L-shaped body into
    # phantom keep-out; keeping only the outline would cost a full polygon
    # pass over ~8600 pairs. So: box to nominate, shape to convict.
    shapes, n_exact = keepout_shapes(snap, args.courtyard_margin, cys)
    overlaps, cleared = [], []
    names = sorted(cys)
    # A courtyard lives on ONE side. Two SMD parts on opposite sides of the
    # board share x/y and never touch, and a scorer with no layer rule
    # convicted 69 such pairs on the first double-sided board (stratos2-pdb,
    # 2026-10-08: its "worst overlap", 43.6 mm2, was the 5 V and 19 V
    # inductors stacked back to back). A through-hole part is the exception:
    # its PADS exist on both sides, so they are tested against the far
    # side's outline; its housing still counts on its own side only.
    comp_by = {c["des"]: c for c in comps}
    _cache = {}
    if CACHE.exists():
        _cache = json.loads(CACHE.read_text(encoding="utf-8")).get("footprints", {})
    import pcbmetrics as _pm2
    _cand = _pm2.fitted_transform()

    def _is_th(c):
        pads = _cache.get(c.get("footprint") or "", {}).get("pads", [])
        return any((p.get("hole_mm_unverified") or p.get("hole_mm") or 0) > 0 for p in pads)

    def _pad_shapes(c):
        try:
            from shapely.geometry import box as _sbox
        except ImportError:
            return []
        out = []
        for p in _cache.get(c.get("footprint") or "", {}).get("pads", []):
            px, py = _pm2.apply_transform(tuple(p["at_mm"]), c["rot"], c["layer"] == BOTTOM, _cand)
            r = max(p.get("w_mm") or 1.0, p.get("h_mm") or 1.0) / 2 + args.courtyard_margin
            out.append(_sbox(c["at_mm"][0] + px - r, c["at_mm"][1] + py - r, c["at_mm"][0] + px + r, c["at_mm"][1] + py + r))
        return out

    def _same_side_or_th_contact(da, db):
        ca, cb = comp_by[da], comp_by[db]
        if ca["layer"] == cb["layer"]:
            return True
        for t, other in ((ca, db), (cb, da)):
            if _is_th(t):
                o = shapes.get(other)
                if o is None:
                    return True                          # no outline to clear it: keep the conservative verdict
                if any(pz.intersects(o) for pz in _pad_shapes(t)):
                    return True
        return False

    cross_side = 0
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = cys[names[i]][0], cys[names[j]][0]
            ov = rect_overlap(a, b)
            if ov <= 1e-6:
                continue
            if not _same_side_or_th_contact(names[i], names[j]):
                cross_side += 1
                continue
            rec = {"pair": [names[i], names[j]], "area_mm2": round(ov, 4),
                   "shape": "bbox"}
            sa, sb = shapes.get(names[i]), shapes.get(names[j])
            if sa is not None and sb is not None:
                try:
                    true_ov = sa.intersection(sb).area
                except Exception:                  # noqa: BLE001
                    true_ov = ov
                if true_ov <= 1e-6:
                    # the boxes touch, the packages do not
                    cleared.append({"pair": rec["pair"],
                                    "bbox_area_mm2": rec["area_mm2"],
                                    "gap_mm": round(sa.distance(sb), 3)})
                    continue
                rec["area_mm2"] = round(true_ov, 4)
                rec["bbox_area_mm2"] = round(ov, 4)
                rec["shape"] = "outline"
            overlaps.append(rec)
    overlaps.sort(key=lambda o: -o["area_mm2"])
    cleared.sort(key=lambda o: -o["bbox_area_mm2"])
    rep["hard"]["courtyard_overlaps"] = {
        "count": len(overlaps), "total_area_mm2": round(
            sum(o["area_mm2"] for o in overlaps), 4), "worst": overlaps[:10],
        "shape_exact": n_exact, "shape_total": len(shapes),
        "cleared_by_outline": len(cleared), "cleared": cleared[:10],
        "margin_mm": args.courtyard_margin,
        "cross_side_skipped": cross_side,
        "margin_level": IPC_LEVEL.get(round(args.courtyard_margin, 3),
                                      "not an IPC-7351B level"),
        "at_other_levels": overlaps_at_levels(snap, overlaps)
        if overlaps else {}}

    # --- mounting holes ---------------------------------------------------
    # A screw needs its HEAD and often a standoff, not just its barrel: the
    # keep-out radius is (hole/2 + SCREW_HEAD_MM), not the hole radius. A part
    # inside it is unbuildable, so this is HARD.
    holes = snap.get("mounting_holes_mm") or []
    hole_hits = []
    for hx, hy, hd in holes:
        keep = hd / 2.0 + SCREW_HEAD_MM
        for des, (bb, _s) in cys.items():
            dx = max(bb[0] - hx, hx - bb[2], 0.0)
            dy = max(bb[1] - hy, hy - bb[3], 0.0)
            gap = math.hypot(dx, dy)
            if gap < keep:
                hole_hits.append({"designator": des,
                                  "hole_mm": [hx, hy], "gap_mm": round(gap, 3),
                                  "needs_mm": round(keep, 3)})
    hole_hits.sort(key=lambda r: r["gap_mm"])
    rep["hard"]["mounting_holes"] = (
        None if not holes else {"count": len(hole_hits), "holes": len(holes),
                                "worst": hole_hits[:10]})

    # --- domain intent ----------------------------------------------------
    # Thermal / RF / magnetic keep-aways cannot be derived from a netlist or
    # from geometry -- they are domain facts about what the parts ARE. Left
    # inline in a solver they get re-typed (differently) every session; the
    # 2026-08-23 LDO search produced two wrong answers because its keep-away
    # sets were ad-hoc. boards/<b>/placement-intent.json makes them data.
    rep["intent"] = None
    intent = getattr(args, "_intent", None)
    if intent:
        rows = []
        for rule in intent.get("separations", []):
            need = float(rule.get("min_mm", 0.0))
            sev = rule.get("severity", "warn")
            worst = None
            for a in rule.get("from", []):
                for b in rule.get("to", []):
                    if a == b or a not in cys or b not in cys:
                        continue
                    g = rect_gap(cys[a][0], cys[b][0])
                    if worst is None or g < worst[0]:
                        worst = (g, a, b)
            if worst is None:
                continue
            rows.append({"id": rule.get("id", "?"), "gap_mm": round(worst[0], 3),
                         "need_mm": need, "pair": [worst[1], worst[2]],
                         "severity": sev, "ok": worst[0] >= need,
                         "kind": "apart", "why": rule.get("why", "")})

        # --- keep-CLOSE ----------------------------------------------------
        # Separations alone cannot express the single most important placement
        # rule a switching regulator has: the hot-loop input ceramic must be
        # the CLOSEST part of all. stratos2 2026-08-24 had VREG_LX 4.88 mm and
        # C_VIN 4.31 mm from their pins while every geometric gate passed and
        # the routing brief's "shortest possible, no vias" went unenforced --
        # a directive in a document is not a gate (AGENTS.md).
        #
        # Measured PAD-to-PAD on the shared net, not courtyard-to-courtyard:
        # what carries the current is the pad, and a package-edge measurement
        # both understates a big part and cannot tell which terminal matters.
        padnets = {}
        for comp in snap["components"]:
            for pd in comp["pads"]:
                if pd.get("net"):
                    padnets.setdefault((comp["des"], pd["net"]), []).append(
                        pd["at_mm"])
        # A `pin` narrows `from` to ONE pad. Without it the rule resolves by
        # NET, and a supply net is on many pins -- so "CIN within 2 mm of
        # VREG_VIN" became "within 2 mm of any of six +3V3 pins", which is
        # trivially satisfiable. BUCK-HOTLOOP-CIN read 1.62 mm "ok" while
        # dsrules, resolving pin 49 from the datasheet pin_map, read 2.35 mm
        # FAIL on the same capacitor. Same class as
        # [[a-pin-role-is-not-its-net]]: the net a board puts on a pin is not
        # the pin's role, and a per-net check is the loosest possible reading
        # of a per-pin requirement.
        by_des_pads = {}
        for c in snap["components"]:
            for p in c["pads"]:
                by_des_pads[(c["des"], str(p.get("n")))] = p["at_mm"]
        for rule in intent.get("proximities", []):
            cap = float(rule.get("max_mm", 0.0))
            sev = rule.get("severity", "warn")
            net = rule.get("net")
            a, b = rule.get("from"), rule.get("to")
            pin = rule.get("pin")
            if pin is not None:
                anchor = by_des_pads.get((a, str(pin)))
                pa = [anchor] if anchor else []
                where = f"{a}.{pin}"
            else:
                pa = padnets.get((a, net), [])
                where = f"{a} on {net}"
            pb = padnets.get((b, net), [])
            if not pa or not pb:
                rows.append({"id": rule.get("id", "?"), "gap_mm": None,
                             "need_mm": cap, "pair": [a, b], "severity": sev,
                             "ok": None, "kind": "close",
                             "why": f"UNMEASURED -- no pad at {where} or no "
                                    f"{net} pad on {b}. "
                                    + rule.get("why", "")})
                continue
            d = min(math.dist(p, q) for p in pa for q in pb)
            rows.append({"id": rule.get("id", "?"), "gap_mm": round(d, 3),
                         "need_mm": cap, "pair": [a, b], "severity": sev,
                         "ok": d <= cap, "kind": "close", "net": net,
                         "pin": pin, "anchor": where,
                         "why": rule.get("why", "")})

        # ORIENTATION. Some parts have a fixed rotation for a reason that is
        # neither geometric nor electrical: a sensor's axes-to-board mapping is
        # documented, printed on silkscreen and consumed by flight software, so
        # rotating the part silently invalidates all three. Every solver here
        # is free to rotate anything it is not told to leave alone, and until
        # this rule existed there was no way to tell one -- pcbfloor turned the
        # BMI088 block 90 degrees and every geometric gate stayed green.
        by_des = {c["des"]: c for c in snap["components"]}
        for rule in intent.get("orientations", []):
            des = rule.get("part")
            sev = rule.get("severity", "error")
            want = rule.get("rotation")
            comp = by_des.get(des)
            if comp is None or want is None:
                rows.append({"id": rule.get("id", "?"), "gap_mm": None,
                             "need_mm": want, "pair": [des, "-"],
                             "severity": sev, "ok": None, "kind": "rot",
                             "why": f"UNMEASURED -- {des} is not on the board. "
                                    + rule.get("why", "")})
                continue
            got = round(float(comp.get("rot", 0)) % 360, 3)
            want_n = round(float(want) % 360, 3)
            ok = abs(got - want_n) < 0.5 or abs(got - want_n - 360) < 0.5
            side_want = rule.get("layer")
            side_got = "BOTTOM" if comp.get("layer") == 2 else "TOP"
            if side_want and side_want.upper() != side_got:
                ok = False
            rows.append({"id": rule.get("id", "?"), "gap_mm": got,
                         "need_mm": want_n, "pair": [des, side_got],
                         "severity": sev, "ok": ok, "kind": "rot",
                         "why": rule.get("why", "")})

        rep["intent"] = {
            "rules": rows,
            "errors": sum(1 for r in rows if r["ok"] is False
                          and r["severity"] == "error"),
            "warns": sum(1 for r in rows if r["ok"] is False
                         and r["severity"] == "warn"),
            "unmeasured": sum(1 for r in rows if r["ok"] is None),
            "manual": intent.get("manual", [])}

    poly = outline_polygon(snap.get("outline_segments_mm") or [])
    if poly:
        outside, close = [], []
        for des, (bb, _s) in cys.items():
            corners = [(bb[0], bb[1]), (bb[0], bb[3]),
                       (bb[2], bb[1]), (bb[2], bb[3])]
            if not all(_inside(poly, p) for p in corners):
                outside.append(des)
                continue
            edges = [(poly[k], poly[(k + 1) % len(poly)])
                     for k in range(len(poly))]
            d = min(_seg_pt(a, b, p) for a, b in edges for p in corners)
            if d < args.edge_clearance:
                close.append({"des": des, "clearance_mm": round(d, 3)})
        close.sort(key=lambda c: c["clearance_mm"])
        rep["hard"]["outside_outline"] = sorted(outside)
        rep["hard"]["edge_clearance"] = {
            "threshold_mm": args.edge_clearance, "violations": close[:15],
            "count": len(close)}
    else:
        # "no outline" and "outline has a gap" are different states that lead
        # to different actions (draw one vs repair one), so do not report them
        # with the same sentence.
        rep["notes"].append(
            ("this board has NO outline primitives on the board-outline layer "
             "-- there is nothing to be inside of"
             if not snap.get("outline_segments_mm") else
             "board outline did not close into a ring (gap, or arc/polyline "
             "segments this reader does not chain yet)")
            + " -- containment and edge clearance were SKIPPED; they are "
              "unmeasured, not passing")
        rep["hard"]["outside_outline"] = None
        rep["hard"]["edge_clearance"] = None

    # ---- COST -----------------------------------------------------------
    nets = collect_nets(snap)
    planes = classify_planes(nets, args.plane_net, not args.no_auto_plane)
    signal = {n: v for n, v in nets.items()
              if n not in planes and len(v) >= 2}
    rep["notes"].append(
        f"{len(signal)} signal net(s) scored; {len(planes)} plane/power net(s) "
        f"excluded ({', '.join(sorted(planes)[:8])}"
        f"{'...' if len(planes) > 8 else ''})")

    hpwl = mst_total = 0.0
    per_net_mst = {}
    for name, pins in signal.items():
        xs = [p["at"][0] for p in pins]
        ys = [p["at"][1] for p in pins]
        hpwl += (max(xs) - min(xs)) + (max(ys) - min(ys))
        pts = [p["at"] for p in pins]
        edges = mst_edges(pts)
        per_net_mst[name] = [(pts[i], pts[j]) for i, j, _d in edges]
        mst_total += sum(d for _i, _j, d in edges)
    rep["cost"]["hpwl_mm"] = round(hpwl, 2)
    rep["cost"]["mst_mm"] = round(mst_total, 2)

    crossings = 0
    flat = [(n, e) for n, es in per_net_mst.items() for e in es]
    for i in range(len(flat)):
        n1, (a, b) = flat[i]
        for j in range(i + 1, len(flat)):
            n2, (c, d) = flat[j]
            if n1 == n2:
                continue
            if _intersects(a, b, c, d):
                crossings += 1
    rep["cost"]["mst_crossings"] = crossings

    # net-separation margin (NS-Place)
    hulls = {n: hull([p["at"] for p in pins]) for n, pins in signal.items()}
    bboxes = {n: (min(p[0] for p in h), min(p[1] for p in h),
                  max(p[0] for p in h), max(p[1] for p in h))
              for n, h in hulls.items() if h}
    pairs = []
    keys = sorted(hulls)
    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            a, b = keys[i], keys[j]
            if rect_gap(bboxes[a], bboxes[b]) > args.margin_window:
                continue
            g = hull_gap(hulls[a], hulls[b])
            if g is not None:
                pairs.append({"nets": [a, b], "margin_mm": round(g, 4)})
    pairs.sort(key=lambda p: p["margin_mm"])
    tangled = [p for p in pairs if p["margin_mm"] <= 0.0]
    rep["cost"]["net_separation"] = {
        "pairs_evaluated": len(pairs),
        "interpenetrating": len(tangled),
        "min_margin_mm": pairs[0]["margin_mm"] if pairs else None,
        "mean_margin_mm": (round(sum(p["margin_mm"] for p in pairs)
                                 / len(pairs), 4) if pairs else None),
        "worst": pairs[:15]}

    # RUDY
    if cys:
        allb = [bb for bb, _s in cys.values()]
        x0 = min(b[0] for b in allb)
        y0 = min(b[1] for b in allb)
        x1 = max(b[2] for b in allb)
        y1 = max(b[3] for b in allb)
        n = max(1, args.rudy_grid)
        cw, ch = (x1 - x0) / n or 1, (y1 - y0) / n or 1
        grid = [[0.0] * n for _ in range(n)]
        for name, pins in signal.items():
            xs = [p["at"][0] for p in pins]
            ys = [p["at"][1] for p in pins]
            # A net smaller than one grid cell occupies one cell -- clamping to
            # a tiny epsilon instead makes (w+h)/(w*h) explode: a net whose
            # pins coincide scored 2001 against a board mean of 3.7 and buried
            # every real hot cell under one degenerate one.
            w = max(max(xs) - min(xs), cw)
            h = max(max(ys) - min(ys), ch)
            dens = (w + h) / (w * h)
            ci0 = max(0, min(n - 1, int((min(xs) - x0) / cw)))
            ci1 = max(0, min(n - 1, int((max(xs) - x0) / cw)))
            cj0 = max(0, min(n - 1, int((min(ys) - y0) / ch)))
            cj1 = max(0, min(n - 1, int((max(ys) - y0) / ch)))
            for ci in range(ci0, ci1 + 1):
                for cj in range(cj0, cj1 + 1):
                    grid[cj][ci] += dens
        flat_g = [v for row in grid for v in row]
        rep["cost"]["rudy"] = {
            "grid": n, "max_cell": round(max(flat_g), 3),
            "mean_cell": round(sum(flat_g) / len(flat_g), 3)}

    # ---- DOMAIN: decoupling ---------------------------------------------
    pad_index = {}
    for c in comps:
        for p in c["pads"]:
            if p["net"]:
                pad_index.setdefault(p["net"], []).append(
                    (c["des"], len(c["pads"]), tuple(p["at_mm"])))
    decouplers = []
    for c in comps:
        if not c["des"].upper().startswith("C") or len(c["pads"]) != 2:
            continue
        nets2 = [p["net"] for p in c["pads"] if p["net"]]
        if len(nets2) != 2:
            continue
        rail = [n for n in nets2 if n not in planes]
        if len(rail) != 1:
            continue
        rail = rail[0]
        here = [tuple(p["at_mm"]) for p in c["pads"] if p["net"] == rail]
        best = None
        for des, npads, at in pad_index.get(rail, []):
            if des == c["des"] or npads < 4:
                continue
            d = min(math.dist(at, h) for h in here)
            if best is None or d < best[1]:
                best = (des, d)
        if best:
            decouplers.append({"cap": c["des"], "rail": rail, "ic": best[0],
                               "distance_mm": round(best[1], 3)})
    decouplers.sort(key=lambda d: -d["distance_mm"])
    far = [d for d in decouplers if d["distance_mm"] > args.decouple_max]
    rep["domain"]["decoupling"] = {
        "threshold_mm": args.decouple_max, "evaluated": len(decouplers),
        "over_threshold": len(far), "worst": decouplers[:10]}

    locked = [c["des"] for c in comps if c.get("lock")]
    rep["hard"]["locked_parts"] = locked
    return rep


def print_report(rep, args):
    h, c, d = rep["hard"], rep["cost"], rep["domain"]
    doc = rep.get("doc") or {}
    print(f"placement score -- doc {doc.get('uuid') or 'offline snapshot'} "
          f"({rep.get('captured') or 'unknown capture time'})")
    for n in rep["notes"]:
        print(f"  note: {n}")

    print("\nHARD (target 0)")
    ov = h["courtyard_overlaps"]
    print(f"  courtyard overlaps       {ov['count']:5}  "
          f"total {ov['total_area_mm2']} mm2")
    if ov.get("margin_mm") is not None:
        print(f"      courtyard excess {ov['margin_mm']:.2f} mm = "
              f"{ov.get('margin_level','-')}  -- a CHOICE of density class, "
              f"not a fab limit")
    for o in ov["worst"][:5]:
        tag = "" if o.get("shape") == "outline" else "  [bbox only]"
        print(f"      {o['pair'][0]} <-> {o['pair'][1]}  "
              f"{o['area_mm2']} mm2{tag}")
    # NB `lvl`, not `d` -- `d` is rep["domain"], bound at the top of this
    # function and read 100 lines below. Shadowing it here made the DOMAIN
    # section raise KeyError('decoupling'), and I missed it because I
    # verified this change through a grep that filtered the traceback out.
    for lv, lvl in sorted((ov.get("at_other_levels") or {}).items(),
                          reverse=True):
        print(f"      at {lv} mm ({lvl['level']}): {lvl['cleared']} of "
              f"{ov['count']} clear, {lvl['still_overlapping']} remain"
              + (f" -- {', '.join(a + '/' + b for a, b in lvl['pairs'][:4])}"
                 if lvl["still_overlapping"] else ""))
    if ov.get("shape_total"):
        print(f"      courtyard shape: {ov['shape_exact']}/"
              f"{ov['shape_total']} real outlines, "
              f"{ov['cleared_by_outline']} pair(s) cleared by outline "
              f"(box overlapped, package did not)")
        for o in ov.get("cleared", [])[:3]:
            print(f"        clear  {o['pair'][0]} <-> {o['pair'][1]}  "
                  f"gap {o['gap_mm']} mm (box said {o['bbox_area_mm2']} mm2)")
    it = rep.get("intent")
    if it is not None:
        print()
        print("INTENT (boards/<b>/placement-intent.json -- domain keep-aways")
        print("        and keep-closes no geometric gate can derive)")
        for r in it["rules"]:
            if r["ok"] is None:
                mark, val = "??  ", "  n/a  "
            else:
                mark = "ok  " if r["ok"] else (
                    "FAIL" if r["severity"] == "error"
                    else r["severity"].upper())
                val = f"{r['gap_mm']:7.2f}"
            kind = r.get("kind")
            if kind == "rot":
                print(f"  {mark} {r['id']:22s} {r['pair'][0]:>8s} -> "
                      f"{r['pair'][1]:<8s} {val} deg "
                      f"(need =={r['need_mm']})")
                if r["ok"] is None:
                    print(f"       {r['why'][:96]}")
                continue
            op = "<=" if kind == "close" else ">="
            # Say which anchor was measured. "on +3V3" and "from pin 49" are
            # different questions and the looser one used to print as if it
            # were the requirement.
            if r.get("pin") is not None:
                net = f" from pin {r['pin']}"
            else:
                net = f" on {r['net']} (ANY pin)" if r.get("net") else ""
            print(f"  {mark} {r['id']:22s} {r['pair'][0]:>8s} -> "
                  f"{r['pair'][1]:<8s} {val} mm "
                  f"(need {op}{r['need_mm']}{net})")
            if r["ok"] is None:
                print(f"       {r['why'][:96]}")
        if it["manual"]:
            print("  MANUAL -- not checkable here:")
            for m in it["manual"]:
                print(f"     [{m.get('status','?')}] {m.get('id','?')}")
        print()

    mh = h.get("mounting_holes")
    if mh is None:
        print("  mounting holes             n/a  (none found on the board)")
    else:
        print(f"  mounting-hole clash      {mh['count']:5}  "
              f"({mh['holes']} hole(s), keep-out = hole/2 + "
              f"{SCREW_HEAD_MM} mm screw head)")
        for v in mh["worst"][:5]:
            print(f"      {v['designator']} at hole "
                  f"({v['hole_mm'][0]}, {v['hole_mm'][1]})  "
                  f"gap {v['gap_mm']} mm, needs {v['needs_mm']} mm")
    if h["outside_outline"] is None:
        print("  outside outline            n/a  (see note above)")
        print("  edge clearance             n/a")
    else:
        print(f"  outside outline          {len(h['outside_outline']):5}"
              f"  {', '.join(h['outside_outline'][:8])}")
        ec = h["edge_clearance"]
        print(f"  edge clearance <{ec['threshold_mm']} mm    "
              f"{ec['count']:5}")
        for v in ec["violations"][:5]:
            print(f"      {v['des']}  {v['clearance_mm']} mm")
    print(f"  locked parts             {len(h['locked_parts']):5}  "
          f"{', '.join(h['locked_parts'][:8])}")

    print("\nCOST (rank, never gate)")
    print(f"  HPWL                     {c['hpwl_mm']:10.2f} mm")
    print(f"  rat's-nest MST           {c['mst_mm']:10.2f} mm")
    print(f"  MST crossings            {c['mst_crossings']:10}")
    ns = c["net_separation"]
    print(f"  net-separation margin    min {ns['min_margin_mm']} mm, "
          f"mean {ns['mean_margin_mm']} mm over {ns['pairs_evaluated']} pair(s)")
    print(f"      interpenetrating nets  {ns['interpenetrating']}  "
          f"(hulls overlap -- the router must cross them)")
    for p in ns["worst"][:8]:
        print(f"      {p['nets'][0]:>14} <-> {p['nets'][1]:<14} "
              f"{p['margin_mm']:8.3f} mm")
    if "rudy" in c:
        print(f"  RUDY {c['rudy']['grid']}x{c['rudy']['grid']} grid       "
              f"max {c['rudy']['max_cell']}, mean {c['rudy']['mean_cell']}")

    dc = d["decoupling"]
    print(f"\nDOMAIN\n  decoupling: {dc['over_threshold']}/{dc['evaluated']} "
          f"cap(s) further than {dc['threshold_mm']} mm from their IC pin")
    for x in dc["worst"][:6]:
        print(f"      {x['cap']:>6} -> {x['ic']:<6} on {x['rail']:<10} "
              f"{x['distance_mm']:6.2f} mm")


def main(argv):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--from", dest="src", help="score a saved snapshot (no bridge)")
    p.add_argument("--board", help="board name; defaults --save/--from to "
                                   "boards/<board>/pcb-live.json")
    p.add_argument("--save", nargs="?", const=True,
                   help="write the snapshot (path, or bare with --board)")
    p.add_argument("--json", action="store_true", help="machine-readable report")
    p.add_argument("--courtyard-margin", type=float, default=0.25,
                   help="mm added around copper when no measured courtyard "
                        "exists (IPC-7351 density B excess; default 0.25)")
    p.add_argument("--edge-clearance", type=float, default=0.5,
                   help="mm; SOP wants body >=2.5 mm from the edge for JLC "
                        "assembly -- raise this for an assembled board")
    p.add_argument("--decouple-max", type=float, default=3.0,
                   help="mm; SOP: <=1-2 ideal, <3-5 acceptable")
    p.add_argument("--margin-window", type=float, default=10.0,
                   help="mm; only net pairs whose hulls are within this "
                        "distance are evaluated for separation")
    p.add_argument("--rudy-grid", type=int, default=24)
    p.add_argument("--plane-net", action="append", default=[],
                   help="force a net to be treated as a plane (repeatable)")
    p.add_argument("--no-auto-plane", action="store_true",
                   help="do not auto-detect ground/plane nets by name or share")
    args = p.parse_args(argv)

    src = args.src
    if not src and args.board and not args.save:
        cand = ROOT / "boards" / args.board / "pcb-live.json"
        if cand.exists():
            src = str(cand)

    if src:
        path = pathlib.Path(src)
        snap = json.loads(path.read_text(encoding="utf-8"))
        if path.stat().st_mtime < pathlib.Path(__file__).stat().st_mtime:
            print("WARNING: this snapshot predates placescore.py -- it may "
                  "have been captured before the current metrics existed. "
                  "Re-capture before trusting a comparison.\n",
                  file=sys.stderr)
    else:
        snap = read_live()
        if args.save:
            out = (ROOT / "boards" / args.board / "pcb-live.json"
                   if args.save is True else pathlib.Path(args.save))
            if args.save is True and not args.board:
                sys.exit("--save with no path needs --board")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(snap, indent=2), encoding="utf-8")
            print(f"snapshot -> {out}", file=sys.stderr)

    if not snap.get("components"):
        sys.exit("snapshot has no components")

    # domain intent is per-board data, not a solver constant
    args._intent = None
    if args.board:
        f = ROOT / "boards" / args.board / "placement-intent.json"
        if f.is_file():
            try:
                args._intent = json.loads(f.read_text(encoding="utf-8"))
            except ValueError as e:
                print(f"placement-intent.json is not valid JSON: {e}")

    rep = score(snap, args)
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        print_report(rep, args)

    hard = rep["hard"]
    fails = hard["courtyard_overlaps"]["count"]
    unmeasured = []
    if hard["outside_outline"] is None:
        unmeasured.append("containment")
    else:
        fails += len(hard["outside_outline"])
    if hard["edge_clearance"] is None:
        unmeasured.append("edge clearance")
    else:
        fails += hard["edge_clearance"]["count"]
    it = rep.get("intent")
    if it:
        fails += it["errors"]
    mh = hard.get("mounting_holes")
    if mh is None:
        unmeasured.append("mounting-hole clearance (none found on the board)")
    else:
        fails += mh["count"]
    if not CACHE.exists():
        unmeasured.append("real courtyards")
    # A copper-only courtyard cannot see an overhanging package, so the
    # overlap check did not fully run for those parts. That is UNMEASURED,
    # not passing -- exactly the distinction this verdict exists to make.
    if rep.get("body_missing"):
        unmeasured.append(
            f"package bodies for {rep['body_missing']} part(s) "
            "(run pcbmetrics.py bodies)")
    rep["hard"]["unmeasured"] = unmeasured

    if not args.json:
        # A bare PASS over checks that never ran is the failure mode this
        # whole pipeline exists to avoid -- an unmeasured check is not a
        # passing one, so the verdict has to carry what it could not see.
        verdict = "PASS" if not fails else f"{fails} hard violation(s)"
        if unmeasured:
            verdict += f" -- but {len(unmeasured)} check(s) UNMEASURED: " \
                       f"{', '.join(unmeasured)}"
        print(f"\nVERDICT: {verdict}")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
