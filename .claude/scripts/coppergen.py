#!/usr/bin/env python3
"""Copper plan generator: turn datasheet layout guidance into real copper —
pours, fills, vias and thermal-via arrays — on the live PCB over the bridge.

This is the WRITE side of the datasheet workflow (datasheet.py is the READ
side): the agent reads a layout/thermal figure, encodes it as a copper plan
JSON (mm, optionally anchored to a component), then:

  python coppergen.py plan.json            # dry run: resolve + print, no writes
  python coppergen.py plan.json --apply    # checkpoint (via preview server),
                                           # then create + rebuild pours

Plan schema (all sections optional, all coordinates mm):
{
  "name": "tmc2209-thermal",
  "anchor": {"designator": "U5"},   // plan coords become relative to this
                                    // component's origin + rotation; omit for
                                    // absolute board coords
  "pours": [{"net":"GND","layer":"TOP","points":[[x,y],...],
             "priority":1,"name":"U5-thermal","line_width":0.254}],
  "fills": [{"net":"GND","layer":"TOP","points":[[x,y],...]}],
  "vias":  [{"net":"GND","at":[x,y],"drill":0.3,"diameter":0.6}],
  "via_arrays": [{"net":"GND","center":[0,0],"rows":3,"cols":3,
                  "pitch":1.0,"drill":0.3,"diameter":0.6}]
}

Layers: TOP, BOTTOM, INNER1..INNER32 (pours/fills). Anchored plans on a
BOTTOM-side component get x mirrored and TOP<->BOTTOM swapped automatically.
After --apply, verify visually: curl -s -X POST localhost:3737/api/refresh
then GET /api/png?zoomComp=<designator>. Rotation sense of anchored plans is
verified for 0/90/180/270 via the preview loop — always eyeball the PNG.
"""
import argparse
import time
import json
import math
import sys
import urllib.request
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent))
from edabridge import BridgeError, exj, preflight, DOC_PCB  # noqa: E402

MM = 0.0254  # 1 mil = 0.0254 mm ; API coordinates are mil
LAYER = {"TOP": 1, "BOTTOM": 2, "MULTI": 12}
LAYER.update({f"INNER{n}": 14 + n for n in range(1, 33)})
FLIP = {"TOP": "BOTTOM", "BOTTOM": "TOP"}


def mil(v_mm):
    return round(v_mm / MM, 4)


def layer_id(name, mirrored):
    name = name.upper()
    if mirrored:
        name = FLIP.get(name, name)
    if name not in LAYER:
        sys.exit(f"unknown layer '{name}' (use TOP/BOTTOM/INNERn)")
    return LAYER[name], name


def resolve_anchor(designator):
    """Component origin (mil), rotation (deg) and side, read-only."""
    js = f"""
const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
for (const id of ids) {{
  const c = await eda.pcb_PrimitiveComponent.get(id);
  if (c && c.designator === {json.dumps(designator)}) {{
    return {{x: c.x, y: c.y, rot: c.rotation || 0,
             layer: c.layerId ?? c.layer, id}};
  }}
}}
return null;"""
    a = exj(js, timeout=60)
    if not a:
        sys.exit(f"anchor component '{designator}' not found on the PCB")
    a["mirrored"] = a.get("layer") == 2
    return a


def transform(points, anchor):
    """mm plan points -> absolute mil board coords through the anchor frame."""
    if not anchor:
        return [(mil(x), mil(y)) for x, y in points]
    th = math.radians(anchor["rot"])
    cos, sin = math.cos(th), math.sin(th)
    out = []
    for x, y in points:
        if anchor["mirrored"]:
            x = -x
        # PCB y axis grows downward on screen; rotation is CCW on screen,
        # which in this axis convention is (x*cos + y*sin, -x*sin + y*cos)
        rx = x * cos + y * sin
        ry = -x * sin + y * cos
        out.append((round(anchor["x"] + mil(rx), 4),
                    round(anchor["y"] + mil(ry), 4)))
    return out


