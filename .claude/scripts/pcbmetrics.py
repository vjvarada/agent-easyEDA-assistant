#!/usr/bin/env python3
"""pcbmetrics.py -- measured footprint geometry for the PCB placement pipeline.

Step 1 of knowledge/pcb-placement-pipeline.md Part 7. Nothing else in that
pipeline is trustworthy until this lands, for one reason: **a mis-rotated part
has perfectly legal geometry**, so every downstream gate passes while the board
is wrong. The schematic side already paid for this -- mirror turned out to be
x-negation applied BEFORE rotation, only one module read the flag, and mirrored
parts routed 20-40 units wrong while every check stayed green (memory:
easyeda-mirror-is-x-negation-and-was-unread). schsync separately had to
normalise a rotation that reads back MIRRORED from what create() was given
(0->0, 90->270, 270->90).

So this script does not encode a convention. It **fits** one:

    probe     rotate a real component through 0/90/180/270 on both sides,
              read the pads back each time, and fit all 8 candidate
              transforms (mirror axis x2, mirror order x2, rotation sense x2).
              The winner and every loser's residual are printed and written to
              cache/footprint-transform.json, so the answer is evidence rather
              than assertion. MUTATES the board -- checkpoints first, restores
              the component afterwards, and verifies the restore.

    measure   read-only: back every component's pads and bbox out of absolute
              board coordinates into its OWN frame using the fitted transform,
              and cache them per FOOTPRINT (several LCSC codes share one).
              Refuses to run until probe has established the transform.

    verify    the P1 gate: re-predict every cached footprint's absolute pad
              coordinates from origin+rotation+side and diff against the live
              read. Round-trip residual is the only proof the cache is usable.

    status    what is cached, and whether the transform is still golden.

Usage:
    python .claude/scripts/pcbmetrics.py probe --designator U1
    python .claude/scripts/pcbmetrics.py measure --all
    python .claude/scripts/pcbmetrics.py verify
    python .claude/scripts/pcbmetrics.py status

Units: the EasyEDA PCB API speaks mil; plans and this cache speak mm.
Traps handled: pad HOLE size reads 10x too small through
getAllPinsByPrimitiveId (memory: easyeda-pad-hole-accessor) -- hole data is
therefore recorded as `hole_mm_unverified` and must not be used for keepouts
until re-read via pcb_PrimitivePad.get(); writes report success and revert, so
every modify() is read-back confirmed (memory:
easyeda-writes-need-readback-not-return-value); the bridge rejects \\n inside JS
string literals, so no JS below builds a newline-joined string.
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import re
import os
import sys
import time

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = pathlib.Path(__file__).resolve().parent
CACHE_DIR = pathlib.Path(os.environ.get("AGENT_CACHE_DIR") or (HERE / "cache"))  # KiCad fork: AGENT_CACHE_DIR selects the cache set
sys.path.insert(0, str(HERE))

from edabridge import ex, exj, preflight, DOC_PCB, DOC_FOOTPRINT  # noqa: E402

CACHE = CACHE_DIR / "footprint-metrics.json"
TRANSFORM = CACHE_DIR / "footprint-transform.json"

MM = 0.0254            # 1 mil in mm; API coordinates are mil
TOP, BOTTOM = 1, 2
ROTS = (0, 90, 180, 270)

# Residual at or below which two coordinates are "the same point".
#
# MEASURED, not chosen: the API reports component-pad coordinates quantised to
# 0.1 mil = 0.00254 mm, while the component ORIGIN keeps full precision (U12:
# origin -904.0574, every pad an exact 0.1 multiple). So a local offset
# (pad - origin) already carries ~0.0025 mm of quantisation, and comparing a
# predicted offset against a read-back one carries about that again.
#
# The first value tried here was 0.002 mm -- finer than the instrument. It made
# the CORRECT transform fail at 0.0029 mm while the wrong ones sat at 3.30 mm,
# i.e. a 1000x-clear answer reported as "no candidate fits". Exactly the error
# recorded in memory convergence-check-must-not-outresolve-the-correction.
# 0.008 mm is ~3x the quantisation floor and still ~400x below the gap that
# separates the right transform from every wrong one.
TOL_MM = 0.008         # ~0.3 mil


def mm(v_mil: float) -> float:
    return round(v_mil * MM, 5)


# --------------------------------------------------------------------------
# candidate transforms
#
# A component's pad sits at   abs = origin + T(local, rot, side).
# `local` is the pad offset in the footprint's own frame (what we cache).
# Which T EasyEDA actually uses is exactly what `probe` decides.
#
# axis  : which coordinate a bottom-side flip negates
# order : is the flip applied before or after the rotation
# sense : y-down clockwise (what coppergen.transform uses for drawn copper,
#         verified there for geometry WE create -- not necessarily for how
#         pads of a rotated component are REPORTED) vs standard CCW.
# --------------------------------------------------------------------------
CANDIDATES = [
    {"axis": axis, "order": order, "sense": sense}
    for axis in ("x", "y")
    for order in ("before", "after")
    for sense in ("ydown_cw", "math_ccw")
]


def apply_transform(local, rot, mirrored, cand):
    """local (lx, ly) -> offset from the component origin, same units in/out."""
    lx, ly = local
    if mirrored and cand["order"] == "before":
        lx, ly = (-lx, ly) if cand["axis"] == "x" else (lx, -ly)
    th = math.radians(rot)
    cos, sin = math.cos(th), math.sin(th)
    if cand["sense"] == "ydown_cw":
        rx = lx * cos + ly * sin
        ry = -lx * sin + ly * cos
    else:
        rx = lx * cos - ly * sin
        ry = lx * sin + ly * cos
    if mirrored and cand["order"] == "after":
        rx, ry = (-rx, ry) if cand["axis"] == "x" else (rx, -ry)
    return rx, ry


def invert_transform(offset, rot, mirrored, cand):
    """Absolute offset from origin -> local footprint-frame coordinate."""
    ox, oy = offset
    if mirrored and cand["order"] == "after":
        ox, oy = (-ox, oy) if cand["axis"] == "x" else (ox, -oy)
    th = math.radians(rot)
    cos, sin = math.cos(th), math.sin(th)
    if cand["sense"] == "ydown_cw":
        # inverse of [[cos, sin], [-sin, cos]]
        lx = ox * cos - oy * sin
        ly = ox * sin + oy * cos
    else:
        lx = ox * cos + oy * sin
        ly = -ox * sin + oy * cos
    if mirrored and cand["order"] == "before":
        lx, ly = (-lx, ly) if cand["axis"] == "x" else (lx, -ly)
    return lx, ly


def cand_name(c) -> str:
    return f"mirror-{c['axis']}-{c['order']}/{c['sense']}"


_FITTED = None


def fitted_transform():
    """The probed rotation/mirror convention; loads once, fails loudly."""
    global _FITTED
    if _FITTED is None:
        if not TRANSFORM.exists():
            raise SystemExit(
                "no fitted transform -- run pcbmetrics.py probe first")
        _FITTED = json.loads(
            TRANSFORM.read_text(encoding="utf-8"))["fitted"]
    return _FITTED


def outline_local(entry: dict, margin: float = 0.25) -> list:
    """The box a part actually occupies: copper+IPC excess UNION the body.

    Neither half is sufficient on its own, and picking one was wrong twice:

    * copper alone ignores parts whose BODY dwarfs their pads. Measured here:
      a CR2032 holder is 44.7 mm2 of copper and 566 mm2 of body (12.7x), a
      TH screw terminal 7.7 vs 65.8 mm2 (8.5x). Floorplanning or spacing
      those on copper puts a neighbour underneath the plastic.
    * body alone (api_bbox) ignores that copper often extends BEYOND the
      body -- U4's pads reach 11.4 mm across a 10.1 mm package -- and it
      also carries silkscreen margin, which is not a keep-out. Using it as
      the courtyard reported 13 false overlaps on a provably clear board.

    `body_mm` is api_bbox by default, which INCLUDES silk and therefore
    overstates fine-pitch SMD bodies slightly (U4: 0.8 mm, on one side).
    There is no assembly-layer outline to read -- getPrimitivesInRegion
    returns the component itself, not its child primitives -- and footprint
    names cannot be used either: U2 is named L4.5-W3.0 but sits 2.6 mm wide
    by 4.6 mm tall, so the name's L/W does not map to the placed axes.
    Override `body_mm` per footprint in the cache where the difference
    actually costs something.
    """
    cu = entry["pad_extent_mm"]
    box = [cu[0] - margin, cu[1] - margin, cu[2] + margin, cu[3] + margin]
    body = entry.get("body_mm")
    if body is None:
        # No measured body (run `pcbmetrics.py bodies`). Fall back to
        # api_bbox, but ONLY when it dwarfs the copper: api_bbox is
        # body+SILK, and silk is not a keep-out -- taking it unconditionally
        # reported 13 false overlaps off U4's one-sided 0.8 mm silk overhang.
        # Measured area ratios split cleanly: true body-dominated parts sit
        # far above 1.5x (XH connector 6.0x, CR2032 holder 9.9x), silk
        # margin sits below 1.3x (U4 1.06x, 0402 1.27x).
        cand = entry.get("api_bbox_mm")
        if cand:
            a_box = (box[2] - box[0]) * (box[3] - box[1])
            a_cand = (cand[2] - cand[0]) * (cand[3] - cand[1])
            if a_box > 0 and a_cand / a_box > 1.5:
                body = cand
    if body:
        # THE MARGIN MUST APPLY TO THE BODY TOO. It used to be added only to
        # the copper extent, and the body was then unioned in RAW -- so for
        # any part whose body dominates its pads (CR2032 holder, TH
        # connectors, USB-C, the GNSS module) the courtyard came back with
        # ZERO clearance on its dominant edge, and "0 courtyard overlaps"
        # meant "nothing is literally interpenetrating". Found 2026-08-23 by
        # the user's eye: U10 (SOIC-16 RTC) sat 0.054 mm from BT1's plastic
        # and every gate passed it, because BT1's courtyard WAS its body.
        #
        # Only a MEASURED body earns the margin. The api_bbox fallback below
        # already carries silkscreen, which is not a keep-out, so inflating
        # it again would re-create the 13 false overlaps that fallback was
        # written to avoid.
        m = margin if entry.get("body_source") == "shape" else 0.0
        box = [min(box[0], body[0] - m), min(box[1], body[1] - m),
               max(box[2], body[2] + m), max(box[3], body[3] + m)]
    # KiCad fork: a footprint's own F.CrtYd is what `kicad-cli pcb drc` checks
    # (courtyards_overlap), and it already carries the vendor's IPC excess. The
    # gates must not call a placement clean that KiCad then rejects (n600,
    # 2026-09-11: placescore 0 overlaps, KiCad 42), so the courtyard layer is
    # unioned in as-is. EasyEDA caches carry no `courtyard_mm`; nothing changes there.
    crt = entry.get("courtyard_mm")
    if crt:
        box = [min(box[0], crt[0]), min(box[1], crt[1]), max(box[2], crt[2]), max(box[3], crt[3])]
    # A `BD<d>` in the footprint NAME is a body DIAMETER, and a diameter is the one dimension a
    # name can state that does not depend on which way the part is turned -- so the objection
    # above ("U2 is named L4.5-W3.0 but sits 2.6 x 4.6") does not apply to it. It is the only
    # record of the body for a round can whose outline is drawn on SILK alone:
    #   CAP-SMD_BD6.3-L6.6-W6.6 (a 470 uF electrolytic) has F.Fab 6.20 x 1.32 -- a sliver, not a
    #   can -- and F.CrtYd 9.54 x 4.20, so the union above returns 4.20 mm in y for a body that
    #   is 6.75 mm across. The can overhangs its own courtyard by 1.28 mm per side and every gate
    #   that reads this function is blind to it. Found 2026-09-16 by the user's eye, on a render:
    #   a neighbour seated legally against that courtyard sat inside the can (C6 x C17, 1.45 mm2).
    # Silk is still NOT taken as a keep-out in general -- that is what the api_bbox fallback above
    # was written to avoid -- only this axis-independent diameter is.
    m = re.search(r"BD([\d.]+)", str(entry.get("name") or ""))
    if m:
        try:
            r = float(m.group(1)) / 2.0
        except ValueError:
            r = 0.0
        if r > 0:
            # centred on the pad field, which is where the can sits
            cu0 = entry["pad_extent_mm"]
            cx, cy = (cu0[0] + cu0[2]) / 2.0, (cu0[1] + cu0[3]) / 2.0
            box = [min(box[0], cx - r), min(box[1], cy - r),
                   max(box[2], cx + r), max(box[3], cy + r)]
    return box


def _shapely():
    """shapely, or (None, None) when it is not installed.

    Every caller falls back to the bbox courtyard, which is CONSERVATIVE --
    it over-states the keep-out, so a missing shapely can only cost you a
    false overlap report, never a missed collision.
    """
    try:
        from shapely.geometry import Polygon, box
        from shapely.ops import unary_union
    except ImportError:                       # pragma: no cover
        return None, None
    return (Polygon, box), unary_union


def keepout_local(entry: dict, margin: float = 0.25):
    """The part's TRUE keep-out in the component frame, as a shapely polygon.

    Same union as `outline_local` -- copper+IPC excess UNION body+IPC excess
    -- but the body is its real OUTLINE rather than that outline's bounding
    box, and the result is a polygon rather than a rectangle.

    Why this exists (2026-08-23, the user's eye again): BT1's CR2032 holder
    is a 22.17 mm DISC with a 3.3 mm tab. Its bbox is 24.74 x 22.17, so the
    rectangle claims ~2.5 mm of plastic in each corner that is not there.
    Every gate then pushed neighbours out of space that was free, and the
    RTC (U10) could not be brought in to where it visibly fits.

    Returns None when shapely is missing or the footprint has no measured
    outline; callers must then use `outline_local`. Never return a shape
    for a body we only know as a box -- silently swapping a rectangle for
    itself buys nothing and hides which parts are still approximate.
    """
    geom, union = _shapely()
    if geom is None:
        return None
    poly = entry.get("body_poly_mm")
    if not poly or entry.get("body_source") != "shape":
        return None
    Polygon, box = geom
    cu = entry.get("pad_extent_mm")
    parts = []
    if cu:
        parts.append(box(cu[0], cu[1], cu[2], cu[3]).buffer(margin,
                                                            join_style=2))
    for ring in poly:
        if len(ring) < 3:
            continue
        p = Polygon(ring)
        if not p.is_valid:
            # self-intersecting ring (an arc sampled back over itself);
            # buffer(0) is the standard repair and keeps the area
            p = p.buffer(0)
        if p.is_empty:
            continue
        parts.append(p.buffer(margin, join_style=2))
    crt = entry.get("courtyard_mm")
    if crt:                        # KiCad F.CrtYd: the DRC keep-out, taken as-is
        parts.append(box(crt[0], crt[1], crt[2], crt[3]))
    if not parts:
        return None
    out = union(parts)
    return out if not out.is_empty else None


def keepout_world(entry: dict, at, rot, mirrored, margin: float = 0.25,
                  cand: dict | None = None):
    """`keepout_local` placed on the board: fitted transform, then translate.

    The transform is the PROBED one (`pcbmetrics probe`), never a hand
    convention -- a hand-written one scored a 3.9 mm2 phantom overlap on a
    provably clear board.
    """
    local = keepout_local(entry, margin)
    if local is None:
        return None
    if cand is None:
        cand = fitted_transform()
    cx, cy = at

    def place(ring):
        out = []
        for lx, ly in ring:
            rx, ry = apply_transform((lx, ly), rot, mirrored, cand)
            out.append((cx + rx, cy + ry))
        return out

    from shapely.geometry import Polygon, MultiPolygon
    polys = (list(local.geoms) if isinstance(local, MultiPolygon)
             else [local])
    moved = [Polygon(place(p.exterior.coords),
                     [place(h.coords) for h in p.interiors])
             for p in polys]
    return moved[0] if len(moved) == 1 else MultiPolygon(moved)


def poly_coverage(cache: dict | None = None) -> dict:
    """How many measured bodies carry a real OUTLINE, not just a bbox."""
    if cache is None:
        cache = (json.loads(CACHE.read_text(encoding="utf-8"))
                 if CACHE.exists() else {})
    fps = cache.get("footprints", {}) if cache else {}
    shaped = [k for k, v in fps.items() if v.get("body_source") == "shape"]
    poly = [k for k in shaped if fps[k].get("body_poly_mm")]
    return {"shaped": len(shaped), "poly": len(poly),
            "bbox_only": sorted((fps[k].get("name") or k)
                                for k in shaped
                                if not fps[k].get("body_poly_mm"))}


def cache_coverage(cache: dict | None = None) -> dict:
    """Which PASSES have populated the footprint cache.

    The cache is built by two independent commands -- `measure` (pads) and
    `bodies` (the layer-48 package outline) -- and a partial cache is the
    dangerous state, not an empty one. `outline_local` = copper UNION body,
    so an entry with no `body_mm` silently yields a copper-only courtyard,
    which UNDERSTATES every part whose plastic or metal overhangs its pads
    (TH connectors, coin cells, USB-C and SD sockets, crystals, metal-capped
    sensors). Every downstream gate then passes a board that has real
    package interference.

    Cost of not having this, 2026-08-23: deleting the cache to fix the pad
    rotation bug dropped all 38 bodies. `measure --all` restored pads only,
    placescore kept printing "132 measured, 0 unknown / 0 courtyard
    overlaps", and two genuine overlaps stayed invisible until `bodies` ran
    -- one of them a 0402 sitting 0.072 mm inside a locked header's plastic.

    NOTE the key is `body_mm`. Probing for `body` returns None on a fully
    populated cache and reports 0% coverage, which is the right alarm for
    the wrong reason.
    """
    if cache is None:
        cache = (json.loads(CACHE.read_text(encoding="utf-8"))
                 if CACHE.exists() else {})
    fps = cache.get("footprints", {}) if cache else {}
    # body_source == "none" means `bodies` DID examine this footprint and
    # there is genuinely nothing to find (a bare test-point pad). That is
    # covered, not missing.
    with_body = [k for k, v in fps.items()
                 if v.get("body_mm") or v.get("body_source") == "none"]
    without = [k for k, v in fps.items()
               if not v.get("body_mm") and v.get("body_source") != "none"]
    return {"total": len(fps), "with_body": len(with_body),
            "without_body": len(without),
            "missing": sorted((fps[k].get("name") or k) for k in without),
            "complete": bool(fps) and not without}


def pads_deviation(a: list, b: list):
    """Worst pad displacement (mm) between two measurements of one footprint.

    None when the two do not describe the same pad set at all -- that is a
    different failure (wrong footprint under one key) and must not be reported
    as a distance.
    """
    da = {p["n"]: p["at_mm"] for p in a}
    db = {p["n"]: p["at_mm"] for p in b}
    if set(da) != set(db):
        return None
    return max((math.dist(da[n], db[n]) for n in da), default=0.0)


# --------------------------------------------------------------------------
# bridge reads
# --------------------------------------------------------------------------
def require_pcb() -> None:
    info = ex("const i = await eda.dmt_SelectControl.getCurrentDocumentInfo();"
              " return i ? {type: i.documentType, uuid: i.uuid,"
              " name: i.name} : null;")
    if not info or info.get("type") != DOC_PCB:
        sys.exit("active document is not a PCB -- open/activate the PCB tab "
                 "first (edacheck.py tells you which document is live)")
    return info


def read_components(designators=None):
    """Compact per-component read: four scalars plus footprint identity.

    Deliberately does NOT return whole component objects -- CLAUDE.md's
    measured result is that projecting fields in the JS is ~32x smaller with
    nothing lost.
    """
    want = json.dumps(sorted(designators)) if designators else "null"
    js = f"""
const want = {want};
const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
const out = [];
for (const id of ids) {{
  const c = await eda.pcb_PrimitiveComponent.get(id);
  if (!c || !c.designator) continue;
  if (want && want.indexOf(c.designator) < 0) continue;
  const fp = c.footprint || {{}};
  out.push({{id, des: c.designator, x: c.x, y: c.y,
             rot: c.rotation || 0, layer: (c.layerId ?? c.layer),
             lock: !!c.primitiveLock,
             fpUuid: fp.uuid || null, fpName: fp.name || null}});
}}
return out;"""
    return exj(js, timeout=180) or []


def read_pads(prim_ids):
    """{componentPrimitiveId: [{n, x, y, net, w, h, shape}]} in mil."""
    out = {}
    for i in range(0, len(prim_ids), 25):        # bridge is capped at 30 s
        chunk = json.dumps(prim_ids[i:i + 25])
        js = f"""
const ids = {chunk};
const out = {{}};
for (const id of ids) {{
  const pads = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id);
  // p.pad is an ARRAY [shape, width, height, rotation] in mil -- verified
  // live 2026-08-16 (["RECT", 19.7, 21.3, 0] on a 0402), NOT an object.
  // p.hole is null on SMD pads; when present its size reads 10x too small
  // through this accessor (memory: easyeda-pad-hole-accessor), which is why
  // it is stored under an _unverified name and must not drive a keepout.
  out[id] = (pads || []).map(p => {{
    const a = Array.isArray(p.pad) ? p.pad : [];
    return {{
      n: p.padNumber, x: p.x, y: p.y, net: p.net || "",
      shape: a[0] ?? null,
      w: typeof a[1] === "number" ? a[1] : null,
      h: typeof a[2] === "number" ? a[2] : null,
      padRot: typeof a[3] === "number" ? a[3] : 0,
      // THE pad rotation lives HERE, not in pad[3]. pad[3] is the shape's own
      // rotation and reads 0 on parts whose pads are demonstrably turned 90
      // deg; p.rotation is the real one, and it is ABSOLUTE -- it tracks the
      // component's rotation (verified 2026-08-23 across 8 footprints:
      // C_1V1 c90/p90, C_DV3 c0/p0, and L0603 showing a 180 deg template
      // offset). Local rotation is therefore p.rotation - component.rotation.
      rot: typeof p.rotation === "number" ? p.rotation : 0,
      hole: p.hole ? (Array.isArray(p.hole) ? p.hole[1] : null) : null,
      layer: p.layer ?? null
    }};
  }});
}}
return out;"""
        out.update(exj(js, timeout=120) or {})
    return out


def read_bboxes(prim_ids):
    """{componentPrimitiveId: [minX, minY, maxX, maxY]} in mil.

    WHAT this bbox covers -- copper only, copper+silk, or a real courtyard --
    is NOT documented and is one of the open questions in the pipeline spec.
    `measure` records it alongside the pad-derived extent so the two can be
    compared; whichever is larger is what a courtyard must be built from.
    """
    out = {}
    for i in range(0, len(prim_ids), 40):
        chunk = json.dumps(prim_ids[i:i + 40])
        js = f"""
