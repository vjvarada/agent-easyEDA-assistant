#!/usr/bin/env python3
"""model3d_k.py -- where each footprint's 3D model ACTUALLY sits, measured with kicad-cli, and the
`(offset ...)` that puts it back on its pads.

    python model3d_k.py --board <b>                     # audit: one row per footprint, delta in mm
    python model3d_k.py --board <b> --fix --apply       # snap the strays onto their courtyard, lib + board
    python model3d_k.py --board <b> --only C0603,R0805  # just these footprints
    python model3d_k.py --board <b> --convention        # re-fit the offset sign convention (E11)

Why measure: JLC2KiCadLib writes `(offset (xyz ...))` from the EasyEDA library's 3D placement, which is
relative to the EasyEDA canvas -- not to the footprint. On Stratos 2 that put the SOT-23 bodies 1.2 m
from their pads and an 0805's body beside its own pads. A STEP file cannot be trusted to say where its
body is either (control points overshoot the solid), so the oracle is a RENDER: the same test board
rendered twice, once with the `(model ...)` node and once without, and the pixels that differ are the
model's silhouette. The board outline (known mm, alpha != 0 against a transparent background) gives the
mm-per-pixel scale, so the silhouette's centre lands in footprint-local mm and is compared with the
courtyard centre.

The courtyard is only a valid reference when it DESCRIBES the body: it is the pads plus a clearance
ring, so for a part whose body sits off its pads (a microSD socket, an edge connector) it is neither
the right size nor the right centre, and centring the model on it moves a correct body away from its
pads. `--fix` refuses to move those (the size disagreement is the tell, REF_TOL_MM) and names them;
look at the part -- the silk or F.Fab is usually the real body outline there -- and use `--set`.
Two more things the silhouette is not: it includes everything in the STEP, so a through-hole housing's
pin tails drag its measured centre off the housing centre; and it cannot see rotation on a body that
is roughly symmetric. Both are why a render, not a number, ends the argument.

Convention (E11, fitted by this script's --convention and verified on the board): the model is placed at
`(offset.x, -offset.y, offset.z)` in the footprint's frame -- the 3D frame is Y-UP while the board file
is Y-DOWN -- so the offset that centres a body-centred STEP on a courtyard centred at (cx, cy) is
(cx, -cy). `(rotate ...)` spins the model about its own origin and does not move a centred body.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadboard as kb  # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TMP = ROOT / ".tmp"
KICAD_CLI = str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/KiCad/10.0/bin/kicad-cli.exe")
ROOT_TMP = Path(__file__).resolve().parents[2] / ".tmp"
PX = 900
PAD_MM = 6.0          # board margin round the part, so an off-centre model is still in frame
TOL_MM = 0.35         # a body this far from its courtyard centre is worth fixing
REF_TOL_MM = 1.5      # a courtyard whose SIZE misses the body by this much is not that body's outline
Z_TOL_MM = 0.12       # ... and this far off the board surface it does not sit on the board


def render(pcb: Path, png: Path, prj: Path, side: str = "top", px: int = PX) -> None:
    cmd = [KICAD_CLI, "pcb", "render", "--side", side, "--quality", "basic", "--background", "transparent",
           "--width", str(px), "--height", str(px), "--zoom", "1", "-D", f"KIPRJMOD={prj.resolve()}",
           "-o", str(png), str(pcb)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if p.returncode != 0 or not png.exists():
        raise RuntimeError(f"render failed: {p.stdout[-300:]} {p.stderr[-300:]}")


def shapes_extent(fp: list, layer: str) -> tuple[float, float, float, float] | None:
    xs, ys = [], []
    for sh in kd.Footprint(root=fp).layer_shapes(layer):
        for t in ("start", "end", "center", "mid"):
            a = kd.first(sh, t)
            if a is not None:
                xs.append(float(a[1])); ys.append(float(a[2]))
        pts = kd.first(sh, "pts")
        if pts is not None:
            for xy in kd.all_(pts, "xy"):
                v = kd.atoms(xy); xs.append(float(v[0])); ys.append(float(v[1]))
    return (min(xs), min(ys), max(xs), max(ys)) if xs else None


def body_box(fp: list) -> tuple[float, float, float, float]:
    """The footprint's own body extent in local mm: courtyard if drawn, else the pad extent."""
    e = shapes_extent(fp, "F.CrtYd") or shapes_extent(fp, "B.CrtYd")
    if e:
        return e
    pads = kd.Footprint(root=fp).pads()
    xs = [q["x"] for q in pads] or [0.0]
    ys = [q["y"] for q in pads] or [0.0]
    return (min(xs), min(ys), max(xs), max(ys))


