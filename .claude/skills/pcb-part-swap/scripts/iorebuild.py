"""Rebuild a component's stubs and netports after its symbol has been MOVED.

Dragging a symbol in EasyEDA rubber-bands its stub wires: they stretch, merge
into single multi-vertex wires, and start crossing each other. Crossings that
share a vertex connect, so a dragged IC can silently short every net on one
side of itself. Seen on the RP2040 -- 51 stubs became 6 wires with 522
vertices, shorting 21 nets on the right-hand side alone.

This tears the tangle out and redraws it at wherever the symbol now sits.

  python iorebuild.py U1              # report
  python iorebuild.py U1 --apply

The pin->net truth comes from the pre-move plan/capture on disk, NOT from the
live sheet -- the live sheet is the thing that is wrong. Any OTHER component
caught in the tangle is reconnected from its PCB pad net, which is untouched by
schematic damage and is therefore the only trustworthy source left.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from edabridge import (  # noqa: E402
    DOC_PCB, DOC_SCH, ensure_doc, exj, project_docs, round_trip, state_dir,
)

STUB = 10
FAR_STUB = 20


def js(v):
    return json.dumps(v)


def truth(des):
    """pin number -> net, from the capture taken before anything moved."""
    p = state_dir() / ("plan_std_%s.json" % des)
    if p.exists():
        pl = json.loads(p.read_text(encoding="utf-8"))
        return {q["num"]: q["net"] for q in pl["ports"]}, pl["unused"]
    io = json.loads((state_dir() / ("io_%s.json" % des)).read_text(encoding="utf-8"))
    want = {q["num"]: q["nets"][0] for q in io["pins"] if q["nets"]}
    unused = [q["num"] for q in io["pins"] if not q["nets"]]
    return want, unused


def sides_of(pins):
    xs = [p[1] for p in pins]
    ys = [p[2] for p in pins]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    out = {}
    for num, x, y in pins:
        if x == x0:
            out[num] = "left"
        elif x == x1:
            out[num] = "right"
        elif y == y1:
            out[num] = "top"
        elif y == y0:
            out[num] = "bottom"
        else:
            d = {"left": x - x0, "right": x1 - x, "bottom": y - y0, "top": y1 - y}
            out[num] = min(d, key=d.get)
    return out


OUTWARD = {"left": (-1, 0, 180), "right": (1, 0, 0),
           "top": (0, 1, 90), "bottom": (0, -1, 270)}


def main():
    des = sys.argv[1] if len(sys.argv) > 1 else "U1"
    apply = "--apply" in sys.argv
    D = project_docs()
    want, unused = truth(des)

    ensure_doc(D["sch"], DOC_SCH, "schematic")
    live = exj("""
    const DES = %s;
    const ids = await eda.sch_PrimitiveComponent.getAllPrimitiveId();
    const comps = [];
    for (const id of ids) {
      const c = await eda.sch_PrimitiveComponent.get(id);
      if (!c || c.componentType === 'sheet') continue;
      const ps = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id);
      comps.push({id:id, type:c.componentType, des:c.designator||'', net:c.net||'',
                  x:Math.round(c.x), y:Math.round(c.y),
                  pins:(ps||[]).map(p=>[String(p.pinNumber),
                                        Math.round(p.x), Math.round(p.y)])});
    }
    const wids = await eda.sch_PrimitiveWire.getAllPrimitiveId();
    const wires = [];
    for (const id of wids) {
      const w = await eda.sch_PrimitiveWire.get(id);
      if (!w || !Array.isArray(w.line)) continue;
      wires.push({id:id, net:w.net||'', line:w.line.map(v=>Math.round(v))});
    }
    return JSON.stringify({comps:comps, wires:wires});
    """ % js(des), timeout=400)

    me = next((c for c in live["comps"] if c["des"] == des), None)
    if not me:
        raise SystemExit("no schematic component named %s" % des)
    mypins = {(x, y) for _, x, y in me["pins"]}
    print("%s now at (%d, %d), %d pins" % (des, me["x"], me["y"], len(me["pins"])))

    owner = {}
    for c in live["comps"]:
        for n, x, y in c["pins"]:
            owner.setdefault((x, y), []).append((c, n))

    # the tangle: every wire that touches one of my pins
    doomed_w, hit_labels, hit_parts = [], {}, {}
    for w in live["wires"]:
        pts = {(w["line"][i], w["line"][i + 1])
               for i in range(0, len(w["line"]), 2)}
        if not (pts & mypins):
            continue
        doomed_w.append(w["id"])
        for p in pts:
            for c, n in owner.get(p, []):
                if c["id"] == me["id"]:
                    continue
                if c["type"] in ("netport", "netflag"):
                    hit_labels[c["id"]] = c
                else:
                    hit_parts.setdefault((c["des"], n), (c, n, p))

    print("wires to delete : %d  (%d vertices)"
          % (len(doomed_w), sum(len(w["line"]) // 2 for w in live["wires"]
                                if w["id"] in doomed_w)))
    print("labels to delete: %d" % len(hit_labels))
    print("other components caught in the tangle: %d  %s"
          % (len(hit_parts), sorted({d for d, _ in hit_parts})))

    # those components' nets come from the PCB, which schematic damage cannot reach
    far = []
    if hit_parts:
        ensure_doc(D["pcb"], DOC_PCB, "PCB")
        padnets = exj("""
        const want = %s;
        const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
        const out = {};
        for (const id of ids) {
          const c = await eda.pcb_PrimitiveComponent.get(id);
          if (!c || want.indexOf(c.designator) < 0) continue;
          const pads = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id);
          for (const p of (pads||[]))
            out[c.designator + '.' + String(p.padNumber)] = p.net || '';
        }
        return JSON.stringify(out);
        """ % js(sorted({d for d, _ in hit_parts})), timeout=250)
        ensure_doc(D["sch"], DOC_SCH, "schematic")
        # Group the caught pins by net. Two pins on the same net that the tangle
        # used to join are reconnected with a plain wire -- giving each its own
        # port would drop a port straight onto the neighbour's pin.
        bynet = {}
        for (dsg, pin), (c, n, p) in sorted(hit_parts.items()):
            net = padnets.get("%s.%s" % (dsg, pin), "")
            if not net:
                raise SystemExit("%s pin %s has no PCB net either; stopping"
                                 % (dsg, pin))
            bynet.setdefault(net, []).append({"des": dsg, "pin": pin,
                                              "at": list(p)})
        for net, members in sorted(bynet.items()):
            if len(members) > 1:
                members.sort(key=lambda m: (m["at"][0], m["at"][1]))
                for a, b in zip(members, members[1:]):
                    far.append({"kind": "wire", "net": net,
                                "a": a["at"], "b": b["at"],
                                "label": "%s.%s-%s.%s" % (a["des"], a["pin"],
                                                          b["des"], b["pin"])})
                    print("   %-11s %s.%s %s <-> %s.%s %s   direct wire"
                          % (net, a["des"], a["pin"], a["at"],
                             b["des"], b["pin"], b["at"]))
            else:
                m = members[0]
                dx = FAR_STUB if m["at"][0] >= me["x"] else -FAR_STUB
                far.append({"kind": "port", "net": net, "a": m["at"],
                            "b": [m["at"][0] + dx, m["at"][1]],
                            "label": "%s.%s" % (m["des"], m["pin"])})
                print("   %-11s %s.%s at %s -> port at %s"
                      % (net, m["des"], m["pin"], m["at"], far[-1]["b"]))

    # my own stubs, at wherever I am now
    side = sides_of(me["pins"])
    jobs = []
    for num, x, y in me["pins"]:
        if num not in want:
            continue
        dx, dy, rot = OUTWARD[side[num]]
        jobs.append({"num": num, "net": want[num], "a": [x, y],
                     "b": [x + dx * STUB, y + dy * STUB], "rot": rot})
    print("\nstubs+ports to recreate: %d   (%d pins stay unconnected: %s)"
          % (len(jobs), len(unused), ", ".join(unused)))

    # A port must not land on another port OR on any surviving component pin --
    # dropping one onto a neighbour's pin silently joins them.
    survivors = set()
    for c in live["comps"]:
        if c["id"] == me["id"] or c["id"] in hit_labels:
            continue
        for n, x, y in c["pins"]:
            survivors.add((x, y))
    seen = {}
    for j in jobs + [f for f in far if f["kind"] == "port"]:
        k = tuple(j["b"])
        label = j.get("num") or j.get("label")
        if k in seen:
            raise SystemExit("ports for %s and %s would collide at %s"
                             % (seen[k], label, list(k)))
        if k in survivors:
            raise SystemExit("port for %s would land on an existing pin at %s"
                             % (label, list(k)))
        seen[k] = label
    print("no port collides with another port or an existing pin")

    if not apply:
        print("\nREPORT ONLY -- pass --apply to rebuild")
        return

    r = exj("""
    const W = %s, C = %s; const out = {w:0, c:0, err:[]};
    for (const id of W) {
      try { await eda.sch_PrimitiveWire.delete(id); out.w++; }
      catch (e) { out.err.push(['wire', id, String(e.message).slice(0,60)]); }
    }
    for (const id of C) {
      try { await eda.sch_PrimitiveComponent.delete(id); out.c++; }
      catch (e) { out.err.push(['label', id, String(e.message).slice(0,60)]); }
    }
    return JSON.stringify(out);
    """ % (js(doomed_w), js(sorted(hit_labels))), timeout=300)
    print("\ndeleted %d wires, %d labels" % (r["w"], r["c"]))
    for e in r["err"]:
        print("  !! %s" % (e,))

    alljobs = [dict(j, kind="port") for j in jobs] + [
        {"num": f["label"], "net": f["net"], "a": f["a"], "b": f["b"],
         "rot": 0, "kind": f["kind"]} for f in far]
    made, fails = 0, []
    for i in range(0, len(alljobs), 12):
        chunk = alljobs[i:i + 12]
        rr = exj("""
        const J = %s; const out = [];
        for (const j of J) {
          try {
            if (j.a[0] !== j.b[0] || j.a[1] !== j.b[1])
              await eda.sch_PrimitiveWire.create([j.a[0], j.a[1], j.b[0], j.b[1]], j.net);
            if (j.kind === 'wire') { out.push([j.num, 'ok']); continue; }
            const p = await eda.sch_PrimitiveComponent.createNetPort(
                'BI', j.net, j.b[0], j.b[1], j.rot, false);
            out.push([j.num, p ? 'ok' : 'PORT RETURNED NOTHING']);
          } catch (e) { out.push([j.num, 'THREW: ' + String(e.message).slice(0,70)]); }
        }
        return JSON.stringify(out);
        """ % js(chunk), timeout=200)
        for num, status in rr:
            if status == "ok":
                made += 1
            else:
                fails.append((num, status))
        print("  %d/%d" % (min(i + 12, len(alljobs)), len(alljobs)))
    print("recreated %d/%d stubs+ports" % (made, len(alljobs)))
    for f in fails:
        print("  !! %s" % (f,))
    round_trip(D["sch"], D["pcb"], land_on="sch")
    print("\nNothing is saved. Verify, then Ctrl+S.")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