const ids = {chunk};
const out = {{}};
for (const id of ids) {{
  const b = await eda.pcb_Primitive.getPrimitivesBBox([id]);
  out[id] = b ? [b.minX, b.minY, b.maxX, b.maxY] : null;
}}
return out;"""
        out.update(exj(js, timeout=120) or {})
    return out


def set_component(prim_id, prop, expect, tries=3):
    """modify() + read-back settle. Returns the observed state.

    A write that reports success and silently reverts is the single most
    expensive failure mode on this API (memory:
    easyeda-writes-need-readback-not-return-value), so nothing here trusts a
    return value.
    """
    for attempt in range(tries):
        exj(f"return await eda.pcb_PrimitiveComponent.modify("
            f"{json.dumps(prim_id)}, {json.dumps(prop)});", timeout=60)
        time.sleep(0.25)
        got = exj(f"const c = await eda.pcb_PrimitiveComponent.get("
                  f"{json.dumps(prim_id)});"
                  f" return c ? {{rot: c.rotation || 0,"
                  f" layer: (c.layerId ?? c.layer), x: c.x, y: c.y}} : null;")
        if not got:
            continue
        if all(abs(got.get(k, 1e9) - v) < 1e-6 if isinstance(v, (int, float))
               else got.get(k) == v for k, v in expect.items()):
            return got
    raise SystemExit(f"modify({prop}) did not stick after {tries} tries -- "
                     f"last read {got}. Restore the checkpoint before "
                     f"continuing.")


def checkpoint(note):
    import urllib.request
    try:
        req = urllib.request.Request(
            "http://localhost:3737/api/checkpoint",
            data=json.dumps({"note": note}).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.loads(r.read()).get("id")
    except Exception:
        return None


# --------------------------------------------------------------------------
# probe -- the experiment
# --------------------------------------------------------------------------
def cmd_probe(args):
    doc = require_pcb()
    comps = read_components([args.designator])
    if not comps:
        sys.exit(f"'{args.designator}' is not on this PCB")
    c = comps[0]
    if c["lock"]:
        sys.exit(f"{c['des']} is locked -- probe needs to rotate it; pick "
                 f"another part or unlock it deliberately")

    ck = checkpoint(f"pcbmetrics probe {c['des']}")
    if ck:
        print(f"checkpoint {ck} taken")
    elif not args.no_checkpoint:
        sys.exit("checkpoint failed (preview server down?) -- start it, or "
                 "pass --no-checkpoint to probe without a rollback point")

    orig = {"rot": c["rot"], "layer": c["layer"], "x": c["x"], "y": c["y"]}
    print(f"probing {c['des']} ({c['fpName'] or c['fpUuid']}) "
          f"from rot={orig['rot']} layer={orig['layer']}")

    states = []
    try:
        for layer in (TOP, BOTTOM):
            for rot in ROTS:
                set_component(c["id"], {"rotation": rot, "layer": layer},
                              {"rot": rot, "layer": layer})
                got = exj(f"const c = await eda.pcb_PrimitiveComponent.get("
                          f"{json.dumps(c['id'])}); return {{x: c.x, y: c.y}};")
                pads = read_pads([c["id"]])[c["id"]]
                states.append({"rot": rot, "layer": layer,
                               "origin": (got["x"], got["y"]),
                               "pads": {p["n"]: (p["x"], p["y"]) for p in pads}})
                print(f"  rot={rot:3} layer={layer} -> origin "
                      f"({got['x']:.3f}, {got['y']:.3f}), {len(pads)} pads")
    finally:
        set_component(c["id"], {"rotation": orig["rot"],
                                "layer": orig["layer"],
                                "x": orig["x"], "y": orig["y"]},
                      {"rot": orig["rot"], "layer": orig["layer"]})
        print(f"restored {c['des']} to rot={orig['rot']} layer={orig['layer']}")

    ref = next(s for s in states if s["rot"] == 0 and s["layer"] == TOP)
    rx, ry = ref["origin"]
    local = {n: (x - rx, y - ry) for n, (x, y) in ref["pads"].items()}
    if len(local) < 2:
        sys.exit("need a footprint with >=2 pads to fit a rotation")

    # Does the origin itself move when the part rotates? If it does, rotation
    # is not about the origin and every offset model here is wrong.
    drift = max(math.dist(s["origin"], ref["origin"]) for s in states
                if s["layer"] == TOP)
    print(f"\norigin drift across TOP rotations: {mm(drift):.4f} mm "
          f"({'rotation is about the origin' if drift * MM < TOL_MM else 'WARNING: origin MOVES -- offsets are not origin-relative'})")

    print("\ncandidate transforms (max pad residual over all 8 states, mm):")
    scored = []
    for cand in CANDIDATES:
        worst = 0.0
        for s in states:
            mirrored = s["layer"] == BOTTOM
            ox, oy = s["origin"]
            for n, loc in local.items():
                if n not in s["pads"]:
                    worst = float("inf")
                    break
                px, py = apply_transform(loc, s["rot"], mirrored, cand)
                got = s["pads"][n]
                worst = max(worst, math.dist((ox + px, oy + py), got))
        scored.append((worst, cand))
    scored.sort(key=lambda t: t[0])
    for worst, cand in scored:
        flag = "  <-- FITS" if worst * MM <= TOL_MM else ""
        shown = "inf" if worst == float("inf") else f"{mm(worst):9.4f}"
        print(f"  {cand_name(cand):32} {shown}{flag}")

    best_res, best = scored[0]
    if best_res * MM > TOL_MM:
        print("\nNO CANDIDATE FITS. The transform is not in this family -- do "
              "NOT write a cache. Inspect the per-state pad tables above; the "
              "likely causes are a non-origin rotation centre or a per-pad "
              "rotation field that also moves.")
        return 1

    record = {
        "fitted": best,
        "max_residual_mm": mm(best_res),
        "tolerance_mm": TOL_MM,
        "probed_with": {"designator": c["des"], "footprint": c["fpName"],
                        "footprint_uuid": c["fpUuid"], "pads": len(local)},
        "doc": {"uuid": doc.get("uuid"), "name": doc.get("name")},
        "origin_drift_mm": mm(drift),
        "runner_up": {"transform": cand_name(scored[1][1]),
                      "max_residual_mm": (None if scored[1][0] == float("inf")
                                          else mm(scored[1][0]))},
        "coppergen_convention": cand_name(
            {"axis": "x", "order": "before", "sense": "ydown_cw"}),
    }
    TRANSFORM.parent.mkdir(parents=True, exist_ok=True)
    golden = json.loads(TRANSFORM.read_text(encoding="utf-8")) \
        if TRANSFORM.exists() else {}
    prev = golden.get("fitted")
    golden.setdefault("probes", []).append(record)
    golden["fitted"] = best
    golden["max_residual_mm"] = record["max_residual_mm"]
    TRANSFORM.write_text(json.dumps(golden, indent=2), encoding="utf-8")

    print(f"\nFITTED: {cand_name(best)} (max residual {mm(best_res):.4f} mm)")
    if prev and prev != best:
        print(f"WARNING: this CONTRADICTS the previously fitted transform "
              f"{cand_name(prev)}. One of the two footprints behaves "
              f"differently -- do not proceed until you know which.")
        return 1
    if cand_name(best) != record["coppergen_convention"]:
        print(f"NOTE: differs from coppergen.transform's convention "
              f"({record['coppergen_convention']}), which was verified for "
              f"copper WE draw. Anchored copper plans and pad geometry may "
              f"genuinely use different conventions -- do not 'fix' coppergen "
              f"on the strength of this.")
    print(f"written to {TRANSFORM.relative_to(HERE.parent.parent)}")
    return 0


# --------------------------------------------------------------------------
# measure -- build the cache (read-only)
# --------------------------------------------------------------------------
def load_transform():
    if not TRANSFORM.exists():
        sys.exit("no fitted transform yet -- run `pcbmetrics.py probe "
                 "--designator <D>` first. Caching pad offsets under a GUESSED "
                 "rotation convention is the exact failure this pipeline is "
                 "designed to prevent.")
    return json.loads(TRANSFORM.read_text(encoding="utf-8"))["fitted"]


def cmd_measure(args):
    doc = require_pcb()
    cand = load_transform()
    comps = read_components(args.designators or None)
    if not comps:
        sys.exit("no matching components on this PCB")
    pads = read_pads([c["id"] for c in comps])
    bboxes = read_bboxes([c["id"] for c in comps])

    cache = json.loads(CACHE.read_text(encoding="utf-8")) \
        if CACHE.exists() else {"transform": cand_name(cand), "footprints": {}}
    if cache.get("transform") not in (None, cand_name(cand)):
        sys.exit(f"cache was built under {cache['transform']} but the fitted "
                 f"transform is now {cand_name(cand)} -- delete the cache and "
                 f"re-measure; mixing conventions is silent corruption")
    cache["transform"] = cand_name(cand)

    added, skipped, conflicts = 0, 0, []
    for c in comps:
        key = c["fpUuid"] or c["fpName"]
        if not key:
            skipped += 1
            continue
        mirrored = c["layer"] == BOTTOM
        local = []
        for p in pads.get(c["id"], []):
            lx, ly = invert_transform((p["x"] - c["x"], p["y"] - c["y"]),
                                      c["rot"], mirrored, cand)
            # w/h come back in the pad's OWN frame. A pad turned 90/270 deg
            # inside its footprint occupies the swapped extent, and dropping
            # that is not cosmetic: the MS5611's pads are 1.501 x 0.599 mm in
            # template frame and all sit at 90 deg, so the footprint really
            # reaches 0.45 mm further in Y than the cache said. That hid a
            # REAL collision -- U5_5 sat 3.2 mil from U2_16 (rule: 6 mil)
            # while placescore reported zero courtyard overlaps, because every
            # courtyard downstream is built from these numbers.
            # Mirroring only negates the angle, so the 90-parity test is
            # mirror-safe.
            lrot = ((p.get("rot", 0) or 0) - c["rot"] +
                    (p.get("padRot", 0) or 0)) % 180
            w_mil, h_mil = p["w"], p["h"]
            if w_mil is not None and h_mil is not None and abs(lrot - 90) < 1:
                w_mil, h_mil = h_mil, w_mil
            local.append({"n": p["n"], "at_mm": [mm(lx), mm(ly)],
                          "w_mm": mm(w_mil) if w_mil is not None else None,
                          "h_mm": mm(h_mil) if h_mil is not None else None,
                          "rot_deg": round(lrot, 1),
                          "shape": p["shape"],
                          "hole_mm_unverified": (mm(p["hole"])
                                                 if p["hole"] else None)})
        if not local:
            skipped += 1
            continue

        xs = [q["at_mm"][0] for q in local]
        ys = [q["at_mm"][1] for q in local]
        hw = [(q["w_mm"] or 0) / 2 for q in local]
        hh = [(q["h_mm"] or 0) / 2 for q in local]
        pad_extent = [round(min(x - w for x, w in zip(xs, hw)), 4),
                      round(min(y - h for y, h in zip(ys, hh)), 4),
                      round(max(x + w for x, w in zip(xs, hw)), 4),
                      round(max(y + h for y, h in zip(ys, hh)), 4)]

        api_bb = bboxes.get(c["id"])
        local_bb = None
        if api_bb:
            corners = [invert_transform((api_bb[i] - c["x"], api_bb[j] - c["y"]),
                                        c["rot"], mirrored, cand)
                       for i, j in ((0, 1), (0, 3), (2, 1), (2, 3))]
            local_bb = [round(min(p[0] for p in corners) * MM, 4),
                        round(min(p[1] for p in corners) * MM, 4),
                        round(max(p[0] for p in corners) * MM, 4),
                        round(max(p[1] for p in corners) * MM, 4)]

        entry = {"name": c["fpName"], "uuid": c["fpUuid"], "pads": local,
                 "pad_extent_mm": pad_extent, "api_bbox_mm": local_bb,
                 "measured_from": c["des"], "pad_count": len(local)}
        old = cache["footprints"].get(key)
        if old:
            dev = pads_deviation(old.get("pads") or [], local)
            if dev is None:
                conflicts.append(
                    f"{key}: pad NUMBERS differ between {c['des']} and "
                    f"{old.get('measured_from')} -- not the same footprint")
            elif dev > TOL_MM:
                conflicts.append(
                    f"{key}: {c['des']} vs {old.get('measured_from')} differ "
                    f"by {dev:.4f} mm (tolerance {TOL_MM})")
            else:
                # Agrees to within the measurement floor. Two instances of one
                # footprint CANNOT reproduce each other exactly: pads are
                # quantised to 0.1 mil while the origin is not, so every
                # instance carries its own ~0.0025 mm of rounding. Comparing
                # these with == flagged 30+ footprints as conflicting on a
                # board where the transform was provably right.
                old["instances"] = old.get("instances", 1) + 1
                old["max_instance_deviation_mm"] = round(
                    max(old.get("max_instance_deviation_mm", 0.0), dev), 5)
                added += 1
                continue
        cache["footprints"][key] = entry
        added += 1

    CACHE.parent.mkdir(parents=True, exist_ok=True)
    cache["doc"] = {"uuid": doc.get("uuid"), "name": doc.get("name")}
    CACHE.write_text(json.dumps(cache, indent=2), encoding="utf-8")
    print(f"measured {added} component(s) into "
          f"{len(cache['footprints'])} footprint entries; skipped {skipped}")
    if conflicts:
        print("CONFLICT -- same footprint measured to different pad offsets:")
        for c_ in conflicts:
            print(f"  {c_}")
        print("That means the transform is wrong for at least one of them. "
              "Re-run probe on the disagreeing part.")
        return 1
    print(f"cache: {CACHE.relative_to(HERE.parent.parent)}")
    # `measure` populates PADS ONLY. Saying nothing here is what let a
    # body-less cache reach placescore and report "0 courtyard overlaps" on
    # a board with two real package collisions (2026-08-23).
    cov = cache_coverage(cache)
    if not cov["complete"]:
        print()
        print(f"WARNING: {cov['without_body']}/{cov['total']} footprint(s) "
              f"have no package body.")
        print("  `measure` caches PADS ONLY -- the layer-48 body is a "
              "SEPARATE pass, and")
        print("  outline_local() = copper UNION body, so these courtyards "
              "are copper-only and")
        print("  UNDERSTATE any part whose plastic/metal overhangs its "
              "pads. Every gate built")
        print("  on courtyards will pass a board that physically "
              "interferes.")
        print("  FIX:  python .claude/scripts/pcbmetrics.py bodies")
        return 2
    return 0


# --------------------------------------------------------------------------
# verify -- the P1 round-trip gate
# --------------------------------------------------------------------------
def cmd_verify(args):
    require_pcb()
    cand = load_transform()
    if not CACHE.exists():
        sys.exit("no cache yet -- run `measure` first")
    cache = json.loads(CACHE.read_text(encoding="utf-8"))
    comps = read_components(args.designators or None)
    pads = read_pads([c["id"] for c in comps])

    checked, worst, bad = 0, 0.0, []
    for c in comps:
        key = c["fpUuid"] or c["fpName"]
        entry = cache["footprints"].get(key)
        if not entry:
            continue
        live = {p["n"]: (p["x"], p["y"]) for p in pads.get(c["id"], [])}
        mirrored = c["layer"] == BOTTOM
        for q in entry["pads"]:
            if q["n"] not in live:
                bad.append(f"{c['des']}.{q['n']} missing on the board")
                continue
            lx, ly = q["at_mm"][0] / MM, q["at_mm"][1] / MM
            px, py = apply_transform((lx, ly), c["rot"], mirrored, cand)
            d = math.dist((c["x"] + px, c["y"] + py), live[q["n"]])
            worst = max(worst, d)
            if d * MM > TOL_MM:
                bad.append(f"{c['des']}.{q['n']} off by {mm(d):.4f} mm")
            checked += 1

    print(f"round-trip: {checked} pad(s) across "
          f"{sum(1 for c in comps if (c['fpUuid'] or c['fpName']) in cache['footprints'])}"
          f" component(s); worst residual {mm(worst):.4f} mm "
          f"(tolerance {TOL_MM} mm)")
    if bad:
        print(f"FAIL -- {len(bad)} deviation(s):")
        for b in bad[:20]:
            print(f"  {b}")
        if len(bad) > 20:
            print(f"  ... and {len(bad) - 20} more")
        return 1
    if not checked:
        print("nothing to check -- no cached footprint is on this board")
        return 2
    print("PASS -- the cache reproduces live pad geometry")
    return 0


def cmd_bodies(args):
    """Extract each footprint's TRUE physical body from its library document.

    The body is NOT derivable from the board document: component records
    reference the footprint but do not inline its geometry, and the API bbox
    is copper+silk. The footprint's own document carries the real shape on
    **layer 48 "Component Shape Layer"** (verified on the XH-2AW: 7.50 x
    7.10 mm, entirely one side of the pads -- the overhanging latch body
    that copper-based spacing walked a neighbour under). Fallback order:
    48 -> silk (3/4) -> document (13), and the source layer is recorded so
    a silk-derived body is never mistaken for a measured one.

    Frame alignment: footprint-document coordinates are in the footprint's
    own frame; the cached pad offsets are in the component frame. The
    translation between them is the mean-pad-position delta -- pads exist in
    both frames, so the body box rides along exactly.

    Opens each footprint via lib_Footprint.openInEditor (openDocument
    no-ops on footprint uuids -- verified), reads the source, switches back
    to the PCB afterwards.
    """
    import collections
    require_pcb()
    if not CACHE.exists():
        sys.exit("run `measure` first -- bodies attach to cached footprints")
    cache = json.loads(CACHE.read_text(encoding="utf-8"))
    pcb = exj("const i=await eda.dmt_SelectControl.getCurrentDocumentInfo();"
              " return JSON.stringify({uuid:i.uuid});")
    # footprint uuid -> the libraryUuid its live component carries
    libs = exj("""
