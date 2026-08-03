"""Audit a standardised component against what it looked like BEFORE.

Reads the live documents fresh. The first version of the swap tool read back
the values it had just written and reported success while the board was broken,
so nothing here trusts the plan: connectivity is re-derived from wire geometry
and port nets, and compared against the pre-swap capture.

Exits non-zero if anything is wrong.
"""
import json
import sys
from pathlib import Path
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).parent))
from edabridge import (  # noqa: E402
    DOC_PCB, DOC_SCH, ensure_doc, exj, project_docs, round_trip, state_dir,
)

DES = sys.argv[1] if len(sys.argv) > 1 else "U1"
STATE = state_dir()
_D = project_docs()
SCH, PCB = _D["sch"], _D["pcb"]
MIL = 39.3700787
PARK = (-40000, 40000)

before = json.loads((STATE / ("io_%s.json" % DES)).read_text(encoding="utf-8"))
plan = json.loads((STATE / ("plan_std_%s.json" % DES)).read_text(encoding="utf-8"))
FORCE = {"19": "GND"}

fails = []

# ---------------------------------------------------------------- schematic
ensure_doc(SCH, DOC_SCH, "schematic")
live = exj("""
const DES = %s;
const ids = await eda.sch_PrimitiveComponent.getAllPrimitiveId();
let me = null; const ports = [];
for (const id of ids) {
  const c = await eda.sch_PrimitiveComponent.get(id);
  if (!c) continue;
  if (c.designator === DES) {
    const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id);
    me = {id:id, x:c.x, y:c.y, uid:c.uniqueId||'', lcsc:c.supplierId||'',
          sym:(c.symbol||{}).name||'', des:c.designator,
          pins:(pins||[]).map(p=>[String(p.pinNumber), p.pinName||'',
                                  Math.round(p.x), Math.round(p.y)])};
  }
  if (c.componentType === 'netport' || c.componentType === 'netflag') {
    const ps = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id);
    for (const p of (ps||[]))
      ports.push([c.net||'', Math.round(p.x), Math.round(p.y), c.componentType]);
  }
}
const wids = await eda.sch_PrimitiveWire.getAllPrimitiveId();
const wires = [];
for (const id of wids) {
  const w = await eda.sch_PrimitiveWire.get(id);
  if (w && Array.isArray(w.line)) wires.push([w.net||'', w.line.map(v=>Math.round(v))]);
}
return JSON.stringify({me:me, ports:ports, wires:wires});
""" % json.dumps(DES), timeout=400)

me = live["me"]
if not me:
    raise SystemExit("FAIL: no schematic component named %s" % DES)
print("schematic %s: %s  uniqueId=%s  lcsc=%s  at (%d,%d)  %d pins" % (
    DES, me["sym"], me["uid"] or "EMPTY", me["lcsc"], me["x"], me["y"],
    len(me["pins"])))
if not me["uid"]:
    fails.append("schematic uniqueId is EMPTY -- documents are unpaired")
if me["uid"] != before["comp"]["uid"]:
    fails.append("schematic uniqueId changed: %s -> %s"
                 % (before["comp"]["uid"], me["uid"]))

# what net does each pin actually reach, via wire geometry then port?
port_at = {}
for net, px, py, kind in live["ports"]:
    port_at[(px, py)] = net


def net_of(px, py):
    """Follow any wire touching (px,py) to a port sitting on one of its ends."""
    found = set()
    for wnet, line in live["wires"]:
        pts = [(line[i], line[i + 1]) for i in range(0, len(line), 2)]
        if not any(abs(a - px) < 1 and abs(b - py) < 1 for a, b in pts):
            continue
        for a, b in pts:
            if (a, b) in port_at and port_at[(a, b)]:
                found.add(port_at[(a, b)])
        if wnet:
            found.add(wnet)
    if (px, py) in port_at and port_at[(px, py)]:
        found.add(port_at[(px, py)])
    return found


want = {}
for p in before["pins"]:
    n = FORCE.get(p["num"]) or (p["nets"][0] if p["nets"] else "")
    if n:
        want[p["num"]] = n

live_pins = {p[0]: (p[2], p[3]) for p in me["pins"]}
ok = 0
print("\n%-5s %-11s %-11s %s" % ("pin", "expected", "actual", ""))
print("-" * 56)
for num in sorted(want, key=int):
    exp = want[num]
    if num not in live_pins:
        fails.append("pin %s missing from the new symbol" % num)
        continue
    got = net_of(*live_pins[num])
    if got == {exp}:
        ok += 1
    else:
        fails.append("pin %s: expected %s, found %s"
                     % (num, exp, sorted(got) or "NOTHING"))
        print("%-5s %-11s %-11s <-- MISMATCH" % (
            num, exp, ",".join(sorted(got)) or "NOTHING"))
print("%d/%d pins carry exactly the net they had before" % (ok, len(want)))

nets_before = {p["nets"][0] for p in before["pins"] if p["nets"]}
nets_now = set()
for num in want:
    if num in live_pins:
        nets_now |= net_of(*live_pins[num])