def test_board(board_root: list, fp: list, half: float) -> list:
    """A copy of the board holding one footprint at the origin inside a square outline of side 2*half."""
    root = [n for n in board_root if not (isinstance(n, list) and kd.tag(n) in
                                          ("footprint", "segment", "arc", "via", "zone", "gr_line", "gr_arc",
                                           "gr_rect", "gr_circle", "gr_poly", "gr_text", "gr_curve", "group"))]
    cx = cy = 100.0
    ring = [(cx - half, cy - half), (cx + half, cy - half), (cx + half, cy + half), (cx - half, cy + half)]
    for a, b in zip(ring, ring[1:] + ring[:1]):
        root.append(kd.S("gr_line", kd.S("start", a[0], a[1]), kd.S("end", b[0], b[1]),
                         kd.S("stroke", kd.S("width", 0.1), kd.S("type", kd.Sym("solid"))),
                         kd.S("layer", "Edge.Cuts"), kd.S("uuid", kd.new_uuid())))
    f2 = kd.deepcopy(fp)
    kd.set_at(f2, cx, cy, 0)
    root.append(f2)
    return root


def silhouette(a_png: Path, b_png: Path, min_area_px: float, grow_px: float = 10.0):
    """(model silhouette bbox px, board silhouette bbox px, area px) -- the model is what differs.

    Two traps, both met on Stratos 2: (1) a DARK body on a dark board differs only round its edge, so the
    mask is hole-filled before it is measured -- eroding it instead erased the IMU's body and called a
    correctly placed model missing; (2) a model parked far off the canvas still changes the render by a
    few hundred pixels (the silk under the reference text is lit differently), so a component has to be
    BIG to count -- the smallest real body here is ~1900 px, the ghosts ~270."""
    import numpy as np
    from PIL import Image
    from scipy import ndimage
    A = np.asarray(Image.open(a_png).convert("RGBA"), dtype=np.int16)
    B = np.asarray(Image.open(b_png).convert("RGBA"), dtype=np.int16)
    alpha = np.asarray(Image.open(b_png).convert("RGBA"))[:, :, 3] > 8
    ys, xs = np.where(alpha)
    board = (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1) if len(xs) else None
    mask = np.abs(A - B).max(axis=2) > 24
    # cluster: a low-profile black body on a dark board differs only where it COVERS a pad, so its
    # silhouette arrives as a dozen pad-shaped fragments (the IMU). Dilating before labelling merges
    # the fragments of one body without merging in a ghost on the other side of the part.
    grown = ndimage.binary_dilation(mask, structure=np.ones((3, 3)), iterations=max(1, int(round(0.2 * grow_px))))
    lab, n = ndimage.label(grown)
    if n == 0:
        return None, board, 0.0, mask
    areas = ndimage.sum(mask, lab, range(1, n + 1))
    keep = [k + 1 for k, ar in enumerate(areas) if ar >= min_area_px]
    if not keep:
        return None, board, float(areas.max()), mask
    sel = np.isin(lab, keep) & mask
    ys, xs = np.where(sel)
    return (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1), board, float(sel.sum()), sel


