#!/usr/bin/env python3
"""designfilm_k.py -- the design as a FILM: schematic on the left, the 3D board on the right,
parts flying from a parts bin into their places, then the copper appearing in the order the
pipeline draws it (power pours, fan-out, power routes, then class by class, planes last).

    python designfilm_k.py --board <b>                          # boards/<b>/<b>.kicad_pcb is the finished board
    python designfilm_k.py --board <b> --source boards/_lab-<b>/_lab-<b>.kicad_pcb --out .tmp/<b>-design.mp4
    options: --frames-place 48 --frames-route 72 --fps 24 --width 1920 --height 1080
             --rotate "-35,0,25" --zoom 1.0 --no-perspective --caption "n600 fan controller"
             --copper-label "EasyEDA reference routing"   # when the copper shown is not the engine's

How: every frame is a real `.kicad_pcb` written to `.tmp/film/<b>/` and rendered by
`kicad-cli pcb render` (STEP models, `--quality basic`, `--perspective`), so what the film shows
is what the file holds. Placement frames: footprints interpolated (ease in/out) from a parts-bin
grid beside the board to their final pose, no copper. Copper frames: the final board's zones
first, then segments + vias grouped per net, nets ordered widest class first (the project net
classes), revealed cumulatively. The schematic is `kicad-cli sch export svg` on a copy whose
page is enlarged to the sheet's content, rasterised once by headless Edge. Frames composited
with Pillow, encoded by ffmpeg (winget Gyan.FFmpeg) to H.264.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadboard as kb  # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TMP = ROOT / ".tmp"
KICAD_BIN = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/KiCad/10.0/bin"
KICAD_CLI = str(KICAD_BIN / "kicad-cli.exe")


def ease(t: float) -> float:
    return 0.5 - 0.5 * math.cos(math.pi * max(0.0, min(1.0, t)))


def ffmpeg_exe() -> str:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    for c in Path(os.environ.get("LOCALAPPDATA", "")).glob("Microsoft/WinGet/Packages/Gyan.FFmpeg*/**/bin/ffmpeg.exe"):
        return str(c)
    sys.exit("ffmpeg not found (winget install Gyan.FFmpeg)")


def render_board(pcb_path: Path, png: Path, rotate: str, zoom: float, perspective: bool, w: int, h: int) -> None:
    # argument ORDER matters to kicad-cli's parser: --perspective and --rotate "<x,y,z>" (two tokens, the
    # value starting with '-') must come right after `render`; the '=' form is rejected ("Unknown argument")
    cmd = [KICAD_CLI, "pcb", "render"]
    if perspective:
        cmd.append("--perspective")
    if rotate:
        cmd += ["--rotate", rotate]
    cmd += ["--side", "top", "--quality", "basic", "--width", str(w), "--height", str(h), "--zoom", str(zoom), "-o", str(png), str(pcb_path)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if p.returncode != 0 or not png.exists():
        sys.exit(f"render failed for {pcb_path.name}: {p.stdout[-400:]} {p.stderr[-400:]}")


def schematic_png(board: str, out_png: Path, width_px: int) -> Path | None:
    sch_p = kb.paths(board)["dir"] / f"{board}.kicad_sch"
    if not sch_p.exists():
        return None
    src = sch_p.read_text(encoding="utf-8")
    root = kd.load(sch_p)
    xs, ys = [], []
    for n in kd.walk(root):
        t = kd.tag(n)
        if t in ("symbol", "label", "global_label", "junction", "text"):
            a = kd.first(n, "at")
            if a is not None and kd.tag(n) != "lib_symbols":
                try:
                    xs.append(float(kd.atoms(a)[0])); ys.append(float(kd.atoms(a)[1]))
                except (ValueError, IndexError):
                    pass
        elif t == "wire":
            for xy in kd.all_(kd.first(n, "pts"), "xy"):
                xs.append(float(kd.atoms(xy)[0])); ys.append(float(kd.atoms(xy)[1]))
    if not xs:
        return None
    W, H = max(xs) + 40, max(ys) + 40
    big = re.sub(r'\(paper "[^"]*"[^)]*\)', f'(paper "User" {W:.0f} {H:.0f})', src, count=1)
    work = TMP / "film" / board
    work.mkdir(parents=True, exist_ok=True)
    big_p = work / f"{board}-film.kicad_sch"
    big_p.write_text(big, encoding="utf-8")
    svgdir = work / "sch-svg"
    subprocess.run([KICAD_CLI, "sch", "export", "svg", "--no-background-color", "--exclude-drawing-sheet", "-o", str(svgdir), str(big_p)],
                   capture_output=True, text=True, timeout=300)
    svgs = sorted(svgdir.glob("*.svg"))
    if not svgs:
        return None
    s = svgs[0].read_text(encoding="utf-8")
    x0, y0 = max(0.0, min(xs) - 20), max(0.0, min(ys) - 20)
    s2 = re.sub(r'viewBox="[^"]+"', f'viewBox="{x0} {y0} {W - x0} {H - y0}"', s, count=1)
    hpx = int(width_px * (H - y0) / (W - x0))
    s2 = re.sub(r'<svg([^>]*)width="[\d.]+mm"([^>]*)height="[\d.]+mm"', rf'<svg\1width="{width_px}px"\2height="{hpx}px"', s2, count=1)
    crop = work / "sch.svg"
    crop.write_text(s2, encoding="utf-8")
    # rasterised by PyMuPDF (MuPDF reads SVG): no browser -- headless Edge instances linger, hold
    # their profile directory and silently write nothing on the second call
    try:
        import fitz
        doc = fitz.open(str(crop))
        page = doc[0]
        zoom = width_px / max(page.rect.width, 1.0)
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        pix.save(str(out_png))
        doc.close()
    except Exception as e:  # noqa: BLE001
        print(f"schematic raster failed: {e}")
        return None
    return out_png if out_png.exists() else None


def copper_nodes(root) -> list:
    return [n for n in root if isinstance(n, list) and kd.tag(n) in ("segment", "arc", "via", "zone")]


def class_width(nc: dict) -> dict[str, float]:
    w = {}
    for c in nc.get("classes") or []:
        for n in c.get("nets") or []:
            w[n] = float(c.get("width_mm") or 0.25)
            w["/" + n] = w[n]
    return w


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--source", help="the finished board (default boards/<b>/<b>.kicad_pcb)")
    ap.add_argument("--out")
    ap.add_argument("--frames-place", type=int, default=48)
    ap.add_argument("--frames-route", type=int, default=72)
    ap.add_argument("--hold", type=int, default=24, help="frames to hold the finished board")
    ap.add_argument("--fps", type=int, default=24)
    ap.add_argument("--width", type=int, default=1920)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--rotate", default="-35,0,25")
    ap.add_argument("--zoom", type=float, default=1.0)
    ap.add_argument("--no-perspective", action="store_true")
    ap.add_argument("--caption", default=None)
    ap.add_argument("--copper-label", default="routing", help="what the copper frames show (e.g. 'EasyEDA reference routing')")
    ap.add_argument("--keep-frames", action="store_true")
    a = ap.parse_args()
    from PIL import Image, ImageDraw, ImageFont

    p = kb.paths(a.board)
    src = Path(a.source) if a.source else p["pcb"]
    if not src.exists():
        sys.exit(f"no board at {src}")
    nc = json.loads(p["netclasses"].read_text(encoding="utf-8")) if p["netclasses"].exists() else {}
    work = TMP / "film" / a.board
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    for old_frame in work.glob("*.png"):
        old_frame.unlink()
    out = Path(a.out) if a.out else TMP / f"{a.board}-design.mp4"
    caption = a.caption or a.board

    # ---- the schematic, once
    sch_w = int(a.width * 0.44)
    sch_png = schematic_png(a.board, work / "sch.png", sch_w)
    sch_img = Image.open(sch_png).convert("RGB") if sch_png else None
    print(f"schematic: {'ok' if sch_img else 'none'}")

    # ---- the finished board, its footprints and copper
    final = kd.Pcb(src)
    fps = list(final.footprints())
    poses = {}
    for fp in fps:
        x, y, r = kd.at(fp)
        poses[id(fp)] = (x, y, r)
    from dsngen_k import outline_segments, chain
    try:
        ring = chain(outline_segments(final))
        bx0, by0, bx1, by1 = min(q[0] for q in ring), min(q[1] for q in ring), max(q[0] for q in ring), max(q[1] for q in ring)
    except Exception:  # noqa: BLE001
        bx0, by0 = min(v[0] for v in poses.values()), min(v[1] for v in poses.values())
        bx1, by1 = max(v[0] for v in poses.values()), max(v[1] for v in poses.values())
    # parts bin: a grid beside the board, biggest parts first
    order = sorted(fps, key=lambda f: -len(kd.all_(f, "pad")))
    cols = max(4, int(math.sqrt(len(order)) + 0.5))
    pitch = max(6.0, (by1 - by0) / cols)
    seed = {}
    for i, fp in enumerate(order):
        c, r = i % cols, i // cols
        seed[id(fp)] = (bx1 + 12 + c * pitch, by0 + r * pitch)
    copper = copper_nodes(final.root)
    board_w = a.width - sch_w if sch_img else a.width
    frame_paths = []

    def composite(board_png: Path, idx: int, step: str, progress: float) -> Path:
        canvas = Image.new("RGB", (a.width, a.height), (18, 20, 24))
        bimg = Image.open(board_png).convert("RGB")
        avail_h = a.height - 90
        if sch_img:
            s = sch_img.copy()
            s.thumbnail((sch_w - 20, avail_h - 20))
            canvas.paste(s, (10, 10 + (avail_h - 20 - s.height) // 2))
            bimg.thumbnail((board_w - 20, avail_h - 20))
            canvas.paste(bimg, (sch_w + 10 + (board_w - 20 - bimg.width) // 2, 10 + (avail_h - 20 - bimg.height) // 2))
        else:
            bimg.thumbnail((a.width - 20, avail_h - 20))
            canvas.paste(bimg, ((a.width - bimg.width) // 2, 10))
        d = ImageDraw.Draw(canvas)
        try:
            font = ImageFont.truetype("arial.ttf", 30)
            small = ImageFont.truetype("arial.ttf", 22)
        except OSError:
            font = small = ImageFont.load_default()
        d.rectangle([0, a.height - 80, a.width, a.height], fill=(30, 33, 40))
        d.text((24, a.height - 66), f"{caption}  |  {step}", fill=(235, 235, 235), font=font)
        d.rectangle([24, a.height - 24, a.width - 24, a.height - 14], outline=(90, 95, 105))
        d.rectangle([24, a.height - 24, 24 + int((a.width - 48) * progress), a.height - 14], fill=(90, 200, 120))
        d.text((a.width - 260, a.height - 66), f"frame {idx:04d}", fill=(150, 150, 150), font=small)
        fp_ = work / f"frame_{idx:04d}.png"
        canvas.save(fp_)
        return fp_

    idx = 0
    # ---- placement frames
    for k in range(a.frames_place + 1):
        t = ease(k / a.frames_place)
        b = kd.Pcb(src)
        root = b.root
        for n in copper_nodes(root):
            root.remove(n)
        for fp in b.footprints():
            key = None
            ref = kd.prop(fp, "Reference")
            for f0 in fps:
                if kd.prop(f0, "Reference") == ref:
                    key = id(f0)
                    break
            if key is None:
                continue
            x1, y1, r1 = poses[key]
            x0, y0 = seed[key]
            kd.set_at(fp, round(x0 + (x1 - x0) * t, 3), round(y0 + (y1 - y0) * t, 3), r1)
        fpcb = work / f"place_{k:03d}.kicad_pcb"
        b.save(fpcb)
        png = work / f"place_{k:03d}.png"
        render_board(fpcb, png, a.rotate, a.zoom, not a.no_perspective, board_w, a.height - 90)
        frame_paths.append(composite(png, idx, "placement" if k < a.frames_place else "placement done", 0.45 * k / a.frames_place))
        idx += 1
        fpcb.unlink()
        print(f"  placement {k}/{a.frames_place}", end="\r")
    print()
    # ---- copper frames: zones, then nets widest first
    cw = class_width(nc)

    def net_of(n):
        r = kd._net_ref(kd.first(n, "net"))
        if r and r[1]:
            return r[1]
        nn = kd.first(n, "net_name")
        return kd.atoms(nn)[0] if nn else ""
    zones = [n for n in copper if kd.tag(n) == "zone"]
    others = [n for n in copper if kd.tag(n) != "zone"]
    by_net: dict[str, list] = {}
    for n in others:
        by_net.setdefault(net_of(n), []).append(n)
    net_order = sorted(by_net, key=lambda n: (-cw.get(n, 0.25), n))
    seq = list(zones)
    for n in net_order:
        seq += sorted(by_net[n], key=lambda q: (float(kd.atoms(kd.first(q, "at") or kd.first(q, "start"))[0]),
                                               float(kd.atoms(kd.first(q, "at") or kd.first(q, "start"))[1])))
    total = len(seq)
    for k in range(1, a.frames_route + 1):
        n_show = int(round(total * ease(k / a.frames_route)))
        shown = set(id(n) for n in seq[:n_show])
        b = kd.Pcb(src)
        keep_ids = set()
        # identify by position + tag since ids differ between loads: build a key
        def key(n):
            at = kd.first(n, "at") or kd.first(n, "start")
            return (kd.tag(n), tuple(kd.atoms(at)[:2]) if at else (), net_of(n))
        shown_keys = {key(n) for n in seq[:n_show]}
        for n in copper_nodes(b.root):
            if key(n) not in shown_keys:
                b.root.remove(n)
        fpcb = work / f"route_{k:03d}.kicad_pcb"
        b.save(fpcb)
        png = work / f"route_{k:03d}.png"
        render_board(fpcb, png, a.rotate, a.zoom, not a.no_perspective, board_w, a.height - 90)
        step = a.copper_label if k < a.frames_route else f"{a.copper_label} done"
        frame_paths.append(composite(png, idx, step, 0.45 + 0.55 * k / a.frames_route))
        idx += 1
        fpcb.unlink()
        print(f"  copper {k}/{a.frames_route}", end="\r")
    print()
    for k in range(a.hold):
        frame_paths.append(composite(work / f"route_{a.frames_route:03d}.png", idx, "done", 1.0))
        idx += 1
    # ---- encode
    ff = ffmpeg_exe()
    subprocess.run([ff, "-y", "-framerate", str(a.fps), "-i", str(work / "frame_%04d.png"), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-crf", "20", str(out)], capture_output=True, text=True, timeout=1800)
    print(f"{idx} frames -> {out} ({out.stat().st_size // 1024} KB)" if out.exists() else "ffmpeg failed")
    if not a.keep_frames:
        for f in work.glob("frame_*.png"):
            f.unlink()
    return 0


if __name__ == "__main__":
    sys.exit(main())
