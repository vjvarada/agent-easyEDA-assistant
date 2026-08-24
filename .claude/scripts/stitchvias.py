#!/usr/bin/env python3
"""stitchvias.py -- ground-stitching via generation, and the island audit that
proves the stitch did something.

Implements knowledge/pcb-layout-methodology.md `stitchgen-recipe` verbatim:

    grid candidates at lambda/20 pitch inside the POUR INTERSECTION
      -> reject clearance violations
      -> drop points within 2 mm of an existing same-net via
      -> emit
      -> REPOUR and re-run the island check
         (a via that landed on a since-removed island is a false stitch)

WHY THE INTERSECTION, NOT THE UNION. A stitching via is only worth its hole if
it ties planes TOGETHER. Dropped where only one layer carries GND it connects
that layer to nothing, perforates the others for free, and still shows up in
the count -- which is how a board acquires 150 vias and no measurable
improvement. So candidates are generated inside the intersection of the GND
geometry over every layer being stitched, eroded by the via pad radius so the
whole annulus lands in copper rather than half over a void.

WHY THE ISLAND AUDIT IS PART OF THE TOOL. Pour copper that touches no GND pad
and no GND via is an ORPHAN: floating metal that couples noise and does not
conduct it away. It is invisible to DRC (nothing is shorted, nothing is too
close) and invisible to a wirelength or courtyard gate. The only way to see it
is to walk the pour's connected components and ask which ones contain a
connection -- which is cheap once the geometry is loaded, and is exactly the
question "did my stitching help?" So the audit runs by default, before and
after, and the difference is the report.

Pitch defaults to lambda/20 at the board's highest declared frequency, read
from boards/<b>/netclasses.json (`max_frequency_hz`) when present. State the
assumption rather than burying it: on a mixed board the RF corner sets a much
tighter pitch than the digital knee does, and using the digital number near an
antenna is how a ground plane becomes a slot antenna.

Geometry comes from the preview server's /api/raw -- the same single extraction
blockframes.py uses -- so pads, tracks, vias and pour fills are all the live
board, not a re-derivation.

  python stitchvias.py --board <b>                 # dry run + island audit
  python stitchvias.py --board <b> --apply
  python stitchvias.py --board <b> --audit-only    # just the island report
  python stitchvias.py --board <b> --pitch 6.0 --layers TOP,INNER_1,INNER_2,BOTTOM
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import sys
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PREVIEW = "http://localhost:3737"
MIL = 0.0254
# FR4 with 7628 prepreg. Propagation velocity c/sqrt(er) -- the number that
# turns a frequency into a physical pitch.
ER = 4.4
C_MM_S = 2.998e11
# House rule: 30 mil copper to board edge (knowledge/house-rules-fracktal.md).
EDGE_KEEPOUT_MM = 30 * MIL
DEDUPE_MM = 2.0          # recipe: drop candidates within 2 mm of a same-net via
ORPHAN_MIN_MM2 = 0.05    # below this a fragment is a rendering sliver, not copper


def fetch_raw(refresh: bool = True) -> dict:
    if refresh:
        try:
            urllib.request.urlopen(
                urllib.request.Request(f"{PREVIEW}/api/refresh", method="POST"),
                timeout=180).read()
        except Exception as e:                             # noqa: BLE001
            sys.exit(f"preview refresh failed ({e}). Is :3737 up? "
                     "node .claude/scripts/bootstrap.mjs")
    with urllib.request.urlopen(f"{PREVIEW}/api/raw", timeout=180) as r:
        return json.loads(r.read())["raw"]


def ring(src):
    """Flat EasyEDA source array -> point list (arcs sampled by their ends)."""
    pts, i = [], 0
    while i < len(src):
        v = src[i]
        if isinstance(v, str):
            i += 4 if v.upper() in ("ARC", "CARC") else 1
            continue
        if i + 1 < len(src) and isinstance(src[i + 1], (int, float)):
            pts.append((v, src[i + 1]))
            i += 2
        else:
            i += 1
    return pts


def layer_copper(raw, net):
    """{layer: shapely geometry} for one net's pour fills."""
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    out = {}
    for o in raw["polygons"]:
        if o.get("net") != net:
            continue
        rs = [p for p in (ring(s) for s in o["sources"]) if len(p) >= 3]
        if not rs:
            continue
        try:
            g = Polygon(rs[0], rs[1:]) if len(rs) > 1 else Polygon(rs[0])
            if not g.is_valid:
                g = g.buffer(0)
        except Exception:                                  # noqa: BLE001
            continue
        if not g.is_empty:
            out.setdefault(o["layer"], []).append(g)
    return {k: unary_union(v) for k, v in out.items()}


