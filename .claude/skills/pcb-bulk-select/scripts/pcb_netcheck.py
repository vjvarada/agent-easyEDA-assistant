"""Snapshot and diff every pad->net binding on the PCB.

Run this BEFORE and AFTER any footprint swap, library re-link or component
replacement. A footprint swap silently drops nets whenever the new footprint's
pad NUMBERS differ from the old one's (thermal pads are the usual casualty --
"57" vs "EP" vs "PAD57"), and nothing in the UI warns you.

  python pcb_netcheck.py --save before.json
  ...do the swap in the UI...
  python pcb_netcheck.py --diff before.json

Netless pads are also skipped by clearance DRC, so a dropped net hides a real
short instead of reporting it.
"""
import argparse
import json
import sys
import urllib.request

BRIDGE = "http://localhost:49620/execute"

READ = """
const ids=await eda.pcb_PrimitiveComponent.getAllPrimitiveId(); const out={};
for(const id of ids){
  const c=await eda.pcb_PrimitiveComponent.get(id); if(!c) continue;
  const key=(c.designator||id);
  out[key]={fp:c.footprint?c.footprint.name:null, x:c.x, y:c.y, rot:c.rotation,
            layer:c.layer, lcsc:c.supplierId||null,
            pads:(c.pads||[]).map(p=>[p.padNumber,p.net||""])};
}
return JSON.stringify(out);
"""


def ex(code, timeout=300):
    req = urllib.request.Request(
        BRIDGE, data=json.dumps({"code": code}).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception as e:
        return {"success": False, "error": str(e)[:200]}


def snapshot():
    d = ex(READ)
    if not d.get("success"):
        raise SystemExit("read failed: %s" % d.get("error"))
    return json.loads(d["result"])


def summarise(s):
    pads = sum(len(v["pads"]) for v in s.values())
    conn = sum(1 for v in s.values() for _, n in v["pads"] if n)
    return len(s), pads, conn


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--save", metavar="FILE")
    p.add_argument("--diff", metavar="FILE")
    p.add_argument("--only", help="comma-separated designators to report on")
    a = p.parse_args()

    cur = snapshot()
    n, pads, conn = summarise(cur)
    print("components %d   pads %d   connected %d   netless %d"
          % (n, pads, conn, pads - conn))

    if a.save:
        json.dump(cur, open(a.save, "w"), indent=1)
        print("saved -> %s" % a.save)
        return

    if not a.diff:
        raise SystemExit("nothing to do: pass --save FILE or --diff FILE")

    old = json.load(open(a.diff))
    on, opads, oconn = summarise(old)
    print("baseline   %d   pads %d   connected %d" % (on, opads, oconn))
    print()

    only = set(a.only.split(",")) if a.only else None
    problems = 0

    for des in sorted(set(old) | set(cur)):
        if only and des not in only:
            continue
        o, c = old.get(des), cur.get(des)
        if o and not c:
            print("REMOVED  %s (%s)" % (des, o["fp"]))
            problems += 1
            continue
        if c and not o:
            print("ADDED    %s (%s)" % (des, c["fp"]))
            problems += 1
            continue

        om = dict(o["pads"])
        cm = dict(c["pads"])
        notes = []
        if o["fp"] != c["fp"]:
            notes.append("footprint %s -> %s" % (o["fp"], c["fp"]))
        if (round(o["x"], 2), round(o["y"], 2)) != (round(c["x"], 2), round(c["y"], 2)):
            notes.append("moved (%.2f,%.2f) -> (%.2f,%.2f)"
                         % (o["x"], o["y"], c["x"], c["y"]))
        if o["rot"] != c["rot"]:
            notes.append("rotation %s -> %s" % (o["rot"], c["rot"]))

        gone = [k for k in om if k not in cm]
        new = [k for k in cm if k not in om]
        lost = [(k, om[k]) for k in om if k in cm and om[k] and not cm[k]]
        chg = [(k, om[k], cm[k]) for k in om
               if k in cm and om[k] and cm[k] and om[k] != cm[k]]

        if not (notes or gone or new or lost or chg):
            continue
        print("%s  (%s)" % (des, c["fp"]))
        for t in notes:
            print("    %s" % t)
        if gone:
            print("    !! pad numbers GONE   : %s" % ", ".join(map(str, gone)))
        if new:
            print("    ?  pad numbers NEW    : %s" % ", ".join(map(str, new)))
        if lost:
            problems += len(lost)
            print("    !! LOST NET on %d pad(s):" % len(lost))
            for k, netname in lost:
                print("         pad %-6s was %s  -> now netless" % (k, netname))
        if chg:
            problems += len(chg)
            print("    !! NET CHANGED on %d pad(s):" % len(chg))
            for k, a_, b_ in chg:
                print("         pad %-6s %s -> %s" % (k, a_, b_))
        if gone and not lost:
            print("    (pads renamed but no net lost)")
        print()

    print("=" * 60)
    if problems:
        print("PROBLEMS: %d  -- do not fabricate until resolved" % problems)
    else:
        print("no net-level regressions")


if __name__ == "__main__":
    sys.exit(main())