const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
const out = {};
for (const id of ids) {
  const c = await eda.pcb_PrimitiveComponent.get(id);
  const fp = c && c.footprint;
  if (fp && fp.uuid) out[fp.uuid] = fp.libraryUuid;
}
return out;""", timeout=180) or {}

    BODY_LAYERS = ((48, "shape"), (3, "silk"), (4, "silk"), (13, "document"))
    done = skipped = 0
    try:
        for key, entry in sorted(cache["footprints"].items()):
            if args.only and args.only not in (entry.get("name") or ""):
                continue
            lib = libs.get(key)
            if not lib:
                skipped += 1
                continue
            try:
                # the tab switch is not synchronous with openInEditor's
                # resolution -- without the settle the FIRST footprint of a
                # batch reads the still-active PCB source (verified: L0402
                # returned {type:3, bytes:295283} then opened fine by hand)
                r = exj(f"""
try {{
  await eda.lib_Footprint.openInEditor({json.dumps(key)}, {json.dumps(lib)});
  let i = null;
  for (let t = 0; t < 10; t++) {{
    await new Promise(res => setTimeout(res, 300));
    i = await eda.dmt_SelectControl.getCurrentDocumentInfo();
    if (i && i.documentType === 4 && i.uuid === {json.dumps(key)}) break;
  }}
  const s = await eda.sys_FileManager.getDocumentSource();
  return JSON.stringify({{type: i && i.documentType,
                          bytes: s ? s.length : 0}});
}} catch (e) {{ return JSON.stringify({{err: String(e && (e.message || e))}}); }}""",
                        timeout=60)
            except Exception as e:  # noqa: BLE001 - report and continue
                print(f"  {entry.get('name')}: open failed ({str(e)[:60]})")
                skipped += 1
                continue
            if not r or r.get("err") or r.get("type") != DOC_FOOTPRINT:
                print(f"  {entry.get('name')}: not opened ({r})")
                skipped += 1
                continue
            src = ""
            for i in range(0, r["bytes"], 80000):
                src += ex("const s=await eda.sys_FileManager."
                          f"getDocumentSource(); return s.substring({i},"
                          f"{i + 80000});", timeout=60)

            head = None
            ext = collections.defaultdict(
                lambda: [1e9, 1e9, -1e9, -1e9])
            # The ORDERED point sequences behind those extents. A bbox is a
            # lossy summary of the body and it invents keep-out that is not
            # there: BT1's CR2032 holder is a 22.17 mm DISC plus a 3.3 mm
            # tab, whose bbox fabricates ~2.5 mm of phantom plastic in every
            # corner. Keeping the rings lets the courtyard be the real shape.
            rings = collections.defaultdict(list)
            fp_pads = []

            def feed(lay, xs, ys):
                if not xs:
                    return
                e = ext[lay]
                e[0] = min(e[0], min(xs))
                e[1] = min(e[1], min(ys))
                e[2] = max(e[2], max(xs))
                e[3] = max(e[3], max(ys))

            def arc_extent(sx, sy, ang_deg, ex_, ey_):
                """Bbox points of an arc given start, sweep angle, end.

                Same chord+angle construction the preview renderer uses:
                radius from chord/(2 sin(|a|/2)), centre offset h along the
                chord normal, sign from the sweep direction. Sampled -- a
                bbox needs no closed form.
                """
                a = math.radians(ang_deg)
                if abs(a) < 1e-9 or (abs(sx - ex_) < 1e-9
                                     and abs(sy - ey_) < 1e-9):
                    return [sx, ex_], [sy, ey_]
                dx, dy = ex_ - sx, ey_ - sy
                chord = math.hypot(dx, dy)
                if chord < 1e-9:
                    return [sx], [sy]
                rr = chord / (2 * math.sin(min(abs(a) / 2, math.pi - 1e-9)))
                h = rr * math.cos(abs(a) / 2)
                mx_, my_ = (sx + ex_) / 2, (sy + ey_) / 2
                nx, ny = -dy / chord, dx / chord
                sgn = 1 if a >= 0 else -1
                cx_, cy_ = mx_ + sgn * nx * h, my_ + sgn * ny * h
                a0 = math.atan2(sy - cy_, sx - cx_)
                xs_, ys_ = [], []
                for t in range(33):
                    th = a0 + a * t / 32
                    xs_.append(cx_ + rr * math.cos(th))
                    ys_.append(cy_ + rr * math.sin(th))
                return xs_, ys_

            def walk_path(lay, seq):
                """Path arrays mix opcodes and coords:
                [["CIRCLE",cx,cy,r]] / [x0,y0,"L",x1,y1,"ARC",ang,x,y,...].
                CIRCLE must be expanded to cx+-r, and ARC consumes
                (angle, endX, endY) with the bulge traced -- treating "ARC"
                as a bare separator paired its ANGLE with the next
                coordinate as a bogus point, which is precisely how the
                CR2032 holder's -319.8 deg ring became a 19.6x12.1 "body"
                (both axes fabricated by the angle value, found because the
                drawn frame visibly cut through the holder in-app)."""
                i, pts = 0, []
                while i < len(seq):
                    t = seq[i]
                    if isinstance(t, list):
                        walk_path(lay, t)
                        i += 1
                    elif isinstance(t, str):
                        u = t.upper()
                        if u == "CIRCLE" and i + 3 < len(seq):
                            cx, cy, r = seq[i + 1], seq[i + 2], seq[i + 3]
                            if all(isinstance(v, (int, float))
                                   for v in (cx, cy, r)):
                                add_circle(lay, cx, cy, r)
                            i += 4
                        elif (u in ("ARC", "CARC") and i + 3 < len(seq)
                              and pts
                              and all(isinstance(seq[i + k], (int, float))
                                      for k in (1, 2, 3))):
                            ang, ex_, ey_ = seq[i + 1], seq[i + 2], seq[i + 3]
                            axs, ays = arc_extent(pts[-1][0], pts[-1][1],
                                                  ang, ex_, ey_)
                            # the SAMPLED arc, in order -- feeding only its
                            # extent was enough for a bbox but throws away
                            # the curve, and the curve is the whole point
                            # for a round body.
                            pts.extend(zip(axs, ays))
                            i += 4
                        else:
                            i += 1        # L / M opcode separators
                    elif isinstance(t, (int, float)):
                        if i + 1 < len(seq) and isinstance(
                                seq[i + 1], (int, float)):
                            pts.append((t, seq[i + 1]))
                            i += 2
                        else:
                            i += 1
                    else:
                        i += 1
                if pts:
                    feed(lay, [p[0] for p in pts], [p[1] for p in pts])
                    rings[lay].append(pts)

            def add_circle(lay, cx, cy, r):
                ring = [(cx + r * math.cos(2 * math.pi * k / 48),
                         cy + r * math.sin(2 * math.pi * k / 48))
                        for k in range(48)]
                feed(lay, [p[0] for p in ring], [p[1] for p in ring])
                rings[lay].append(ring)

            for rec in src.split("|"):
                rec = rec.strip()
                if not rec.startswith("{"):
                    continue
                try:
                    d = json.loads(rec)
                except json.JSONDecodeError:
                    continue
                if "type" in d:
                    head = d["type"]
                    continue
                lay = d.get("layerId")
                if head == "PAD" and d.get("centerX") is not None:
                    fp_pads.append((d["centerX"], d["centerY"]))
                    continue
                if lay is None or head not in ("POLY", "FILL", "LINE",
                                               "ARC", "RECT", "CIRCLE"):
                    continue
                if head == "RECT" and d.get("topLeftX") is not None:
                    tx, ty = d["topLeftX"], d["topLeftY"]
                    tw = d.get("width") or 0
                    th = d.get("height") or 0
                    ring = [(tx, ty), (tx + tw, ty),
                            (tx + tw, ty - th), (tx, ty - th)]
                    feed(lay, [p[0] for p in ring], [p[1] for p in ring])
                    rings[lay].append(ring)
                elif head == "CIRCLE" and d.get("centerX") is not None:
                    add_circle(lay, d["centerX"], d["centerY"],
                               d.get("radius") or 0)
                elif head == "LINE" and d.get("startX") is not None:
                    feed(lay, [d["startX"], d["endX"]],
                         [d["startY"], d["endY"]])
                else:
                    for k in ("path", "polyData", "points", "pathStr"):
                        v = d.get(k)
                        if isinstance(v, list):
                            walk_path(lay, v)

            body = source = None
            body_lay = None
            for lay, tag in BODY_LAYERS:
                if lay in ext:
                    body, source, body_lay = ext[lay], tag, lay
                    break
            if body is None or not fp_pads:
                print(f"  {entry.get('name')}: no body geometry "
                      f"(layers {sorted(ext)}) or no pads")
                # Record that this footprint WAS examined and legitimately
                # has no body (a bare test-point pad is the honest case).
                # Without this the coverage check cannot tell "never run"
                # from "nothing to find" and warns forever on a correct
                # cache -- which is how a check becomes noise people skip.
                entry["body_source"] = "none"
                skipped += 1
                continue
            # translate footprint frame -> component frame via mean pad delta
            mx = sum(p[0] for p in fp_pads) / len(fp_pads)
            my = sum(p[1] for p in fp_pads) / len(fp_pads)
            cx = sum(q["at_mm"][0] for q in entry["pads"]) / len(entry["pads"])
            cy = sum(q["at_mm"][1] for q in entry["pads"]) / len(entry["pads"])
            dx, dy = cx - mx * MM, cy - my * MM
            entry["body_mm"] = [round(body[0] * MM + dx, 3),
                                round(body[1] * MM + dy, 3),
                                round(body[2] * MM + dx, 3),
                                round(body[3] * MM + dy, 3)]
            entry["body_source"] = source
            b = entry["body_mm"]

            # The real outline, not just its bbox. Stored ONLY when the rings
            # reproduce the recorded bbox to within 0.02 mm: that equality is
            # the proof that nothing (a bare LINE record, an opcode this
            # walker skipped) was left out of the polygon. A keep-out that
            # silently shrinks is far worse than one that stays a rectangle,
            # so a mismatch keeps the bbox and says so.
            entry.pop("body_poly_mm", None)
            rr = [[[round(px * MM + dx, 4), round(py * MM + dy, 4)]
                   for px, py in ring]
                  for ring in rings.get(body_lay, []) if len(ring) >= 3]
            tag = ""
            if rr:
                xs = [p[0] for ring in rr for p in ring]
                ys = [p[1] for ring in rr for p in ring]
                got = [min(xs), min(ys), max(xs), max(ys)]
                dev = max(abs(got[k] - b[k]) for k in range(4))
                if dev <= 0.02:
                    entry["body_poly_mm"] = rr
                    npts = sum(len(ring) for ring in rr)
                    tag = f" poly {len(rr)}r/{npts}pt"
                else:
                    tag = f" poly REJECTED (bbox off {dev:.3f} mm)"
            print(f"  {entry.get('name')[:36]:36} body {b[2]-b[0]:6.2f} x "
                  f"{b[3]-b[1]:6.2f} mm  [{source}]{tag}")
            done += 1
    finally:
        ex(f"return await eda.dmt_EditorControl.openDocument("
           f"{json.dumps(pcb['uuid'])});")
    CACHE.write_text(json.dumps(cache, indent=2), encoding="utf-8")
    print(f"\nbodies: {done} extracted, {skipped} skipped -> "
          f"{CACHE.relative_to(HERE.parent.parent)}")
    return 0


def cmd_status(_args):
    if TRANSFORM.exists():
        t = json.loads(TRANSFORM.read_text(encoding="utf-8"))
        print(f"transform: {cand_name(t['fitted'])} "
              f"(max residual {t.get('max_residual_mm')} mm, "
              f"{len(t.get('probes', []))} probe(s))")
    else:
        print("transform: NOT PROBED -- measure/verify are blocked")
    if CACHE.exists():
        c = json.loads(CACHE.read_text(encoding="utf-8"))
        fps = c.get("footprints", {})
        print(f"cache: {len(fps)} footprint(s), built under "
              f"{c.get('transform')}")
        cov = cache_coverage(c)
        if cov["complete"]:
            print(f"  bodies: {cov['with_body']}/{cov['total']} COMPLETE")
        else:
            print(f"  bodies: {cov['with_body']}/{cov['total']} -- "
                  f"{cov['without_body']} MISSING. Courtyards for these are "
                  f"copper-only and UNDERSTATE any overhanging package. "
                  f"Run: pcbmetrics.py bodies")
            for n in cov["missing"][:10]:
                print(f"     missing body: {n}")
        for k, v in sorted(fps.items(), key=lambda kv: kv[1].get("name") or ""):
            print(f"  {(v.get('name') or k)[:38]:38} {v['pad_count']:3} pads "
                  f"extent {v['pad_extent_mm']}")
    else:
        print("cache: empty")
    return 0


def main(argv):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    pr = sub.add_parser("probe", help="fit the rotation/mirror transform")
    pr.add_argument("--designator", required=True,
                    help="an UNLOCKED multi-pad part to rotate; an asymmetric "
                         "footprint (SOT/SOIC) discriminates best")
    pr.add_argument("--no-checkpoint", action="store_true")
    pr.set_defaults(fn=cmd_probe)

    me = sub.add_parser("measure", help="cache footprint geometry (read-only)")
    me.add_argument("designators", nargs="*")
    me.add_argument("--all", action="store_true", help="every component")
    me.set_defaults(fn=cmd_measure)

    ve = sub.add_parser("verify", help="round-trip the cache against the board")
    ve.add_argument("designators", nargs="*")
    ve.set_defaults(fn=cmd_verify)

    bo = sub.add_parser("bodies",
                        help="extract true body outlines from the footprint "
                             "library documents (layer 48)")
    bo.add_argument("--only", help="substring filter on footprint name")
    bo.set_defaults(fn=cmd_bodies)

    st = sub.add_parser("status", help="what is cached")
    st.set_defaults(fn=cmd_status)

    args = p.parse_args(argv)
    if args.cmd != "status":
        preflight()
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