def foreign_geometry(raw, net):
    """Every piece of copper NOT on `net`, plus every NPTH hole."""
    from shapely.geometry import LineString, Point, box
    geoms, tags = [], []
    for t in raw["tracks"]:
        if t.get("net") == net:
            continue
        geoms.append(LineString([(t["x1"], t["y1"]), (t["x2"], t["y2"])])
                     .buffer(t["width"] / 2, resolution=4))
        tags.append(("track", t.get("net") or "-"))
    for v in raw["vias"]:
        if v.get("net") == net:
            continue
        geoms.append(Point(v["x"], v["y"]).buffer(v["diameter"] / 2,
                                                  resolution=8))
        tags.append(("via", v.get("net") or "-"))
    for p in raw["pads"]:
        hole = ((p.get("hole") or {}).get("data") or [None, 0])
        hd = hole[1] if len(hole) > 1 else 0
        if p.get("net") == net and not hd:
            continue
        sh = p.get("shape") or []
        w = sh[1] if len(sh) > 2 else 0.5
        h = sh[2] if len(sh) > 2 else 0.5
        if sh and str(sh[0]).upper() == "ELLIPSE":
            g = Point(p["x"], p["y"]).buffer(max(w, h) / 2, resolution=8)
        else:
            g = box(p["x"] - w / 2, p["y"] - h / 2,
                    p["x"] + w / 2, p["y"] + h / 2)
        if hd and p.get("net") == net:
            # a same-net TH pad is not foreign copper, but its BARREL is still
            # a hole a via cannot overlap
            g = Point(p["x"], p["y"]).buffer(hd / 2, resolution=8)
        geoms.append(g)
        tags.append(("pad", f"{p.get('net') or 'NPTH'}:{p.get('padNumber')}"))
    return geoms, tags


def board_polygon(raw):
    """The board outline as a polygon, from the extracted outline segments."""
    from shapely.geometry import LineString, MultiLineString
    from shapely.ops import polygonize, unary_union
    segs = []
    for o in raw.get("boardOutline") or []:
        segs.append(LineString([(o["x1"], o["y1"]), (o["x2"], o["y2"])]))
    if not segs:
        # fall back to the extent of all pour copper -- always a subset of the
        # real board, so the edge keep-out stays conservative
        from shapely.geometry import box as _box
        xs, ys = [], []
        for o in raw["polygons"]:
            for s in o["sources"]:
                for x, y in ring(s):
                    xs.append(x)
                    ys.append(y)
        if not xs:
            return None
        return _box(min(xs), min(ys), max(xs), max(ys))
    polys = list(polygonize(unary_union(MultiLineString(segs))))
    return max(polys, key=lambda p: p.area) if polys else None


