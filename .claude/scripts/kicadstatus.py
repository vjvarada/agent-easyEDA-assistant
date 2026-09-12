#!/usr/bin/env python3
"""kicadstatus.py -- one page for a KiCad board: WHAT JUST CHANGED and by which tool, then the
stage, un-absorbed sheet edits, health, ERC/DRC, BOM stock and renders that are stamped with the
board state they show. The fork's replacement for the EasyEDA preview panel: no server.

    python kicadstatus.py --board <b>               # -> .tmp/<b>-status.html (open in Simple Browser)
    python kicadstatus.py --board <b> --no-render   # text sections only (fast)
    python kicadstatus.py --board <b> --watch 60    # regenerate every 60 s; the page reloads itself

Why a page and not a server: with KiCad the human's view IS pcbnew/eeschema and the design state IS
the files under git; what the panel added -- a glance at agent progress, approvals, checkpoints --
maps onto `boardstate status` / `boardstate handoff` / git. This page is the glance.

The top section is the one the panel never had and this fork needed: `boardlog_k` journals the
pre-image of every board write, so the page can say that pcbplace moved 14 parts, that a 3D offset
changed on one footprint, or that a tool that claimed to do something changed nothing at all. Every
picture carries the sha of the board it was rendered from, and says STALE when that is no longer the
current board -- because a stale render reads as proof, and once was.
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


def badge(png: Path) -> str:
    """Does this picture show the CURRENT board?"""
    try:
        import kicadboard as kb
        f = kb.png_freshness(png)
    except Exception:
        return ""
    if f.get("stale") is None:
        return "<span style='background:#ddd;color:#333;padding:1px 6px;border-radius:3px;font-size:12px'>unstamped</span>"
    if f["stale"]:
        return ("<span style='background:#c0392b;color:#fff;padding:1px 6px;border-radius:3px;font-size:12px'>"
                "STALE &mdash; board has changed since this was rendered</span>")
    return ("<span style='background:#1e8449;color:#fff;padding:1px 6px;border-radius:3px;font-size:12px'>"
            "current (%s)</span>" % f["sha"][:8])


def changes_section(board: str, limit: int = 10) -> str:
    """The board's own history: who wrote it, and what the write actually did."""
    try:
        import boardlog_k as bl
        import kicadboard as kb
    except Exception:
        return "<p>(boardlog unavailable)</p>"
    ents = bl.entries(board)
    if not ents:
        return ("<p>No writes journalled yet. The journal fills as tools write the board &mdash; every "
                "<code>kicaddoc.save()</code> of a file under <code>boards/</code> records its pre-image.</p>")
    P = kb.paths(board)
    live_of = {P["pcb"].name: P["pcb"], P["sch"].name: P["sch"]}
    rows = []
    for i, e in enumerate(ents):
        if i < len(ents) - limit:
            continue
        before = bl.pre_text(board, e["seq"])
        after = None
        for nxt in ents:
            if nxt["seq"] > e["seq"] and nxt["file"] == e["file"]:
                after = bl.pre_text(board, nxt["seq"])
                break
        if after is None:
            f = live_of.get(e["file"])
            after = f.read_text(encoding="utf-8") if (f and f.exists()) else None
        if before is None or after is None:
            desc, cls = "(pre-image pruned)", "#888"
        else:
            d = bl.diff(bl.summarise(before), bl.summarise(after))
            ls = bl.describe(d)
            if bl.is_empty(d):
                desc, cls = "no semantic change", "#888"
            else:
                desc, cls = "<br>".join(html.escape(q.strip()) for q in ls[:8]), "#111"
        rows.append("<tr><td>%d</td><td>%s</td><td><code>%s</code></td><td style='color:%s'>%s</td></tr>"
                    % (e["seq"], time.strftime("%H:%M:%S", time.localtime(e["ts"])),
                       html.escape(e["tool"][:70]), cls, desc))
    return ("<table style='border-collapse:collapse;width:100%'>"
            "<tr style='text-align:left;border-bottom:1px solid #ccc'><th>#</th><th>time</th><th>tool</th>"
            "<th>what it did to the board</th></tr>" + "".join(reversed(rows)) + "</table>"
            "<p style='color:#666;font-size:13px'>Newest first. "
            "<code>boardlog_k.py --board %s --render N</code> puts any one of these side by side as a picture.</p>"
            % html.escape(board))


def img_tag(p: Path) -> str:
    if not p.exists():
        return f"<p><i>{html.escape(p.name)} not rendered</i></p>"
    b = base64.b64encode(p.read_bytes()).decode()
    return f'<img src="data:image/png;base64,{b}" style="max-width:100%;border:1px solid #ccc;margin:4px 0">'


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--no-render", action="store_true")
    ap.add_argument("--watch", type=int, metavar="SECONDS",
                    help="regenerate every SECONDS until interrupted; the page reloads itself")
    ap.add_argument("--last", type=int, default=10, help="how many journalled writes to show")
    a = ap.parse_args()
    if a.watch:
        print(f"watching {a.board}; regenerating every {a.watch}s (Ctrl+C to stop)")
        while True:
            build(a)
            try:
                time.sleep(a.watch)
            except KeyboardInterrupt:
                return 0
    return build(a)


def build(a) -> int:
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
        pics = "<h2>Board</h2>"
        for v in ("top", "iso"):
            f = tmp / f"{b}-{v}.png"
            pics += f"<p>{v} {badge(f)}</p>" + img_tag(f)
        try:
            kc = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "KiCad" / "10.0" / "bin" / "kicad-cli.exe"
            subprocess.run([str(kc), "sch", "export", "svg", "-o", str(tmp), "--no-background-color", "-e",
                            str(ROOT / "boards" / b / f"{b}.kicad_sch")], capture_output=True, timeout=300)
            svg = tmp / f"{b}.svg"
            if svg.exists():
                pics += "<h2>Schematic</h2>" + svg.read_text(encoding="utf-8", errors="replace").split("?>")[-1]
        except Exception:  # noqa: BLE001
            pass
    body = f"<h1>{html.escape(b)} &mdash; {time.strftime('%Y-%m-%d %H:%M:%S')}</h1>"
    body += "<h2>What changed</h2>" + changes_section(b, a.last)
    for title, text in sections:
        body += f"<h2>{html.escape(title)}</h2><pre>{html.escape(text.strip())}</pre>"
    body += pics
    out = tmp / f"{b}-status.html"
    refresh = f"<meta http-equiv='refresh' content='{a.watch}'>" if getattr(a, "watch", None) else ""
    out.write_text("<!doctype html><meta charset='utf-8'>%s<title>%s status</title>"
                   "<style>body{font:14px system-ui;margin:24px;max-width:1400px}pre{background:#f6f6f6;padding:8px;overflow:auto}"
                   "table{font-size:13px}td,th{padding:4px 8px;vertical-align:top;border-bottom:1px solid #eee}"
                   "svg{max-width:100%%;height:auto;border:1px solid #ccc}</style>%s"
                   % (refresh, html.escape(b), body), encoding="utf-8")
    print(f"status page -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