def measure(board: str, refs: list[str] | None, only: list[str] | None, work: Path, verbose: bool = True,
            zcheck: bool = False) -> list[dict]:
    p = kb.paths(board)
    pcb = kd.Pcb(p["pcb"])
    prj = p["dir"]
    seen: dict[str, list] = {}
    for fp in pcb.footprints():
        ref = kd.prop(fp, "Reference") or "?"
        if refs and ref not in refs:
            continue
        lib = str(fp[1])
        if only and not any(o in lib for o in only):
            continue
        seen.setdefault(lib, []).append(ref)
    work.mkdir(parents=True, exist_ok=True)
    rows = []
    for i, (lib, users) in enumerate(sorted(seen.items())):
        fp = next(f for f in pcb.footprints() if str(f[1]) == lib)
        models = kd.all_(fp, "model")
        x0, y0, x1, y1 = body_box(fp)
        bcx, bcy = (x0 + x1) / 2, (y0 + y1) / 2
        row = {"lib": lib, "users": users, "n": len(users), "body": (x0, y0, x1, y1), "body_c": (bcx, bcy),
               "offset": None, "found": False, "dx": None, "dy": None}
        if not models:
            row["note"] = "no 3D model"
            rows.append(row)
            continue
        off = kd.first(models[0], "offset")
        oxyz = [float(v) for v in kd.atoms(kd.first(off, "xyz"))] if off is not None else [0.0, 0.0, 0.0]
        row["offset"] = oxyz
        half = max(x1 - x0, y1 - y0) / 2 + PAD_MM + max(abs(oxyz[0]), abs(oxyz[1]))
        if half > 60:            # a model flung off the canvas: frame the footprint, report it missing
            half = max(x1 - x0, y1 - y0) / 2 + PAD_MM
        name = lib.replace(":", "_").replace("/", "_")
        rootA = test_board(pcb.root, fp, half)
        pa = work / f"{name}-a.kicad_pcb"; kd.save(pa, rootA)
        f2 = next(f for f in rootA if isinstance(f, list) and kd.tag(f) == "footprint")
        rootB = kd.deepcopy(rootA)
        for f3 in [f for f in rootB if isinstance(f, list) and kd.tag(f) == "footprint"]:
            for m in kd.all_(f3, "model"):
                f3.remove(m)
        pb = work / f"{name}-b.kicad_pcb"; kd.save(pb, rootB)
        ia, ib = work / f"{name}-a.png", work / f"{name}-b.png"
        render(pa, ia, prj); render(pb, ib, prj)
        scale_guess = PX / (2 * half)                       # px per mm, before the board is measured
        body_mm2 = max(0.2, 0.08 * (x1 - x0) * (y1 - y0))    # a real body is this big; a relight ghost is not
        sil, brd, area, _ = silhouette(ia, ib, body_mm2 * scale_guess ** 2, scale_guess)
        if sil is None or brd is None:
            row["note"] = "model not visible in frame"
            rows.append(row)
            if verbose:
                print(f"  {lib:46s} MISSING  offset={oxyz}")
            continue
        # board outline (2*half mm) maps to the board silhouette: one scale for both axes
        s = (brd[2] - brd[0]) / (2 * half)
        mx = ((sil[0] + sil[2]) / 2 - (brd[0] + brd[2]) / 2) / s
        my = ((sil[1] + sil[3]) / 2 - (brd[1] + brd[3]) / 2) / s
        bw, bh = (sil[2] - sil[0]) / s, (sil[3] - sil[1]) / s
        # Does the outline we are judging against actually DESCRIBE this body? A courtyard is drawn
        # around the pads plus a clearance ring, so for most parts it is the body plus a margin and
        # centring on it is right. For a part whose body sits OFF its pads -- a microSD socket, an
        # edge connector -- it is neither the right size nor the right centre, and "fixing" the model
        # onto it moves a correct body away from its pads (verified: TF-SMD_TF-PUSH, 2.0 mm).
        # The size disagreement is the tell, because a margin grows both dimensions evenly.
        row.update({"found": True, "model_c": (mx, my), "dx": mx - bcx, "dy": my - bcy,
                    "size": (bw, bh), "area_mm2": round(area / s / s, 3),
                    "ref_miss": round(max(abs((x1 - x0) - bw), abs((y1 - y0) - bh)), 3),
                    "scale": s, "half": half})
        if zcheck:
            # a front view: the board's top surface is the top of its silhouette, so the model's own
            # z extent reads off against it -- an SMD body starts at 0, a through-hole housing sits at 0
            # with its pins below, and a buried model (J3's XH-4AW at oz -3) never shows from the top
            fa, fb = work / f"{name}-af.png", work / f"{name}-bf.png"
            render(pa, fa, prj, side="front"); render(pb, fb, prj, side="front")
            zs, zb, zarea, zmask = silhouette(fa, fb, body_mm2 * scale_guess ** 2 * 0.25, scale_guess)
            if zs and zb:
                import numpy as np
                sz = (zb[2] - zb[0]) / (2 * half)
                row["z_top"] = round((zb[1] - zs[1]) / sz, 3)
                row["z_bot"] = round((zb[1] - zs[3]) / sz, 3)
                # the HOUSING bottom: pins are thin, the body is wide, so the lowest row still at least
                # half as wide as the widest row is where the body sits (a TH housing rests on the board
                # while its pins go through -- its silhouette bottom is the pin tips, not the seat)
                per_row = zmask.sum(axis=1)
                wide = np.where(per_row >= 0.5 * per_row.max())[0]
                row["z_seat"] = round((zb[1] - int(wide.max())) / sz, 3) if len(wide) else None
                row["th"] = any(q["kind"] != "smd" for q in kd.Footprint(root=fp).pads())
        rows.append(row)
        if verbose:
            z = (f" z[{row['z_bot']:+6.2f},{row['z_top']:+6.2f}] seat={row.get('z_seat'):+6.2f}"
                 if row.get("z_top") is not None else "")
            print(f"  {lib:46s} d=({mx - bcx:+7.3f},{my - bcy:+7.3f}) mm  body={row['size'][0]:5.2f}x{row['size'][1]:5.2f} "
                  f"body_c=({bcx:+.2f},{bcy:+.2f}){z} offset={[round(v, 3) for v in oxyz]}")
    return rows


