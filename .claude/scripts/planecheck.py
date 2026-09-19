#!/usr/bin/env python3
"""planecheck.py -- is the POURED copper of each power net actually good enough?

`regioncheck.py` judges the PLAN (rectangles on paper). This judges what the app
actually POURED: it reads every pour's filled geometry off the live board
(`getCopperRegion`, 10-mil units, ring 1 outer, rings 2+ holes), rasterises it,
and measures the things a DRC cannot see:

  1. FRAGMENTS -- a net's copper in two pieces is an open circuit the DRC calls
     connected (each piece touches pads of the same net). Every source/load pad
     must land in the SAME piece.
  2. THE NECK -- over the FIELD, not the pad escape (a 1.27 mm-pitch pin cannot
     emit 60 mil of copper; judging the escape by the run's floor condemns every
     correct board). For each source -> load pair the widest-path (maximin) search
     over the distance transform gives the narrowest cross-section the current
     must pass through, and WHERE it is. That number, not the region's area, is
     the rail's real width. Compared against the class floor
     (`netclasses.json` classes[].width_mm) and any per-net override.
  3. AMPACITY at the neck -- IPC-2221 internal, I = k*dT^0.44*A^0.725
     (k = 0.024 internal, 0.048 external), for the copper weight given.
     Rated against `A_rms`, NOT the peak: IPC-2221 is a steady-state THERMAL
     rule, and a 2.1 A / 577 us pulse at 12.5 % duty heats copper like its
     0.74 A RMS. The peak is what sets the IR DROP, which is a different test
     with a different budget (the module's 350 mV).
  4. IR DROP -- squares counted along that same widest path
     (N = sum ds/w(s) from the distance transform), times the sheet resistance,
     times the net's peak current. This is what a "< 150 mOhm source impedance"
     datasheet line actually asks for.
  5. TERMINAL TABS as SHAPES -- each must leave its pad FLUSH (the full pad
     width across the exit), carry no corner tighter than 45 degrees, and lie
     across no other pad. All three were defects a person saw before any gate.
  6. CONNECTIONS -- how every power pad reaches its plane (through-hole, a tab,
     a stub and n vias, or its decap on a fine-pitch part), and whether any
     outer-layer power copper reaches nothing: a stub going nowhere, an orphan
     via. Both of those survived a pass here before this check existed.
  7. SLIVERS AND SPIKES -- copper narrower than --sliver anywhere (a fab and
     aesthetic defect: an acid trap and an antenna), reported with its area and
     location, plus the fraction of the region that is sliver.

  python planecheck.py --board stratos2-comms                 # live read + cache
  python planecheck.py --board stratos2-comms --cached        # re-measure offline
  python planecheck.py --board stratos2-comms --json          # machine-readable

The current budget lives in `boards/<b>/power-budget.json` (authored, it is
design intent, not geometry):

{
  "_doc": "...",
  "copper_oz": {"outer": 1.0, "inner": 0.5},
  "delta_t_c": 10,
  "nets": {
    "+4V0": {"source": ["U6.4"], "loads": {"U5.34": 2.1, "R1.1": 0.012},
             "peak_A": 2.1, "min_width_mm": 1.524, "max_mohm": 150,
             "why": "SIM800C-VBAT-TRACE-60MIL"}
  }
}

`source` = where current ENTERS the region (a regulator output, the connector
pins); `loads` = pad -> amps. A pad named in neither is still checked for
fragment membership. With no budget file the class width is the floor and every
pad is measured against every other, which is stricter and slower.

Exit 1 if any net fails a floor, splits into pieces, or exceeds its mOhm budget.
Needs shapely, numpy, scipy.
"""
import argparse
import heapq
import json
import math
import sys
from pathlib import Path

try:
    import numpy as np
    from scipy import ndimage
    from shapely.geometry import Polygon, MultiPolygon
    from shapely.ops import unary_union
except ImportError:  # pragma: no cover
    sys.exit("planecheck needs numpy, scipy and shapely")

sys.path.insert(0, str(Path(__file__).resolve().parent))

ROOT = Path(__file__).resolve().parents[2]
MIL = 0.0254
COPPER_GRID = 0.254          # pour fill sources are in 10-mil units
RHO_CU = 1.72e-8             # ohm-m at 20 C
OZ_M = 34.8e-6               # 1 oz copper thickness, metres

# ---------------------------------------------------------------- live read

FILLS_JS = r"""
const out = [];
for (const p of await eda.pcb_PrimitivePour.getAll()) {
  const name = p.getState_PourName ? p.getState_PourName() : '';
  const net = p.getState_Net(), layer = p.getState_Layer();
  let cr = null;
  try { cr = await p.getCopperRegion(); } catch (e) { cr = null; }
  if (!cr) { out.push({name, net, layer, fills: null}); continue; }
  const fills = cr.getState_PourFills ? cr.getState_PourFills() : cr.pourFills;
  const srcs = [];
  for (const f of fills) {
    try {
      const s = f.path.getSourceStrictComplex ? f.path.getSourceStrictComplex() : f.path.getSource();
      srcs.push({s, w: f.lineWidth || 0, fill: !!f.fill});
    } catch (e) {}
  }
  out.push({name, net, layer, fills: srcs});
}
return out;"""


def read_live_fills(cache):
    from edabridge import exj, preflight, DOC_PCB
    preflight(DOC_PCB)
    data = exj(FILLS_JS, timeout=300)
    cache.write_text(json.dumps(data), encoding="utf-8")
    return data


# ------------------------------------------------------- polygon source parse

def parse_source(src):
    """EasyEDA polygon source -> [(x, y), ...] in the source's own units.
    'ARC' is followed by an ANGLE and then the endpoint: skipping the angle is
    the whole trick (it is not a coordinate)."""
    pts, i = [], 0
    if src and isinstance(src[0], (int, float)):
        pts.append((src[0], src[1]))
        i = 2
    while i < len(src):
        t = src[i]
        if t == "L":
            i += 1
            while i + 1 < len(src) and isinstance(src[i], (int, float)):
                pts.append((src[i], src[i + 1]))
                i += 2
        elif t in ("ARC", "CARC"):
            pts.append((src[i + 2], src[i + 3]))
            i += 4
        elif isinstance(t, (int, float)):
            pts.append((t, src[i + 1]))
            i += 2
        else:
            i += 1
    return pts


