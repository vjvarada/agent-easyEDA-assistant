#!/usr/bin/env python3
"""schshot.py -- the LIVE half of the schematic image loop: EasyEDA's own rendering of each block.

schreview renders the PLAN offline (schpreview), which is what the solver intended. This
grabs what EasyEDA actually DREW: for every block frame on the active page it zooms the
canvas to the frame and saves `dmt_EditorControl.getCurrentRenderedAreaImage()` as a PNG,
so the agent (or the owner) can read the real sheet block by block after a redraw. The
owner asked for exactly this on 2026-11-29: "after generating a schematic, take a screenshot
and see what can be made better".

    python .claude/scripts/schshot.py --board stratos2-compute            # active page, all blocks
    python .claude/scripts/schshot.py --board stratos2-compute --only power_prot
    python .claude/scripts/schshot.py --board stratos2-compute --page power

Frames come from the board's ir.json (the same bboxes schgen drew), so a block crop is the
block, not a guess. The view is restored to zoom-to-all at the end. READ-ONLY: nothing on the
sheet changes. BETA API: if the blob comes back empty, say so -- never report a blank crop as
a clean block.
"""
from __future__ import annotations

import argparse
import base64
import json
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from edabridge import ex  # noqa: E402

REPO = HERE.parent.parent


def grab(left, right, top, bottom) -> bytes | None:
    code = (
        f"await eda.dmt_EditorControl.zoomToRegion({left}, {right}, {top}, {bottom});"
        "await new Promise(r => setTimeout(r, 900));"
        "const b = await eda.dmt_EditorControl.getCurrentRenderedAreaImage();"
        "if (!b) return '';"
        "const u = new Uint8Array(await b.arrayBuffer()); let s = '';"
        "for (let i = 0; i < u.length; i += 0x8000) s += String.fromCharCode.apply(null, u.subarray(i, i + 0x8000));"
        "return btoa(s);")
    out = ex(code, timeout=60)
    return base64.b64decode(out) if out else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--board", required=True)
    ap.add_argument("--only", default="", help="substring filter on block name")
    ap.add_argument("--page", default="", help="plan page key (default: every frame on the active page)")
    ap.add_argument("--pad", type=float, default=40.0)
    a = ap.parse_args()
    ir = json.loads((REPO / "boards" / a.board / "ir.json").read_text(encoding="utf-8"))
    frames = ir.get("frames") or []
    if a.page:
        frames = [f for f in frames if f.get("page") == a.page]
    if a.only:
        frames = [f for f in frames if a.only.lower() in f["name"].lower()]
    out = REPO / ".tmp" / "schshot" / a.board
    out.mkdir(parents=True, exist_ok=True)
    n_ok = n_empty = 0
    for f in frames:
        x0, y0, x1, y1 = f["bbox"]
        png = grab(x0 - a.pad, x1 + a.pad, y1 + a.pad, y0 - a.pad)
        if not png:
            print(f"  EMPTY  {f['name']}: no image returned (BETA API) -- not a clean block")
            n_empty += 1
            continue
        path = out / f"{f.get('page', 'p')}-{f['name']}.png"
        path.write_bytes(png)
        print(f"  {len(png) // 1024:>5} KB  {path}")
        n_ok += 1
        time.sleep(0.2)
    ex("await eda.dmt_EditorControl.zoomToAllPrimitives(); return true;", timeout=30)
    print(f"{n_ok} block image(s), {n_empty} empty -> {out}")
    return 1 if n_empty else 0


if __name__ == "__main__":
    raise SystemExit(main())