def fix_offsets(board: str, rows: list[dict], apply: bool) -> list[tuple[str, list, list]]:
    """offset := offset - (measured centre - body centre), with the Y flip of the 3D frame (E11)."""
    p = kb.paths(board)
    plans = []
    for r in rows:
        if r.get("offset") is None:
            continue
        ox, oy, oz = r["offset"]
        if r.get("set"):
            plans.append((r["lib"], r["offset"], [round(v, 4) for v in r["set"]]))
            continue
        # z is corrected only for a footprint whose pads are ALL smd: its body has nothing below the
        # board, so the silhouette's bottom IS where it must sit. A through-hole part's silhouette bottom
        # is its pin tips and the widest-row "seat" is unreliable (the 40 tails of J1's header read as the
        # widest row, which would have lifted a correctly seated body 2.5 mm off the board) -- those are
        # probed by eye with --z and set with --set.
        seat = None if r.get("th") else r.get("z_bot")
        dz = -seat if (seat is not None and abs(seat) > Z_TOL_MM) else 0.0
        if r["found"]:
            dxy = max(abs(r["dx"]), abs(r["dy"])) > TOL_MM
            if dxy and r.get("ref_miss", 0.0) > REF_TOL_MM:
                # the courtyard is not this body's outline, so the offset it implies is meaningless:
                # look at the part (the silk or F.Fab usually IS the body here) and use --set
                r["skipped"] = (f"courtyard {r['body'][2] - r['body'][0]:.1f}x{r['body'][3] - r['body'][1]:.1f} vs "
                                f"body {r['size'][0]:.1f}x{r['size'][1]:.1f} mm -- not this body's outline")
                dxy = False
            if not dxy and not dz:
                continue
            new = [round(ox - r["dx"], 4) if dxy else round(ox, 4),
                   round(oy + r["dy"], 4) if dxy else round(oy, 4), round(oz + dz, 4)]
        else:
            new = [round(r["body_c"][0], 4), round(-r["body_c"][1], 4), round(oz + dz, 4)]
        plans.append((r["lib"], r["offset"], new))
    if not apply:
        return plans
    want = {lib: new for lib, _, new in plans}
    # the library: every .kicad_mod whose name matches the lib_id's footprint name
    libdir = p["dir"] / "lib"
    for fpath in sorted(libdir.glob("*.pretty/*.kicad_mod")):
        name = fpath.stem
        hit = next((v for k, v in want.items() if k.split(":")[-1] == name), None)
        if hit is None:
            continue
        root = kd.load(fpath)
        for m in kd.all_(root, "model"):
            off = kd.first(m, "offset")
            if off is None:
                m.append(kd.S("offset", kd.S("xyz", *hit)))
            else:
                kd.set_atoms(kd.first(off, "xyz"), list(hit))
        kd.save(fpath, root)
    # the board's embedded copies
    pcb = kd.Pcb(p["pcb"])
    for fp in pcb.footprints():
        hit = want.get(str(fp[1]))
        if hit is None:
            continue
        for m in kd.all_(fp, "model"):
            off = kd.first(m, "offset")
            if off is None:
                m.append(kd.S("offset", kd.S("xyz", *hit)))
            else:
                kd.set_atoms(kd.first(off, "xyz"), list(hit))
    pcb.save()
    return plans


