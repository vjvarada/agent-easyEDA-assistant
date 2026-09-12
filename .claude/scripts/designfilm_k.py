#!/usr/bin/env python3
"""designfilm_k.py -- the design as a FILM in the GPT-6 Astra layout: the pcbnew canvas on the
left (2D, layer colours, rat's nest), the 3D board on the right, both redrawn from the same
per-frame `.kicad_pcb` as parts fly in block by block, zones appear, and copper accretes region
by region until the rat's nest is gone.

    python designfilm_k.py --board <b>                          # boards/<b>/<b>.kicad_pcb is the finished board
    python designfilm_k.py --board <b> --source boards/_lab-<b>/_lab-<b>.kicad_pcb --out .tmp/<b>-design.mp4
    options: --frames-spread 12 --frames-place 84 --frames-route 168 --frames-pour 26 --frames-silk 26
             --hold 36 --fps 24
             --layout wide|tall  (tall = 1080x1920, panes STACKED for a phone)
             --width 1920 --height 960 --rotate "-35,0,25" --zoom auto --fit 0.94 --no-perspective --workers 6
             --left pcb|schematic         # pcb = the Astra layout (default); schematic = the sheet on the left
             --caption "Stratos 2 avionics" --copper-label "EasyEDA reference routing"   # when the copper is not the engine's
             --keep-frames

How: the finished board is loaded once; every frame is a real `.kicad_pcb` written to
`.tmp/film/<b>/` (footprints interpolated from a parts bin beside the board, block by block in
the plan's block order; then segments/arcs/vias revealed cumulatively, net class by net class,
each net growing outward from its first pad; then the plane pours, because a zone's fill already
holds the clearance voids of every trace crossing it; and the SILKSCREEN last of all -- the logos and
the board's lettering go on after the copper, the way a board is actually made).
Left pane: `boardview_k.draw` (KiCad default theme) with the rat's nest of whatever
`boardview_k.Connectivity` still finds unconnected -- the lines vanish as the copper joins the
pads. Right pane: `kicad-cli pcb render` (STEP models, `--quality basic`, `--perspective`),
run in parallel workers because one render of a 135-part board takes ~13 s. Composited with
Pillow, encoded by ffmpeg (winget Gyan.FFmpeg) to H.264.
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
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadboard as kb  # noqa: E402
import boardview_k as bv  # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TMP = ROOT / ".tmp"
KICAD_BIN = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/KiCad/10.0/bin"
KICAD_CLI = str(KICAD_BIN / "kicad-cli.exe")
COPPER_TAGS = ("segment", "arc", "via", "zone")


def ease(t: float) -> float:
    return 0.5 - 0.5 * math.cos(math.pi * max(0.0, min(1.0, t)))


def ffmpeg_exe() -> str:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    for c in Path(os.environ.get("LOCALAPPDATA", "")).glob("Microsoft/WinGet/Packages/Gyan.FFmpeg*/**/bin/ffmpeg.exe"):
        return str(c)
    sys.exit("ffmpeg not found (winget install Gyan.FFmpeg)")


def stackup_node(copper: list[str], mask_color: str, board_mm: float = 1.6) -> list:
    """A stackup whose solder mask is TRANSLUCENT, so `--use-board-stackup-colors` renders the copper
    through it: without it the 3D pane barely changes while the router works (a trace under an opaque
    green mask is a faint ridge), which is most of the point of showing the board in 3D at all."""
    cu_t = [0.035 if l in ("F.Cu", "B.Cu") else 0.0175 for l in copper]
    die = max(0.1, (board_mm - sum(cu_t)) / max(1, len(copper) - 1))
    out = [kd.Sym("stackup"),
           kd.S("layer", "F.SilkS", kd.S("type", "Top Silk Screen")),
           kd.S("layer", "F.Paste", kd.S("type", "Top Solder Paste")),
           kd.S("layer", "F.Mask", kd.S("type", "Top Solder Mask"), kd.S("color", mask_color), kd.S("thickness", 0.01))]
    for i, l in enumerate(copper):
        out.append(kd.S("layer", l, kd.S("type", "copper"), kd.S("thickness", cu_t[i])))
        if i < len(copper) - 1:
            out.append(kd.S("layer", "dielectric " + str(i + 1), kd.S("type", "core" if i else "prepreg"),
                            kd.S("thickness", round(die, 4)), kd.S("material", "FR4")))
    out += [kd.S("layer", "B.Mask", kd.S("type", "Bottom Solder Mask"), kd.S("color", mask_color), kd.S("thickness", 0.01)),
            kd.S("layer", "B.Paste", kd.S("type", "Bottom Solder Paste")),
            kd.S("layer", "B.SilkS", kd.S("type", "Bottom Silk Screen")),
            kd.S("copper_finish", "ENIG")]
    return out


def render_board(pcb_path: Path, png: Path, rotate: str, zoom: float, perspective: bool, w: int, h: int,
                 prj_dir: Path | None = None, stackup_colors: bool = False, background: str = "opaque") -> None:
    # argument ORDER matters to kicad-cli's parser: --perspective and --rotate "<x,y,z>" (two tokens, the
    # value starting with '-') must come right after `render`; the '=' form is rejected ("Unknown argument")
    cmd = [KICAD_CLI, "pcb", "render"]
    if perspective:
        cmd.append("--perspective")
    if rotate:
        cmd += ["--rotate", rotate]
    if stackup_colors:
        cmd.append("--use-board-stackup-colors")
    cmd += ["--side", "top", "--quality", "basic", "--background", background, "--width", str(w), "--height", str(h),
            "--zoom", str(zoom)]
    if prj_dir is not None:
        # the frame file lives in .tmp, so ${KIPRJMOD} (every JLC model path) must be pointed back at the
        # board's directory; -D does it, the KIPRJMOD environment variable does not (verified: bare board)
        cmd += ["-D", f"KIPRJMOD={prj_dir.resolve()}"]
    cmd += ["-o", str(png), str(pcb_path)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if p.returncode != 0 or not png.exists():
        raise RuntimeError(f"render failed for {pcb_path.name}: {p.stdout[-400:]} {p.stderr[-400:]}")


def drawn_extent(png: Path) -> tuple[float, float]:
    """(width, height) of everything actually drawn, as a fraction of the image -- measured on a
    TRANSPARENT background, so it covers the models too, not just the board outline."""
    from PIL import Image
    import numpy as np
    a = np.asarray(Image.open(png).convert("RGBA"))[:, :, 3] > 8
    ys, xs = np.where(a)
    if not len(xs):
        return (0.0, 0.0)
    return ((xs.max() - xs.min() + 1) / a.shape[1], (ys.max() - ys.min() + 1) / a.shape[0])


def fit_zoom(pcb: Path, work: Path, rotate: str, perspective: bool, w: int, h: int, prj: Path,
             target: float = 0.94) -> float:
    """The zoom at which the whole board -- including the connectors that overhang its edge -- fits the
    pane. kicad-cli frames the camera on the BOARD, so a model hanging past the outline is cut off at a
    zoom that looks right for the outline itself (the XH connectors on Stratos 2 at 0.8).

    Measured from BELOW, never from above: a clipped render measures as exactly 1.0 wide however far
    past the edge the board runs, so probing at zoom 1.0 and scaling down converges on a zoom that is
    still clipped. Start small (nothing can be cut), scale up once on the measured fraction, then verify
    and back off while anything still touches the frame."""
    probe = work / "_fit.png"

    def extent(z: float) -> float:
        render_board(pcb, probe, rotate, z, perspective, w, h, prj, stackup_colors=False, background="transparent")
        fx, fy = drawn_extent(probe)
        return max(fx, fy)

    z = 0.5
    for _ in range(4):                      # find a zoom where the whole board is inside the frame
        f = extent(z)
        if f < 0.98:
            break
        z *= 0.6
    if f <= 0:
        probe.unlink(missing_ok=True)
        return 1.0
    z = max(0.05, min(3.0, z * target / f))
    for _ in range(5):                      # perspective is not quite linear in zoom: verify and back off
        f = extent(z)
        if f <= 0.985:
            break
        z *= 0.93
    probe.unlink(missing_ok=True)
    return round(z, 3)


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


def plan_blocks(board: str) -> list[tuple[str, list[str]]]:
    """[(block name, [refs])] in the plan's order -- the order the parts fly in and the regions route in."""
    p = kb.paths(board)["dir"] / "plan.json"
    if not p.exists():
        return []
    plan = json.loads(p.read_text(encoding="utf-8"))
    out = []
    for b in plan.get("blocks") or []:
        parts = b.get("parts") or []
        refs = [x.get("id") or x.get("ref") for x in parts if isinstance(x, dict)] if isinstance(parts, list) else []
        out.append((str(b.get("name") or b.get("key") or len(out)), [r for r in refs if r]))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--source", help="the finished board (default boards/<b>/<b>.kicad_pcb)")
    ap.add_argument("--out")
    ap.add_argument("--frames-spread", type=int, default=12, help="frames holding the parts bin + rat's nest before placement")
    ap.add_argument("--frames-place", type=int, default=84)
    ap.add_argument("--frames-pour", type=int, default=26, help="the plane pour, which comes AFTER the routing")
    ap.add_argument("--frames-route", type=int, default=168)
    ap.add_argument("--frames-silk", type=int, default=26,
                    help="the silkscreen pass, which comes LAST -- artwork is applied after the copper")
    ap.add_argument("--hold", type=int, default=36, help="frames to hold the finished board")
    ap.add_argument("--fps", type=int, default=24)
    ap.add_argument("--layout", choices=("wide", "tall"), default="wide",
                    help="wide = the two panes side by side (1920x960, the Astra layout); "
                         "tall = stacked, 2D over 3D (1080x1920, a phone screen)")
    ap.add_argument("--width", type=int, default=None, help="default 1920 wide / 1080 tall")
    ap.add_argument("--height", type=int, default=None, help="default 960 wide / 1920 tall")
    ap.add_argument("--rotate", default="-35,0,25")
    ap.add_argument("--zoom", default="auto",
                    help="3D camera zoom; 'auto' (default) measures the rendered board and fits it to the pane")
    ap.add_argument("--fit", type=float, default=0.94, help="fraction of the 3D pane the board fills when --zoom auto")
    ap.add_argument("--no-perspective", action="store_true")
    ap.add_argument("--left", choices=("pcb", "schematic"), default="pcb")
    ap.add_argument("--workers", type=int, default=max(2, min(6, (os.cpu_count() or 4) - 2)))
    ap.add_argument("--caption", default=None)
    ap.add_argument("--mask-color", default="#20202050",
                    help="translucent solder mask for the 3D pane so copper reads through it; 'none' = the board's own")
    ap.add_argument("--copper-label", default="routing", help="the verb in the copper captions")
    ap.add_argument("--keep-frames", action="store_true")
    a = ap.parse_args()
    from PIL import Image, ImageDraw, ImageFont

    p = kb.paths(a.board)
    src = Path(a.source) if a.source else p["pcb"]
    if not src.exists():
        sys.exit(f"no board at {src}")
    work = TMP / "film" / a.board
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    out = Path(a.out) if a.out else TMP / f"{a.board}-design.mp4"
    caption = a.caption or a.board
    # Two panes, side by side or stacked. Stacked is for a phone: 9:16, the 2D canvas on top and
    # the 3D board under it, with the caption in its own strip rather than overlaying the artwork
    # (on a phone the top of the frame is where the eye lands and where a platform puts its chrome).
    tall = a.layout == "tall"
    a.width = a.width or (1080 if tall else 1920)
    a.height = a.height or (1920 if tall else 960)
    BAR = 44 if tall else 0
    if tall:
        pane_w, pane_h = a.width, (a.height - BAR) // 2
    else:
        pane_w, pane_h = a.width // 2, a.height

    # ---- the finished board, loaded once; frames are views of these same nodes
    final = kd.Pcb(src)
    root = final.root
    copper = kb.copper_layers(final)
    fps_ = list(final.footprints())
    ref_of = {id(fp): (kd.prop(fp, "Reference") or "?") for fp in fps_}
    poses = {id(fp): kd.at(fp) for fp in fps_}
    board_box = bv.board_bbox(final)
    bx0, by0, bx1, by1 = board_box
    pads = bv.board_pads(final, copper)
    pad_fp = {}                                   # pad index -> footprint id (by ref)
    fp_by_ref = {ref_of[id(fp)]: id(fp) for fp in fps_}
    for i, q in enumerate(pads):
        pad_fp[i] = fp_by_ref.get(q["ref"])
    items = bv.board_items(final, copper)
    cnodes = [n for n in root if isinstance(n, list) and kd.tag(n) in COPPER_TAGS]
    assert len(cnodes) == len(items), "copper items and nodes out of step"
    node_of_item = {j: cnodes[j] for j in range(len(items))}

    # ---- blocks: fly-in order and routing regions
    blocks = plan_blocks(a.board)
    block_of_ref: dict[str, int] = {}
    for bi, (_, refs) in enumerate(blocks):
        for r in refs:
            block_of_ref.setdefault(r, bi)
    rest = [ref_of[id(fp)] for fp in fps_ if ref_of[id(fp)] not in block_of_ref]
    if rest:
        blocks.append(("the rest", rest))
        for r in rest:
            block_of_ref[r] = len(blocks) - 1
    nb = len(blocks)

    # ---- parts bin: a grid to the right of the board, biggest first, sized to the board's height
    order = sorted(fps_, key=lambda f: -len(kd.all_(f, "pad")))
    n_parts = len(order)
    rows = max(3, int(math.sqrt(n_parts * (by1 - by0) / max(1.0, (bx1 - bx0) * 0.6)) + 0.5))
    cols = math.ceil(n_parts / rows)
    pitch = max(5.0, (by1 - by0) / rows)
    seed = {}
    for i, fp in enumerate(order):
        c, r = i // rows, i % rows
        seed[id(fp)] = (bx1 + 10 + c * pitch, by0 + 2 + r * pitch)
    bin_box = (bx0, by0, bx1 + 10 + cols * pitch, max(by1, by0 + rows * pitch))

    # ---- copper order: zones first; nets grouped by the block most of their pads sit in, in block
    # order (region by region), widest class first inside a block; items grow outward from the net's first pad
    net_pads: dict[str, list[int]] = {}
    for i, q in enumerate(pads):
        if q["net"] and not q["net"].startswith("unconnected-"):
            net_pads.setdefault(q["net"], []).append(i)
    nc = json.loads(p["netclasses"].read_text(encoding="utf-8")) if p["netclasses"].exists() else {}
    cw, cls = {}, {}
    for c in nc.get("classes") or []:
        for n in c.get("nets") or []:
            cw[n] = cw["/" + n] = float(c.get("width_mm") or 0.25)
            cls[n] = cls["/" + n] = str(c.get("name") or "default")
    for n, k in kb.netclass_assignments(p["pro"]).items():      # the project's own assignments fill the gaps
        cls.setdefault(n, k)
        cls.setdefault("/" + n, k)
    for n in (nc.get("plane") or {}).get("nets") or []:
        cls[n] = cls["/" + n] = "plane"

    def net_class(n: str) -> str:
        return cls.get(n) or cls.get(n.lstrip("/")) or "default"

    def net_block(net: str) -> int:
        cnt = Counter(block_of_ref.get(pads[i]["ref"], nb) for i in net_pads.get(net, []))
        return cnt.most_common(1)[0][0] if cnt else nb

    zone_ids = [j for j, it in enumerate(items) if it["tag"] == "zone"]
    by_net: dict[str, list[int]] = {}
    for j, it in enumerate(items):
        if it["tag"] != "zone":
            by_net.setdefault(it["net"], []).append(j)
    # class by class, widest first (the order autolayout_k routes in), and region by region inside a
    # class -- so one net class names a whole stretch of the film instead of flickering per net
    net_order = sorted(by_net, key=lambda n: (-cw.get(n, 0.25), net_class(n), net_block(n), n))
    route_seq: list[int] = []
    for n in net_order:
        ids = net_pads.get(n) or []
        if ids:
            blk = net_block(n)
            first = next((i for i in ids if block_of_ref.get(pads[i]["ref"]) == blk), ids[0])
            ox, oy = pads[first]["x"], pads[first]["y"]
        else:
            ox, oy = 0.0, 0.0

        def dist(j):
            it = items[j]
            pt = it.get("at") or it["pts"][0]
            return math.hypot(pt[0] - ox, pt[1] - oy)
        route_seq += sorted(by_net[n], key=dist)
    print(f"{len(fps_)} parts in {nb} block(s); {len(zone_ids)} zone(s), {len(route_seq)} copper item(s) in {len(net_order)} net(s)")

    # ---- fonts, schematic (only for --left schematic)
    def _font(px: int):
        try:
            return ImageFont.truetype("arial.ttf", px)
        except OSError:
            return ImageFont.load_default()
    font, small = _font(26), _font(20)
    fonts = [_font(px) for px in (26, 24, 22, 20, 18)]     # the status SHRINKS to fit before it is cut
    sch_img = None
    if a.left == "schematic":
        sp = schematic_png(a.board, work / "sch.png", pane_w)
        sch_img = Image.open(sp).convert("RGB") if sp else None

    # ---- frame plan: each entry = (pcb path, left png path, status text, progress)
    frames: list[dict] = []
    conn = bv.Connectivity(pads, items)
    frames_total = a.frames_spread + a.frames_place + a.frames_route + a.frames_pour + a.frames_silk
    pos_cache: dict[int, tuple[float, float]] = {}

    stack = stackup_node(copper, a.mask_color) if (a.mask_color and a.mask_color != "none") else None

    # The board's OWN artwork -- the logos, the title, the connector labels -- is applied last, the
    # way it is in fabrication: copper, then mask, then silkscreen. Ordered so each logo draws as a
    # piece rather than scattering: by layer, then by position along the board.
    free_silk = []
    for n in root:
        if not (isinstance(n, list) and kd.tag(n) in
                ("gr_poly", "gr_text", "gr_line", "gr_arc", "gr_rect", "gr_circle", "gr_curve")):
            continue
        ln = kd.first(n, "layer")
        if ln is None or str(kd.atoms(ln)[0]) not in ("F.SilkS", "B.SilkS"):
            continue
        u = kd.first(n, "uuid")
        if u is not None:
            free_silk.append((str(kd.atoms(ln)[0]), str(kd.atoms(u)[0]), n))
    free_silk.sort(key=lambda t: t[0])
    silk_uuids = [t[1] for t in free_silk]
    silk_nodes = {t[1]: t[2] for t in free_silk}

    def write_pcb(idx: int, shown: set[int], silk: set[str] | None = frozenset()) -> Path:
        root2 = [n for n in root if not (isinstance(n, list) and kd.tag(n) in COPPER_TAGS)]
        if silk is not None:
            hide = {id(v) for k, v in silk_nodes.items() if k not in silk}
            root2 = [n for n in root2 if id(n) not in hide]
        if stack is not None:
            setup = kd.first(root2, "setup")
            if setup is not None and kd.first(setup, "stackup") is None:
                setup.insert(1, stack)
        for j in sorted(shown):
            root2.append(node_of_item[j])
        fpcb = work / f"f_{idx:04d}.kicad_pcb"
        kd.save(fpcb, root2)
        return fpcb

    def left_png(idx: int, view_box, shown_items: list[int], rats, status: str,
                 silk: set[str] | None = frozenset()) -> Path:
        view = bv.View(view_box, pane_w, pane_h, margin_mm=6.0)
        img = bv.draw(final, view, pads=pads, items=[items[j] for j in shown_items], rats=rats,
                      free_gfx=silk)
        fp_ = work / f"l_{idx:04d}.png"
        img.save(fp_)
        return fp_

    def set_parts(t_of_block) -> dict[int, tuple[float, float]]:
        """Move every footprint to its interpolated pose; return pad positions for the rat's nest."""
        disp = {}
        for fp in fps_:
            k = id(fp)
            x1, y1, r1 = poses[k]
            x0, y0 = seed[k]
            t = t_of_block(block_of_ref.get(ref_of[k], nb))
            kd.set_at(fp, round(x0 + (x1 - x0) * t, 3), round(y0 + (y1 - y0) * t, 3), r1)
            disp[k] = ((x0 - x1) * (1 - t), (y0 - y1) * (1 - t))
        return {i: (q["x"] + disp[pad_fp[i]][0], q["y"] + disp[pad_fp[i]][1]) for i, q in enumerate(pads) if pad_fp[i] in disp}

    idx = 0
    # spread: everything in the bin, full rat's nest
    pos = set_parts(lambda b: 0.0)
    rats = bv.full_ratsnest(pads, None, pos)
    for k in range(a.frames_spread):
        frames.append({"pcb": write_pcb(idx, set()), "left": left_png(idx, bin_box, [], rats, "netlist"),
                       "status": "netlist loaded      %d footprints      %d nets" % (len(fps_), len(net_pads)),
                       "counter": "%d connections" % len(rats), "progress": idx / frames_total})
        idx += 1
    # placement: block by block
    D = 0.35
    for k in range(1, a.frames_place + 1):
        t = k / a.frames_place
        def t_of_block(b, t=t):
            s0 = (b / max(1, nb)) * (1 - D)
            return ease((t - s0) / D)
        pos = set_parts(t_of_block)
        rats = bv.full_ratsnest(pads, None, pos)
        active = [name for bi, (name, _) in enumerate(blocks) if 0 < t_of_block(bi) < 1]
        status = ("placing      " + ", ".join(active[:3])) if active else "placement done"
        frames.append({"pcb": write_pcb(idx, set()), "left": left_png(idx, bin_box, [], rats, status, set()),
                       "status": status, "counter": "%d connections" % len(rats), "progress": idx / frames_total})
        idx += 1
        print(f"  placement {k}/{a.frames_place}", end="\r")
    print()
    set_parts(lambda b: 1.0)
    # routing: net class by net class, the view zooming from the parts bin onto the outline as it starts.
    # The PLANES are not here -- they are poured at the end (below): a zone's filled polygon already
    # carries the clearance voids of every trace that will cross it, so pouring first shows a plane full
    # of holes round copper that has not been drawn yet.
    shown: set[int] = set()
    ZOOM_IN = max(1, min(14, a.frames_route // 6))
    total = len(route_seq)
    for k in range(1, a.frames_route + 1):
        n_show = int(round(total * ease(k / a.frames_route)))
        for j in route_seq[:n_show]:
            if j not in shown:
                shown.add(j); conn.add(j)
        rats = bv.full_ratsnest(pads, conn)
        cur = items[route_seq[min(n_show, total) - 1]] if n_show else None
        if cur:
            wid = cw.get(cur["net"]) or cw.get(cur["net"].lstrip("/")) or cur.get("w") or 0.0
            wtxt = ("  %.3g mm" % wid) if wid else ""
            status = ("%s net class      %s%s         %s   %s"
                      % (a.copper_label, net_class(cur["net"]), wtxt, cur["net"], cur["layers"][0]))
        else:
            status = a.copper_label
        view_box = bv.blend(bin_box, board_box, ease(k / ZOOM_IN)) if k <= ZOOM_IN else board_box
        frames.append({"pcb": write_pcb(idx, shown, set()), "left": left_png(idx, view_box, sorted(shown), rats, status, set()),
                       "status": status if k < a.frames_route else "routed",
                       "counter": "%d left" % len(rats), "progress": idx / frames_total})
        idx += 1
        print(f"  copper {k}/{a.frames_route}", end="\r")
    print()
    # the planes, last: each zone's fill lands whole, and the rat's nest of the plane nets collapses
    for k in range(1, a.frames_pour + 1):
        n_z = int(round(len(zone_ids) * ease(k / a.frames_pour)))
        for j in zone_ids[:n_z]:
            if j not in shown:
                shown.add(j); conn.add(j)
        rats = bv.full_ratsnest(pads, conn)
        zn = sorted({items[j]["net"].lstrip("/") for j in zone_ids[:n_z] if items[j]["net"]})
        status = ("pouring copper planes      " + ", ".join(zn[:4])) if zn else "pouring copper planes"
        frames.append({"pcb": write_pcb(idx, shown, set()), "left": left_png(idx, board_box, sorted(shown), rats, status, set()),
                       "status": status if k < a.frames_pour else "poured",
                       "counter": "%d left" % len(rats), "progress": idx / frames_total})
        idx += 1
        print(f"  pour {k}/{a.frames_pour}", end="\r")
    print()
    # the silkscreen, last of all: the logos and the board's lettering land on the finished copper
    for k in range(1, a.frames_silk + 1):
        n_s = int(round(len(silk_uuids) * ease(k / a.frames_silk)))
        silk = set(silk_uuids[:n_s])
        status = "silkscreen      logos, board name, connector labels"
        frames.append({"pcb": write_pcb(idx, shown, silk),
                       "left": left_png(idx, board_box, sorted(shown), rats, status, silk),
                       "status": status if k < a.frames_silk else "silkscreen",
                       "counter": "%d left" % len(rats), "progress": idx / frames_total})
        idx += 1
        print(f"  silk {k}/{a.frames_silk}", end="\r")
    print()
    print(f"{len(frames)} board states written; rendering 3D with {a.workers} worker(s) ...")

    # ---- the camera: one zoom for every frame, so the board does not swim
    if str(a.zoom).strip().lower() in ("auto", "fit"):
        zoom = fit_zoom(frames[-1]["pcb"], work, a.rotate, not a.no_perspective, pane_w, pane_h, src.parent, a.fit)
        print(f"3D zoom: {zoom} (fitted to {a.fit:.0%} of the pane)")
    else:
        zoom = float(a.zoom)

    # ---- 3D renders in parallel
    def r3d(f):
        png = f["pcb"].with_suffix(".png")
        render_board(f["pcb"], png, a.rotate, zoom, not a.no_perspective, pane_w, pane_h, src.parent,
                     stackup_colors=bool(a.mask_color and a.mask_color != "none"))
        return png
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        for i, png in enumerate(ex.map(r3d, frames)):
            frames[i]["right"] = png
            print(f"  3D {i + 1}/{len(frames)}", end="\r")
    print()

    # ---- composite
    def composite(f, i: int) -> Path:
        canvas = Image.new("RGB", (a.width, a.height), (0, 16, 35))
        x2, y2 = (0, BAR + pane_h) if tall else (pane_w, 0)      # where the 3D pane goes
        if sch_img is not None:
            s = sch_img.copy(); s.thumbnail((pane_w - 16, pane_h - 16))
            canvas.paste(s, (8, BAR + (pane_h - s.height) // 2))
        else:
            canvas.paste(Image.open(f["left"]).convert("RGB"), (0, BAR))
        canvas.paste(Image.open(f["right"]).convert("RGB"), (x2, y2))
        d = ImageDraw.Draw(canvas, "RGBA")
        d.rectangle([0, 0, a.width, 44], fill=(0, 0, 0, 140) if not tall else (0, 0, 0, 255))
        rt = f.get("counter") or ""
        rtw = d.textlength(rt, font=font) if rt else 0
        # stacked, the caption owns the full width minus the counter; side by side it must stay
        # inside the 2D pane or it crosses the divider into the 3D one
        limit = (a.width - 32 - rtw - 24) if tall else (pane_w - 40)
        left = f"{caption}   |   {f['status']}"
        fnt = next((q for q in fonts if d.textlength(left, font=q) <= limit), fonts[-1])
        while d.textlength(left, font=fnt) > limit and len(left) > 12:
            left = left[:-2]
        d.text((16, 9 + (26 - fnt.size) // 2), left, fill=(235, 235, 235), font=fnt)
        if rt:
            d.text((a.width - 16 - rtw, 9), rt, fill=(150, 210, 165), font=font)
        d.rectangle([0, a.height - 6, int(a.width * f["progress"]), a.height], fill=(90, 200, 120, 255))
        if tall:
            d.line([(0, y2), (a.width, y2)], fill=(60, 66, 80), width=2)
        else:
            d.line([(pane_w, 0), (pane_w, a.height)], fill=(60, 66, 80), width=2)
        fp_ = work / f"frame_{i:04d}.png"
        canvas.save(fp_)
        return fp_
    n = 0
    for i, f in enumerate(frames):
        composite(f, n); n += 1
    last = frames[-1]
    for _ in range(a.hold):
        composite({**last, "progress": 1.0}, n); n += 1
    # ---- encode
    ff = ffmpeg_exe()
    subprocess.run([ff, "-y", "-framerate", str(a.fps), "-i", str(work / "frame_%04d.png"), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-crf", "20", str(out)], capture_output=True, text=True, timeout=1800)
    print(f"{n} frames -> {out} ({out.stat().st_size // 1024} KB)" if out.exists() else "ffmpeg failed")
    if not a.keep_frames:
        for f in list(work.glob("frame_*.png")) + list(work.glob("f_*.kicad_pcb")) + list(work.glob("l_*.png")) + list(work.glob("f_*.png")):
            f.unlink()
    return 0


if __name__ == "__main__":
    sys.exit(main())