def fill_polygon(fill_src, scale=COPPER_GRID):
    """One pourFill -> a shapely polygon in mm (ring 1 outer, rings 2+ holes)."""
    rings = fill_src if fill_src and isinstance(fill_src[0], list) else [fill_src]
    parsed = [[(x * scale, y * scale) for x, y in parse_source(r)] for r in rings]
    parsed = [r for r in parsed if len(r) >= 3]
    if not parsed:
        return None
    poly = Polygon(parsed[0], parsed[1:] if len(parsed) > 1 else None)
    if not poly.is_valid:
        poly = poly.buffer(0)
    return poly if not poly.is_empty else None


# ------------------------------------------------------------- measurement

def rasterise(geom, res):
    """MultiPolygon -> (mask, origin, res). True where copper is."""
    x0, y0, x1, y1 = geom.bounds
    pad = res * 3
    x0, y0, x1, y1 = x0 - pad, y0 - pad, x1 + pad, y1 + pad
    nx = int(math.ceil((x1 - x0) / res)) + 1
    ny = int(math.ceil((y1 - y0) / res)) + 1
    if nx * ny > 40_000_000:
        raise MemoryError(f"raster {nx}x{ny} too large; raise --res")
    # point-in-polygon per cell centre, done by scanline through shapely prep
    from shapely.prepared import prep
    from shapely.geometry import box as shbox
    mask = np.zeros((ny, nx), dtype=bool)
    pg = prep(geom)
    # coarse tiling keeps the per-point test cheap
    tile = 64
    for iy in range(0, ny, tile):
        for ix in range(0, nx, tile):
            ty, tx = min(tile, ny - iy), min(tile, nx - ix)
            cell = shbox(x0 + ix * res, y0 + iy * res,
                         x0 + (ix + tx) * res, y0 + (iy + ty) * res)
            if not pg.intersects(cell):
                continue
            if pg.contains(cell):
                mask[iy:iy + ty, ix:ix + tx] = True
                continue
            ys = y0 + (np.arange(iy, iy + ty) + 0.0) * res
            xs = x0 + (np.arange(ix, ix + tx) + 0.0) * res
            from shapely.geometry import Point
            for jy, yy in enumerate(ys):
                for jx, xx in enumerate(xs):
                    if pg.contains(Point(xx, yy)):
                        mask[iy + jy, ix + jx] = True
    return mask, (x0, y0), res


def widest_path(dist, start, goal):
    """Maximin (bottleneck) path: maximise the minimum half-width along the way.
    Returns (bottleneck_halfwidth_px, path[(iy,ix)...]) or (0, None)."""
    ny, nx = dist.shape
    best = np.zeros(dist.shape, dtype=np.float32)
    prev = {}
    sy, sx = start
    if dist[sy, sx] <= 0:
        return 0.0, None
    best[sy, sx] = dist[sy, sx]
    pq = [(-dist[sy, sx], sy, sx)]
    seen = np.zeros(dist.shape, dtype=bool)
    while pq:
        negw, y, x = heapq.heappop(pq)
        if seen[y, x]:
            continue
        seen[y, x] = True
        if (y, x) == goal:
            break
        w = -negw
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1),
                       (1, 1), (1, -1), (-1, 1), (-1, -1)):
            ny_, nx_ = y + dy, x + dx
            if not (0 <= ny_ < ny and 0 <= nx_ < nx) or seen[ny_, nx_]:
                continue
            d = dist[ny_, nx_]
            if d <= 0:
                continue
            nw = min(w, d)
            if nw > best[ny_, nx_]:
                best[ny_, nx_] = nw
                prev[(ny_, nx_)] = (y, x)
                heapq.heappush(pq, (-nw, ny_, nx_))
    gy, gx = goal
    if best[gy, gx] <= 0:
        return 0.0, None
    path, cur = [goal], goal
    while cur != start:
        cur = prev.get(cur)
        if cur is None:
            return 0.0, None
        path.append(cur)
    path.reverse()
    return float(best[gy, gx]), path


def path_squares(path, dist, res):
    """Number of squares along a path: sum(ds / w) with w = 2*dist."""
    n = 0.0
    for (y1, x1), (y2, x2) in zip(path, path[1:]):
        ds = res * (math.sqrt(2) if (y1 != y2 and x1 != x2) else 1.0)
        w = max(2.0 * dist[y2, x2] * res, res)
        n += ds / w
    return n


def ampacity(width_mm, thick_oz, delta_t, internal=True):
    """IPC-2221: I = k * dT^0.44 * A^0.725, A in mil^2."""
    k = 0.024 if internal else 0.048
    area_mil2 = (width_mm / MIL) * (thick_oz * 1.378)
    return k * (delta_t ** 0.44) * (area_mil2 ** 0.725)


def width_for_current(amps, thick_oz, delta_t, internal=True):
    k = 0.024 if internal else 0.048
    area = (amps / (k * delta_t ** 0.44)) ** (1 / 0.725)
    return area / (thick_oz * 1.378) * MIL


def sheet_mohm(thick_oz):
    return RHO_CU / (thick_oz * OZ_M) * 1000.0


def via_amp(dia_mm, delta_t, plating_um=25.0, drill_mm=None):
    """Current one plated barrel carries. The conductor is the PLATING, an
    annulus of circumference pi*drill and thickness `plating_um` (JLCPCB plates
    >= 18 um, 25 um typical). IPC-2221 internal k: a barrel is buried in FR4 and
    this is the conservative end -- Saturn/IPC-2152 style numbers are ~1.7x
    higher. Gate on this one."""
    drill = drill_mm if drill_mm else max(dia_mm - 0.3, 0.2)
    area_mm2 = math.pi * drill * (plating_um / 1000.0)
    area_mil2 = area_mm2 / (MIL ** 2)
    return 0.024 * (delta_t ** 0.44) * (area_mil2 ** 0.725)


