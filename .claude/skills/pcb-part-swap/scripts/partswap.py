"""Net-preserving component swap for EasyEDA Pro.

    python partswap.py docs
    python partswap.py capture USB
    python partswap.py inspect C2765186
    python partswap.py plan USB C2765186 --datasheet <url>
    python partswap.py apply USB --confirm
    #   >>> then in EasyEDA: Design -> Update PCB from Schematic <<<
    python partswap.py verify USB

Two rules drive the whole design, both learned the hard way:

1. **Connectivity comes from the schematic.** Never write a net onto a PCB pad
   with `pcb_PrimitivePad.modify({net})`. It appears to work and then leaves the
   pad half-detached from its footprint -- individually draggable, separate from
   its parent component. Fix the schematic, then let EasyEDA push the netlist.

2. **Map pads by pin FUNCTION**, never by pad number or position. The same
   connector is `1..12` in one library and `A1B12`/`A6`/`B7` in another.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from edabridge import (  # noqa: E402
    DOC_PCB, DOC_SCH, BridgeError, ensure_doc, ex, exj, health,
)
from pinfunc import (  # noqa: E402
    NET_FUNCTION_OK, check_rules, normalise,
)

STATE = Path(os.environ.get("PARTSWAP_DIR") or (Path.cwd() / ".partswap"))
CONFIG = STATE / "docs.json"
MIL = 39.3700787
PARK = (-40000, 40000)          # off-canvas scratch spot for inspect
POS_TOL = 1.0                   # mil; pad-attachment guard threshold


def js(v) -> str:
    return json.dumps(v)


def numkey(n):
    try:
        return (0, int(n), "")
    except Exception:
        return (1, 0, str(n))


def expand_pin_spec(spec: str) -> list[str]:
    """One symbol pin can cover several footprint pads.

    '13*18' -> ['13'..'18']   contiguous numeric range
    'A1B12' -> ['A1','B12']   Type-C, two pads fused into one label
    '3'     -> ['3']

    Only ever used as a FALLBACK -- always prefer an exact match against the
    real footprint pad list, because 'A1B12' is frequently the literal name of
    a single pad.
    """
    s = str(spec).strip()
    m = re.fullmatch(r"(\d+)\s*\*\s*(\d+)", s)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        if a <= b:
            return [str(i) for i in range(a, b + 1)]
    if re.fullmatch(r"(?:[AB]\d{1,2}){2,}", s):
        return re.findall(r"[AB]\d{1,2}", s)
    return [s]


def _rot(x: float, y: float, deg: float) -> tuple[float, float]:
    a = math.radians(deg)
    return (x * math.cos(a) - y * math.sin(a),
            x * math.sin(a) + y * math.cos(a))


def as_degrees(rot) -> float:
    """EasyEDA hands rotation back as degrees in some views, radians in others."""
    r = float(rot or 0)
    return r if abs(r) > 6.3 else math.degrees(r)


# --------------------------------------------------------------------------
# document discovery
# --------------------------------------------------------------------------

def discover_docs(force: bool = False) -> dict:
    if CONFIG.exists() and not force:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    info = ex("return await eda.dmt_SelectControl.getCurrentDocumentInfo();") or {}
    docs = {}
    t = info.get("documentType")
    if t == DOC_SCH:
        docs["sch"] = info.get("uuid")
    elif t == DOC_PCB:
        docs["pcb"] = info.get("uuid")
    prev = json.loads(CONFIG.read_text(encoding="utf-8")) if CONFIG.exists() else {}
    merged = {**prev, **{k: v for k, v in docs.items() if v}}
    STATE.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(merged, indent=2), encoding="utf-8")
    return merged


def need_docs() -> dict:
    d = discover_docs()
    missing = [k for k in ("sch", "pcb") if not d.get(k)]
    if missing:
        raise SystemExit(
            f"don't know the uuid for: {', '.join(missing)}.\n"
            f"Open that document in EasyEDA and run `partswap.py docs` again, "
            f"or edit {CONFIG}.")
    return d


# --------------------------------------------------------------------------
# reads
# --------------------------------------------------------------------------

SCH_READ = """
const want = %s;
const ids = await eda.sch_PrimitiveComponent.getAllPrimitiveId();
for (const id of ids) {
  const c = await eda.sch_PrimitiveComponent.get(id);
  if (!c || String(c.designator||'') !== want) continue;
  const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id);
  return JSON.stringify({
    primitiveId:id, designator:c.designator, name:c.name, x:c.x, y:c.y,
    rotation:c.rotation, mirror:c.mirror, subPartName:c.subPartName,
    addIntoBom:c.addIntoBom, addIntoPcb:c.addIntoPcb, uniqueId:c.uniqueId,
    supplier:c.supplier, supplierId:c.supplierId,
    manufacturer:c.manufacturer, manufacturerId:c.manufacturerId,
    component:c.component, symbol:c.symbol, footprint:c.footprint,
    pins:(pins||[]).map(p=>({number:p.pinNumber, name:p.pinName,
                             x:p.x, y:p.y, rotation:p.rotation}))});
}
return JSON.stringify(null);
"""

# Every wire vertex, so we can tell which pin anchors are actually connected.
WIRE_READ = """
const ids = await eda.sch_PrimitiveWire.getAllPrimitiveId();
const out = [];
for (const id of ids) {
  const w = await eda.sch_PrimitiveWire.get(id);
  if (!w || !Array.isArray(w.line)) continue;
  for (let i = 0; i + 1 < w.line.length; i += 2)
    out.push([Math.round(w.line[i]), Math.round(w.line[i+1]), w.net||'', id]);
}
return JSON.stringify(out);
"""

PCB_READ = """
const want = %s;
const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
for (const id of ids) {
  const c = await eda.pcb_PrimitiveComponent.get(id);
  if (!c || String(c.designator||'') !== want) continue;
  const pads = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id);
  const outp = [];
  for (const p of (pads||[])) {
    // getAllPinsByPrimitiveId reports `hole` 10x too small; pcb_PrimitivePad.get
    // is the accurate accessor for hole and plating.
    const f = await eda.pcb_PrimitivePad.get(p.primitiveId);
    outp.push({number:String(p.padNumber), net:p.net||'', x:p.x, y:p.y,
               layer:p.layer, pad:p.pad, rotation:p.rotation,
               primitiveId:p.primitiveId,
               hole: f ? f.hole : null,
               metallization: f ? f.metallization : null});
  }
  return JSON.stringify({
    primitiveId:id, designator:c.designator, name:c.name, x:c.x, y:c.y,
    rotation:c.rotation, layer:c.layer, uniqueId:c.uniqueId,
    addIntoBom:c.addIntoBom, supplier:c.supplier, supplierId:c.supplierId,
    manufacturer:c.manufacturer, manufacturerId:c.manufacturerId,
    component:c.component, footprint:c.footprint, pads:outp});
}
return JSON.stringify(null);
"""


def wire_anchors(pins: list[dict], verts: list) -> dict:
    """pin anchor (x,y) -> net, for anchors a wire actually reaches."""
    out = {}
    for p in pins:
        px, py = p["x"], p["y"]
        nets = {v[2] for v in verts
                if abs(v[0] - px) < 1 and abs(v[1] - py) < 1 and v[2]}
        if nets:
            out[f"{px},{py}"] = sorted(nets)[0] if len(nets) == 1 else sorted(nets)
    return out


# --------------------------------------------------------------------------
# capture
# --------------------------------------------------------------------------

def cmd_capture(args) -> None:
    docs = need_docs()
    des = args.designator

    ensure_doc(docs["sch"], DOC_SCH, "schematic")
    sch = exj(SCH_READ % js(des), timeout=90)
    verts = exj(WIRE_READ, timeout=180) if sch else []
    ensure_doc(docs["pcb"], DOC_PCB, "PCB")
    pcb = exj(PCB_READ % js(des), timeout=120)

    if not sch and not pcb:
        raise SystemExit(f"no component named {des!r} on either document")

    anchors = {}
    if sch:
        for p in sch["pins"]:
            p["function"] = normalise(p["name"])
        anchors = wire_anchors(sch["pins"], verts)

    padname_to_fn = {}
    if sch:
        for p in sch["pins"]:
            for n in expand_pin_spec(p["number"]):
                padname_to_fn[n] = p["function"]
            padname_to_fn[str(p["number"])] = p["function"]
    if pcb:
        for p in pcb["pads"]:
            p["function"] = padname_to_fn.get(p["number"])

    fn_nets: dict[str, set] = {}
    for p in (pcb or {}).get("pads", []):
        if p.get("function") and p.get("net"):
            fn_nets.setdefault(p["function"], set()).add(p["net"])

    snap = {"designator": des, "docs": docs, "sch": sch, "pcb": pcb,
            "wireAnchors": anchors,
            "functionNets": {k: sorted(v) for k, v in fn_nets.items()}}
    STATE.mkdir(parents=True, exist_ok=True)
    path = STATE / f"capture_{des}.json"
    path.write_text(json.dumps(snap, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"captured {des} -> {path}")

    if sch and pcb and sch["uniqueId"] != pcb["uniqueId"]:
        print(f"  !! uniqueId differs sch={sch['uniqueId']} pcb={pcb['uniqueId']}"
              f" -- the sch/PCB link is already broken")
    if sch:
        print(f"  sch {sch['primitiveId']} at ({sch['x']},{sch['y']}) "
              f"rot={sch['rotation']} {len(sch['pins'])} pins, "
              f"{len(anchors)} of them wired")
    if pcb:
        print(f"  pcb {pcb['primitiveId']} at ({pcb['x']},{pcb['y']}) "
              f"rot={pcb['rotation']} layer={pcb['layer']} "
              f"{len(pcb['pads'])} pads  fp={(pcb.get('footprint') or {}).get('name')}")
        print(f"\n  {'pad':<8}{'function':<10}{'net':<12}position")
        print("  " + "-" * 56)
        for p in sorted(pcb["pads"], key=lambda z: numkey(z["number"])):
            print("  %-8s%-10s%-12s(%.1f, %.1f)" % (
                p["number"], p.get("function") or "-", p["net"] or "-",
                p["x"], p["y"]))
    if sch:
        print(f"\n  wired pin anchors ({len(anchors)}):")
        for k, v in sorted(anchors.items()):
            print(f"    {k:<16} {v}")


# --------------------------------------------------------------------------
# inspect
# --------------------------------------------------------------------------

def cmd_inspect(args) -> None:
    """Place the candidate off-canvas, read symbol pins AND footprint pads, delete.

    Nothing else can read a library symbol's pin list or a footprint's pad names
    on v3 -- lib_Symbol.get / lib_Footprint.get return metadata only.
    """
    docs = need_docs()
    dev = exj("""
    const d = await eda.lib_Device.getByLcscIds([%s]);
    return JSON.stringify(d && d.length ? d[0] : null);
    """ % js(args.lcsc), timeout=90)
    if not dev:
        raise SystemExit(f"{args.lcsc}: not in the library "
                         f"(client must be half-offline or online)")
    op = dev.get("otherProperty") or {}
    print(f"{args.lcsc}  {op.get('DeviceName') or dev.get('manufacturerId')}")
    print(f"  mfr        {dev.get('manufacturer')} {dev.get('manufacturerId')}")
    print(f"  class      {op.get('JLCPCB Part Class')}")
    print(f"  datasheet  {op.get('Datasheet')}")

    ensure_doc(docs["sch"], DOC_SCH, "schematic")
    sym = exj("""
    const dev = %s;
    const c = await eda.sch_PrimitiveComponent.create(
        {libraryUuid: dev.libraryUuid, uuid: dev.uuid}, %d, %d,
        undefined, 0, false, false, false);
    if (!c) return JSON.stringify({error:'sch create returned nothing'});
    const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(c.primitiveId);
    const outp = (pins||[]).map(p=>({number:p.pinNumber, name:p.pinName,
                                     x:p.x, y:p.y, rotation:p.rotation}));
    await eda.sch_PrimitiveComponent.delete(c.primitiveId);
    return JSON.stringify({symbol:c.symbol, pins:outp});
    """ % (json.dumps(dev), PARK[0], PARK[1]), timeout=120)
    if sym.get("error"):
        raise SystemExit(f"could not place {args.lcsc}: {sym['error']}")

    ensure_doc(docs["pcb"], DOC_PCB, "PCB")
    fp = exj("""
    const dev = %s;
    const c = await eda.pcb_PrimitiveComponent.create(
        {libraryUuid: dev.libraryUuid, uuid: dev.uuid}, 1, %d, %d, 0, false);
    if (!c) return JSON.stringify({error:'pcb create returned nothing'});
    const pads = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(c.primitiveId);
    const outp = [];
    for (const p of (pads||[])) {
      const f = await eda.pcb_PrimitivePad.get(p.primitiveId);
      outp.push({number:String(p.padNumber), x:p.x, y:p.y, pad:p.pad,
                 hole: f ? f.hole : null,
                 metallization: f ? f.metallization : null});
    }
    await eda.pcb_PrimitiveComponent.delete(c.primitiveId);
    return JSON.stringify({footprint:c.footprint, pads:outp});
    """ % (json.dumps(dev), PARK[0], PARK[1]), timeout=150)
    fp_pads = [] if fp.get("error") else fp.get("pads", [])
    if fp.get("error"):
        print(f"  !! footprint unreadable: {fp['error']}")

    rows = []
    for p in sorted(sym["pins"], key=lambda z: numkey(z["number"])):
        rows.append({**p, "function": normalise(p["name"])})

    print(f"\n  symbol     {(sym.get('symbol') or {}).get('name')}")
    print(f"  footprint  {(fp.get('footprint') or {}).get('name')} "
          f"({len(fp_pads)} pads)")

    padnames = {p["number"] for p in fp_pads}
    print(f"\n  {'pin':<9}{'name':<12}{'function':<10}{'-> pads':<18}how")
    print("  " + "-" * 60)
    for r in rows:
        num = str(r["number"])
        if num in padnames:
            tg, how = [num], "exact"
        else:
            tg = [n for n in expand_pin_spec(num) if n in padnames]
            how = "expanded" if tg else "NO MATCH"
        r["padTargets"] = tg
        print("  %-9s%-12s%-10s%-18s%s%s" % (
            num, r["name"], r["function"] or "?", ",".join(tg) or "-", how,
            "   <-- cannot be netted" if not tg else ""))

    orphan = sorted(padnames - {t for r in rows for t in r["padTargets"]})
    if orphan:
        print(f"\n  pads with no symbol pin (mounting/shield, usually fine): "
              f"{', '.join(orphan)}")
    unknown = [r for r in rows if not r["function"]]
    if unknown:
        print(f"\n  {len(unknown)} pin name(s) unrecognised -- add them to "
              f"pinfunc.ALIASES rather than using --override every time")

    STATE.mkdir(parents=True, exist_ok=True)
    path = STATE / f"inspect_{args.lcsc}.json"
    path.write_text(json.dumps(
        {"lcsc": args.lcsc, "device": dev, "symbol": sym.get("symbol"),
         "footprint": fp.get("footprint"), "pins": rows,
         "footprintPads": fp_pads}, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n  -> {path}")


# --------------------------------------------------------------------------
# alignment
# --------------------------------------------------------------------------

def align_schematic(cur_pins: list[dict], anchors: dict,
                    want_net: dict | None = None) -> dict:
    """Offset that lands new pins on the existing wire anchors.

    Scores every candidate translation. A pin landing on an anchor counts as a
    hit only if it *belongs* there, judged in this order:

      1. `want_net` -- the net the plan assigned to that pin. This is the
         strongest signal and works for parts with no pin names at all
         (2-terminal switches), because the plan already resolved them by pad
         number.
      2. the pin's FUNCTION being legal for the anchor's net.

    So an offset that lines pins up geometrically but puts D+ on the D- wire
    scores zero rather than winning.
    """
    want_net = want_net or {}

    def fits(p, net):
        w = want_net.get(str(p["number"]))
        if w:
            return w == net
        if p.get("function"):
            return NET_FUNCTION_OK(net, p["function"])
        return False

    anch = {tuple(float(v) for v in k.split(",")): n
            for k, n in anchors.items() if isinstance(n, str)}

    # `cur_pins` were measured with the candidate parked off-canvas, so work in
    # coordinates local to the symbol origin and return an ABSOLUTE target
    # position. Returning a raw delta would be relative to the parking spot.
    local = [{"number": p["number"], "function": p.get("function"),
              "lx": p["x"] - PARK[0], "ly": p["y"] - PARK[1]} for p in cur_pins]

    cands = set()
    for p in local:
        for (ax, ay), net in anch.items():
            if fits(p, net):
                cands.add((ax - p["lx"], ay - p["ly"]))
    best = None
    for ox, oy in sorted(cands):
        good = bad = 0
        for p in local:
            net = anch.get((ox + p["lx"], oy + p["ly"]))
            if net is None:
                continue
            if fits(p, net):
                good += 1
            else:
                bad += 1
        if best is None or (good, -bad) > (best["good"], -best["bad"]):
            best = {"newX": ox, "newY": oy, "good": good, "bad": bad}
    if not best:
        return {"ok": False, "reason": "no compatible anchor pairing"}
    best["ok"] = True
    best["total"] = len(anch)
    best["uncovered"] = sorted(
        f"{k[0]},{k[1]}={v}" for k, v in anch.items()
        if not any(best["newX"] + p["lx"] == k[0] and best["newY"] + p["ly"] == k[1]
                   for p in local))
    return best


def align_pcb(old_pcb: dict, new_pads: list[dict], fnmap: dict) -> dict:
    """Where the new footprint must sit for its pads to land on the old pads."""
    cx, cy = old_pcb["x"], old_pcb["y"]
    rot = as_degrees(old_pcb.get("rotation"))
    old_local = {}
    for p in old_pcb["pads"]:
        old_local.setdefault(p["number"], _rot(p["x"] - cx, p["y"] - cy, -rot))
    new_local = {p["number"]: (p["x"] - PARK[0], p["y"] - PARK[1])
                 for p in new_pads}

    old_fn: dict[str, list] = {}
    for p in old_pcb["pads"]:
        if p.get("function") and p.get("net"):
            old_fn.setdefault(p["function"], []).append(p["number"])
    new_fn: dict[str, list] = {}
    for num, fn in fnmap.items():
        if fn and num in new_local:
            new_fn.setdefault(fn, []).append(num)

    deltas = []
    for fn, onums in old_fn.items():
        o = sorted(set(onums), key=lambda n: old_local.get(n, (0, 0))[0])
        n = sorted(set(new_fn.get(fn) or []), key=lambda m: new_local[m][0])
        for a, b in zip(o, n):
            if a in old_local:
                deltas.append((old_local[a][0] - new_local[b][0],
                               old_local[a][1] - new_local[b][1]))
    # Fallback for parts with no pin functions (2-terminal switches, passives):
    # pair pads by identical pad number.
    if not deltas:
        for num, (lx, ly) in new_local.items():
            if num in old_local:
                deltas.append((old_local[num][0] - lx, old_local[num][1] - ly))
    if not deltas:
        return {"ok": False, "reason": "no matched pads to align on"}
    mx = sum(d[0] for d in deltas) / len(deltas)
    my = sum(d[1] for d in deltas) / len(deltas)
    resid = [math.hypot(d[0] - mx, d[1] - my) for d in deltas]
    ox, oy = _rot(mx, my, rot)
    return {"ok": True, "newX": cx + ox, "newY": cy + oy,
            "shift": math.hypot(ox, oy), "maxResidual": max(resid),
            "meanResidual": sum(resid) / len(resid)}


# --------------------------------------------------------------------------
# plan
# --------------------------------------------------------------------------

def cmd_plan(args) -> None:
    cap_p = STATE / f"capture_{args.designator}.json"
    ins_p = STATE / f"inspect_{args.lcsc}.json"
    if not cap_p.exists():
        raise SystemExit(f"run `capture {args.designator}` first")
    if not ins_p.exists():
        raise SystemExit(f"run `inspect {args.lcsc}` first")
    cap = json.loads(cap_p.read_text(encoding="utf-8"))
    ins = json.loads(ins_p.read_text(encoding="utf-8"))

    overrides = {}
    for o in (args.override or []):
        k, _, v = o.partition("=")
        overrides[k.strip()] = v.strip()

    fn_nets = cap.get("functionNets") or {}
    padnames = {p["number"] for p in ins.get("footprintPads", [])}
    # Pad-number fallback. Two-terminal parts -- switches, passives, jumpers --
    # have no functional pin names, so there is no function to map. For those,
    # matching pad number to pad number IS the correct mapping. It is a weaker
    # guarantee than a function match, so it is labelled as such in the table
    # and only used when neither side offers a function.
    old_by_num = {p["number"]: (p.get("net") or "")
                  for p in (cap.get("pcb") or {}).get("pads", [])}
    old_has_fn = any(p.get("function") for p in (cap.get("pcb") or {}).get("pads", []))

    assignments, unmatched, fallback_used = [], [], []
    fnmap = {}
    for p in sorted(ins["pins"], key=lambda z: numkey(z["number"])):
        num, fn = str(p["number"]), p.get("function")
        if num in overrides:
            net, src = overrides[num], "override"
        else:
            nets = fn_nets.get(fn or "", [])
            if len(nets) == 1:
                net, src = nets[0], f"function {fn}"
            elif len(nets) > 1:
                net, src = "", f"AMBIGUOUS {fn}: {'/'.join(nets)}"
            elif not fn and not old_has_fn and num in old_by_num:
                net = old_by_num[num]
                src = f"pad number {num}  (no pin functions either side)"
                if net:
                    fallback_used.append(num)
            else:
                net, src = "", (f"no net on old {fn}" if fn else "unmapped")
        tg = p.get("padTargets") or (
            [num] if num in padnames else
            [n for n in expand_pin_spec(num) if n in padnames])
        if not tg:
            unmatched.append(f"{num} ({p['name']})")
            continue
        for t in tg:
            fnmap[t] = fn
            assignments.append({"number": t, "pinSpec": num, "name": p["name"],
                                "function": fn, "net": net, "source": src})

    errors, warnings = check_rules(assignments)
    print(f"plan: {args.designator}  "
          f"{(cap.get('sch') or {}).get('supplierId')} -> {args.lcsc}\n")
    print(f"  {'pad':<9}{'name':<12}{'function':<10}{'net':<12}source")
    print("  " + "-" * 66)
    for a in assignments:
        print("  %-9s%-12s%-10s%-12s%s" % (
            a["number"], str(a["name"])[:11], a["function"] or "-",
            a["net"] or "(none)", a["source"]))

    old_nets = {p["net"] for p in cap["pcb"]["pads"] if p.get("net")}
    new_nets = {a["net"] for a in assignments if a["net"]}
    if old_nets - new_nets:
        errors.append("net(s) would be lost: %s" % ", ".join(sorted(old_nets - new_nets)))
    if unmatched:
        errors.append("symbol pin(s) with no footprint pad: %s" % ", ".join(unmatched))
    if fallback_used:
        warnings.append(
            "pad(s) %s were mapped by PAD NUMBER, not by function -- neither part "
            "names its pins. Correct for symmetric 2-terminal parts (SPST switch, "
            "resistor); CHECK BY HAND if the part is polarised (diode, LED, "
            "electrolytic) or the two libraries could number pads differently."
            % ", ".join(fallback_used))

    # --- schematic placement ---
    want_net = {a["pinSpec"]: a["net"] for a in assignments if a["net"]}
    sal = align_schematic(ins["pins"], cap.get("wireAnchors") or {}, want_net)
    print()
    if sal.get("ok"):
        print(f"  schematic: place at ({sal['newX']:g}, {sal['newY']:g}) -- "
              f"{sal['good']}/{sal['total']} wired anchors matched, "
              f"{sal['bad']} mismatches")
        for u in sal["uncovered"]:
            print(f"             uncovered anchor {u} (its wire will dangle)")
        if sal["bad"]:
            errors.append(f"{sal['bad']} wire(s) would land on a wrong-function pin")
    else:
        warnings.append("schematic alignment: " + sal.get("reason", "?"))

    # --- pcb placement ---
    pal = align_pcb(cap["pcb"], ins.get("footprintPads", []), fnmap)
    if pal.get("ok"):
        print(f"  pcb:       move to ({pal['newX']:.1f}, {pal['newY']:.1f}), "
              f"{pal['shift']:.1f} mil ({pal['shift'] / MIL:.2f} mm); "
              f"residual max {pal['maxResidual']:.1f} mil")
        if pal["maxResidual"] > 5:
            warnings.append(
                f"land patterns are not rigidly compatible (residual "
                f"{pal['maxResidual']:.1f} mil) -- expect manual re-routing")
    else:
        warnings.append("pcb alignment: " + pal.get("reason", "?"))

    print()
    for w in warnings:
        print(f"  WARN   {w}")
    for e in errors:
        print(f"  ERROR  {e}")

    plan = {"designator": args.designator, "toLcsc": args.lcsc,
            "fromLcsc": (cap.get("sch") or {}).get("supplierId"),
            "device": ins["device"], "assignments": assignments,
            "schAlign": sal, "pcbAlign": pal,
            "errors": errors, "warnings": warnings,
            "datasheet": args.datasheet,
            "datasheetConfirmed": bool(args.datasheet),
            "placement": {
                "sch": {k: (cap.get("sch") or {}).get(k) for k in
                        ("x", "y", "rotation", "mirror", "subPartName",
                         "addIntoBom", "addIntoPcb", "uniqueId", "designator")},
                "pcb": {k: (cap.get("pcb") or {}).get(k) for k in
                        ("x", "y", "rotation", "layer", "uniqueId",
                         "addIntoBom", "designator")}}}
    p = STATE / f"plan_{args.designator}.json"
    p.write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n  -> {p}")
    if errors:
        print("  apply will refuse until these are resolved (--override PAD=NET)")
    if not args.datasheet:
        print("  no --datasheet given; apply requires it")


# --------------------------------------------------------------------------
# apply
# --------------------------------------------------------------------------

def cmd_apply(args) -> None:
    path = STATE / f"plan_{args.designator}.json"
    if not path.exists():
        raise SystemExit(f"run `plan {args.designator} <lcsc>` first")
    plan = json.loads(path.read_text(encoding="utf-8"))
    if plan["errors"] and not args.force:
        for e in plan["errors"]:
            print(f"  ERROR  {e}")
        raise SystemExit("refusing to apply (--force overrides; read them first)")
    if not plan["datasheetConfirmed"] and not args.force:
        raise SystemExit("no confirmed datasheet -- re-run plan with --datasheet "
                         "<url> once you have checked the real pinout, "
                         "especially which pads are D+ and which are D-.")
    if not args.confirm:
        raise SystemExit("dry run. Re-run with --confirm to modify the board.")

    docs = need_docs()
    des, dev = plan["designator"], plan["device"]
    s, p = dict(plan["placement"]["sch"]), dict(plan["placement"]["pcb"])
    sal, pal = plan.get("schAlign") or {}, plan.get("pcbAlign") or {}

    # ---- schematic ----
    ensure_doc(docs["sch"], DOC_SCH, "schematic")
    res = exj("""
    const des=%s, dev=%s, s=%s, sup=%s;
    const ids = await eda.sch_PrimitiveComponent.getAllPrimitiveId();
    let oldId=null;
    for (const id of ids) {
      const c = await eda.sch_PrimitiveComponent.get(id);
      if (c && String(c.designator||'')===des) { oldId=id; break; }
    }
    if (!oldId) return JSON.stringify({error:'schematic component vanished'});
    await eda.sch_PrimitiveComponent.delete(oldId);
    const c = await eda.sch_PrimitiveComponent.create(
        {libraryUuid:dev.libraryUuid, uuid:dev.uuid}, s.x, s.y,
        s.subPartName||undefined, s.rotation||0, !!s.mirror,
        s.addIntoBom!==false, s.addIntoPcb!==false);
    if (!c) return JSON.stringify({error:'sch create returned nothing'});
    // supplierId must be passed explicitly or modify() overwrites it with subPartName
    await eda.sch_PrimitiveComponent.modify(c.primitiveId, {
        designator:s.designator, uniqueId:s.uniqueId,
        supplier:'LCSC', supplierId:sup,
        manufacturer:dev.manufacturer, manufacturerId:dev.manufacturerId});
    return JSON.stringify({ok:true, primitiveId:c.primitiveId, x:c.x, y:c.y});
    """ % (js(des), json.dumps(dev), json.dumps(s), js(plan["toLcsc"])), timeout=150)
    if res.get("error"):
        raise SystemExit("schematic swap failed: " + res["error"])
    print(f"schematic: replaced {des} -> {res['primitiveId']}")

    # move so the new pins land on the existing wires
    if sal.get("ok") and not args.no_align:
        moved = exj("""
        const id=%s, nx=%s, ny=%s, sup=%s;
        await eda.sch_PrimitiveComponent.modify(id, {x:nx, y:ny, supplierId:sup});
        const a = await eda.sch_PrimitiveComponent.get(id);
        return JSON.stringify({x:a.x, y:a.y});
        """ % (js(res["primitiveId"]), sal["newX"], sal["newY"],
               js(plan["toLcsc"])), timeout=90)
        print(f"           aligned to ({moved['x']}, {moved['y']}) -- "
              f"{sal['good']}/{sal['total']} wire anchors reconnected")

    # ---- pcb ----
    ensure_doc(docs["pcb"], DOC_PCB, "PCB")
    if pal.get("ok") and not args.no_align:
        p["x"], p["y"] = pal["newX"], pal["newY"]
    res = exj("""
    const des=%s, dev=%s, p=%s, sup=%s;
    const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
    let oldId=null;
    for (const id of ids) {
      const c = await eda.pcb_PrimitiveComponent.get(id);
      if (c && String(c.designator||'')===des) { oldId=id; break; }
    }
    if (!oldId) return JSON.stringify({error:'pcb component vanished'});
    await eda.pcb_PrimitiveComponent.delete(oldId);
    const c = await eda.pcb_PrimitiveComponent.create(
        {libraryUuid:dev.libraryUuid, uuid:dev.uuid},
        p.layer, p.x, p.y, p.rotation||0, false);
    if (!c) return JSON.stringify({error:'pcb create returned nothing'});
    await eda.pcb_PrimitiveComponent.modify(c.primitiveId, {
        designator:p.designator, uniqueId:p.uniqueId,
        supplier:'LCSC', supplierId:sup,
        manufacturer:dev.manufacturer, manufacturerId:dev.manufacturerId});
    // NOTE: pad nets are deliberately NOT written here. Writing a net onto a
    // component pad detaches it from its footprint. Nets come from the
    // schematic via Design -> Update PCB from Schematic.
    return JSON.stringify({ok:true, primitiveId:c.primitiveId, x:c.x, y:c.y});
    """ % (js(des), json.dumps(dev), json.dumps(p), js(plan["toLcsc"])), timeout=150)
    if res.get("error"):
        raise SystemExit(f"PCB swap failed: {res['error']} "
                         f"(schematic already changed -- undo in the app)")
    print(f"pcb:       replaced {des} -> {res['primitiveId']} "
          f"at ({res['x']:.1f}, {res['y']:.1f})")

    print("\n" + "=" * 66)
    print("NEXT, IN EASYEDA:  Design -> Update PCB from Schematic")
    print("Pad nets were intentionally not written. They must come from the")
    print("schematic, or pads end up detached from their footprint.")
    print("Then run:  partswap.py verify %s" % des)
    print("=" * 66)
    print("\nNothing is saved. Ctrl+S to keep, Ctrl+Z per document to back out.")


# --------------------------------------------------------------------------
# verify
# --------------------------------------------------------------------------

def cmd_verify(args) -> None:
    """Post-sync audit. Never trusts a value this tool wrote."""
    cap_p = STATE / f"capture_{args.designator}.json"
    if not cap_p.exists():
        raise SystemExit(f"no capture for {args.designator}")
    cap = json.loads(cap_p.read_text(encoding="utf-8"))
    des = args.designator
    docs = need_docs()
    issues = []

    ins_p = None
    for cand in STATE.glob("inspect_*.json"):
        ins_p = cand
    plan_p = STATE / f"plan_{des}.json"
    lib_pads = {}
    if plan_p.exists():
        plan = json.loads(plan_p.read_text(encoding="utf-8"))
        ip = STATE / f"inspect_{plan['toLcsc']}.json"
        if ip.exists():
            for p in json.loads(ip.read_text(encoding="utf-8"))["footprintPads"]:
                lib_pads.setdefault(p["number"], []).append(
                    (p["x"] - PARK[0], p["y"] - PARK[1]))

    # ---- schematic connectivity, measured from wires ----
    ensure_doc(docs["sch"], DOC_SCH, "schematic")
    sch = exj(SCH_READ % js(des), timeout=90)
    verts = exj(WIRE_READ, timeout=180)
    if not sch:
        raise SystemExit(f"{des} is not on the schematic")
    print(f"SCHEMATIC  {des}  {sch['supplierId']}  at ({sch['x']},{sch['y']})")
    print(f"  {'pin':<9}{'name':<12}{'function':<10}{'net':<12}verdict")
    print("  " + "-" * 58)
    for p in sorted(sch["pins"], key=lambda z: numkey(z["number"])):
        fn = normalise(p["name"])
        nets = sorted({v[2] for v in verts
                       if abs(v[0] - p["x"]) < 1 and abs(v[1] - p["y"]) < 1 and v[2]})
        if not nets:
            v = "no wire"
        elif len(nets) > 1:
            v = f"*** MULTIPLE NETS {nets} ***"
            issues.append(f"sch pin {p['number']} on {nets}")
        elif fn and not NET_FUNCTION_OK(nets[0], fn):
            v = f"*** {nets[0]} on a {fn} pin ***"
            issues.append(f"sch pin {p['number']} ({p['name']}) on {nets[0]}")
        else:
            v = "OK"
        print("  %-9s%-12s%-10s%-12s%s" % (
            p["number"], p["name"], fn or "?", ",".join(nets) or "-", v))

    # ---- pcb ----
    ensure_doc(docs["pcb"], DOC_PCB, "PCB")
    pcb = exj(PCB_READ % js(des), timeout=120)
    if not pcb:
        raise SystemExit(f"{des} is not on the PCB")
    print(f"\nPCB  {des}  {pcb['supplierId']}  at ({pcb['x']},{pcb['y']}) "
          f"rot={pcb['rotation']}")
    print(f"  footprint {(pcb.get('footprint') or {}).get('name')}")
    same = sch["uniqueId"] == pcb["uniqueId"]
    print(f"  uniqueId  sch={sch['uniqueId']} pcb={pcb['uniqueId']}  "
          f"{'MATCH' if same else '*** MISMATCH ***'}")
    if not same:
        issues.append("uniqueId mismatch -- schematic and PCB are unpaired")

    # ---- PAD ATTACHMENT GUARD ----
    # A pad that has been detached from its footprint (which is what writing a
    # pad net does) no longer sits at its footprint-local position. This is the
    # check that catches "one pad moves independently of the component".
    if lib_pads:
        rot = as_degrees(pcb["rotation"])
        print(f"\n  pad attachment check (tolerance {POS_TOL} mil):")
        worst, offenders = 0.0, []
        for pad in sorted(pcb["pads"], key=lambda z: numkey(z["number"])):
            cands = lib_pads.get(pad["number"])
            if not cands:
                continue
            d = min(math.hypot(pcb["x"] + _rot(lx, ly, rot)[0] - pad["x"],
                               pcb["y"] + _rot(lx, ly, rot)[1] - pad["y"])
                    for lx, ly in cands)
            worst = max(worst, d)
            if d > POS_TOL:
                offenders.append((pad["number"], d))
        print(f"    worst deviation {worst:.2f} mil")
        for num, d in offenders:
            print(f"    *** pad {num} is {d:.1f} mil off its footprint position "
                  f"-- DETACHED")
            issues.append(f"pad {num} detached ({d:.1f} mil off)")
        if not offenders:
            print("    all pads sit exactly on their footprint positions")
    else:
        print("\n  (no inspect data -- skipping the pad attachment check)")

    # ---- nets preserved ----
    old_nets = {p["net"] for p in cap["pcb"]["pads"] if p.get("net")}
    new_by_net: dict[str, set] = {}
    for p in pcb["pads"]:
        if p["net"]:
            new_by_net.setdefault(p["net"], set()).add(p["number"])
    print(f"\n  {'net':<12}{'old pads':<20}new pads")
    print("  " + "-" * 52)
    old_by_net: dict[str, set] = {}
    for p in cap["pcb"]["pads"]:
        if p.get("net"):
            old_by_net.setdefault(p["net"], set()).add(p["number"])
    for net in sorted(old_by_net | new_by_net.keys()):
        o = ",".join(sorted(old_by_net.get(net, set()), key=numkey)) or "-"
        n = ",".join(sorted(new_by_net.get(net, set()), key=numkey)) or "-"
        lost = net in old_nets and net not in new_by_net
        if lost:
            issues.append(f"net {net} no longer reaches {des}")
        print(f"  {net:<12}{o:<20}{n}{'   <-- LOST' if lost else ''}")

    tot = exj("""
    const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
    const n = await eda.pcb_Net.getAllNetsName();
    return JSON.stringify({comps:ids.length, nets:(Array.isArray(n)?n.length:0)});
    """, timeout=90)
    print(f"\n  board: {tot['comps']} components, {tot['nets']} nets")

    print("\n" + ("ISSUES:\n  " + "\n  ".join(issues) if issues
                  else "CLEAN -- no issues found"))
    sys.exit(1 if issues else 0)


def main() -> None:
    ap = argparse.ArgumentParser(prog="partswap")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("docs", help="record schematic + PCB uuids")
    c = sub.add_parser("capture", help="snapshot pins, pads, nets, wire anchors")
    c.add_argument("designator")
    c = sub.add_parser("inspect", help="read a candidate's symbol pins + footprint pads")
    c.add_argument("lcsc")
    c = sub.add_parser("plan", help="propose the swap")
    c.add_argument("designator")
    c.add_argument("lcsc")
    c.add_argument("--override", action="append", metavar="PAD=NET")
    c.add_argument("--datasheet", metavar="URL")
    c = sub.add_parser("apply", help="execute a plan")
    c.add_argument("designator")
    c.add_argument("--confirm", action="store_true")
    c.add_argument("--force", action="store_true")
    c.add_argument("--no-align", action="store_true")
    c = sub.add_parser("verify", help="post-sync audit")
    c.add_argument("designator")
    args = ap.parse_args()

    try:
        if not health().get("edaConnected"):
            raise SystemExit("bridge up but EasyEDA not connected "
                             "(API Gateway -> Reconnect)")
    except SystemExit:
        raise
    except Exception as e:
        raise SystemExit(f"cannot reach the bridge at localhost:49620: {e}")

    if args.cmd == "docs":
        print(json.dumps(discover_docs(force=True), indent=2))
        return
    {"capture": cmd_capture, "inspect": cmd_inspect, "plan": cmd_plan,
     "apply": cmd_apply, "verify": cmd_verify}[args.cmd](args)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        main()
    except BridgeError as e:
        raise SystemExit(f"bridge error: {e}")
