"""Prove a swapped component's nets against evidence that predates the swap.

stdverify.py has a weakness worth naming: it compares the live schematic to a
capture, and the live PCB pad nets were themselves produced FROM that schematic
by importChanges. Both sides trace back to the same work, so agreement is
partly circular.

This does not. It cross-checks four sources, two of which were recorded before
anything was touched and cannot have been influenced by it:

  A  ORIGINAL PCB pad nets   -- board_snapshot.json, taken on the EAGLE-imported
                                footprint before the swap.  INDEPENDENT.
  B  ORIGINAL schematic nets -- io_<DES>.json, captured before the swap.
                                INDEPENDENT.
  C  CURRENT schematic       -- live, re-derived from wire geometry + port nets.
  D  CURRENT PCB pad nets    -- live.

A pin is proven when all four agree. Deliberate corrections (a pin the schematic
had lost) are declared up front and shown as such rather than hidden.

Exits non-zero on any unexplained disagreement.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from edabridge import (  # noqa: E402
    DOC_PCB, DOC_SCH, ensure_doc, exj, project_docs, state_dir,
)

# pin -> (net, why). Declared, not inferred.
INTENDED = {
    "U1": {"19": ("GND", "TESTEN: schematic had lost it; original PCB had GND")},
}

LIVE_JS = """
const DES = %s;
const ids = await eda.sch_PrimitiveComponent.getAllPrimitiveId();
let me = null; const ports = [];
for (const id of ids) {
  const c = await eda.sch_PrimitiveComponent.get(id);
  if (!c) continue;
  const ps = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id);
  if (c.designator === DES)
    me = {pins:(ps||[]).map(p=>[String(p.pinNumber), Math.round(p.x),
                                Math.round(p.y)])};
  if ((c.componentType==='netport'||c.componentType==='netflag') && (ps||[]).length)
    ports.push([c.net||'', Math.round(ps[0].x), Math.round(ps[0].y)]);
  if (c.componentType === 'part' && c.designator !== DES)
    for (const p of (ps||[]))
      ports.push(['@pin:'+c.designator+'.'+String(p.pinNumber),
                  Math.round(p.x), Math.round(p.y)]);
}
const wids = await eda.sch_PrimitiveWire.getAllPrimitiveId();
const wires = [];
for (const id of wids) {
  const w = await eda.sch_PrimitiveWire.get(id);
  if (w && Array.isArray(w.line))
    wires.push([w.net||'', w.line.map(v=>Math.round(v))]);
}
return JSON.stringify({me:me, ports:ports, wires:wires});
"""


def main():
    des = sys.argv[1] if len(sys.argv) > 1 else "U1"
    D = project_docs()
    S = state_dir()
    intended = INTENDED.get(des, {})

    snap = json.loads((S / "board_snapshot.json").read_text(encoding="utf-8"))
    old_pcb = next((c for c in snap["pcb"] if c.get("des") == des), None)
    if not old_pcb:
        raise SystemExit("%s not in board_snapshot.json -- no independent "
                         "evidence available, cannot prove anything" % des)
    A = {p[0]: p[1] for p in old_pcb["pads"] if p[1]}

    io = json.loads((S / ("io_%s.json" % des)).read_text(encoding="utf-8"))
    B = {p["num"]: p["nets"][0] for p in io["pins"] if p["nets"]}

    # ---- C: live schematic, derived from geometry ------------------------
    ensure_doc(D["sch"], DOC_SCH, "schematic")
    live = exj(LIVE_JS % json.dumps(des), timeout=400)
    if not live or not live.get("me"):
        raise SystemExit("no schematic component named %s" % des)

    # A transient empty read makes every pin look disconnected -- a false
    # "everything is broken" is as bad as a false pass. Refuse to draw any
    # conclusion from input that cannot be right, and retry once via a reload.
    def degenerate(L):
        return (not L["wires"]) or (not L["ports"]) or (not L["me"]["pins"])

    if degenerate(live):
        print("live read looks degenerate (wires=%d ports=%d pins=%d); "
              "reloading and retrying once"
              % (len(live["wires"]), len(live["ports"]),
                 len(live["me"]["pins"])))
        round_trip(D["sch"], D["pcb"], land_on="sch")
        live = exj(LIVE_JS % json.dumps(des), timeout=400)
        if not live or not live.get("me") or degenerate(live):
            raise SystemExit(
                "schematic read still degenerate -- NOT reporting a result. "
                "This is a read failure, not evidence about the design.")

    port_at = {}
    for net, x, y in live["ports"]:
        port_at.setdefault((x, y), []).append(net)

    def reached(px, py):
        """Nets reachable from this pin by walking connected wires."""
        seen_pts, nets, frontier = {(px, py)}, set(), [(px, py)]
        for net in port_at.get((px, py), []):
            if net and not net.startswith("@pin:"):
                nets.add(net)
        while frontier:
            cur = frontier.pop()
            for wnet, line in live["wires"]:
                pts = [(line[i], line[i + 1]) for i in range(0, len(line), 2)]
                if cur not in pts:
                    continue
                if wnet:
                    nets.add(wnet)
                for p in pts:
                    if p in seen_pts:
                        continue
                    seen_pts.add(p)
                    frontier.append(p)
                    for net in port_at.get(p, []):
                        if net and not net.startswith("@pin:"):
                            nets.add(net)
        return nets

    C = {}
    for num, x, y in live["me"]["pins"]:
        got = reached(x, y)
        C[num] = sorted(got)

    # ---- D: live PCB -----------------------------------------------------
    ensure_doc(D["pcb"], DOC_PCB, "PCB")
    cur_pcb = exj("""
    const DES = %s;
    const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
    for (const id of ids) {
      const c = await eda.pcb_PrimitiveComponent.get(id);
      if (!c || c.designator !== DES) continue;
      const pads = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id);
      return JSON.stringify((pads||[]).map(p=>[String(p.padNumber), p.net||'']));
    }
    return JSON.stringify(null);
    """ % json.dumps(des), timeout=250)
    if cur_pcb is None:
        raise SystemExit("no PCB component named %s" % des)
    Dm = {p[0]: p[1] for p in cur_pcb if p[1]}

    # ---- compare ---------------------------------------------------------
    allpins = sorted({p[0] for p in live["me"]["pins"]} | set(A) | set(B),
                     key=lambda s: (len(s), s))
    print("%s -- %d pins" % (des, len(allpins)))
    print("A = original PCB (pre-swap, independent)   "
          "B = original schematic (pre-swap, independent)")
    print("C = current schematic (live)               D = current PCB (live)\n")
    print("%-4s %-11s %-11s %-11s %-11s %s" % ("pin", "A orig PCB",
                                               "B orig sch", "C now sch",
                                               "D now PCB", ""))
    print("-" * 74)

    proven = fixed = 0
    problems = []
    for num in allpins:
        a, b = A.get(num, ""), B.get(num, "")
        c = C.get(num, [])
        dd = Dm.get(num, "")
        cs = c[0] if len(c) == 1 else ("" if not c else "MULTI:" + ",".join(c))
        note = ""
        if len(c) > 1:
            problems.append("pin %s reaches %d nets: %s" % (num, len(c), c))
            note = "<-- SHORTED"
        elif num in intended:
            wnet, why = intended[num]
            if cs == wnet and dd == wnet:
                fixed += 1
                note = "fixed: " + why
            else:
                problems.append("pin %s intended %s, got sch=%r pcb=%r"
                                % (num, wnet, cs, dd))
                note = "<-- INTENDED FIX FAILED"
        elif not a and not b and not cs and not dd:
            note = "unused, still unused"
        elif a == b == cs == dd and a:
            proven += 1
        else:
            problems.append("pin %s: origPCB=%r origSch=%r nowSch=%r nowPCB=%r"
                            % (num, a, b, cs, dd))
            note = "<-- MISMATCH"
        if note or a or b or cs or dd:
            print("%-4s %-11s %-11s %-11s %-11s %s" % (
                num, a or "-", b or "-", cs or "-", dd or "-", note))

    print("\n" + "=" * 74)
    print("pins where all four sources agree : %d" % proven)
    print("pins deliberately corrected       : %d" % fixed)
    print("pins unused before and after      : %d"
          % sum(1 for n in allpins
                if not A.get(n) and not B.get(n) and not C.get(n)
                and not Dm.get(n)))
    lost = set(A) - {n for n in allpins if C.get(n)}
    if lost:
        problems.append("nets present on the ORIGINAL PCB but not reachable "
                        "now: %s" % sorted(lost))
    if problems:
        print("\nNOT PROVEN -- %d problem(s):" % len(problems))
        for p in problems:
            print("  - %s" % p)
        sys.exit(1)
    print("\nPROVEN: every connection matches the pre-swap PCB and schematic,")
    print("        and nothing is shorted to anything else.")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
