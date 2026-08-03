"""Measure each component's pick-and-place rotation error against JLCPCB's
canonical orientation.

    python rotcheck.py                 # every BOM part with an LCSC code
    python rotcheck.py U2 D1 C33 ...   # just these

Why this exists: the CPL exports `Rotation` = the component's raw placement
rotation, and JLCPCB applies it to THEIR canonical 0deg for the package (the
EasyEDA-native footprint, since EasyEDA is JLC's own tool). An EAGLE-imported
footprint is often drawn at a different 0deg, so the exported number is wrong
for JLC even though the board is right -> parts placed rotated/flipped. The 3D
model rotation is cosmetic and never reaches the CPL, so fixing it cannot help.

The measurement: read the board footprint's pads in the component's own frame
(un-rotated by its placement), read the LCSC-native footprint's pads by
briefly placing the device at 0deg, and find the rotation r in {0,90,180,270}
that maps native onto the board layout. That r is exactly the correction to
ADD to the exported rotation for JLC. A part whose pads are symmetric under a
rotation (a 2-pad resistor, a square QFN with no keyed corner detectable from
pads alone) is reported as ambiguous -- for a non-polar passive the rotation
does not affect assembly; for a keyed part the pads cannot decide it and a
human must look.
"""
from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from edabridge import DOC_PCB, ensure_doc, exj  # noqa: E402

STATE = Path(os.environ.get("PARTSWAP_DIR") or (Path.cwd() / ".partswap"))
PARK = (-40000, 40000)
ROTS = (0, 90, 180, 270)


def unrot(x, y, deg):
    a = math.radians(-float(deg or 0))
    return x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)


def rot(x, y, deg):
    a = math.radians(float(deg))
    return x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)


def sym_rots(native_local, tol=2.0):
    """Rotations under which the pad POSITION set maps onto itself (ignoring
    pad numbers). A 2-pad resistor is invariant under 180deg, so rotating it
    180deg moves no copper and is harmless whatever the pad numbering says."""
    pts = list(native_local.values())
    out = set()
    for r in ROTS:
        turned = [rot(x, y, r) for x, y in pts]
        ok = all(any(math.hypot(tx - px, ty - py) < tol for px, py in pts)
                 for tx, ty in turned)
        if ok:
            out.add(r)
    return out


def best_rot(board_local, native_local):
    """(effective_r, rms, harmless) mapping native onto board.

    effective_r is the rotation matched BY PAD NUMBER (orientation-aware, so a
    polarized 2-pad diode is decided correctly). `harmless` is true when that
    rotation is a geometric symmetry of the pad set -- i.e. it does not move
    any copper, so it cannot cause a real assembly flip (non-polar passives).
    """
    common = [n for n in board_local if n in native_local]
    if not common:
        return None, None, False
    scores = []
    for r in ROTS:
        s = sum((rot(*native_local[n], r)[0] - board_local[n][0]) ** 2 +
                (rot(*native_local[n], r)[1] - board_local[n][1]) ** 2
                for n in common)
        scores.append((s, r))
    scores.sort()
    best_s, best_r = scores[0]
    rms = math.sqrt(best_s / len(common))
    harmless = best_r in sym_rots(native_local)
    return best_r, rms, harmless


def docs():
    cfg = STATE / "docs.json"
    if not cfg.exists():
        raise SystemExit(f"no {cfg}; run `partswap.py docs` first")
    return json.loads(cfg.read_text(encoding="utf-8"))


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    want = sys.argv[1:]
    d = docs()
    ensure_doc(d["pcb"], DOC_PCB, "PCB")

    board = exj("""
    const want = %s, out = [];
    for (const id of await eda.pcb_PrimitiveComponent.getAllPrimitiveId()) {
      const c = await eda.pcb_PrimitiveComponent.get(id);
      if (!c) continue;
      if (want.length && want.indexOf(String(c.designator||'')) < 0) continue;
      if (c.addIntoBom === false && !want.length) continue;
      if (!c.supplierId && !want.length) continue;
      const ps = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id);
      out.push([String(c.designator||''), String(c.supplierId||''),
                c.x, c.y, c.rotation,
                (ps||[]).map(q => [String(q.padNumber), q.x, q.y])]);
    }
    return JSON.stringify(out);
    """ % json.dumps(want), timeout=500)

    # native pad layouts, one device create/read/delete per distinct code.
    # Batch of 2 keeps each call well under the 30s bridge timeout -- a batch
    # of 6 overran it and silently returned null natives (missed real errors).
    codes = sorted({b[1] for b in board if b[1]})
    native = {}
    NATIVE = """
        const codes = %s, PX = %d, PY = %d, out = {};
        for (const code of codes) {
          let dev = null;
          try { const ds = await eda.lib_Device.getByLcscIds([code]);
                dev = ds && ds[0]; } catch (e) {}
          if (!dev) { out[code] = null; continue; }
          let c = null;
          try { c = await eda.pcb_PrimitiveComponent.create(
                  {libraryUuid: dev.libraryUuid, uuid: dev.uuid}, 1, PX, PY,
                  0, false); } catch (e) {}
          if (!c) { out[code] = null; continue; }
          const ps = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(
                       c.primitiveId);
          out[code] = (ps||[]).map(q => [String(q.padNumber), q.x-PX, q.y-PY]);
          await eda.pcb_PrimitiveComponent.delete(c.primitiveId);
        }
        return JSON.stringify(out);
    """

    def read_natives(cs, size):
        for i in range(0, len(cs), size):
            chunk = cs[i:i + size]
            r = exj(NATIVE % (json.dumps(chunk), PARK[0], PARK[1]), timeout=300)
            native.update(r)

    read_natives(codes, 2)
    # a null is a failed create, not "no footprint" -- retry those once, alone
    retry = [c for c in codes if not native.get(c)]
    if retry:
        print("retrying %d native read(s) individually..." % len(retry),
              file=sys.stderr)
        read_natives(retry, 1)

    print("%-8s %-10s %-5s %-9s %-7s %-6s %s"
          % ("part", "lcsc", "place", "correct+", "rms", "npads", "verdict"))
    print("-" * 74)
    rows = []
    for des, lcsc, cx, cy, prot, pads in sorted(board):
        nat = native.get(lcsc)
        if not nat:
            print("%-8s %-10s %-5s  no native footprint" % (des, lcsc or "-", prot))
            continue
        bl = {n: unrot(x - cx, y - cy, prot) for n, x, y in pads}
        nl = {n: (x, y) for n, x, y in nat}
        r, rms, harmless = best_rot(bl, nl)
        if r is None:
            print("%-8s %-10s %-5s  pad numbers do not match" % (des, lcsc, prot))
            continue
        real = (r != 0) and not harmless
        if harmless and r != 0:
            verdict = "symmetric %ddeg - harmless (non-polar)" % r
        elif r == 0:
            verdict = "OK (matches JLC)"
        else:
            verdict = "*** off %d deg -> export should be %d ***" % (
                r, (float(prot) + r) % 360)
        rows.append((des, lcsc, r, real, rms, prot))
        print("%-8s %-10s %-5s %-9s %-7.2f %-6d %s"
              % (des, lcsc, int(prot) if str(prot).lstrip('-').isdigit()
                 else prot, "+%d" % r, rms, len(bl), verdict))

    bad = [x for x in rows if x[3]]
    print("\n%d part(s) with a real (non-symmetric) rotation error" % len(bad))
    for des, lcsc, r, real, rms, prot in bad:
        print("   %-8s %-10s export %s -> %s"
              % (des, lcsc, prot, int((float(prot) + r) % 360)))


if __name__ == "__main__":
    main()
