"""Capture everything hanging off a component's pins, so it can be rebuilt.

For each pin: the net, the stub wire(s) that touch it, and the netport / netflag
sitting at the far end. This is the ONLY record of U1's 50 connections once the
old symbol is deleted, so it is written to disk before anything is touched.

READ-ONLY.
"""
import json
import sys
from pathlib import Path
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).parent))
from edabridge import (  # noqa: E402
    DOC_SCH, ensure_doc, exj, project_docs, round_trip, state_dir,
)

if len(sys.argv) < 2:
    raise SystemExit("usage: iocapture.py <DESIGNATOR>")
DES = sys.argv[1]
OUT = state_dir() / ("io_%s.json" % DES)
SCH = project_docs()["sch"]
ensure_doc(SCH, DOC_SCH, "schematic")

data = exj("""
const DES = %s;
const ids = await eda.sch_PrimitiveComponent.getAllPrimitiveId();

// every component + its pins, once
const all = [];
for (const id of ids) {
  const c = await eda.sch_PrimitiveComponent.get(id);
  if (!c) continue;
  const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id);
  all.push({id:id, c:c, pins:pins||[]});
}
const me = all.find(e => e.c.designator === DES);
if (!me) return JSON.stringify({miss:true});

const wids = await eda.sch_PrimitiveWire.getAllPrimitiveId();
const wires = [];
for (const id of wids) {
  const w = await eda.sch_PrimitiveWire.get(id);
  if (w && Array.isArray(w.line))
    wires.push({id:id, net:w.net||'', line:w.line.map(v=>Math.round(v))});
}

// index every OTHER component's pins by coordinate
const at = {};
for (const e of all) {
  if (e.id === me.id) continue;
  for (const p of e.pins) {
    const k = Math.round(p.x) + ',' + Math.round(p.y);
    (at[k] = at[k] || []).push({id:e.id, type:e.c.componentType,
        des:e.c.designator||'', net:e.c.net||'', x:e.c.x, y:e.c.y,
        rot:e.c.rotation, mirror:!!e.c.mirror,
        sym:((e.c.component||{}).name)||'', pin:String(p.pinNumber)});
  }
}

const out = [];
for (const p of me.pins) {
  const px = Math.round(p.x), py = Math.round(p.y);
  const touching = wires.filter(w => {
    for (let i=0;i+1<w.line.length;i+=2)
      if (Math.abs(w.line[i]-px)<1 && Math.abs(w.line[i+1]-py)<1) return true;
    return false;
  });
  // far endpoints of those wires, and whatever sits there
  const ends = [];
  for (const w of touching) {
    const a = [w.line[0], w.line[1]];
    const b = [w.line[w.line.length-2], w.line[w.line.length-1]];
    for (const e of [a, b]) {
      if (Math.abs(e[0]-px)<1 && Math.abs(e[1]-py)<1) continue;
      ends.push({at:e, on:at[e[0]+','+e[1]]||[]});
    }
  }
  // Walk the WHOLE connected wire group, not just the wires that touch this
  // pin. M1's source pin reached GND through a netflag two wires away that
  // also fed R30.1 and U6.3; deleting it silently un-grounded both of them.
  // Anything sharing this group has to be kept alive when the pin's wiring
  // is torn out, so record it.
  const seen = {}, front = [[px,py]]; seen[px+','+py] = 1;
  const group = [];
  while (front.length) {
    const cur = front.pop();
    for (const w of wires) {
      let on = false;
      for (let i=0;i+1<w.line.length;i+=2)
        if (Math.abs(w.line[i]-cur[0])<1 && Math.abs(w.line[i+1]-cur[1])<1) on = true;
      if (!on) continue;
      if (group.indexOf(w.id) < 0) group.push(w.id);
      for (let i=0;i+1<w.line.length;i+=2) {
        const k = w.line[i]+','+w.line[i+1];
        if (seen[k]) continue;
        seen[k] = 1; front.push([w.line[i], w.line[i+1]]);
      }
    }
  }
  const shares = [];
  for (const k in seen) {
    if (k === px+','+py) continue;
    for (const o of (at[k]||[]))
      if (o.type === 'part')
        shares.push({at:k.split(',').map(Number), des:o.des, pin:o.pin});
  }

  out.push({num:String(p.pinNumber), name:p.pinName||'',
            x:px, y:py, rot:p.rotation,
            nets:[...new Set(touching.map(w=>w.net).filter(Boolean))],
            wires:touching.map(w=>({id:w.id, net:w.net, line:w.line})),
            ends:ends, group:group, shares:shares});
}
return JSON.stringify({comp:{id:me.id, x:me.c.x, y:me.c.y, rot:me.c.rotation,
    uid:me.c.uniqueId||'', lcsc:me.c.supplierId||'',
    sym:((me.c.symbol||{}).name)||'', mirror:!!me.c.mirror,
    addIntoBom:me.c.addIntoBom, addIntoPcb:me.c.addIntoPcb,
    mfr:me.c.manufacturer||'', mfrId:me.c.manufacturerId||''}, pins:out});
""" % json.dumps(DES), timeout=400)

if data.get("miss"):
    raise SystemExit("no schematic component named %s" % DES)

OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")

c = data["comp"]
print("\n%s  uid=%s  lcsc=%s  at (%s,%s) rot %s" % (
    DES, c["uid"] or "EMPTY", c["lcsc"], c["x"], c["y"], c["rot"]))
print("symbol: %s" % c["sym"])

kinds = {}
unwired, multi = [], []
print("\n%-5s %-14s %-11s %-7s %-9s %s" % (
    "pin", "name", "net", "stub", "endpoint", "what is there"))
print("-" * 82)
for p in data["pins"]:
    if not p["wires"]:
        unwired.append(p["num"])
        continue
    if len(p["wires"]) > 1:
        multi.append(p["num"])
    net = p["nets"][0] if p["nets"] else "(none)"
    e = p["ends"][0] if p["ends"] else None
    on = e["on"][0] if e and e["on"] else None
    kind = ("%s %s" % (on["type"], on["net"] or on["des"])) if on else "junction"
    kinds[on["type"] if on else "junction"] = kinds.get(
        on["type"] if on else "junction", 0) + 1
    length = (abs(e["at"][0] - p["x"]) + abs(e["at"][1] - p["y"])) if e else 0
    print("%-5s %-14s %-11s %-7d %-9s %s" % (
        p["num"], p["name"][:14], net[:11], length,
        "%d,%d" % (e["at"][0], e["at"][1]) if e else "-", kind))

print("\nwhat sits at the far end:")
for k, v in sorted(kinds.items(), key=lambda z: -z[1]):
    print("  %-12s %d" % (k, v))
print("unwired pins: %s" % (", ".join(unwired) or "none"))
print("pins with >1 wire: %s" % (", ".join(multi) or "none"))
print("\nsaved -> %s" % OUT)
