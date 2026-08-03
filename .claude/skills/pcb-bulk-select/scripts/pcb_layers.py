"""Show/hide PCB layers -- isolate what actually gets fabricated.

After an EAGLE import the canvas is unreadable: the importer leaves Document,
Assembly and ~18 EAGLE custom layers (tOrigins, tKeepout, Measures, Reference,
...) switched on, so text and graphics that will NEVER be manufactured are drawn
on top of the real board.

  python pcb_layers.py --list                 # layer table + what has content
  python pcb_layers.py --only 3               # ONLY top silkscreen -> what plots
  python pcb_layers.py --fab-view             # only layers that get manufactured
  python pcb_layers.py --hide 13,87,88
  python pcb_layers.py --restore              # put visibility back

The FIRST visibility change snapshots the current state to --state (default
next to this script), so --restore always has something to go back to.

layerStatus: 0 = off/unused, 1 = visible, 2 = system (footprint-editor layers)
"""
import argparse
import json
import os
import sys
import urllib.request

BRIDGE = "http://localhost:49620/execute"
DEFAULT_STATE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             ".layer_state.json")

# Layers that end up on a manufactured film. Everything else is editor-only.
FAB = {
    1: "top copper", 2: "bottom copper",
    3: "top silkscreen", 4: "bottom silkscreen",
    5: "top solder mask", 6: "bottom solder mask",
    7: "top paste", 8: "bottom paste",
    11: "board outline", 12: "multi-layer", 47: "holes",
}


def ex(code, timeout=120):
    req = urllib.request.Request(
        BRIDGE, data=json.dumps({"code": code}).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception as e:
        return {"success": False, "error": str(e)[:200]}


def layers():
    d = ex("const L=await eda.pcb_Layer.getAllLayers();"
           "return JSON.stringify(L.map(x=>[x.id,x.name,x.type,x.layerStatus]));")
    if not d.get("success"):
        raise SystemExit("getAllLayers failed: %s" % d.get("error"))
    return [dict(id=r[0], name=r[1], type=r[2], status=r[3])
            for r in json.loads(d["result"])]


def content_counts():
    """How many primitives sit on each layer, from the saved document source."""
    d = ex("const s=await eda.sys_FileManager.getDocumentSource(); return s;")
    if not d.get("success"):
        return {}
    # layer column differs per record type
    COL = {"LINE": 4, "POLY": 4, "ARC": 4, "FILL": 4, "PAD": 4,
           "ATTR": 4, "STRING": 3, "IMAGE": 3, "VIA": None}
    out = {}
    for ln in d["result"].splitlines():
        ln = ln.strip()
        if not ln.startswith("["):
            continue
        try:
            r = json.loads(ln)
        except Exception:
            continue
        c = COL.get(r[0])
        if c is None or c >= len(r) or not isinstance(r[c], int):
            continue
        out.setdefault(r[c], {}).setdefault(r[0], 0)
        out[r[c]][r[0]] += 1
    return out


def apply_visibility(want_visible, all_layers):
    """want_visible: set of layer ids to show; others (status 1 or 0) hidden."""
    show = sorted(want_visible)
    hide = sorted(l["id"] for l in all_layers
                  if l["id"] not in want_visible and l["status"] != 2)
    for label, ids, fn in (("show", show, "setLayerVisible"),
                           ("hide", hide, "setLayerInvisible")):
        ok = 0
        for i in range(0, len(ids), 40):
            chunk = ids[i:i + 40]
            r = ex("let n=0; for(const id of %s){ try{ await eda.pcb_Layer.%s(id); n++; }"
                   "catch(e){} } return String(n);" % (json.dumps(chunk), fn))
            if r.get("success"):
                ok += int(r["result"])
        print("  %s %d layers -> %d ok" % (label, len(ids), ok))


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--list", action="store_true")
    p.add_argument("--only", help="comma-separated layer ids; hide everything else")
    p.add_argument("--fab-view", action="store_true",
                   help="show only layers that get manufactured")
    p.add_argument("--hide", help="comma-separated layer ids to hide")
    p.add_argument("--show", help="comma-separated layer ids to show")
    p.add_argument("--restore", action="store_true")
    p.add_argument("--state", default=DEFAULT_STATE)
    a = p.parse_args()

    L = layers()

    if a.restore:
        if not os.path.exists(a.state):
            raise SystemExit("no snapshot at %s" % a.state)
        snap = json.load(open(a.state))
        vis = {int(k) for k, v in snap.items() if v == 1}
        print("restoring %d visible layers from %s" % (len(vis), a.state))
        apply_visibility(vis, L)
        return

    if a.list or not (a.only or a.fab_view or a.hide or a.show):
        counts = content_counts()
        print("%-5s %-26s %-18s %-8s %s"
              % ("id", "name", "type", "status", "content"))
        for l in sorted(L, key=lambda x: x["id"]):
            c = counts.get(l["id"], {})
            if l["status"] == 0 and not c:
                continue
            tag = {0: "off", 1: "VISIBLE", 2: "system"}[l["status"]]
            fab = "FAB" if l["id"] in FAB else "   "
            print("%-5s %-26s %-18s %-8s %s  %s"
                  % (l["id"], l["name"][:26], l["type"][:18], tag, fab,
                     ", ".join("%s=%d" % kv for kv in sorted(c.items())) or "-"))
        print()
        onscreen = [l for l in L if l["status"] == 1]
        junk = [l for l in onscreen if l["id"] not in FAB]
        print("visible: %d   of which NOT manufactured: %d"
              % (len(onscreen), len(junk)))
        print("  not manufactured: %s"
              % ", ".join("%s:%s" % (l["id"], l["name"]) for l in junk))
        return

    # snapshot before the first mutation
    if not os.path.exists(a.state):
        json.dump({str(l["id"]): l["status"] for l in L}, open(a.state, "w"))
        print("snapshot -> %s" % a.state)

    cur = {l["id"] for l in L if l["status"] == 1}
    if a.only:
        want = {int(x) for x in a.only.split(",")}
    elif a.fab_view:
        want = set(FAB)
    else:
        want = set(cur)
    if a.show:
        want |= {int(x) for x in a.show.split(",")}
    if a.hide:
        want -= {int(x) for x in a.hide.split(",")}

    names = {l["id"]: l["name"] for l in L}
    print("showing %d layers: %s"
          % (len(want), ", ".join(names.get(i, str(i)) for i in sorted(want))))
    apply_visibility(want, L)
    print("\nrestore with:  python %s --restore" % os.path.basename(__file__))


if __name__ == "__main__":
    sys.exit(main())
