#!/usr/bin/env python3
"""blockframes.py -- draw the subsystem block frames INSIDE EasyEDA.

The preview panel already shows each block as an amber dashed box; this
mirrors the same frames onto the PCB document itself (DOCUMENT layer, 13) so
the human sees block identity while hand-placing in the app. Rectangles +
name labels, all tagged in .tmp/pcb-frames-drawn.json so a re-run deletes the
previous set before drawing the current one -- run it after every floorplan.

Frame GEOMETRY comes from the preview server's /api/raw (the single
implementation that unions live member outlines), so the app, the panel and
the scorer can never disagree about where a block is.

    python blockframes.py           # redraw frames from the live board
    python blockframes.py --clear   # remove them
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from edabridge import exj, preflight  # noqa: E402

TMP = HERE.parent.parent / ".tmp"
DRAWN = TMP / "pcb-frames-drawn.json"
DOC_LAYER = 13            # EPCB_LayerId.DOCUMENT
MIL = 1 / 0.0254
LINE_W = 0.15 * MIL       # mm -> mil
FONT_MM = 1.4


def fetch_frames():
    with urllib.request.urlopen(
            "http://localhost:3737/api/raw?refresh=1", timeout=180) as r:
        body = json.load(r)
    # /api/raw wraps the RawPcb as {cachedAt, raw}
    return (body.get("raw") or {}).get("blocks") or []


def delete_previous():
    """Clear the WHOLE document layer, not just tracked ids: a run that
    crashes between drawing and saving its id file leaves orphans that
    id-tracked deletion can never reclaim (found as 627 ghost lines after
    one early crash + several redraws). Frames are the only thing this
    toolchain draws on layer 13, so a layer-wide clear is safe."""
    r = exj(f"""
const l = await eda.pcb_PrimitiveLine.getAllPrimitiveId(undefined, {DOC_LAYER});
if (l && l.length) await eda.pcb_PrimitiveLine.delete(l);
const t = await eda.pcb_PrimitiveString.getAll();
const s = (t || []).filter(x => x && ((x.layer ?? x.layerId) === {DOC_LAYER}))
                   .map(x => x.primitiveId);
if (s.length) await eda.pcb_PrimitiveString.delete(s);
return (l || []).length + s.length;""", timeout=120) or 0
    if DRAWN.exists():
        DRAWN.unlink()
    return r


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--clear", action="store_true")
    args = p.parse_args()

    preflight()
    gone = delete_previous()
    if gone:
        print(f"removed {gone} previous frame primitive(s)")
    if args.clear:
        return

    frames = fetch_frames()
    if not frames:
        sys.exit("no block frames -- is .tmp/pcb-blocks.json present and the "
                 "preview server up?")

    lines, strings = [], []
    for b in frames:
        x0, y0, x1, y1 = (v * MIL for v in b["bbox"])
        segs = json.dumps([[round(v, 1) for v in s] for s in
                           ((x0, y0, x1, y0), (x1, y0, x1, y1),
                            (x1, y1, x0, y1), (x0, y1, x0, y0))])
        r = exj(f"""
const out = {{lines: [], label: null}};
for (const s of {segs}) {{
  const l = await eda.pcb_PrimitiveLine.create('', {DOC_LAYER},
    s[0], s[1], s[2], s[3], {LINE_W:.1f}, false);
  if (l && l.primitiveId) out.lines.push(l.primitiveId);
}}
const t = await eda.pcb_PrimitiveString.create({DOC_LAYER},
  {x0:.1f}, {y1 + 0.4 * MIL:.1f}, {json.dumps(b["name"])}, '',
  {FONT_MM * MIL:.1f}, {0.12 * MIL:.1f}, 3, 0, false, 0, false, false);
if (t && t.primitiveId) out.label = t.primitiveId;
return out;""") or {}
        lines += r.get("lines") or []
        if r.get("label"):
            strings.append(r["label"])

    TMP.mkdir(exist_ok=True)
    DRAWN.write_text(json.dumps({"lines": lines, "strings": strings}),
                     encoding="utf-8")
    print(f"drew {len(frames)} frame(s): {len(lines)} lines, "
          f"{len(strings)} labels on the DOCUMENT layer "
          f"(re-run after a floorplan; --clear to remove)")
    if len(lines) < 4 * len(frames) or len(strings) < len(frames):
        sys.exit("WARNING: some primitives failed to create -- see counts")


if __name__ == "__main__":
    main()
