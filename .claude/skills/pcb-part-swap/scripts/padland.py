"""Re-anchor a replaced footprint onto the pad positions it had before.

`stdswap` places the new footprint at the OLD component's x/y/rotation. That is
right only while the vendor uses the same origin and axis convention as the
footprint being replaced. It often doesn't:

  M1 (WSD3066DN33) -- the EAGLE footprint ran its pads vertically about the
  package centre; the official DFN-8 runs them horizontally about an origin
  offset 31 mil from centre, because it merges four drain fingers and the
  exposed pad into one land whose centroid is nowhere near the die centre.
  Reusing the old placement put every pad 24-33 mil out AND 90 degrees round.

A component's x/y/rotation are safe to write -- unlike pad primitives, which
detach when written. So solve for the (rotation, origin) that lands the new
pads on the old ones and apply that.

  python padland.py M1                 # report
  python padland.py M1 --apply
  python padland.py M1 --ref copper_M1.json

The reference file is anything holding the pre-swap pad positions: the
`copper_<DES>.json` written before the swap, or `board_snapshot.json`.
"""
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from edabridge import (  # noqa: E402
    DOC_PCB, ensure_doc, exj, project_docs, state_dir,
)

STATE = state_dir()
ROTS = (0, 90, 180, 270)


def rot(x, y, d):
    """Rotate a component-local offset. Verified against a placed rot=180
    part, whose pads read as the negation of their rot=0 offsets."""
    for _ in range((d // 90) % 4):
        x, y = -y, x
    return x, y


def load_ref(des, name):
    """Pre-swap pad positions as [[num, net, x, y], ...] in board coords."""
    p = STATE / (name or ("copper_%s.json" % des))
    if not p.exists():
        raise SystemExit("no reference file %s -- capture pad positions "
                         "BEFORE swapping" % p)
    d = json.loads(p.read_text(encoding="utf-8"))
    if "pads" in d:                                   # copper_<DES>.json
        return d["pads"]
    for c in d.get("pcb", []):                        # board_snapshot.json
        if c.get("des") == des:
            return c["pads"]
    raise SystemExit("%s holds no pads for %s" % (p.name, des))


LIVE = """
const want = %s;
const ids = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
for (const id of ids) {
  const c = await eda.pcb_PrimitiveComponent.get(id);
  if (!c || c.designator !== want) continue;
  const ps = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id);
  return JSON.stringify({id:id, x:c.x, y:c.y, rot:c.rotation,
    fp:(c.footprint||{}).name||'',
    pads:(ps||[]).map(p=>[String(p.padNumber), p.net||'',
                          Math.round(p.x*1000)/1000,
                          Math.round(p.y*1000)/1000])});
}
return JSON.stringify(null);
"""


def solve(live, ref):
    """(delta_rotation, new_x, new_y, worst, residuals) landing live on ref.

    Scored NEW -> OLD: every new pad should sit on old copper. The reverse is
    meaningless when the new footprint merges pads -- four old drain fingers
    collapse onto one land, so most of them are necessarily far from its
    centre however well the copper lines up.

    LIMIT: this searches by anchoring one pad EXACTLY onto an old pad. That is
    right when an exact landing exists (M1 solved to 0.000 mil) and wrong when
    the two land patterns have different pitch -- putting one pad dead on a
    target then throws the opposite pad off by twice the pitch error. On the
    CAN choke (Murata 1.702 mm columns vs the EAGLE import's 1.900 mm) it
    returned 7.80 mil where 3.90 was achievable.

    When the pitch differs and the rotation is already known good, do not use
    this. Match each pad to ITS OWN net's old copper and take the mean
    displacement -- with rotation fixed, that least-squares translation IS the
    optimum, and it recovered the full 3.90 mil. Match by net, never by
    nearest pad: nearest-pad scoring will happily rate a swapped pair as a
    perfect fit.
    """
    ox, oy = live["x"], live["y"]
    local = [(p[0], p[2] - ox, p[3] - oy) for p in live["pads"]]
    targets = [(p[2], p[3]) for p in ref]
    best = None
    for d in ROTS:
        turned = [(n, ) + rot(lx, ly, d) for n, lx, ly in local]
        for _, tx, ty in turned:                  # candidate anchors
            for qx, qy in targets:
                nx, ny = qx - tx, qy - ty
                res = {n: min(math.hypot(nx + px - qx2, ny + py - qy2)
                              for qx2, qy2 in targets)
                       for n, px, py in turned}
                score = sum(v * v for v in res.values())
                if best is None or score < best[0]:
                    best = (score, d, nx, ny, max(res.values()), res)
    return best[1:]


def main():
    des = next((a for a in sys.argv[1:] if not a.startswith("-")), None)
    if not des:
        raise SystemExit(__doc__)
    apply = "--apply" in sys.argv
    refname = None
    if "--ref" in sys.argv:
        refname = sys.argv[sys.argv.index("--ref") + 1]

    D = project_docs()
    ensure_doc(D["pcb"], DOC_PCB, "PCB")
    ref = load_ref(des, refname)
    live = exj(LIVE % json.dumps(des), timeout=250)
    if not live or not live["pads"]:
        raise SystemExit("no PCB component %s, or it read back with no pads "
                         "-- that is a read failure, not a result" % des)

    print("%s  %s  %d pads at (%.2f, %.2f) rot %s"
          % (des, live["fp"], len(live["pads"]), live["x"], live["y"],
             live["rot"]))
    print("reference: %d pads recorded before the swap" % len(ref))

    d, nx, ny, worst, res = solve(live, ref)
    newrot = (live["rot"] + d) % 360
    moved = (abs(nx - live["x"]) > 0.01 or abs(ny - live["y"]) > 0.01 or d)

    print("\nbest landing: rotate %+d deg -> rot %d, origin (%.2f, %.2f)"
          % (d, newrot, nx, ny))
    print("worst pad off its old position: %.3f mil (%.4f mm)"
          % (worst, worst / 39.3700787))
    for n in sorted(res, key=lambda s: -res[s])[:8]:
        print("    pad %-5s %7.3f mil" % (n, res[n]))

    if not moved:
        print("\nalready seated correctly -- nothing to do")
        return
    if not apply:
        print("\nREPORT ONLY -- pass --apply to move it")
        return

    r = exj("""
    const g = await eda.pcb_PrimitiveComponent.modify(%s,
        {x:%r, y:%r, rotation:%d});
    if (!g) return JSON.stringify({err:'modify returned nothing'});
    const ps = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(%s);
    return JSON.stringify({x:g.x, y:g.y, rot:g.rotation,
      pads:(ps||[]).map(p=>[String(p.padNumber),
        Math.round(p.x*1000)/1000, Math.round(p.y*1000)/1000])});
    """ % (json.dumps(live["id"]), nx, ny, newrot, json.dumps(live["id"])),
             timeout=250)
    if r.get("err"):
        raise SystemExit("move failed: %s" % r["err"])

    # Verify against the reference rather than trusting the solver's arithmetic.
    targets = [(p[2], p[3]) for p in ref]
    off = {n: min(math.hypot(x - qx, y - qy) for qx, qy in targets)
           for n, x, y in r["pads"]}
    print("\nmoved to (%.2f, %.2f) rot %s" % (r["x"], r["y"], r["rot"]))
    print("MEASURED after the move -- worst pad %.3f mil from its old position"
          % max(off.values()))
    for n in sorted(off, key=lambda s: -off[s]):
        print("    pad %-5s %7.3f mil" % (n, off[n]))
    if max(off.values()) > 2.0:
        raise SystemExit("\n!! pads are still more than 2 mil out -- do NOT "
                         "trust this placement")
    print("\nNothing is saved. Ctrl+S to keep.")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