def look(board: str, who: str, work: Path, px: int = 1000) -> Path:
    """The part, rendered alone, with the outlines it is supposed to agree with drawn ON it.

    This is the check that settled every 3D argument in this fork: the silhouette says a number, the
    number is judged against an outline, and when the outline is the wrong one (E11.11) or the model
    is rotated (E11.12) the number is confidently wrong. Draw F.SilkS / F.Fab / F.CrtYd and the pad
    centres over the actual render and the eye decides in one look."""
    from PIL import Image, ImageDraw
    p = kb.paths(board)
    pcb = kd.Pcb(p["pcb"])
    fp = next((f for f in pcb.footprints() if kd.prop(f, "Reference") == who), None)
    if fp is None:
        fp = next((f for f in pcb.footprints() if who.lower() in str(kd.atoms(f)[0]).lower()), None)
    if fp is None:
        raise SystemExit(f"no footprint matches {who!r} (try a designator like J2, or part of the library name)")
    ref = kd.prop(fp, "Reference") or "?"
    lib = str(kd.atoms(fp)[0])
    x0, y0, x1, y1 = body_box(fp)
    half = max(x1 - x0, y1 - y0) / 2 + PAD_MM
    work.mkdir(parents=True, exist_ok=True)
    rootA = test_board(pcb.root, fp, half)
    pa = work / "look-a.kicad_pcb"; kd.save(pa, rootA)
    rootB = kd.deepcopy(rootA)
    for f3 in [f for f in rootB if isinstance(f, list) and kd.tag(f) == "footprint"]:
        for m in kd.all_(f3, "model"):
            f3.remove(m)
    pb = work / "look-b.kicad_pcb"; kd.save(pb, rootB)
    ia, ib = work / "look-a.png", work / "look-b.png"
    render(pa, ia, p["dir"], px=px); render(pb, ib, p["dir"], px=px)
    scale_guess = px / (2 * half)
    body_mm2 = max(0.2, 0.08 * (x1 - x0) * (y1 - y0))
    sil, brd, _, _ = silhouette(ia, ib, body_mm2 * scale_guess ** 2, scale_guess)
    img = Image.open(ia).convert("RGB")
    dr = ImageDraw.Draw(img)
    legend = []
    if brd is not None:
        s_px = (brd[2] - brd[0]) / (2 * half)
        cx, cy = (brd[0] + brd[2]) / 2, (brd[1] + brd[3]) / 2
        for lname, col in (("F.SilkS", (0, 220, 255)), ("B.SilkS", (0, 220, 255)),
                           ("F.Fab", (255, 0, 255)), ("B.Fab", (255, 0, 255)),
                           ("F.CrtYd", (255, 150, 0)), ("B.CrtYd", (255, 150, 0))):
            e = shapes_extent(fp, lname)
            if e is None:
                continue
            dr.rectangle([cx + e[0] * s_px, cy + e[1] * s_px, cx + e[2] * s_px, cy + e[3] * s_px], outline=col, width=3)
            legend.append((lname, col, "%.2f x %.2f mm" % (e[2] - e[0], e[3] - e[1])))
        for q in kd.Footprint(root=fp).pads():
            qx, qy = cx + q["x"] * s_px, cy + q["y"] * s_px
            dr.line([qx - 9, qy, qx + 9, qy], fill=(255, 255, 255), width=2)
            dr.line([qx, qy - 9, qx, qy + 9], fill=(255, 255, 255), width=2)
        if sil is not None:
            dr.rectangle(list(sil), outline=(255, 255, 0), width=3)
            legend.append(("3D body", (255, 255, 0),
                           "%.2f x %.2f mm" % ((sil[2] - sil[0]) / s_px, (sil[3] - sil[1]) / s_px)))
    bar = 22 + 20 * (len(legend) + 1)
    out_img = Image.new("RGB", (img.width, img.height + bar), (14, 14, 14))
    out_img.paste(img, (0, bar))
    d2 = ImageDraw.Draw(out_img)
    d2.text((10, 6), f"{ref}   {lib}", fill=(255, 255, 255))
    for i, (nm, col, size) in enumerate(legend):
        d2.text((10, 26 + 20 * i), f"{nm:9s} {size}", fill=col)
    d2.text((10, 26 + 20 * len(legend)), "white + = pad centres", fill=(255, 255, 255))
    out = ROOT_TMP / f"{board}-{ref}-look.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    out_img.save(out)
    for f in (pa, pb, ia, ib):
        f.unlink(missing_ok=True)
    return out


