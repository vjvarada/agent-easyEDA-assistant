#!/usr/bin/env python3
"""kicadstatus.py -- one static status page for a KiCad board: what stage it is in, whether the
sheet has un-absorbed edits, the health check, ERC/DRC counts, BOM stock, and fresh renders.
The fork's replacement for the EasyEDA preview panel: no server, regenerated on demand.

    python kicadstatus.py --board <b>              # -> .tmp/<b>-status.html (open in Simple Browser)
    python kicadstatus.py --board <b> --no-render  # text sections only (fast)

Why a page and not a server: with KiCad the human's view IS pcbnew/eeschema and the design
state IS the files under git; what the panel added -- a glance at agent progress, approvals,
checkpoints -- maps onto `boardstate status` / `boardstate handoff` / git. This page is the
glance.
"""
from __future__ import annotations

import argparse
import base64
import html
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def run(cmd: list[str], env: dict | None = None, timeout: int = 900) -> str:
    r = subprocess.run([sys.executable, *cmd], cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, env={**os.environ, **(env or {})})
    return (r.stdout or "") + (r.stderr or "")


def img_tag(p: Path) -> str:
    if not p.exists():
        return f"<p><i>{html.escape(p.name)} not rendered</i></p>"
    b = base64.b64encode(p.read_bytes()).decode()
    return f'<img src="data:image/png;base64,{b}" style="max-width:100%;border:1px solid #ccc;margin:4px 0">'


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--no-render", action="store_true")
    a = ap.parse_args()
    b = a.board
    S = str(HERE)
    sections = []
    sections.append(("Build state", run([f"{S}/boardstate.py", "status", "--board", b])))
    sections.append(("Health (kicadcheck)", run([f"{S}/kicadcheck.py", "--board", b])))
    sections.append(("Sheet sync (human edits since the baseline)", run([f"{S}/schsync_k.py", "--board", b, "changes"])))
    sections.append(("ERC", run([f"{S}/kicadcli.py", "erc", f"boards/{b}/{b}.kicad_sch"])))
    sections.append(("DRC", run([f"{S}/kicadcli.py", "drc", f"boards/{b}/{b}.kicad_pcb"])))
    sections.append(("Placement gates (placescore)", run([f"{S}/kicadrun.py", "--board", b, "placescore.py"])))
    sections.append(("BOM (local JLCPCB mirror)", run([f"{S}/bomcheck_k.py", "--board", b])))
    tmp = ROOT / ".tmp"
    tmp.mkdir(exist_ok=True)
    pics = ""
    if not a.no_render:
        run([f"{S}/kicadrender.py", "--board", b, "--view", "top", "--view", "iso"])
        pics = "<h2>Board</h2>" + img_tag(tmp / f"{b}-top.png") + img_tag(tmp / f"{b}-iso.png")
        try:
            kc = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "KiCad" / "10.0" / "bin" / "kicad-cli.exe"
            subprocess.run([str(kc), "sch", "export", "svg", "-o", str(tmp), "--no-background-color", "-e",
                            str(ROOT / "boards" / b / f"{b}.kicad_sch")], capture_output=True, timeout=300)
            svg = tmp / f"{b}.svg"
            if svg.exists():
                pics += "<h2>Schematic</h2>" + svg.read_text(encoding="utf-8", errors="replace").split("?>")[-1]
        except Exception:  # noqa: BLE001
            pass
    body = f"<h1>{html.escape(b)} &mdash; {time.strftime('%Y-%m-%d %H:%M')}</h1>"
    for title, text in sections:
        body += f"<h2>{html.escape(title)}</h2><pre>{html.escape(text.strip())}</pre>"
    body += pics
    out = tmp / f"{b}-status.html"
    out.write_text("<!doctype html><meta charset='utf-8'><title>%s status</title>"
                   "<style>body{font:14px system-ui;margin:24px;max-width:1400px}pre{background:#f6f6f6;padding:8px;overflow:auto}"
                   "svg{max-width:100%%;height:auto;border:1px solid #ccc}</style>%s" % (html.escape(b), body), encoding="utf-8")
    print(f"status page -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
