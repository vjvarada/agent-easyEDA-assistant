"""Find and remove net flags / ports that connect to nothing.

A label whose pin touches no wire and no other pin is dead weight: it renders a
+3.3V or GND symbol that implies a connection which does not exist, which is
worse than no symbol at all. They accumulate whenever a symbol is replaced or
dragged and its stubs are rebuilt elsewhere.

Deletes ONLY labels with zero wire vertices and zero coincident pins on their
own pin coordinate -- anything carrying current is left alone.

  python orphanlabels.py            # report
  python orphanlabels.py --apply
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from edabridge import (  # noqa: E402
    DOC_SCH, ensure_doc, exj, project_docs, round_trip,
)


def main():
    apply = "--apply" in sys.argv
    D = project_docs()
    ensure_doc(D["sch"], DOC_SCH, "schematic")

    d = exj("""
    const ids = await eda.sch_PrimitiveComponent.getAllPrimitiveId();
    const comps = [];
    for (const id of ids) {
      const c = await eda.sch_PrimitiveComponent.get(id);
      if (!c || c.componentType === 'sheet') continue;
      const ps = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id);
      comps.push({id:id, type:c.componentType, des:c.designator||'',
                  net:c.net||'', x:Math.round(c.x), y:Math.round(c.y),
                  pins:(ps||[]).map(p=>[Math.round(p.x), Math.round(p.y)])});
    }
    const wids = await eda.sch_PrimitiveWire.getAllPrimitiveId();
    const verts = [];
    for (const id of wids) {
      const w = await eda.sch_PrimitiveWire.get(id);
      if (!w || !Array.isArray(w.line)) continue;
      for (let i=0;i<w.line.length;i+=2)
        verts.push([Math.round(w.line[i]), Math.round(w.line[i+1])]);
    }
    return JSON.stringify({comps:comps, verts:verts});
    """, timeout=400)

    onwire = set(map(tuple, d["verts"]))
    pin_owner = {}
    for c in d["comps"]:
        for p in c["pins"]:
            pin_owner.setdefault(tuple(p), []).append(c)

    orphans = []
    labels = 0
    for c in d["comps"]:
        if c["type"] not in ("netport", "netflag") or not c["pins"]:
            continue
        labels += 1
        p = tuple(c["pins"][0])
        if p in onwire:
            continue
        if any(o["id"] != c["id"] for o in pin_owner.get(p, [])):
            continue
        orphans.append(c)

    print("%d labels on the sheet; %d connect to nothing" % (labels, len(orphans)))
    if not orphans:
        return
    print("\n%-20s %-8s %-11s %s" % ("id", "kind", "net", "at"))
    print("-" * 52)
    for c in orphans:
        print("%-20s %-8s %-11s (%d, %d)" % (
            c["id"], c["type"], c["net"] or "(none)",
            c["pins"][0][0], c["pins"][0][1]))

    if not apply:
        print("\nREPORT ONLY -- pass --apply to delete")
        return

    r = exj("""
    const C = %s; const out = {n:0, err:[]};
    for (const id of C) {
      try { await eda.sch_PrimitiveComponent.delete(id); out.n++; }
      catch (e) { out.err.push([id, String(e.message).slice(0,60)]); }
    }
    return JSON.stringify(out);
    """ % json.dumps([c["id"] for c in orphans]), timeout=300)
    print("\ndeleted %d" % r["n"])
    for e in r["err"]:
        print("  !! %s" % (e,))
    # a big batch of deletions leaves the editor unable to create wires until
    # the document is reloaded -- and leaves reads stale
    round_trip(D["sch"], D["pcb"], land_on="sch")
    print("Nothing is saved. Ctrl+S to keep.")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
