#!/usr/bin/env python3
"""fillcheck.py -- foreign-net pads sitting on (or too close to) a copper FILL.

THE GAP THIS EXISTS FOR. Every placement gate in this repo reasons about
COMPONENTS: courtyards, pad extents, keep-outs, outlines. None of them knows a
Fill exists. And a Fill is not a pour:

    a POUR clears around foreign copper automatically (that is what its
    clearance rule is for), so a part landing on one is untidy but not shorted;

    a FILL is unconditional copper with NO auto-clearance -- coppergen.py's
    own docstring says so, and it is why a heat spreader has to be a Fill in
    the first place. A foreign-net pad on a Fill IS A SHORT.

Verified 2026-08-24 on stratos2: a placement pass moved `C_VSYS` (GND) onto the
5.5 x 5.5 mm BENCH_3V3 heat spreader under U14. 0.41 mm2 of overlap, a direct
GND-to-BENCH_3V3 short -- and placescore, routability, viaspace and dsrules all
read clean, because none of them looks at copper primitives. The user caught it
by eye.

RUN THIS after any placement change on a board that has fills, and before any
Gerber export.

Usage:
    python .claude/scripts/fillcheck.py --board <b> [--from snap]        # EasyEDA, over the bridge
    python .claude/scripts/kicadrun.py --board <b> fillcheck.py --board <b>   # KiCad board (KICAD_PCB)
Exit 0 clean / 1 a foreign-net pad shorts or crowds a fill.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE / ".claude" / "scripts"))
import placescore as ps                                       # noqa: E402
from edabridge import ex                                      # noqa: E402
from shapely.geometry import Polygon, box                     # noqa: E402

MIL = 0.0254

FETCH = """
const ids = await eda.pcb_PrimitiveFill.getAllPrimitiveId();
const out=[];
for (const id of (ids||[])) {
  const p = await eda.pcb_PrimitiveFill.get(id);
  if (p && p.complexPolygon) out.push(JSON.stringify({
      id:id, net:p.net, layer:p.layer, poly:p.complexPolygon.polygon}));
}
return out;
"""


def load_fills():
    out = []
    for f in ex(FETCH):
        d = json.loads(f)
        raw = [v for v in d["poly"] if v != "L"]
        pts = [(raw[i] * MIL, raw[i + 1] * MIL)
               for i in range(0, len(raw) - 1, 2)]
        if len(pts) >= 3:
            out.append((d["id"], d.get("net"), d.get("layer"), Polygon(pts), str(d.get("layer"))))
    return out


def load_fills_kicad(pcb_path):
    """The same thing on a KiCad board: a netted `gr_poly` on a copper layer.

    That IS the EasyEDA Fill -- unconditional copper with no auto-clearance -- and it is what
    `coppergen_k` writes (its own comment: "netted gr_poly -- NO auto-clearance, prove it first").
    A `zone` is the POUR equivalent: it clears around foreign copper by itself, so a pad landing on
    one is untidy, not shorted, and zones are deliberately NOT returned here."""
    import kicaddoc as kd
    root = kd.parse(pathlib.Path(pcb_path).read_text(encoding="utf-8"))
    root = root[0] if isinstance(root, list) and root and isinstance(root[0], list) else root
    out = []
    for n in root:
        if not (isinstance(n, list) and kd.tag(n) == "gr_poly"):
            continue
        ln = kd.first(n, "layer")
        name = str(kd.atoms(ln)[0]) if ln is not None else ""
        if not name.endswith(".Cu"):
            continue
        ref = kd._net_ref(kd.first(n, "net"))
        net = (ref[1] if ref else "") or ""
        pts = [tuple(float(v) for v in kd.atoms(xy))
               for xy in kd.all_(kd.first(n, "pts") or [], "xy")]
        if len(pts) < 3:
            continue
        u = kd.first(n, "uuid")
        fid = str(kd.atoms(u)[0]) if u is not None else name
        out.append((fid, net, layer_index(name), Polygon(pts), name))
    return out


def layer_index(name: str) -> int:
    """Copper layer as the snapshot numbers component sides: 1 top, 2 bottom, 3+ inner."""
    if name == "F.Cu":
        return 1
    if name == "B.Cu":
        return 2
    digits = "".join(c for c in name if c.isdigit())
    return 2 + int(digits) if digits else 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--board", required=True)
    ap.add_argument("--from", dest="src")
    a = ap.parse_args(argv)

    snap = (json.loads(pathlib.Path(a.src).read_text(encoding="utf-8"))
            if a.src else ps.read_live())
    nc = json.loads((HERE / "boards" / a.board / "netclasses.json")
                    .read_text(encoding="utf-8"))
    clr = nc["drc_matrix_mm"]["track_pad"]

    kicad_pcb = os.environ.get("KICAD_PCB")
    fills = load_fills_kicad(kicad_pcb) if kicad_pcb else load_fills()
    print(f"fillcheck -- board {a.board}, clearance {clr*1000:.0f} um"
          + ("  (KiCad board: netted gr_poly fills; zones clear themselves and are not checked)"
             if kicad_pcb else ""))
    if not fills:
        print("  no fills on this board -- nothing to check")
        print("\nVERDICT: ok")
        return 0
    for fid, net, lay, g, lname in fills:
        b = g.bounds
        print(f"  FILL {fid[:8]} net={(net or '-'):12s} layer={lname}  "
              f"x[{b[0]:7.2f},{b[2]:7.2f}] y[{b[1]:7.2f},{b[3]:7.2f}]  "
              f"{g.area:.2f} mm2")

    bad = []
    for c in snap["components"]:
        lay = 2 if c.get("layer") == 2 else 1
        for p in c["pads"]:
            w = p.get("w_mm") or 0.4
            h = p.get("h_mm") or 0.4
            x, y = p["at_mm"]
            pad = box(x - w / 2, y - h / 2, x + w / 2, y + h / 2)
            # a drilled pad is copper on EVERY layer, so an inner-layer fill shorts it just as
            # surely as one on its own side; an SMD pad only meets the fill it sits on
            through = bool(p.get("hole"))
            for fid, fnet, flay, g, lname in fills:
                if not through and flay != lay:
                    continue
                if p.get("net") == fnet:
                    continue          # same net = a joint, not a short
                if pad.intersects(g):
                    bad.append(("SHORT", c["des"], p.get("n"), p.get("net"),
                                fnet, lname, pad.intersection(g).area))
                elif pad.distance(g) < clr:
                    bad.append(("CLOSE", c["des"], p.get("n"), p.get("net"),
                                fnet, lname, pad.distance(g)))
    print()
    if not bad:
        print("  no foreign-net pad on or within clearance of a fill")
    for kind, des, n, net, fnet, lay, v in sorted(bad, key=lambda r: -r[6]):
        if kind == "SHORT":
            print(f"  SHORT  {des}.{n} ({net}) overlaps the {fnet} fill on "
                  f"{lay if str(lay)[0].isalpha() else 'L' + str(lay)} by {v:.4f} mm2")
        else:
            print(f"  CLOSE  {des}.{n} ({net}) is {v*1000:.0f} um from the "
                  f"{fnet} fill on {lay if str(lay)[0].isalpha() else 'L' + str(lay)} (needs {clr*1000:.0f} um)")
    shorts = sum(1 for r in bad if r[0] == "SHORT")
    print(f"\nVERDICT: {'FAIL -- ' + str(len(bad)) + ' pad(s), ' + str(shorts) + ' shorting' if bad else 'ok'}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
