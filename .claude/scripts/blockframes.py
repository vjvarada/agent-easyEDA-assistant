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


GROUP_MARGIN_MM = 2.6     # a master frame sits OUTSIDE its sub-block frames (0.7 mm), never on top of them


def master_frames(frames):
    """Two-level frames (master-blocks-are-two-level): a schematic GROUP is a master block holding its sub-blocks.
    `groups` in .tmp/pcb-blocks.json lists {name, title, blocks}; each master frame is the union of its member
    sub-block frames (the server's, so geometry stays single-sourced) grown by GROUP_MARGIN_MM."""
    try:
        groups = json.loads((TMP / "pcb-blocks.json").read_text(encoding="utf-8")).get("groups") or []
    except (OSError, ValueError):
        return []
    by = {f["name"]: f for f in frames}
    out = []
    for g in groups:
        fs = [by[b]["bbox"] for b in g.get("blocks", []) if b in by]
        if not fs:
            continue
        m = g.get("margin_mm", GROUP_MARGIN_MM)
        out.append({"name": g.get("title") or g["name"], "master": True,
                    "bbox": [min(f[0] for f in fs) - m, min(f[1] for f in fs) - m,
                             max(f[2] for f in fs) + m, max(f[3] for f in fs) + m]})
    return out


TIGHT_MARGIN_MM = 0.25    # outline distance from a member's body/copper extent
TIGHT_CLOSE_MM = 1.5      # closing radius: members closer than ~2x this merge into one outline
TIGHT_FOREIGN_MM = 0.12   # a non-member part is cut out of the outline with this clearance
TIGHT_MASTER_MM = 0.9     # a master outline sits this far outside its sub-block outlines


def tight_shapes(snap, blocks, groups):
    """Frames that contain ONLY their own parts (user, 2026-10-02: "I'm unable to make out the
    different sub-circuit blocks from each other because they're too close").

    A bounding box cannot say membership once blocks interleave -- on stratos2-comms-v2 57 parts
    sat inside two or three box frames at once (the balun runs through the CC1101 block by
    design, the bulk-cap block spans the board). Here a block is the UNION of its members'
    extents (placescore.courtyards at zero margin, + TIGHT_MARGIN_MM), CLOSED (grow then shrink,
    mitred, so the outline stays rectilinear -- still boxes), with every non-member part
    notched out. A master is the same over its sub-blocks' parts, outside their outlines.
    Returns [{name, master, polys: [shapely Polygon]}]; scattered members give several polys."""
    from shapely.geometry import box
    from shapely.ops import unary_union
    import placescore as ps
    cys, _ = ps.courtyards(snap, 0.0)
    rect = {d: box(*v[0]) for d, v in cys.items()}
    MITRE = 2

    def outline(members, grow, close):
        own = [rect[d] for d in members if d in rect]
        if not own:
            return None
        shape = unary_union([r.buffer(grow, join_style=MITRE) for r in own])
        shape = shape.buffer(close, join_style=MITRE).buffer(-close, join_style=MITRE)
        foreign = [r.buffer(TIGHT_FOREIGN_MM, join_style=MITRE) for d, r in rect.items()
                   if d not in members and r.intersects(shape)]
        if foreign:
            shape = shape.difference(unary_union(foreign))
        # drop the slivers a notch can leave between two foreign cut-outs
        shape = shape.buffer(-0.05, join_style=MITRE).buffer(0.05, join_style=MITRE).simplify(0.005)
        polys = list(getattr(shape, "geoms", [shape]))
        # a piece holding no member is a fragment of the closing fill, not part of the block
        return [p for p in polys if not p.is_empty and any(p.intersects(r) for r in own)]

    out, by = [], {}
    for b in blocks:
        polys = outline(set(b["members"]), TIGHT_MARGIN_MM, TIGHT_CLOSE_MM)
        if polys:
            out.append({"name": b["name"], "master": False, "polys": polys})
            by[b["name"]] = set(b["members"])
    for g in groups:
        members = set().union(*[by.get(n, set()) for n in g.get("blocks", [])])
        polys = outline(members, TIGHT_MARGIN_MM + TIGHT_MASTER_MM, TIGHT_CLOSE_MM * 2)
        if polys:
            out.append({"name": g.get("title") or g["name"], "master": True, "polys": polys})
    return out


def rings_of(poly):
    """Every ring of a polygon (exterior + holes) as closed coordinate lists."""
    return [list(poly.exterior.coords)] + [list(i.coords) for i in poly.interiors]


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


