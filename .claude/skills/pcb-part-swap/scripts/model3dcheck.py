"""Find components whose 3D model is probably rotated 90 degrees wrong.

    python model3dcheck.py

The 3D view is the cheapest way to catch a bad footprint before paying for
boards, but it is only useful if the models sit straight. On an EAGLE-imported
board EasyEDA attaches models by matching the footprint, and when the imported
footprint uses a different axis convention from the vendor's, the model lands
90 degrees out. Nothing complains, because none of this reaches manufacturing:
the CPL carries only Mid X/Y (computed from pad geometry) and Rotation. This is
a *review* problem, not a fab problem.

The check: EasyEDA's model names encode the body, e.g. `C0402_L1.0-W0.5-H0.5`
or `SMD-4_L2.0-W1.2-H1.3`. L is the body's long axis. Measure the footprint's
pad span in the component's OWN frame and compare which axis is longer. If the
model says wide-and-short while the pads say tall-and-narrow, the model is
turned the wrong way.

This is a HEURISTIC, and it says so in its output. Pads are not the body:
a part whose pads sit inboard of a long body, or a connector with one pad row,
can trip it. Treat a hit as "go look at this one in the 3D view", never as
proof. Square-ish parts (aspect < RATIO) are skipped entirely because their
orientation cannot be inferred this way -- for those the 3D view is the only
judge.
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from edabridge import DOC_PCB, ensure_doc, exj  # noqa: E402

STATE = Path(os.environ.get("PARTSWAP_DIR") or (Path.cwd() / ".partswap"))
MIL = 39.3700787
RATIO = 1.25      # below this the part is too square to judge
DIMS = re.compile(r"L(\d+(?:\.\d+)?)[-_]W(\d+(?:\.\d+)?)", re.I)

SCAN = """
const out = [];
for (const id of await eda.pcb_PrimitiveComponent.getAllPrimitiveId()) {
  const c = await eda.pcb_PrimitiveComponent.get(id);
  if (!c) continue;
  const ps = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id);
  if (!ps || !ps.length) continue;
  let m = undefined;
  try { m = c.getState_Model3D ? c.getState_Model3D() : undefined; } catch (e) {}
  out.push([String(c.designator||''), String((c.footprint||{}).name||''),
            String(c.supplierId||''), m ? String(m.name||'') : '',
            c.x, c.y, c.rotation,
            ps.map(q => [q.x, q.y])]);
}
return JSON.stringify(out);
"""


def unrot(x, y, deg):
    """Board offset -> component-local offset."""
    a = math.radians(-float(deg or 0))
    return x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cfg = STATE / "docs.json"
    if not cfg.exists():
        raise SystemExit(f"no {cfg}; run `partswap.py docs` first")
    d = json.loads(cfg.read_text(encoding="utf-8"))

    ensure_doc(d["pcb"], DOC_PCB, "PCB")
    rows = exj(SCAN, timeout=500)
    if not rows:
        raise SystemExit("degenerate read -- refusing to interpret")

    suspect, skipped, nodims, ok = [], [], [], 0
    for des, fp, lcsc, model, cx, cy, rot, pads in rows:
        m = DIMS.search(model or "")
        if not m:
            nodims.append((des, fp, model))
            continue
        bl, bw = float(m.group(1)), float(m.group(2))
        if bl < bw:
            bl, bw = bw, bl
        local = [unrot(px - cx, py - cy, rot) for px, py in pads]
        dx = (max(p[0] for p in local) - min(p[0] for p in local)) / MIL
        dy = (max(p[1] for p in local) - min(p[1] for p in local)) / MIL

        body_ratio = bl / bw if bw else 1.0
        pad_ratio = (max(dx, dy) / min(dx, dy)) if min(dx, dy) > 0.05 else 999
        if body_ratio < RATIO or pad_ratio < RATIO:
            skipped.append((des, fp, model, dx, dy, bl, bw))
            continue
        # model's long axis is X in its own frame; pads should agree
        if dx >= dy:
            ok += 1
        else:
            suspect.append((des, fp, lcsc, model, dx, dy, bl, bw))

    print("scanned %d components" % len(rows))
    print("  %d consistent, %d SUSPECT, %d too square to judge, "
          "%d model name carries no dimensions"
          % (ok, len(suspect), len(skipped), len(nodims)))

    if suspect:
        print("\n-- probably rotated 90 degrees in the 3D view (%d) --"
              % len(suspect))
        print("   %-8s %-26s %-11s %-30s %s"
              % ("part", "footprint", "lcsc", "model", "pad span vs body"))
        for des, fp, lcsc, model, dx, dy, bl, bw in sorted(suspect):
            print("   %-8s %-26s %-11s %-30s pads %.2fx%.2f mm, body %.1fx%.1f"
                  % (des, fp[:26], lcsc or "-", model[:30], dx, dy, bl, bw))

    if nodims:
        print("\n-- model name has no L/W, cannot judge (%d) --" % len(nodims))
        for des, fp, model in sorted(nodims)[:15]:
            print("   %-8s %-26s %s" % (des, fp[:26], model or "(unnamed)"))
        if len(nodims) > 15:
            print("   ... and %d more" % (len(nodims) - 15))

    print("\nHEURISTIC. Pads are not the body -- confirm each hit in the 3D "
          "view before changing anything. None of this reaches JLCPCB: the "
          "CPL has no 3D field.")


if __name__ == "__main__":
    main()