VIAS_JS = """const out = [];
for (const v of await eda.pcb_PrimitiveVia.getAll())
  out.push([v.getState_Net() || '', v.getState_X() * 0.0254, v.getState_Y() * 0.0254,
            v.getState_Diameter() * 0.0254, v.getState_HoleDiameter() * 0.0254]);
return out;"""


# --------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--budget", help="power-budget.json (default: boards/<b>/power-budget.json)")
    ap.add_argument("--cached", action="store_true", help="re-use the last live read")
    ap.add_argument("--res", type=float, default=0.1, help="raster step, mm")
    ap.add_argument("--sliver", type=float, default=0.3,
                    help="copper narrower than this is a sliver, mm")
    ap.add_argument("--nets", help="comma list; default every poured non-plane net")
    ap.add_argument("--escape", type=float, default=1.5,
                    help="copper within this of a terminal pad is its ESCAPE, "
                         "bounded by pin pitch, and is reported separately from "
                         "the field neck, mm")
    ap.add_argument("--via-reach", type=float, default=2.0,
                    help="a via this close to a pad counts as feeding it, mm")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    via_reach = a.via_reach
    bdir = ROOT / "boards" / a.board
    cache = ROOT / ".tmp" / f"plane-fills-{a.board}.json"
    vcache = ROOT / ".tmp" / f"plane-vias-{a.board}.json"
    if a.cached and cache.exists():
        raw = json.loads(cache.read_text(encoding="utf-8"))
        live_vias_raw = json.loads(vcache.read_text(encoding="utf-8")) if vcache.exists() else []
    else:
        raw = read_live_fills(cache)
        from edabridge import exj
        live_vias_raw = exj(VIAS_JS, timeout=120)
        vcache.write_text(json.dumps(live_vias_raw), encoding="utf-8")
    live_vias = [{"net": v[0], "x": v[1], "y": v[2], "d": v[3], "hole": v[4]}
                 for v in live_vias_raw]
    tab_fills = []
    if not a.cached:
        from edabridge import exj as _exj
        tab_fills = _exj("""const M = 0.0254; const out = [];
for (const f of await eda.pcb_PrimitiveFill.getAll()) {
  let src = null; try { src = f.getState_ComplexPolygon().getSource(); } catch (e) { continue; }
  const xs = [], ys = [];
  for (let i = 0; i < src.length - 1; i++) {
    if (typeof src[i] === 'number' && typeof src[i + 1] === 'number') { xs.push(src[i] * M); ys.push(src[i + 1] * M); i++; }
  }
  if (!xs.length) continue;
  const pts = []; for (let i = 0; i < xs.length; i++) pts.push([xs[i], ys[i]]);
  out.push({net: f.getState_Net() || '', pts, cx: (Math.max(...xs) + Math.min(...xs)) / 2,
            cy: (Math.max(...ys) + Math.min(...ys)) / 2,
            hx: (Math.max(...xs) - Math.min(...xs)) / 2, hy: (Math.max(...ys) - Math.min(...ys)) / 2});
}
return out;""", timeout=120)
        (ROOT / ".tmp" / f"plane-tabs-{a.board}.json").write_text(json.dumps(tab_fills), encoding="utf-8")
    else:
        tp = ROOT / ".tmp" / f"plane-tabs-{a.board}.json"
        if tp.exists():
            tab_fills = json.loads(tp.read_text(encoding="utf-8"))
    # The pad/segment geometry must be as fresh as the fills, or a drop created
    # after the last snapshot reads as absent (U6.2's second via did).
    if not a.cached:
        try:
            import routecheck
            routecheck.snapshot()
        except Exception as e:
            print(f"note: could not refresh live geometry ({e}); using the cache")
    geom_pads, geom_segs = [], []
    gp = ROOT / ".tmp" / "live-geom.json"
    if gp.exists():
        _g = json.loads(gp.read_text(encoding="utf-8"))
        geom_pads, geom_segs = _g.get("pads", []), _g.get("segs", [])

    nc = json.loads((bdir / "netclasses.json").read_text(encoding="utf-8"))
    cls_of, width_of = {}, {}
    for c in nc.get("classes", []):
        for n in c.get("nets", []):
            cls_of[n] = c["name"]
            width_of[n] = c.get("width_mm", c.get("width_mil", 8) * MIL)
    plane_nets = set(nc.get("plane", {}).get("nets", ["GND"])) | {"GND"}

    bpath = Path(a.budget) if a.budget else bdir / "power-budget.json"
    budget = json.loads(bpath.read_text(encoding="utf-8")) if bpath.exists() else {}
    bnets = budget.get("nets", {})
    oz = budget.get("copper_oz", {"outer": 1.0, "inner": 0.5})
    dt = budget.get("delta_t_c", 10)

    snap = json.loads((bdir / f"{a.board}.snapshot.json").read_text(encoding="utf-8"))
    pad_xy = {}
    for c in snap["components"]:
        for p in c["pads"]:
            pad_xy[f"{c['des']}.{p['n']}"] = tuple(p["at_mm"])
            pad_xy.setdefault(f"{c['des']}.{p.get('net')}", tuple(p["at_mm"]))
    net_pads, pad_size, pad_name = {}, {}, {}
    for c in snap["components"]:
        for p in c["pads"]:
            pad_size[f"{c['des']}.{p['n']}"] = (p.get("w_mm", 0.5), p.get("h_mm", 0.5))
            pad_name[(round(p["at_mm"][0], 2), round(p["at_mm"][1], 2))] = f"{c['des']}.{p['n']}"
            if p.get("net"):
                net_pads.setdefault(p["net"], []).append(
                    (f"{c['des']}.{p['n']}", tuple(p["at_mm"])))

    LNAME_PRE = {1: "TOP", 2: "BOTTOM", 15: "INNER1", 16: "INNER2"}
    want = set(a.nets.split(",")) if a.nets else None
    report, errors, warns = [], 0, 0
    unserved, served = {}, set()

    # group fills by (net, layer)
    groups = {}
    for pour in raw:
        net, layer = pour["net"], pour["layer"]
        if net in plane_nets and not want:
            continue
        if want and net not in want:
            continue
        groups.setdefault((net, layer), {"names": [], "polys": [], "spokes": []})
        groups[(net, layer)]["names"].append(pour["name"])
        if not pour["fills"]:
            continue
        for f in pour["fills"]:
            src = f["s"] if isinstance(f, dict) else f
            w = (f.get("w") or 0) * COPPER_GRID if isinstance(f, dict) else 0.0
            poly = fill_polygon(src)
            if poly is None:
                # a 2-point "fill" is a THERMAL SPOKE: a line, not an area.
                pts = [(x * COPPER_GRID, y * COPPER_GRID) for x, y in parse_source(src)]
                if len(pts) == 2 and w > 0:
                    groups[(net, layer)]["spokes"].append((pts, w))
                continue
            if poly.area > 1e-9:
                groups[(net, layer)]["polys"].append(poly)
            elif w > 0:
                groups[(net, layer)]["spokes"].append(
                    ([(x * COPPER_GRID, y * COPPER_GRID) for x, y in parse_source(src)][:2], w))

    poured_nets = {net for (net, layer) in groups
                   if LNAME_PRE.get(layer, "").startswith("INNER")}
    pad_fp = {}
    for c in snap["components"]:
        for q in c["pads"]:
            pad_fp[f"{c['des']}.{q['n']}"] = c.get("footprint_name", "")
    outer_pours = {}
    for pour in raw:
        if pour["layer"] not in (1, 2) or not pour["fills"]:
            continue
        for f in pour["fills"]:
            src = f["s"] if isinstance(f, dict) else f
            pg = fill_polygon(src)
            if pg is not None and pg.area > 0.05:
                outer_pours.setdefault(pour["net"], []).append(pg)

    LNAME = {1: "TOP", 2: "BOTTOM", 15: "INNER1", 16: "INNER2"}
    print(f"planecheck {a.board}: {len(groups)} poured net/layer regions, "
          f"copper {oz['inner']} oz inner / {oz['outer']} oz outer, dT {dt} C, "
          f"raster {a.res} mm\n")

    for (net, layer), g in sorted(groups.items(), key=lambda kv: (-sum(p.area for p in kv[1]['polys']), kv[0][0])):
        lname = LNAME.get(layer, f"L{layer}")
        internal = lname.startswith("INNER")
        thick = oz["inner"] if internal else oz["outer"]
        spec = bnets.get(net, {})
        floor = spec.get("min_width_mm", width_of.get(net, 0.2032))
        peak = spec.get("peak_A")
        entry = {"net": net, "layer": lname, "pours": g["names"]}

        if not g["polys"]:
            print(f"{net:<11} {lname:<7} NO FILL -- the pour exists but poured nothing")
            errors += 1
            report.append({**entry, "error": "no fill"})
            continue

        # Thermal spokes come back as 2-point degenerate "fills"; drop them.
        real = [p for p in g["polys"] if p.area > 0.05]
        geom = unary_union(real)
        if isinstance(geom, Polygon):
            geom = MultiPolygon([geom])
        pieces = sorted(geom.geoms, key=lambda p: -p.area)
        area = sum(p.area for p in pieces)
        print(f"{net:<11} {lname:<7} {area:8.1f} mm2  "
              f"{len(pieces)} piece{'s' if len(pieces) != 1 else ''}"
              f"  class floor {floor:.3f} mm"
              + (f"  peak {peak} A" if peak else ""))

        # --- which pads/vias are in which piece
        pads = net_pads.get(net, [])
        srcs = spec.get("source") or []
        loads = spec.get("loads") or {}
        def piece_of(pt):
            from shapely.geometry import Point
            P = Point(pt)
            for i, pc in enumerate(pieces):
                if pc.buffer(0.05).contains(P):
                    return i
            return None
        members = {name: piece_of(xy) for name, xy in pads}
        inside = {k: v for k, v in members.items() if v is not None}
        if len(set(inside.values())) > 1:
            byp = {}
            for k, v in inside.items():
                byp.setdefault(v, []).append(k)
            print(f"    ERROR copper is in {len(set(inside.values()))} electrically separate "
                  f"pieces: " + "; ".join(f"[{i}] {', '.join(sorted(v)[:5])}" for i, v in sorted(byp.items())))
            errors += 1
        if len(pieces) > 1:
            small = sum(p.area for p in pieces[1:])
            orphan = [i for i in range(1, len(pieces))
                      if not any(v == i for v in inside.values())]
            print(f"    note  biggest piece {pieces[0].area:.1f} mm2 "
                  f"({100 * pieces[0].area / area:.1f} %), {small:.1f} mm2 in "
                  f"{len(pieces) - 1} smaller piece(s)"
                  + (f", {len(orphan)} carrying no pad (dead copper)" if orphan else ""))
            if orphan:
                warns += 1

        # --- raster + distance transform on the biggest piece
        main_piece = pieces[0]
        try:
            mask, (ox, oy), res = rasterise(main_piece, a.res)
        except MemoryError as e:
            print(f"    skip  {e}")
            continue
        dist = ndimage.distance_transform_edt(mask).astype(np.float32)

        def to_px(pt):
            return (int(round((pt[1] - oy) / res)), int(round((pt[0] - ox) / res)))

        def nearest_copper(px, reach=1.2):
            # a same-net pad sits in a THERMAL RELIEF -- a hole in the fill with
            # spokes across it -- so its centre is not on copper. Snap out to
            # the copper that surrounds the relief, by the pad's own size.
            y, x = px
            ny_, nx_ = dist.shape
            if 0 <= y < ny_ and 0 <= x < nx_ and dist[y, x] > 0:
                return (y, x)
            best, bd = None, 1e9
            r = int(round(reach / res))
            for dy in range(-r, r + 1):
                for dx in range(-r, r + 1):
                    yy, xx = y + dy, x + dx
                    if 0 <= yy < ny_ and 0 <= xx < nx_ and dist[yy, xx] > 0:
                        d = dy * dy + dx * dx
                        if d < bd:
                            bd, best = d, (yy, xx)
            return best

        # the paths to measure: explicit `paths`, else source x loads
        paths = list(spec.get("paths") or [])
        if not paths:
            if not srcs:
                srcs = [n for n, v in inside.items() if v == 0][:1]
            if not loads:
                loads = {n: (peak or 0.0) for n, v in inside.items()
                         if v == 0 and n not in srcs}
            paths = [{"from": s_, "to": l_, "A": amps}
                     for s_ in srcs for l_, amps in loads.items()]

        worst = None
        rows = []
        for pth in paths:
            sname, lname_ = pth["from"], pth["to"]
            amps = pth.get("A") or 0.0                       # peak, for IR drop
            arms = pth.get("A_rms", amps)                     # RMS, for heating
            sxy, lxy = pad_xy.get(sname), pad_xy.get(lname_)
            if sxy is None or lxy is None:
                print(f"    WARN  {sname} -> {lname_}: not a pad on this board")
                warns += 1
                continue
            def reach_of(nm):
                w, h = pad_size.get(nm, (0.5, 0.5))
                return max(1.2, math.hypot(w, h) / 2 + 0.8)
            spx = nearest_copper(to_px(sxy), reach_of(sname))
            lpx = nearest_copper(to_px(lxy), reach_of(lname_))
            if spx is None or lpx is None:
                # this LAYER does not serve the path; another one may. Recorded
                # and judged once per net, after every layer has been measured.
                unserved.setdefault((sname, lname_), pth)
                continue
            served.add((sname, lname_))
            # THE ESCAPE MUST NOT CAP THE SEARCH. A maximin search seeded at a
            # pad inherits that pad's own narrow width as its ceiling, so every
            # route ties at the escape and the winner is whichever the queue
            # pops first -- which hugged the region's edge for 10 mm and read
            # as a 1.0 mm plane (2026-09-19, and the plane is 5.5 mm there).
            # Free the escape zone, search the FIELD, measure the escape apart.
            esc_px = a.escape / res
            yy, xx = np.ogrid[0:dist.shape[0], 0:dist.shape[1]]
            free = (((yy - spx[0]) ** 2 + (xx - spx[1]) ** 2) <= esc_px ** 2) |                    (((yy - lpx[0]) ** 2 + (xx - lpx[1]) ** 2) <= esc_px ** 2)
            dsearch = np.where(free & (dist > 0), np.float32(1e6), dist)
            hw, path = widest_path(dsearch, spx, lpx)
            if path is None:
                print(f"    ERROR no copper path {sname} -> {lname_}")
                errors += 1
                continue
            nsq = path_squares(path, dist, res)
            mohm = nsq * sheet_mohm(thick)
            # A pad's ESCAPE is set by its pin pitch, not by the plane: copper
            # leaving a 1.27 mm-pitch TO-252 pin or a 1.1 mm-pitch module pad
            # CANNOT be 60 mil wide, and calling that a bottleneck condemns
            # every correct board. So the neck is measured over the FIELD --
            # the path outside `--escape` of either endpoint -- and the escape
            # is reported beside it as its own number.
            field = [i for i, (py_, px_) in enumerate(path) if not free[py_, px_]]
            if field:
                i_min = min(field, key=lambda i: dist[path[i]])
                neck = 2.0 * float(dist[path[i_min]]) * res
            else:
                # The pads are closer than 2 x escape: there IS no field between
                # them, every pixel is free, the search has no gradient and the
                # path wanders. Such a pair is escape-bound by definition and
                # gets no neck verdict -- only the escape one.
                i_min = 0
                neck = None
            escape = 2.0 * min(float(dist[path[0]]), float(dist[path[-1]])) * res
            ny_, nx__ = path[i_min]
            at = (ox + nx__ * res, oy + ny_ * res)
            cap = ampacity(neck, thick, dt, internal) if neck is not None else float("inf")
            esc_cap = ampacity(escape, thick, dt, internal)
            dpad = math.dist(sxy, lxy)
            rows.append((sname, lname_, arms, neck, at, cap, mohm, pth.get("why", ""),
                         amps, escape, esc_cap, dpad))
            if neck is not None and (worst is None or worst[3] is None or neck < worst[3]):
                worst = rows[-1]

        for (sname, lname_, amps, neck, at, cap, mohm, why, peak_a,
             escape, esc_cap, dpad) in sorted(rows, key=lambda r: (r[3] is not None, r[3] or 0))[:10]:
            if neck is None:
                print(f"    ok  {sname:>8} -> {lname_:<8} adjacent ({dpad:.1f} mm apart): "
                      f"escape-bound, no field to neck  {mohm:5.1f} mOhm"
                      + (f"   [{why}]" if why else ""))
            else:
                ok = "ok " if neck >= floor - 1e-6 else "LOW"
                amp_ok = "" if not amps else (
                    f", {cap:.1f} A vs {amps} A rms"
                    + ("" if cap >= amps else "  <-- COPPER OVER"))
                print(f"    {ok} {sname:>8} -> {lname_:<8} neck {neck:5.2f} mm at "
                      f"({at[0]:6.1f},{at[1]:6.1f})  {mohm:5.1f} mOhm{amp_ok}"
                      + (f"   [{why}]" if why else ""))
                if neck < floor - 1e-6:
                    errors += 1
                if amps and cap < amps:
                    errors += 1
            if amps and esc_cap < amps:
                print(f"        escape {escape:.2f} mm at a pad carries only "
                      f"{esc_cap:.2f} A vs {amps} A rms -- the pin pitch bounds this, "
                      f"so widen it with a TOP polygon terminal or more via drops, "
                      f"not with the plane")
                warns += 1

        terminals = {}
        for pth in paths:
            arms_ = pth.get("A_rms", pth.get("A") or 0.0)
            for nm in (pth["from"], pth["to"]):
                terminals[nm] = max(terminals.get(nm, 0.0), arms_)

        # --- THE SPOKE. A pour reaches a same-net pad through thermal spokes,
        # not solid copper: n spokes of the pour's line width IS the connection,
        # and on a 2 A terminal that is the bottleneck, not the plane.
        spokes = g.get("spokes") or []
        for nm, amps in sorted(terminals.items(), key=lambda kv: -kv[1]):
            xy = pad_xy.get(nm)
            if not amps or xy is None:
                continue
            w, h = pad_size.get(nm, (0.5, 0.5))
            reach = math.hypot(w, h) / 2 + 0.6
            mine = [(pts, sw) for pts, sw in spokes
                    if min(math.hypot(px - xy[0], py - xy[1]) for px, py in pts) <= reach]
            if not mine:
                continue
            scap = sum(ampacity(sw, thick, dt, internal) for _, sw in mine)
            mark = "ok " if scap >= amps else "LOW"
            print(f"    {mark} {nm:>8} joins the pour by {len(mine)} thermal spoke(s) of "
                  f"{mine[0][1]:.2f} mm = {scap:.2f} A vs {amps} A rms"
                  + ("" if scap >= amps else "  <-- SPOKE-LIMITED, pour it solid or widen the spoke"))
            if scap < amps:
                errors += 1

        # --- THE VIAS. On a plane the copper is rarely the bottleneck; the
        # drops are. A 0.3 mm barrel plated 25 um is 0.024 mm2 of copper --
        # about a 20 mil trace -- so a 2 A terminal fed by one via is a defect
        # no DRC reports and no area measurement sees.
        vias = [v for v in live_vias if v["net"] == net]
        for nm, amps in sorted(terminals.items(), key=lambda kv: -kv[1]):
            if not amps:
                continue
            xy = pad_xy.get(nm)
            if xy is None:
                continue
            # reach scales with the PAD: a drop beside a 1210 or a 6 mm
            # electrolytic sits further than 2 mm from the pad centre and was
            # not counted, so a correctly doubled terminal read as single-via
            # (2026-09-19). powervias sizes drops with the same rule.
            # Pad extents from the LIVE geometry, which has the part's rotation
            # applied. The snapshot's w/h are footprint-LOCAL, so on a 90-degree
            # part they are swapped and a tab 2.0 mm below a pin reads as out of
            # range -- U6.2 and U6.4 each showed 1 via while carrying 2.
            gq = min(geom_pads, key=lambda q: math.hypot(q["x"] - xy[0], q["y"] - xy[1]))                 if geom_pads else None
            if gq and math.hypot(gq["x"] - xy[0], gq["y"] - xy[1]) < 0.05:
                pw, ph = 2 * gq["hx"], 2 * gq["hy"]
            else:
                pw, ph = pad_size.get(nm, (0.5, 0.5))
            reach_v = max(via_reach, math.hypot(pw, ph) / 2 + 1.0)
            # PROXIMITY IS THE FALLBACK; the STUB is the truth. A drop is a via
            # joined to the pad by a same-net segment -- powervias draws exactly
            # that -- and no radius gets a long pin pad and a 1210 both right
            # (U6.2's second via sat 2.43 mm out and read as absent).
            # ...and the chain, not just the first hop: powervias stacks a second
            # via off the first when the pad's own flank is taken, so the drop is
            # pad -> via1 -> via2 and a one-hop test counts one (U6.2, 2026-09-19).
            # Walk same-net STUBS (short segments) a few hops from the pad.
            stubs = [sg for sg in geom_segs
                     if sg.get("net") == net and math.dist(tuple(sg["a"]), tuple(sg["b"])) <= 3.0]
            reached, frontier = [xy], [xy]
            for _ in range(4):
                nxt = []
                for pt in frontier:
                    for sg in stubs:
                        a_, b_ = tuple(sg["a"]), tuple(sg["b"])
                        for e1, e2 in ((a_, b_), (b_, a_)):
                            if math.dist(e1, pt) < 0.12 and all(
                                    math.dist(e2, q) >= 0.12 for q in reached):
                                reached.append(e2)
                                nxt.append(e2)
                frontier = nxt
                if not frontier:
                    break
            # ...and the vias inside a TAB that touches this pad: they hang off
            # no stub and the far rank sits outside any sane radius, so a
            # 2-via terminal reads as 1 (U6.2 and U6.4 did, 2026-09-19).
            in_tab = []
            for f in tab_fills:
                if f["net"] != net:
                    continue
                if (abs(f["cx"] - xy[0]) > f["hx"] + pw / 2 + 0.4
                        or abs(f["cy"] - xy[1]) > f["hy"] + ph / 2 + 0.4):
                    continue
                for v in vias:
                    if (abs(v["x"] - f["cx"]) <= f["hx"] + 0.1
                            and abs(v["y"] - f["cy"]) <= f["hy"] + 0.1):
                        in_tab.append((v["x"], v["y"]))
            near = [v for v in vias
                    if math.hypot(v["x"] - xy[0], v["y"] - xy[1]) <= reach_v
                    or any(math.hypot(v["x"] - q[0], v["y"] - q[1]) < 0.12 for q in reached)
                    or (v["x"], v["y"]) in in_tab]
            th = any(g["hole"] and abs(g["x"] - xy[0]) < 0.05 and abs(g["y"] - xy[1]) < 0.05
                     for g in geom_pads)
            if th:
                print(f"    ok  {nm:>8} is a through-hole pad: the barrel IS the drop")
                continue
            ncap = sum(via_amp(v["d"], dt) for v in near)
            mark = "ok " if ncap >= amps else "LOW"
            print(f"    {mark} {nm:>8} fed by {len(near)} via(s) within {reach_v:.1f} mm "
                  f"= {ncap:.2f} A vs {amps} A rms needed"
                  + ("" if ncap >= amps else
                     f"  <-- needs {math.ceil(amps / max(via_amp(0.6, dt), 1e-9))} of 0.3 mm drill, "
                     f"or a TOP polygon terminal"))
            if ncap < amps:
                errors += 1

        if worst:
            neck, cap, mohm = worst[3], worst[5], worst[6]
            entry.update({"neck_mm": round(float(neck), 3), "mohm": round(float(mohm), 2),
                          "amps_at_neck": round(float(cap), 2)})
            maxm = spec.get("max_mohm")
            if maxm and mohm > maxm:
                print(f"    ERROR worst path {mohm:.1f} mOhm > the {maxm} mOhm budget "
                      f"({spec.get('why', '')})")
                errors += 1
            elif maxm:
                print(f"    ok  worst path {mohm:.1f} mOhm inside the {maxm} mOhm budget"
                      + (f" ({spec['why']})" if spec.get("why") else ""))
            if peak:
                drop = mohm * peak
                print(f"    ok  IR drop at {peak} A = {drop:.1f} mV over the plane")

        # --- slivers: copper that survives no erosion of --sliver/2
        eroded = main_piece.buffer(-a.sliver / 2).buffer(a.sliver / 2)
        sliver = main_piece.difference(eroded)
        if sliver.area > 0.05:
            sl = [p for p in (sliver.geoms if hasattr(sliver, "geoms") else [sliver])
                  if p.area > 0.02]
            worst_sl = max(sl, key=lambda p: p.area) if sl else None
            print(f"    {'WARN ' if sliver.area > 0.5 else 'note '}"
                  f"{sliver.area:.2f} mm2 ({100 * sliver.area / area:.2f} %) is narrower "
                  f"than {a.sliver} mm, in {len(sl)} spot(s)"
                  + (f", worst {worst_sl.area:.2f} mm2 at "
                     f"({worst_sl.centroid.x:.1f},{worst_sl.centroid.y:.1f})" if worst_sl else ""))
            if sliver.area > 0.5:
                warns += 1
        entry["area_mm2"] = round(area, 1)
        entry["pieces"] = len(pieces)
        report.append(entry)
        print()

    # ---------------------------------------------------------------- tabs
    # Every terminal TAB is judged as a shape, not just as copper: it must leave
    # its pad FLUSH (the full pad width across the exit), carry no corner
    # tighter than 45 degrees, and lie across no other pad. Each of those was a
    # real defect the user saw before a gate did (2026-09-19).
    if tab_fills and geom_pads:
        from shapely.geometry import Polygon as _P, LineString as _L, box as _B
        print("terminal tabs")
        nbad = 0
        for f in tab_fills:
            if not f.get("pts"):
                continue
            poly = _P(f["pts"])
            if not poly.is_valid:
                poly = poly.buffer(0)
            hit = []
            for q in geom_pads:
                if q.get("net") != f["net"]:
                    continue
                r_ = _B(q["x"] - q["hx"], q["y"] - q["hy"], q["x"] + q["hx"], q["y"] + q["hy"])
                if poly.intersects(r_):
                    hit.append(q)
            # Adjacent same-net pads of ONE PART are one terminal, and a tab
            # bonding them is the correct drawing, not a crossing -- the GSM
            # module's VBAT pair is exactly that (user, 2026-09-20). Count a
            # crossing only across parts, or across pads too far apart to be
            # one terminal.
            if len(hit) > 1:
                owner = {}
                for c_ in snap["components"]:
                    for q_ in c_["pads"]:
                        owner[(round(q_["at_mm"][0], 2), round(q_["at_mm"][1], 2))] = c_["des"]
                des = [owner.get((round(q["x"], 2), round(q["y"], 2))) for q in hit]
                if len(set(d for d in des if d)) == 1 and all(des):
                    span = max(math.hypot(a_["x"] - b_["x"], a_["y"] - b_["y"])
                               for a_ in hit for b_ in hit)
                    if span <= 3.0:
                        hit = hit[:1]           # one terminal, spanned by design
            if not hit:
                continue
            cx, cy = poly.centroid.x, poly.centroid.y
            g = min(hit, key=lambda q: math.hypot(q["x"] - cx, q["y"] - cy))
            nm = pad_name.get((round(g["x"], 2), round(g["y"], 2)), "?")
            dx, dy = cx - g["x"], cy - g["y"]
            if abs(dx) >= abs(dy):
                ux, uy = (1 if dx > 0 else -1), 0
            else:
                ux, uy = 0, (1 if dy > 0 else -1)
            if ux:
                ex = g["x"] + ux * g["hx"]
                edge = _L([(ex, g["y"] - g["hy"]), (ex, g["y"] + g["hy"])]); full = 2 * g["hy"]
            else:
                ey = g["y"] + uy * g["hy"]
                edge = _L([(g["x"] - g["hx"], ey), (g["x"] + g["hx"], ey)]); full = 2 * g["hx"]
            got = poly.intersection(edge).length
            pts_ = list(poly.exterior.coords)[:-1]
            mn = 180.0
            for i in range(len(pts_)):
                a_, b_, c_ = pts_[i - 1], pts_[i], pts_[(i + 1) % len(pts_)]
                v1 = (a_[0] - b_[0], a_[1] - b_[1]); v2 = (c_[0] - b_[0], c_[1] - b_[1])
                n1, n2 = math.hypot(*v1), math.hypot(*v2)
                if n1 < 1e-9 or n2 < 1e-9:
                    continue
                mn = min(mn, math.degrees(math.acos(
                    max(-1.0, min(1.0, (v1[0] * v2[0] + v1[1] * v2[1]) / (n1 * n2))))))
            why = []
            if got < full - 0.02:
                why.append(f"root {full - got:.2f} mm short of the pad edge (a wedge)")
            if mn < 44:
                why.append(f"a {mn:.0f} degree corner")
            if len(hit) > 1:
                why.append(f"lies across {len(hit) - 1} other same-net pad(s)")
            if why:
                nbad += 1
                errors += 1
                print(f"    ERROR {nm:>8} tab: " + "; ".join(why))
            else:
                print(f"    ok  {nm:>8} tab flush across {full:.2f} mm, "
                      f"min corner {mn:.0f} deg, {poly.area:.2f} mm2")
        print(f"    {len(tab_fills)} tab(s), {nbad} bad\n")

    # ------------------------------------------------------- connections
    # HOW DOES EVERY POWER PAD REACH ITS PLANE, and is there any power copper
    # on the outer layers that reaches nothing? A pad with no drop is an open
    # circuit the ladder will not notice; a stub whose via was replaced is
    # copper going nowhere. Both happened here before this ran (2026-09-19).
    if poured_nets and geom_pads:
        from shapely.geometry import Point as _Pt, box as _Bx
        print("connections into the plane")
        pitch_of, count_of = {}, {}
        for c in snap["components"]:
            pts_ = [tuple(q["at_mm"]) for q in c["pads"]]
            pit = None
            for i in range(len(pts_)):
                for j in range(i + 1, len(pts_)):
                    dd = math.dist(pts_[i], pts_[j])
                    if dd > 0.05 and (pit is None or dd < pit):
                        pit = dd
            for q in c["pads"]:
                pitch_of[f"{c['des']}.{q['n']}"] = pit
                count_of[f"{c['des']}.{q['n']}"] = len(c["pads"])

        def near(a_, b_, t=0.12):
            return math.hypot(a_[0] - b_[0], a_[1] - b_[1]) < t

        tabpolys = []
        for f in tab_fills:
            if f.get("pts"):
                pp = Polygon(f["pts"])
                tabpolys.append((f["net"], pp if pp.is_valid else pp.buffer(0)))
        classes, nbad, notes = {}, 0, []
        for netname in sorted(poured_nets):
            for padname, xy in net_pads.get(netname, []):
                g = next((q for q in geom_pads
                          if math.hypot(q["x"] - xy[0], q["y"] - xy[1]) < 0.05), None)
                if g is None:
                    continue
                if g.get("hole"):
                    classes.setdefault("through-hole (the barrel is the drop)", []).append(padname)
                    continue
                prect = _Bx(g["x"] - g["hx"], g["y"] - g["hy"], g["x"] + g["hx"], g["y"] + g["hy"])
                in_tab = [pp for n_, pp in tabpolys if n_ == netname and pp.intersects(prect)]
                seen, frontier = [xy], [xy]
                for _ in range(4):
                    nxt = []
                    for pt in frontier:
                        for sg in geom_segs:
                            if sg.get("net") != netname:
                                continue
                            a_, b_ = tuple(sg["a"]), tuple(sg["b"])
                            for e1, e2 in ((a_, b_), (b_, a_)):
                                if near(e1, pt) and all(not near(e2, q2) for q2 in seen):
                                    seen.append(e2); nxt.append(e2)
                    frontier = nxt
                    if not frontier:
                        break
                nv = sum(1 for v in live_vias if v["net"] == netname
                         and (any(near((v["x"], v["y"]), q2) for q2 in seen)
                              or any(pp.contains(_Pt(v["x"], v["y"])) for pp in in_tab)))
                fine = (pitch_of.get(padname) is not None
                        and pitch_of[padname] <= 0.65 and count_of.get(padname, 0) >= 8)
                if in_tab and nv:
                    classes.setdefault(f"a tab with vias", []).append(padname)
                elif nv:
                    classes.setdefault(f"a stub and {nv} via" + ("s" if nv > 1 else ""), []).append(padname)
                elif fine:
                    classes.setdefault("fine pitch: through its own decap", []).append(padname)
                else:
                    tp = "test-point" in (pad_fp.get(padname) or "").lower()
                    if tp:
                        notes.append(f"{padname} ({netname}) is a test point: wired last, by rule")
                    else:
                        print(f"    ERROR {padname} ({netname}) reaches the plane by NOTHING "
                              f"-- no tab, no stub, no via")
                        errors += 1
                        nbad += 1
        for k in sorted(classes):
            v = classes[k]
            print(f"    ok  {len(v):>3} pad(s) by {k}")
        for n_ in notes:
            print(f"    note  {n_}")

        # copper on an outer layer that reaches nothing
        dang = orph = 0
        for sg in geom_segs:
            netname = sg.get("net")
            if netname not in poured_nets or sg.get("layer") not in (1, 2):
                continue
            for e in (tuple(sg["a"]), tuple(sg["b"])):
                if (any(q.get("net") == netname and abs(q["x"] - e[0]) <= q["hx"] + 0.05
                        and abs(q["y"] - e[1]) <= q["hy"] + 0.05 for q in geom_pads)
                        or any(near((v["x"], v["y"]), e) for v in live_vias if v["net"] == netname)
                        or any(near(tuple(o["a"]), e) or near(tuple(o["b"]), e)
                               for o in geom_segs if o is not sg and o.get("net") == netname)
                        or any(pp.contains(_Pt(e)) for n_, pp in tabpolys if n_ == netname)):
                    continue
                dang += 1
                print(f"    ERROR {netname} copper ends at ({e[0]:.2f},{e[1]:.2f}) "
                      f"touching nothing -- a stub going nowhere")
                errors += 1
        for v in live_vias:
            if v["net"] not in poured_nets:
                continue
            if (any(near(tuple(sg["a"]), (v["x"], v["y"])) or near(tuple(sg["b"]), (v["x"], v["y"]))
                    for sg in geom_segs if sg.get("net") == v["net"])
                    or any(pp.contains(_Pt(v["x"], v["y"])) for n_, pp in tabpolys if n_ == v["net"])
                    or any(q.get("net") == v["net"] and abs(q["x"] - v["x"]) <= q["hx"] + 0.05
                           and abs(q["y"] - v["y"]) <= q["hy"] + 0.05 for q in geom_pads)
                    or any(pg.contains(_Pt(v["x"], v["y"])) for pg in outer_pours.get(v["net"], []))):
                continue
            orph += 1
            print(f"    ERROR {v['net']} via at ({v['x']:.2f},{v['y']:.2f}) is reached by "
                  f"nothing on an outer layer")
            errors += 1
        print(f"    {dang} stub(s) going nowhere, {orph} orphan via(s)\n")

    really_unserved = {k: v for k, v in unserved.items() if k not in served}
    if really_unserved:
        print("paths no poured layer serves (each needs an outer-layer route, "
              "or a via drop at one end):")
        for (sname, lname_), pth in really_unserved.items():
            if pth.get("by") == "trace":
                print(f"    ok    {sname} -> {lname_}: routed as a TRACE by design"
                      + (f"  [{pth.get('why')}]" if pth.get("why") else ""))
                continue
            print(f"    ERROR {sname} -> {lname_}"
                  + (f"  [{pth.get('why')}]" if pth.get("why") else ""))
            errors += 1

    print(f"planecheck: {errors} error(s), {warns} warning(s)")
    if a.json:
        out = ROOT / ".tmp" / f"planecheck-{a.board}.json"
        out.write_text(json.dumps({"board": a.board, "errors": errors,
                                   "warnings": warns, "regions": report}, indent=1),
                       encoding="utf-8")
        print(f"-> {out}")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