def draw_tight(snapshot):
    """--tight: draw tight_shapes() outlines, one label per piece, segments sent in chunks."""
    import placescore as ps
    snap = (json.loads(Path(snapshot).read_text(encoding="utf-8")) if snapshot
            else ps.read_live())
    pb = json.loads((TMP / "pcb-blocks.json").read_text(encoding="utf-8"))
    shapes = tight_shapes(snap, pb.get("blocks") or [], pb.get("groups") or [])
    if not shapes:
        sys.exit("no block frames -- is .tmp/pcb-blocks.json present?")
    lines, strings, want_l, want_s = [], [], 0, 0
    for s in shapes:
        lw = LINE_W * (2.0 if s["master"] else 1.0)
        font = FONT_MM * (1.5 if s["master"] else 1.0)
        segs = [[round(a[0] * MIL, 1), round(a[1] * MIL, 1), round(b[0] * MIL, 1), round(b[1] * MIL, 1)]
                for poly in s["polys"] for ring in rings_of(poly) for a, b in zip(ring, ring[1:])]
        labels = [[round(p.bounds[0] * MIL, 1), round(p.bounds[3] * MIL + 0.4 * MIL, 1)] for p in s["polys"]]
        want_l += len(segs)
        want_s += len(labels)
        for i in range(0, len(segs), 60):
            r = exj(f"""
const ids = [];
for (const s of {json.dumps(segs[i:i + 60])}) {{
  const l = await eda.pcb_PrimitiveLine.create('', {DOC_LAYER}, s[0], s[1], s[2], s[3], {lw:.1f}, false);
  if (l && l.primitiveId) ids.push(l.primitiveId);
}}
return ids;""", timeout=120) or []
            lines += r
        r = exj(f"""
const ids = [];
for (const p of {json.dumps(labels)}) {{
  const t = await eda.pcb_PrimitiveString.create({DOC_LAYER}, p[0], p[1], {json.dumps(s["name"])}, '',
    {font * MIL:.1f}, {0.12 * MIL * (1.5 if s["master"] else 1.0):.1f}, 3, 0, false, 0, false, false);
  if (t && t.primitiveId) ids.push(t.primitiveId);
}}
return ids;""", timeout=60) or []
        strings += r
    TMP.mkdir(exist_ok=True)
    DRAWN.write_text(json.dumps({"lines": lines, "strings": strings}), encoding="utf-8")
    n_m = sum(1 for s in shapes if s["master"])
    print(f"drew {len(shapes)} tight outline(s) ({n_m} master, "
          f"{sum(len(s['polys']) for s in shapes)} pieces): {len(lines)}/{want_l} lines, "
          f"{len(strings)}/{want_s} labels on the DOCUMENT layer (--clear to remove)")
    if len(lines) < want_l or len(strings) < want_s:
        sys.exit("WARNING: some primitives failed to create -- see counts")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--clear", action="store_true")
    p.add_argument("--tight", action="store_true",
                   help="outlines that hug each block's own parts (rectilinear, non-members notched "
                        "out) instead of bounding boxes -- use when blocks interleave")
    p.add_argument("--snapshot", help="placescore snapshot for --tight (default: read the live board)")
    args = p.parse_args()

    preflight()
    # BOARD IDENTITY. .tmp/pcb-blocks.json is shared by every board, so it can be another board's:
    # on 2026-11-28 a stale stratos2-comms-v2 copy (2026-10-02) put 19 comms frames on the compute
    # PCB. Refuse unless most of its member designators exist on the live board.
    if not args.clear:
      try:
          pb = json.loads((TMP / "pcb-blocks.json").read_text(encoding="utf-8"))
          want = {m for b in pb.get("blocks") or [] for m in (b.get("members") or [])}
          live = set(exj("const ids=await eda.pcb_PrimitiveComponent.getAllPrimitiveId(); const o=[];"
                         " for (const id of ids) { const c=await eda.pcb_PrimitiveComponent.get(id);"
                         " if (c && c.designator) o.push(c.designator); } return JSON.stringify(o);",
                         timeout=120) or [])
          hit = len(want & live) / len(want) if want else 0.0
          if want and hit < 0.8:
              sys.exit(f"REFUSED: .tmp/pcb-blocks.json (board {pb.get('board', '?')}) names {len(want)} parts, "
                       f"only {hit:.0%} exist on this PCB -- it belongs to another board. Regenerate it "
                       f"(pcbcompose/pcbfloor) for this board first.")
      except FileNotFoundError:
          pass
    gone = delete_previous()
    if gone:
        print(f"removed {gone} previous frame primitive(s)")
    if args.clear:
        return
    if args.tight:
        return draw_tight(args.snapshot)

    frames = fetch_frames()
    if not frames:
        sys.exit("no block frames -- is .tmp/pcb-blocks.json present and the "
                 "preview server up?")

    masters = master_frames(frames)
    lines, strings = [], []
    for b in frames + masters:
        x0, y0, x1, y1 = (v * MIL for v in b["bbox"])
        lw = LINE_W * (2.0 if b.get("master") else 1.0)
        font = FONT_MM * (1.5 if b.get("master") else 1.0)
        segs = json.dumps([[round(v, 1) for v in s] for s in
                           ((x0, y0, x1, y0), (x1, y0, x1, y1),
                            (x1, y1, x0, y1), (x0, y1, x0, y0))])
        r = exj(f"""
const out = {{lines: [], label: null}};
for (const s of {segs}) {{
  const l = await eda.pcb_PrimitiveLine.create('', {DOC_LAYER},
    s[0], s[1], s[2], s[3], {lw:.1f}, false);
  if (l && l.primitiveId) out.lines.push(l.primitiveId);
}}
const t = await eda.pcb_PrimitiveString.create({DOC_LAYER},
  {x0:.1f}, {y1 + 0.4 * MIL:.1f}, {json.dumps(b["name"])}, '',
  {font * MIL:.1f}, {0.12 * MIL * (1.5 if b.get("master") else 1.0):.1f}, 3, 0, false, 0, false, false);
if (t && t.primitiveId) out.label = t.primitiveId;
return out;""") or {}
        lines += r.get("lines") or []
        if r.get("label"):
            strings.append(r["label"])

    TMP.mkdir(exist_ok=True)
    DRAWN.write_text(json.dumps({"lines": lines, "strings": strings}),
                     encoding="utf-8")
    frames = frames + masters
    print(f"drew {len(frames)} frame(s) ({len(masters)} master): {len(lines)} lines, "
          f"{len(strings)} labels on the DOCUMENT layer "
          f"(re-run after a floorplan; --clear to remove)")
    if len(lines) < 4 * len(frames) or len(strings) < len(frames):
        sys.exit("WARNING: some primitives failed to create -- see counts")


if __name__ == "__main__":
    main()
