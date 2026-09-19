#!/usr/bin/env python3
"""coppersnap.py -- the LIVE copper of an EasyEDA board as one file, so a file
watcher can draw it.

`placescore --save` writes the PLACEMENT snapshot: parts, outline, mounting
holes. It carries no copper at all, which is why the :3838 hub drew a fully
routed board bare and that read as "the hub is not updating" (user, 2026-09-20).
`routecheck.snapshot()` adds tracks and vias but still no POURS, so the power
planes stayed invisible too.

This writes all four -- pads, tracks, vias and the poured/filled polygons --
into `boards/<b>/<b>.copper.json`, in the shape `boardview_k.py --geom` reads:

    {"pads": [...], "segs": [...], "vias": [...],
     "pours": [{"net": "+3V3", "layer": 16, "rings": [[[x,y],...], ...]}]}

`rings[0]` is the outer boundary and `rings[1:]` are holes, in mm, in the
board's own y-up frame -- the same convention `planecheck.fill_polygon` parses,
whose reader is reused here rather than re-derived (the fill source encodes arcs
as `'ARC', angle, x, y`, and a parser that skips the angle reads every ring as
garbage).

  python coppersnap.py --board stratos2-comms [-o path]
"""
import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))

# the pour/fill reader that netconnect and planecheck already use live
SHAPES_JS = r"""
const M = 0.0254;
const out = {fills: [], pours: []};
for (const f of await eda.pcb_PrimitiveFill.getAll()) {
  let src = null; try { src = f.getState_ComplexPolygon().getSource(); } catch (e) { continue; }
  const pts = [];
  for (let i = 0; i < src.length - 1; i++) {
    if (typeof src[i] === 'number' && typeof src[i + 1] === 'number') { pts.push([src[i] * M, src[i + 1] * M]); i++; }
  }
  if (pts.length > 2) out.fills.push({net: f.getState_Net() || '', layer: f.getState_Layer(), pts});
}
for (const p of await eda.pcb_PrimitivePour.getAll()) {
  let cr = null; try { cr = await p.getCopperRegion(); } catch (e) { continue; }
  if (!cr) continue;
  const fl = cr.getState_PourFills ? cr.getState_PourFills() : cr.pourFills;
  const srcs = [];
  for (const x of fl || []) { try { srcs.push(x.path.getSourceStrictComplex ? x.path.getSourceStrictComplex() : x.path.getSource()); } catch (e) {} }
  out.pours.push({net: p.getState_Net(), layer: p.getState_Layer(), srcs});
}
return out;"""


def capture(board: str, out_path: Path | None = None) -> dict:
    """Read the live board's copper and write the board's copper file."""
    import routecheck                                        # noqa: PLC0415
    from edabridge import exj                                # noqa: PLC0415
    from planecheck import fill_polygon                      # noqa: PLC0415

    geom = routecheck.snapshot()
    shapes = exj(SHAPES_JS, timeout=300)

    pours = []

    def add(net, layer, poly):
        if poly is None or poly.is_empty:
            return
        polys = list(poly.geoms) if poly.geom_type == "MultiPolygon" else [poly]
        for pg in polys:
            if pg.area <= 1e-6:
                continue
            rings = [[[round(x, 4), round(y, 4)] for x, y in pg.exterior.coords]]
            rings += [[[round(x, 4), round(y, 4)] for x, y in r.coords] for r in pg.interiors]
            pours.append({"net": net or "", "layer": int(layer), "rings": rings})

    from shapely.geometry import Polygon                     # noqa: PLC0415
    for f in shapes.get("fills") or []:
        pg = Polygon(f["pts"])
        if not pg.is_valid:
            pg = pg.buffer(0)
        add(f.get("net"), f.get("layer"), pg)
    for pr in shapes.get("pours") or []:
        for src in pr.get("srcs") or []:
            add(pr.get("net"), pr.get("layer"), fill_polygon(src))

    data = {"pads": geom["pads"], "segs": geom["segs"], "vias": geom["vias"],
            "pours": pours}
    if out_path is None:
        out_path = ROOT / "boards" / board / f"{board}.copper.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(data), encoding="utf-8")
    return {"path": str(out_path), "segs": len(data["segs"]),
            "vias": len(data["vias"]), "pours": len(pours)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("-o", "--out")
    a = ap.parse_args(argv)
    r = capture(a.board, Path(a.out) if a.out else None)
    print("copper: {segs} track(s), {vias} via(s), {pours} poured piece(s) -> {path}".format(**r))
    return 0


if __name__ == "__main__":
    os.chdir(ROOT)
    sys.exit(main())