def convention(board: str, work: Path) -> None:
    """E11: move one model by a known offset and measure which way it goes."""
    p = kb.paths(board)
    pcb = kd.Pcb(p["pcb"])
    fp = next(f for f in pcb.footprints() if "C0603" in str(f[1]))
    work.mkdir(parents=True, exist_ok=True)
    for dx, dy in ((0.0, 0.0), (2.0, 0.0), (0.0, 2.0)):
        f2 = kd.deepcopy(fp)
        for m in kd.all_(f2, "model"):
            off = kd.first(m, "offset")
            kd.set_atoms(kd.first(off, "xyz"), [dx, dy, 0])
        root = test_board(pcb.root, f2, 8.0)
        pa = work / f"conv-{dx}-{dy}.kicad_pcb"; kd.save(pa, root)
        rootB = kd.deepcopy(root)
        for f3 in [f for f in rootB if isinstance(f, list) and kd.tag(f) == "footprint"]:
            for m in kd.all_(f3, "model"):
                f3.remove(m)
        pb = work / "conv-none.kicad_pcb"; kd.save(pb, rootB)
        ia, ib = work / f"conv-{dx}-{dy}-a.png", work / "conv-none.png"
        render(pa, ia, p["dir"]); render(pb, ib, p["dir"])
        sil, brd, _, _ = silhouette(ia, ib, 0.2 * (PX / 16.0) ** 2, PX / 16.0)
        s = (brd[2] - brd[0]) / 16.0
        mx = ((sil[0] + sil[2]) / 2 - (brd[0] + brd[2]) / 2) / s
        my = ((sil[1] + sil[3]) / 2 - (brd[1] + brd[3]) / 2) / s
        print(f"  offset=({dx},{dy}) -> body at ({mx:+.3f},{my:+.3f}) mm in the board frame")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--only", help="comma-separated substrings of the footprint name")
    ap.add_argument("--refs", help="comma-separated designators")
    ap.add_argument("--fix", action="store_true")
    ap.add_argument("--apply", action="store_true", help="write the fix to lib/*.kicad_mod and the board")
    ap.add_argument("--convention", action="store_true")
    ap.add_argument("--look", metavar="REF",
                    help="render ONE part alone with its silk/fab/courtyard outlines and pad centres drawn on it "
                         "-- the check that settles whether a body is where it belongs")
    ap.add_argument("--set", action="append", default=[], metavar="NAME=x,y,z",
                    help="write one offset by hand (a z probed by eye): --set CONN-TH_XH-4AW=0,-3.13,3.0")
    ap.add_argument("--z", action="store_true", help="also measure each body's z extent against the board surface (front view)")
    ap.add_argument("--json", help="write the audit rows here")
    a = ap.parse_args()
    if a.look:
        out = look(a.board, a.look, ROOT_TMP / "model3d")
        print(f"-> {out}")
        return 0
    work = TMP / "model3d" / a.board
    if a.convention:
        convention(a.board, work)
        return 0
    only = [s.strip() for s in a.only.split(",")] if a.only else None
    refs = [s.strip() for s in a.refs.split(",")] if a.refs else None
    rows = measure(a.board, refs, only, work, zcheck=a.z)
    bad = [r for r in rows if r.get("offset") is not None and (not r["found"] or max(abs(r["dx"]), abs(r["dy"])) > TOL_MM)]
    print(f"\n{len(rows)} footprint(s), {sum(r['n'] for r in rows)} instance(s); {len(bad)} misplaced "
          f"(> {TOL_MM} mm or not in frame), {sum(1 for r in rows if r.get('note') == 'no 3D model')} with no model")
    for r in sorted(bad, key=lambda r: -(abs(r["dx"]) + abs(r["dy"]) if r["found"] else 1e9)):
        d = f"{abs(r['dx']) + abs(r['dy']):8.3f} mm" if r["found"] else "  off-canvas"
        print(f"  {d}  {r['lib']:46s} {','.join(r['users'][:6])}")
    zbad = [r for r in rows if r.get("z_top") is not None and
            (r["z_top"] < 0.05 or abs(r.get("z_seat") or 0.0) > 0.30)]
    if a.z:
        print(f"{len(zbad)} body/bodies off the board plane (seat != 0 -- sunk if negative, floating if positive):")
        for r in sorted(zbad, key=lambda r: r.get("z_seat") or 0):
            print(f"  seat={r.get('z_seat'):+6.2f} z[{r['z_bot']:+6.2f},{r['z_top']:+6.2f}] {'TH' if r.get('th') else 'SMD'}"
                  f"  {r['lib']:46s} {','.join(r['users'][:5])}")
    if a.json:
        Path(a.json).write_text(json.dumps([{k: v for k, v in r.items()} for r in rows], indent=1), encoding="utf-8")
    if a.set:
        manual = []
        for spec in a.set:
            name, vals = spec.split("=", 1)
            xyz = [float(v) for v in vals.split(",")]
            row = next((r for r in rows if r["lib"].split(":")[-1] == name or r["lib"] == name), None)
            manual.append({"lib": (row or {}).get("lib", name), "offset": (row or {}).get("offset") or [0, 0, 0],
                           "found": False, "body_c": (xyz[0], -xyz[1]), "set": xyz})
        plans = fix_offsets(a.board, manual, a.apply)
        print(f"\n{'APPLIED' if a.apply else 'would set'} {len(plans)} offset(s) by hand:")
        for lib, old, new in plans:
            print(f"  {lib:46s} {[round(v, 3) for v in old]} -> {new}")
    if a.fix:
        plans = fix_offsets(a.board, rows, a.apply)
        print(f"\n{'APPLIED' if a.apply else 'would fix'} {len(plans)} footprint(s):")
        for lib, old, new in plans:
            print(f"  {lib:46s} {[round(v, 3) for v in old]} -> {new}")
        skipped = [r for r in rows if r.get("skipped")]
        if skipped:
            print(f"\nNOT moved -- no outline to judge them against ({len(skipped)}); check by eye, then --set:")
            for r in skipped:
                print(f"  {r['lib']:46s} off by ({r['dx']:+.2f},{r['dy']:+.2f}) mm from a {r['skipped']}")
        if not a.apply:
            print("  (re-run with --apply)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