lost = nets_before - nets_now
print("nets before: %d   nets now: %d   lost: %s"
      % (len(nets_before), len(nets_now), sorted(lost) or "none"))
if lost:
    fails.append("nets lost: %s" % sorted(lost))

# pins that should be unconnected really are
stray = [n for n in plan["unused"] if n in live_pins and net_of(*live_pins[n])]
if stray:
    fails.append("pins %s should be unconnected but reach a net" % stray)
else:
    print("the %d unused pins are still unconnected: %s"
          % (len(plan["unused"]), ", ".join(plan["unused"])))

# ---------------------------------------------------------------- PCB
ensure_doc(PCB, DOC_PCB, "PCB")
pcb = exj("""
const DES = %s;
const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
for (const id of ids) {
  const c = await eda.pcb_PrimitiveComponent.get(id);
  if (!c || c.designator !== DES) continue;
  const pads = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id);
  return JSON.stringify({id:id, x:c.x, y:c.y, rot:c.rotation, uid:c.uniqueId||'',
    lcsc:c.supplierId||'', fp:(c.footprint||{}).name||'',
    pads:(pads||[]).map(p=>[String(p.padNumber), p.net||'',
        Math.round((p.x-c.x)*1000)/1000, Math.round((p.y-c.y)*1000)/1000])});
}
return JSON.stringify(null);
""" % json.dumps(DES), timeout=200)
if not pcb:
    raise SystemExit("FAIL: no PCB component named %s" % DES)
print("\nPCB %s: %s  uniqueId=%s  %d pads at (%s,%s) rot %s" % (
    DES, pcb["fp"], pcb["uid"] or "EMPTY", len(pcb["pads"]),
    pcb["x"], pcb["y"], pcb["rot"]))
if pcb["uid"] != me["uid"]:
    fails.append("PCB uniqueId %s != schematic uniqueId %s" % (pcb["uid"], me["uid"]))
else:
    print("  uniqueId matches the schematic -- documents are paired")

# pad-attachment guard: every pad must sit where the library footprint says
lib = exj("""
const d = await eda.lib_Device.getByLcscIds([%s]);
const dev = d[0];
const c = await eda.pcb_PrimitiveComponent.create(
    {libraryUuid:dev.libraryUuid, uuid:dev.uuid}, 1, %d, %d, 0, false);
const pads = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(c.primitiveId);
const outp = (pads||[]).map(p=>[String(p.padNumber),
    Math.round((p.x-(%d))*1000)/1000, Math.round((p.y-(%d))*1000)/1000]);
try { await eda.pcb_PrimitiveComponent.delete(c.primitiveId); } catch (e) {}
return JSON.stringify(outp);
""" % (json.dumps(pcb["lcsc"]), PARK[0], PARK[1], PARK[0], PARK[1]), timeout=200)
libp = {r[0]: (r[1], r[2]) for r in lib}
worst, worstpad = 0.0, None
checked = 0
for num, net, lx, ly in pcb["pads"]:
    if num not in libp:
        fails.append("pad %s is not in the library footprint" % num)
        continue
    d = ((lx - libp[num][0]) ** 2 + (ly - libp[num][1]) ** 2) ** 0.5
    checked += 1
    if d > worst:
        worst, worstpad = d, num
print("  pad attachment: %d pads checked, worst deviation %.3f mil (pad %s)"
      % (checked, worst, worstpad))
if checked != len(pcb["pads"]):
    fails.append("only %d of %d pads were checked" % (checked, len(pcb["pads"])))
if worst > 1.0:
    fails.append("pad %s sits %.3f mil off its footprint position -- detached"
                 % (worstpad, worst))

netted = [p for p in pcb["pads"] if p[1]]
print("  %d of %d pads carry a net" % (len(netted), len(pcb["pads"])))

# The strongest check available: after Update PCB from Schematic, does each PAD
# carry the net the SCHEMATIC pin of the same number carries? This audits
# EasyEDA's netlist engine rather than anything this tool wrote.
if netted:
    padnet = {p[0]: p[1] for p in pcb["pads"]}
    good = bad = 0
    for num in sorted(want, key=int):
        exp, got = want[num], padnet.get(num, "")
        if got == exp:
            good += 1
        else:
            bad += 1
            fails.append("PCB pad %s carries %r, schematic says %r"
                         % (num, got or "(none)", exp))
    print("  pad nets vs schematic: %d correct, %d wrong" % (good, bad))
    unexpected = [n for n, v in padnet.items()
                  if v and n not in want]
    if unexpected:
        fails.append("pads %s carry a net but should be unconnected"
                     % sorted(unexpected, key=int))
    else:
        print("  no net appeared on a pin that should be unconnected")
else:
    fails.append("no pad carries a net -- run Update PCB from Schematic")

# ---------------------------------------------------------------- verdict
print("\n" + "=" * 60)
if fails:
    print("FAILED -- %d problem(s):" % len(fails))
    for f in fails:
        print("  - %s" % f)
    sys.exit(1)
print("PASS: every net preserved, documents paired, no pad detached.")