def poly_source(pts):
    """Verified live format: [x0, y0, "L", x1, y1, ..., x0, y0] — bare start
    point, one "L" introducing all following pairs, and the ring MUST be
    explicitly closed (repeat the start point) or pour create() rejects it."""
    src = [pts[0][0], pts[0][1], "L"]
    for x, y in pts[1:]:
        src += [x, y]
    src += [pts[0][0], pts[0][1]]
    return src


def expand_vias(plan):
    """vias + via_arrays -> flat list of {net, at(mm), drill, diameter}."""
    out = list(plan.get("vias", []))
    for arr in plan.get("via_arrays", []):
        cx, cy = arr.get("center", [0, 0])
        rows, cols, pitch = arr["rows"], arr["cols"], arr["pitch"]
        for r in range(rows):
            for c in range(cols):
                out.append({
                    "net": arr["net"],
                    "at": [cx + (c - (cols - 1) / 2) * pitch,
                           cy + (r - (rows - 1) / 2) * pitch],
                    "drill": arr.get("drill", 0.3),
                    "diameter": arr.get("diameter", 0.6),
                })
    return out


def checkpoint(note):
    try:
        req = urllib.request.Request(
            "http://localhost:3737/api/checkpoint",
            data=json.dumps({"note": note}).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.loads(r.read()).get("id")
    except Exception:
        return None


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("plan", help="copper plan JSON (see module docstring)")
    p.add_argument("--apply", action="store_true",
                   help="actually create primitives (default: dry run)")
    p.add_argument("--no-checkpoint", action="store_true",
                   help="apply even when the preview server checkpoint fails")
    args = p.parse_args()

    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    preflight()
    info = exj("const i = await eda.dmt_SelectControl.getCurrentDocumentInfo();"
               " return {type: i && i.documentType};")
    if not info or info.get("type") != DOC_PCB:
        sys.exit(f"active document is not a PCB (documentType="
                 f"{info and info.get('type')}) — activate the PCB tab first")

    anchor = None
    if plan.get("anchor"):
        anchor = resolve_anchor(plan["anchor"]["designator"])
        side = "BOTTOM" if anchor["mirrored"] else "TOP"
        print(f"anchor {plan['anchor']['designator']}: "
              f"({anchor['x']:.1f}, {anchor['y']:.1f}) mil, "
              f"rot {anchor['rot']}°, side {side}")

    polys = []   # (kind, net, layer_id, layer_name, source, opts)
    for kind in ("pours", "fills"):
        for item in plan.get(kind, []):
            pts = transform(item["points"], anchor)
            lid, lname = layer_id(item["layer"], anchor and anchor["mirrored"])
            polys.append((kind, item.get("net", ""), lid, lname,
                          poly_source(pts), item))
    vias = []
    for v in expand_vias(plan):
        x, y = transform([v["at"]], anchor)[0]
        vias.append({"net": v["net"], "x": x, "y": y,
                     "hole": mil(v["drill"]), "dia": mil(v["diameter"])})

    for kind, net, lid, lname, src, _ in polys:
        head = ", ".join(str(s) for s in src[:7])
        print(f"{kind[:-1]:5} net={net:8} layer={lname:7} [{head} ...]")
    print(f"vias: {len(vias)}"
          + (f" (first at {vias[0]['x']}, {vias[0]['y']} mil)" if vias else ""))

    if not args.apply:
        print("dry run only — re-run with --apply to create")
        return

    ck = checkpoint(f"coppergen {plan.get('name', Path(args.plan).stem)}")
    if ck:
        print(f"checkpoint {ck} taken")
    elif not args.no_checkpoint:
        sys.exit("checkpoint failed (preview server not running?) — start it "
                 "(cd preview && npm run server) or pass --no-checkpoint")

    created = []
    for kind, net, lid, lname, src, item in polys:
        fn = ("pcb_PrimitivePour" if kind == "pours" else "pcb_PrimitiveFill")
        if kind == "pours":
            # pourFillMethod and preserveSilos MUST be passed explicitly:
            # with `undefined` the pour is created but every later
            # rebuildCopperRegion() throws "Cannot read properties of
            # undefined (reading 'length')", so the pour never fills and
            # getCopperRegion() reports 0 regions (verified 2026-08-22).
            call = (f"await eda.{fn}.create({json.dumps(net)}, {lid}, poly, "
                    f"{json.dumps(item.get('fill_method', 'solid'))}, "
                    f"{json.dumps(bool(item.get('preserve_silos', False)))}, "
                    f"{json.dumps(item.get('name') or None)}, "
                    f"{item.get('priority', 1)}, "
                    f"{mil(item.get('line_width', 0.254))}, false)")
            rebuild = ("if (prim && prim.rebuildCopperRegion) "
                       "{ await prim.rebuildCopperRegion(); }")
        else:
            call = f"await eda.{fn}.create({lid}, poly, {json.dumps(net)})"
            rebuild = ""
        js = f"""
const poly = eda.pcb_MathPolygon.createComplexPolygon({json.dumps(src)});
if (!poly) return {{err: 'createComplexPolygon returned undefined'}};
const prim = {call};
{rebuild}
return {{id: prim && prim.getState_PrimitiveId ? prim.getState_PrimitiveId() : (prim ? 'created' : null)}};"""
        # create() 500s with the Chinese "cannot create pour, parameters may be
        # wrong" while the app is still rebuilding the PREVIOUS pour's copper
        # (the identical polygon creates fine two seconds later -- verified
        # 2026-09-19, the second of seven pours failed, all variants passed
        # once the app was idle). Retry a few times before believing it.
        r = None
        for attempt in range(4):
            try:
                r = exj(js, timeout=120)
            except BridgeError as e:
                r = {"err": str(e)[:120]}
            if r and r.get("id"):
                break
            # The refused call can STILL have created the pour (2026-09-19: the
            # error came back, the pour was on the board, and the retry made a
            # twin the app renamed IN2 -> IN3; same-net twins never fill). Look
            # for it by name before retrying.
            if kind == "pours" and item.get("name"):
                time.sleep(2.0)
                found = exj(f"""const want={json.dumps(item['name'])}; const out=[];
for (const p of await eda.pcb_PrimitivePour.getAll()) {{ const n=p.getState_PourName?p.getState_PourName():''; if (n===want && p.getState_Net()==={json.dumps(net)} && p.getState_Layer()==={lid}) out.push(p.getState_PrimitiveId()); }}
return out;""", timeout=60)
                if found:
                    print(f"  create {kind[:-1]} on {lname} reported an error but the pour is on the board: {found[0]}")
                    r = {"id": found[0]}
                    break
            print(f"  create {kind[:-1]} on {lname} refused (attempt {attempt + 1}): {r}; waiting for the app")
            time.sleep(2.5 * (attempt + 1))
        if not r or r.get("err") or not r.get("id"):
            sys.exit(f"FAILED creating {kind[:-1]} on {lname}: {r}")
        created.append(f"{kind[:-1]}:{r['id']}")
        print(f"created {kind[:-1]} {r['id']} ({net} on {lname})")

    if vias:
        js = f"""
const vias = {json.dumps(vias)};
let ok = 0, fail = 0;
for (const v of vias) {{
  try {{
    const p = await eda.pcb_PrimitiveVia.create(v.net, v.x, v.y, v.hole, v.dia);
    p ? ok++ : fail++;
  }} catch (e) {{ fail++; }}
}}
return {{ok, fail}};"""
        r = exj(js, timeout=120)
        print(f"vias: {r.get('ok', 0)} created, {r.get('fail', 0)} failed")
        if r.get("fail"):
            sys.exit("some vias failed — inspect and restore the checkpoint "
                     "if needed")

    print(f"done ({len(created)} polygons, {len(vias)} vias). Verify: "
          f"curl -s -X POST localhost:3737/api/refresh ; then "
          f"GET /api/png?zoomComp=... — restore the checkpoint to undo.")


if __name__ == "__main__":
    main()
