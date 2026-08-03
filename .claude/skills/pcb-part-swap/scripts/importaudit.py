"""Find schematic defects that only bite when you sync to the PCB.

An imported board can look completely healthy and route correctly while the
SCHEMATIC quietly disagrees with it, because the importer wrote the PCB's nets
directly and never had to justify them from the drawing. Nothing complains --
until `Update PCB from Schematic` makes the schematic authoritative and
overwrites a correct board with a broken one. Measured on this project:

  * TESTEN (U1.19) had GND on the pad and nothing in the schematic. A sync
    would have un-grounded the pin that holds the RP2040 out of test mode.
  * SUPPLY65, a GND-BAR symbol, rendered as a ground symbol but was never
    bound to a net. C38.2 and C39.2 hung off it. A sync turned their ground
    into an auto-named private net, `$2N27`.
  * M1's ganged pins `P$5*5` / `P$1*3` matched no pad, so 8 of 9 pads carried
    no net while the copper still looked right.

Each was invisible in the editor and obvious to a query. So query for them.

  python importaudit.py            # report everything
  python importaudit.py --quiet    # only the checks that found something

Reports, never edits.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from edabridge import (  # noqa: E402
    DOC_PCB, DOC_SCH, ensure_doc, exj, project_docs,
)

SCH_JS = """
const ids = await eda.sch_PrimitiveComponent.getAllPrimitiveId();
const labels = [], parts = [], pins = [];
for (const id of ids) {
  const c = await eda.sch_PrimitiveComponent.get(id);
  if (!c || c.componentType === 'sheet') continue;
  const ps = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id);
  if (c.componentType === 'netflag' || c.componentType === 'netport')
    labels.push([id, c.componentType, c.net||'', c.designator||'',
                 (c.symbol||{}).name||'',
                 (ps&&ps[0]) ? Math.round(ps[0].x) : null,
                 (ps&&ps[0]) ? Math.round(ps[0].y) : null]);
  if (c.componentType === 'part') {
    parts.push([c.designator||'?', c.supplierId||'']);
    for (const p of (ps||[]))
      pins.push([c.designator||'?', String(p.pinNumber), p.pinName||'',
                 Math.round(p.x), Math.round(p.y)]);
  }
}
const wires = [];
for (const id of await eda.sch_PrimitiveWire.getAllPrimitiveId()) {
  const w = await eda.sch_PrimitiveWire.get(id);
  if (!w || !Array.isArray(w.line)) continue;
  const pts = [];
  for (let i = 0; i < w.line.length; i += 2)
    pts.push([Math.round(w.line[i]), Math.round(w.line[i+1])]);
  wires.push([id, w.net||'', pts]);
}
return JSON.stringify({labels:labels, parts:parts, pins:pins, wires:wires});
"""

PCB_JS = """
const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
const out = [];
for (const id of ids) {
  const c = await eda.pcb_PrimitiveComponent.get(id);
  if (!c) continue;
  const ps = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id);
  for (const p of (ps||[]))
    out.push([c.designator||'?', String(p.padNumber), p.net||'']);
}
return JSON.stringify(out);
"""


def resolve(pins, wires, labels):
    """Net each schematic pin reaches, by walking wire vertices.

    Connection is by NAME, so a pin's net is whatever label the wire group
    carries -- plus any pin sitting on the same coordinate, which connects
    directly without a wire (D9.A and R28.1 do exactly that).
    """
    label_at = {}
    for _, _, net, _, _, x, y in labels:
        if x is not None and net:
            label_at.setdefault((x, y), set()).add(net)
    wire_net = {}
    for _, net, pts in wires:
        if net:
            for p in pts:
                wire_net.setdefault(tuple(p), set()).add(net)

    out = {}
    for des, num, name, px, py in pins:
        seen, frontier, nets = {(px, py)}, [(px, py)], set()
        nets |= label_at.get((px, py), set()) | wire_net.get((px, py), set())
        while frontier:
            cur = frontier.pop()
            for _, wnet, pts in wires:
                tp = [tuple(p) for p in pts]
                if cur not in tp:
                    continue
                if wnet:
                    nets.add(wnet)
                for p in tp:
                    if p in seen:
                        continue
                    seen.add(p)
                    frontier.append(p)
                    nets |= label_at.get(p, set()) | wire_net.get(p, set())
        out[(des, num)] = nets
    return out


def main():
    quiet = "--quiet" in sys.argv
    D = project_docs()

    ensure_doc(D["sch"], DOC_SCH, "schematic")
    s = exj(SCH_JS, timeout=500)
    ensure_doc(D["pcb"], DOC_PCB, "PCB")
    pcb = exj(PCB_JS, timeout=500)

    # Never report on a read that cannot be right -- an empty sheet would make
    # every check "pass" and every pin look disconnected.
    if not s["wires"] or not s["pins"] or not pcb:
        raise SystemExit(
            "degenerate read (wires=%d pins=%d pads=%d) -- this is a read "
            "failure, not a clean board. Nothing reported."
            % (len(s["wires"]), len(s["pins"]), len(pcb)))

    print("schematic: %d parts, %d pins, %d wires, %d labels"
          % (len(s["parts"]), len(s["pins"]), len(s["wires"]),
             len(s["labels"])))
    print("pcb      : %d pads\n" % len(pcb))

    findings = []

    # 1 -- a label that names nothing. SUPPLY65 was one of these.
    bad = [L for L in s["labels"] if not L[2]]
    findings.append(("labels with NO net assigned", bad,
                     "renders like a normal power symbol; binds nothing",
                     lambda L: "%s %s %s at (%s,%s)"
                     % (L[3] or L[0], L[1], L[4], L[5], L[6])))

    # 2 -- ganged pin numbers the netlist engine cannot match to a pad.
    bad = [p for p in s["pins"] if "*" in p[1]]
    findings.append(("pins whose number the netlist cannot match", bad,
                     "EAGLE ganged pins (P$5*5); every pad on them goes netless",
                     lambda p: "%s pin %s (%s)" % (p[0], p[1], p[2])))

    # 3 -- zero-length wires. Draw as nothing, connect nothing, hide labels.
    bad = [w for w in s["wires"]
           if len({tuple(p) for p in w[2]}) == 1]
    findings.append(("zero-length wires", bad,
                     "invisible; a label on one is stranded",
                     lambda w: "%s at %s" % (w[0], w[2][0])))

    # 4 -- THE IMPORTANT ONE. The pad has a net; the schematic pin does not
    #      reach it. A sync overwrites the good pad with the bad schematic.
    reached = resolve(s["pins"], s["wires"], s["labels"])
    schpins = {(p[0], p[1]) for p in s["pins"]}
    bad = []
    for des, num, net in pcb:
        if not net or net.startswith("$"):
            continue
        if (des, num) not in schpins:
            continue                      # pad with no schematic pin: §5
        got = reached.get((des, num), set())
        if net not in got:
            bad.append((des, num, net, sorted(got)))
    findings.append(("PAD has a net the SCHEMATIC pin does not reach", bad,
                     "*** a sync will overwrite the good pad ***",
                     lambda b: "%s.%s  pad=%s  schematic reaches %s"
                     % (b[0], b[1], b[2], b[3] or "NOTHING")))

    # 5 -- a pin reaching two names at once is a short waiting to be believed.
    bad = [(k, v) for k, v in reached.items() if len(v) > 1]
    findings.append(("schematic pins reaching MORE THAN ONE net", bad,
                     "two names on one node -- a short, or a stale label",
                     lambda b: "%s.%s reaches %s" % (b[0][0], b[0][1],
                                                     sorted(b[1]))))

    # 6 -- auto-named nets: a name was lost somewhere.
    bad = sorted({net for _, _, net in pcb if net.startswith("$")})
    findings.append(("auto-named nets on the PCB", bad,
                     "EasyEDA invented these because a label went missing",
                     lambda n: n))

    total = 0
    for title, items, why, fmt in findings:
        total += len(items)
        if quiet and not items:
            continue
        mark = "!!" if items else "ok"
        print("%s %-52s %d" % (mark, title, len(items)))
        if items:
            print("     (%s)" % why)
            for it in items[:15]:
                print("       - %s" % fmt(it))
            if len(items) > 15:
                print("       ... and %d more" % (len(items) - 15))
        print()

    print("=" * 68)
    print("total findings: %d" % total)
    sys.exit(1 if total else 0)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