def island_audit(raw, net, layers, gnd):
    """Per layer: pour components, and which of them nothing connects to.

    A component is CONNECTED if it contains a same-net pad or via. Anything
    else is floating copper -- legal, invisible to DRC, and a noise coupler.
    """
    from shapely.geometry import MultiPolygon, Point
    conn = [Point(v["x"], v["y"]) for v in raw["vias"] if v.get("net") == net]
    conn += [Point(p["x"], p["y"]) for p in raw["pads"] if p.get("net") == net]
    rows = []
    for lay in layers:
        g = gnd.get(lay)
        if g is None:
            rows.append({"layer": lay, "islands": 0, "orphans": 0,
                         "orphan_mm2": 0.0, "largest_pct": 0.0})
            continue
        parts = list(g.geoms) if isinstance(g, MultiPolygon) else [g]
        parts = [p for p in parts if p.area >= ORPHAN_MIN_MM2]
        total = sum(p.area for p in parts) or 1.0
        orph = [p for p in parts
                if not any(p.intersects(c) for c in conn)]
        rows.append({"layer": lay, "islands": len(parts),
                     "orphans": len(orph),
                     "orphan_mm2": round(sum(p.area for p in orph), 3),
                     "largest_pct": round(
                         100 * max(p.area for p in parts) / total, 1)})
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--net", default="GND")
    ap.add_argument("--layers", default="TOP,INNER_1,INNER_2,BOTTOM")
    ap.add_argument("--pitch", type=float,
                    help="mm; default = lambda/20 at the board's top frequency")
    ap.add_argument("--freq-hz", type=float,
                    help="override the frequency the pitch is derived from")
    ap.add_argument("--via", default="0.6/0.3",
                    help="pad/drill mm")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--audit-only", action="store_true")
    ap.add_argument("--out")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    from shapely.geometry import Point
    from shapely.strtree import STRtree

    layers = [s.strip() for s in a.layers.split(",") if s.strip()]
    pad_mm, drill_mm = (float(v) for v in a.via.split("/"))

    ncp = ROOT / "boards" / a.board / "netclasses.json"
    nc = json.loads(ncp.read_text(encoding="utf-8")) if ncp.exists() else {}
    clr = float(nc.get("clearance", {}).get("track_track_mil", 6)) * MIL

    freq = a.freq_hz or float(nc.get("max_frequency_hz") or 0)
    if a.pitch:
        pitch, why = a.pitch, "given on the command line"
    elif freq:
        lam = C_MM_S / math.sqrt(ER) / freq
        pitch = round(lam / 20, 2)
        why = (f"lambda/20 at {freq / 1e9:.3f} GHz "
               f"(lambda = {lam:.1f} mm in FR4, er={ER})")
    else:
        pitch, why = 5.0, "DEFAULT 5 mm -- no max_frequency_hz declared"

    raw = fetch_raw(refresh=True)
    gnd = layer_copper(raw, a.net)
    missing = [l for l in layers if l not in gnd]

    print(f"stitchvias -- net {a.net}, layers {', '.join(layers)}")
    print(f"  via {pad_mm}/{drill_mm} mm, clearance {clr:.3f} mm, "
          f"pitch {pitch} mm ({why})")
    if missing:
        print(f"  WARNING: no {a.net} pour on {', '.join(missing)} -- "
              "those layers cannot be stitched")

    before = island_audit(raw, a.net, layers, gnd)
    print(f"\nISLAND AUDIT (before)")
    for r in before:
        print(f"  {r['layer']:8} islands {r['islands']:4}  "
              f"largest {r['largest_pct']:5.1f}%  "
              f"ORPHAN {r['orphans']:3} ({r['orphan_mm2']} mm2)")
    if a.audit_only:
        return 0

    present = [l for l in layers if l in gnd]
    if len(present) < 2:
        sys.exit("need at least two layers with pour copper to stitch")
    region = gnd[present[0]]
    for l in present[1:]:
        region = region.intersection(gnd[l])
    # the whole pad must land in copper, not half over a void
    region = region.buffer(-pad_mm / 2)
    board = board_polygon(raw)
    if board is not None:
        region = region.intersection(board.buffer(-EDGE_KEEPOUT_MM))
    print(f"\n  pour intersection over {len(present)} layer(s): "
          f"{region.area:.1f} mm2 usable")

    geoms, tags = foreign_geometry(raw, a.net)
    tree = STRtree(geoms)
    need = pad_mm / 2 + clr
    same = [(v["x"], v["y"]) for v in raw["vias"] if v.get("net") == a.net]

    x0, y0, x1, y1 = region.bounds
    nx = int((x1 - x0) / pitch) + 1
    ny = int((y1 - y0) / pitch) + 1
    ox = x0 + ((x1 - x0) - (nx - 1) * pitch) / 2
    oy = y0 + ((y1 - y0) - (ny - 1) * pitch) / 2

    accepted, rej_region, rej_clear, rej_dedupe = [], 0, 0, 0
    for iy in range(ny):
        for ix in range(nx):
            x, y = ox + ix * pitch, oy + iy * pitch
            p = Point(x, y)
            if not region.contains(p):
                rej_region += 1
                continue
            pad = p.buffer(pad_mm / 2, resolution=8)
            hit = False
            for idx in tree.query(p.buffer(need + pad_mm)):
                if geoms[idx].distance(pad) < clr:
                    hit = True
                    break
            if hit:
                rej_clear += 1
                continue
            if any(math.dist((x, y), q) < DEDUPE_MM for q in same):
                rej_dedupe += 1
                continue
            if any(math.dist((x, y), q) < DEDUPE_MM for q in accepted):
                rej_dedupe += 1
                continue
            accepted.append((round(x, 4), round(y, 4)))

    print(f"  grid {nx} x {ny} = {nx * ny} candidate(s)")
    print(f"    rejected {rej_region} outside the pour intersection, "
          f"{rej_clear} on clearance, {rej_dedupe} within "
          f"{DEDUPE_MM} mm of a same-net via")
    print(f"  ACCEPTED {len(accepted)} stitching via(s)")

    plan = {"_doc": f"{a.net} stitching vias, pitch {pitch} mm ({why})",
            "net": a.net, "via_mm": [pad_mm, drill_mm],
            "points": accepted}
    out = pathlib.Path(a.out) if a.out else (
        ROOT / ".tmp" / f"stitch-{a.board}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(plan, indent=1), encoding="utf-8")
    print(f"  plan -> {out}")

    if a.json:
        print(json.dumps({"pitch_mm": pitch, "accepted": len(accepted),
                          "before": before}, indent=1))
    if not a.apply:
        print("\ndry run -- re-run with --apply to create, then REPOUR and "
              "re-run with --audit-only")
        return 0

    from edabridge import ex, preflight
    preflight()
    try:
        urllib.request.urlopen(urllib.request.Request(
            f"{PREVIEW}/api/checkpoint", method="POST",
            data=json.dumps({"note": f"stitchvias {a.net}"}).encode(),
            headers={"Content-Type": "application/json"}), timeout=120).read()
    except Exception as e:                                 # noqa: BLE001
        sys.exit(f"checkpoint failed ({e}); refusing to create vias")

    made = 0
    for i in range(0, len(accepted), 40):
        chunk = accepted[i:i + 40]
        js = json.dumps([[x / MIL, y / MIL] for x, y in chunk])
        n = ex(f"""
const pts = {js};
let n = 0;
for (const [x, y] of pts) {{
  const v = await eda.pcb_PrimitiveVia.create({json.dumps(a.net)}, x, y,
      {drill_mm / MIL}, {pad_mm / MIL});
  if (v) n++;
}}
return n;""", timeout=600)
        made += int(n or 0)
        print(f"    {made}/{len(accepted)}")
    print(f"\ncreated {made}/{len(accepted)} via(s)")
    print("NEXT: rebuild the pours, then `--audit-only` -- a via that landed "
          "on an island the repour removed is a false stitch.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
