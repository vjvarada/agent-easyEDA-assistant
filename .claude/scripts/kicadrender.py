#!/usr/bin/env python3
"""kicadrender.py -- pictures of a KiCad board/sheet for in-chat verification (the fork's
stand-in for the preview panel): 3D raytraced views and 2D top/bottom views via kicad-cli.

    python kicadrender.py --board <b>                  # .tmp/<b>-top.png + -iso.png
    python kicadrender.py --board <b> --view bottom
    python kicadrender.py --board <b> --view iso --zoom 1.4 -o out.png
    python kicadrender.py --board <b> --sch            # schematic -> .tmp/<b>-sch.svg (kicad-cli)

Views: top (orthographic-ish from above, silk readable), bottom, iso (the raytraced 3D with STEP
models). `kicad-cli pcb render` is the only PNG path on 10.x; the 2D SVG export has no raster
form, so "top" is a render with the camera straight down.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import kicadlib  # noqa: E402
import kicadboard as kb  # noqa: E402
from kicadcli import KicadCli  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

VIEWS = {
    "top": ["--side", "top", "--rotate", "0,0,0", "--zoom", "1.0"],
    "bottom": ["--side", "bottom", "--rotate", "0,0,0", "--zoom", "1.0"],
    "iso": ["--side", "top", "--rotate", "-30,20,0", "--zoom", "1.3"],
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--view", choices=list(VIEWS), action="append")
    ap.add_argument("--zoom", type=float)
    ap.add_argument("--width", type=int, default=1400)
    ap.add_argument("--height", type=int, default=1000)
    ap.add_argument("--sch", action="store_true")
    ap.add_argument("-o", "--out")
    ap.add_argument("--check", action="store_true",
                    help="do not render: report which existing pictures of this board are STALE")
    a = ap.parse_args()
    bd = kicadlib.board_dir(a.board)
    tmp = HERE.parents[1] / ".tmp"
    tmp.mkdir(exist_ok=True)
    pcb_file = bd / f"{a.board}.kicad_pcb"
    if a.check:
        rows = []
        for png in sorted(list(tmp.glob("*.png")) + list((HERE.parents[1] / "outputs").rglob("*.png"))):
            f = kb.png_freshness(png)
            if f["board"] == a.board:
                rows.append((f["stale"], png))
        if not rows:
            print("no stamped pictures of this board yet (renders made from now on carry the stamp)")
            return 0
        for stale, png in sorted(rows, key=lambda r: (not r[0], str(r[1]))):
            print("%-6s %s" % ("STALE" if stale else "ok", png))
        n = sum(1 for st, _ in rows if st)
        print(f"\n{len(rows)} picture(s), {n} stale" + ("  -- re-render before showing any of them" if n else ""))
        return 0
    k = KicadCli()
    if a.sch:
        out = Path(a.out) if a.out else tmp / f"{a.board}-sch.svg"
        k.run(["sch", "export", "svg", "-o", str(out.parent), "--no-background-color", "-e", str(bd / f"{a.board}.kicad_sch")])
        print(f"schematic SVG(s) -> {out.parent}")
        return 0
    views = a.view or ["top", "iso"]
    for v in views:
        args = list(VIEWS[v])
        if a.zoom:
            i = args.index("--zoom"); args[i + 1] = str(a.zoom)
        out = Path(a.out) if (a.out and len(views) == 1) else tmp / f"{a.board}-{v}.png"
        k.run(["pcb", "render", "--width", str(a.width), "--height", str(a.height), *args, "-o", str(out), str(pcb_file)])
        kb.stamp_png(out, pcb_file, a.board)
        print(f"{v}: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
