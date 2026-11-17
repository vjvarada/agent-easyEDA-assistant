#!/usr/bin/env python3
"""kicadpreview.py -- the live panel for the KiCad fork: schematic AND board, in a browser,
refreshing themselves as the files on disk change.

    python .claude/scripts/kicadpreview.py                 # all boards, :3838
    python .claude/scripts/kicadpreview.py --board n600 --port 4000
    python .claude/scripts/kicadpreview.py --once           # build artifacts, don't serve

WHY THIS EXISTS. The EasyEDA branch has `preview/` on :3737, which is a Node service talking to
a bridge. This branch has no bridge, so that panel was never ported and the only views were
pcbnew/eeschema (human) and kicadrender/kicadstatus (agent, still pictures). That leaves nobody
able to WATCH a board change while an agent works on it. This is that panel, files-first: it
watches `boards/<b>/*.kicad_sch` and `*.kicad_pcb` and rebuilds two artifacts when they move.

It is deliberately stdlib-only -- no npm, no vite, no node_modules. `boardview_k.py` rasterises
the board in ~1.5 s without pcbnew, and `kicad-cli sch export svg` draws the sheet.

THE PAPER TRAP (why the schematic is not just exported straight). schgen_k tags every sheet
`(paper "A3")` while the solver lays blocks out over a canvas metres tall -- stratos2-comms is
756 x 2576 mm, the avionics board 785 x 2901 mm. eeschema's canvas is unbounded so a human never
notices, but EVERY kicad-cli export clips to that A3 frame and yields a near-empty page. So the
sheet is copied to .tmp, the paper is re-tagged to the measured content extent, and the copy is
exported. The board's own file is never touched.

EASYEDA BOARDS (2026-09-17). A `boards/<b>/` with `plan.json` and no `.kicad_sch`/`.kicad_pcb` is
an EasyEDA Pro board, and the panel serves it with the same features from the files the EasyEDA
chain already writes -- never the bridge, so it keeps working with no EasyEDA open. Schematic:
`live.json` (schwatch/schsync's mirror of the sheet) rendered by `schlive.py` when it exists, else
the PLAN -- `layout-preview.svg` from schpreview, re-rendered from `ir.json` when the svg is older
than it. Board: `<b>.snapshot.json` (placescore --save) drawn by `boardview_k.py --snapshot`
(pads from the EasyEDA footprint cache, the same `pcbblocks.json` frames). Search index: IR parts +
frames + the svg's own <text>. Watched files: live.json, changes.json, ir.json, layout-preview.svg,
<b>.snapshot.json. The status strip says LIVE or PLAN.

MULTI-PAGE EASYEDA SHEETS (2026-11-16). An IR with `pages` is served page by page (see
page_manifest / build_pages): each page from its own EasyEDA mirror (live-<uuid8>.json, matched to
its plan page by the designators on it) or else from its plan render, with a tab strip, per-page
view memory, a block list grouped by page and a search that spans every page. KiCad hierarchical
sheets are not paged yet.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import gzip
import hashlib
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
BOARDS = ROOT / "boards"
OUT = ROOT / ".tmp" / "preview"
sys.path.insert(0, str(HERE))

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PAPER_MARGIN = 20.0          # mm around the content
PAPER_MAX = 3000.0           # kicad-cli refuses much beyond this
POLL_SECONDS = 1.5


def kicad_cli() -> str | None:
    try:
        from kicadcli import find_kicad_cli
        return str(find_kicad_cli())
    except Exception:
        return shutil.which("kicad-cli")


def sig(p: Path) -> str:
    try:
        st = p.stat()
        return f"{int(st.st_mtime_ns)}:{st.st_size}"
    except OSError:
        return ""


def board_kind(board: str) -> str | None:
    """'kicad' (a sheet or a pcb file), 'easyeda' (a plan.json and neither), else None."""
    d = BOARDS / board
    if (d / f"{board}.kicad_sch").exists() or (d / f"{board}.kicad_pcb").exists():
        return "kicad"
    if (d / "plan.json").exists():
        return "easyeda"
    return None


def discover() -> list[str]:
    if not BOARDS.is_dir():
        return []
    out = []
    # `is_dir()`, not a real-directory scan: `boards/stratos2-comms` (and stratos2-avionics) are
    # directory JUNCTIONS into the product repo, and a scan that matched real directories only
    # hid a junctioned board once (CLAUDE.md, "The running server is a snapshot").
    for d in sorted(BOARDS.iterdir()):
        if not d.is_dir():
            continue
        if board_kind(d.name):
            out.append(d.name)
    return out


PCB_SRC = {"snap", "copper", "pcb"}        # sources() keys that feed the BOARD; the rest feed the sheet


def sources(board: str) -> dict[str, Path]:
    """The files whose mtime+size the watcher polls for this board."""
    d = BOARDS / board
    if board_kind(board) == "easyeda":
        src = {"live": d / "live.json", "changes": d / "changes.json", "ir": d / "ir.json",
               "plan_svg": d / "layout-preview.svg", "snap": d / f"{board}.snapshot.json",
               # the COPPER. A placement snapshot carries parts and the outline and
               # nothing else, so without this the hub can only ever show an EasyEDA
               # board unrouted -- which reads as "the hub is not updating" the moment
               # anyone starts routing (user, 2026-09-20).
               "copper": d / f"{board}.copper.json"}
        # MULTI-PAGE inputs: schwatch mirrors each page it syncs to live-<uuid8>.json (+
        # changes-<uuid8>.json) and schpreview writes layout-preview-<key>.svg for every page after
        # the first. A glob and a stat each, so the 1.5 s poll stays cheap.
        for pat in ("live-*.json", "changes-*.json", "layout-preview-*.svg"):
            for p in d.glob(pat):
                src[p.name] = p
        return src
    return {"sch": d / f"{board}.kicad_sch", "pcb": d / f"{board}.kicad_pcb"}


# ---- schematic PAGES (EasyEDA multi-page boards) ------------------------------------------
# A multi-page plan (`ir.json` `pages`) is drawn as one EasyEDA document per page, and every page
# restarts at the sheet origin. The hub used to read only `live.json` / `layout-preview.svg`, and
# `live.json` is not "the schematic" -- it is WHICHEVER PAGE SYNCED LAST (schwatch follows the
# active tab). So the panel showed one page out of four, with no hint the others existed, and
# silently swapped it for another page whenever someone clicked a different tab in EasyEDA (seen
# on stratos2-compute, 2026-11-16: Power, then CM5, a minute apart, under one unchanged view).
#
# Each page is now built on its own from its own inputs: the page's live mirror
# (`live-<uuid8>.json`, rendered by schlive with its own `changes-<uuid8>.json`) when EasyEDA has
# it, else the page's plan render. Which mirror is which page is decided by the PARTS on it --
# schgen forces designator == IR id, so each mirror's designators vote for the plan page they
# belong to (46 of 46 on the Compute power page). Page ORDER is the bridge's business, and the hub
# never calls the bridge; a vote needs no order and survives a renamed or reordered tab.
LIVE_MIRROR = re.compile(r"^live-([0-9a-f]{8})\.json$")
_JSON_CACHE: dict[str, tuple[str, object]] = {}


def _json(p: Path | None):
    """Parsed JSON, cached on (mtime, size): the manifest re-reads the IR and every mirror."""
    if p is None:
        return None
    s = sig(p)
    if not s:
        return None
    hit = _JSON_CACHE.get(str(p))
    if hit and hit[0] == s:
        return hit[1]
    try:
        v = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        v = None
    _JSON_CACHE[str(p)] = (s, v)
    return v


def safe_key(k: str) -> str:
    """A page key as a file-name fragment (keys are plan identifiers, but they arrive in URLs)."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(k))[:48] or "_"


def page_manifest(board: str) -> list[dict]:
    """The schematic's pages in plan order, each with the files that draw it; [] for one sheet.

    Row: key, title, n (1-based), plan (its layout-preview svg), live / changes (the newest
    mirror whose parts vote for this page, or None), u8. A mirror whose parts the plan does not
    know at all becomes an extra row after the planned ones -- a page EasyEDA has and the plan
    does not is worth seeing, not dropping. KiCad multi-sheet boards are not paged here yet.
    """
    if board_kind(board) != "easyeda":
        return []
    d = BOARDS / board
    ir = _json(d / "ir.json") or {}
    pages = [p for p in (ir.get("pages") or []) if isinstance(p, dict) and p.get("key")]
    if not pages:
        return []
    keys = [p["key"] for p in pages]
    page_of = {str(p["id"]): (p.get("page") or keys[0])
               for p in ir.get("parts") or [] if p.get("id")}
    out: list[dict] = []
    for i, pg in enumerate(pages):
        k = pg["key"]
        out.append({"key": k, "title": pg.get("title") or k, "n": i + 1,
                    "plan": d / ("layout-preview.svg" if i == 0 else f"layout-preview-{k}.svg"),
                    "live": None, "changes": None, "u8": ""})
    by = {e["key"]: e for e in out}
    for m in sorted(d.glob("live-*.json")):
        mm = LIVE_MIRROR.match(m.name)
        live = _json(m) if mm else None
        if not isinstance(live, dict) or not live.get("parts"):
            continue
        votes: dict[str, int] = {}
        for p in live["parts"]:
            k = page_of.get(str(p.get("des")))
            if k:
                votes[k] = votes.get(k, 0) + 1
        u8 = mm.group(1)
        if votes:
            e = by[max(votes, key=lambda k: (votes[k], -keys.index(k)))]
        else:
            k = "live-" + u8
            e = by.get(k) or {"key": k, "title": f"EasyEDA page {u8} (not in the plan)",
                              "n": len(out) + 1, "plan": None, "live": None, "changes": None, "u8": ""}
            if k not in by:
                out.append(e)
                by[k] = e
        # two mirrors for one page (the sheet was regenerated as a new document): the newest wins
        if e["live"] is None or m.stat().st_mtime > e["live"].stat().st_mtime:
            ch = d / f"changes-{u8}.json"
            e.update(live=m, u8=u8, changes=ch if ch.exists() else None)
    # The unsuffixed changes.json always describes live.json's page, and a rebaseline re-diff
    # used to rewrite only that one (schwatch.redo_diff, fixed 2026-11-16; a watcher started
    # before the fix still does). For that page, the newer of the two is the verdict.
    last = str(((_json(d / "live.json") or {}).get("doc") or {}).get("uuid", ""))[:8]
    plain = d / "changes.json"
    for e in out:
        if last and e["u8"] == last and plain.exists() and \
                (e["changes"] is None or plain.stat().st_mtime > e["changes"].stat().st_mtime):
            e["changes"] = plain
    return out


def content_extent(sch: Path) -> tuple[float, float]:
    """Measured bbox of everything drawn on the sheet, in mm."""
    txt = sch.read_text(encoding="utf-8", errors="replace")
    xs: list[float] = []
    ys: list[float] = []
    for m in re.finditer(r"\(xy (-?[\d.]+) (-?[\d.]+)\)", txt):
        xs.append(float(m.group(1)))
        ys.append(float(m.group(2)))
    for m in re.finditer(r"\n\t\t\(at (-?[\d.]+) (-?[\d.]+)", txt):
        xs.append(float(m.group(1)))
        ys.append(float(m.group(2)))
    # Block frames are top-level (rectangle (start ..) (end ..)) and are the OUTERMOST
    # thing on the sheet -- the frame is drawn round its parts, so its corner is past
    # every (xy) and (at) inside it. Omitting them clipped the last ~1.6 mm of the
    # bottom frame off every export (measured on stratos2-comms: content 2589.53 mm,
    # paper tagged 2587.93).
    for m in re.finditer(r"\n\t\t\((?:start|end) (-?[\d.]+) (-?[\d.]+)\)", txt):
        xs.append(float(m.group(1)))
        ys.append(float(m.group(2)))
    if not xs:
        return 420.0, 297.0
    w = max(xs) + PAPER_MARGIN
    h = max(ys) + PAPER_MARGIN
    return min(max(w, 210.0), PAPER_MAX), min(max(h, 148.0), PAPER_MAX)


def _hhmm(p: Path) -> str:
    try:
        return time.strftime("%H:%M", time.localtime(p.stat().st_mtime))
    except OSError:
        return "?"


SVG_BOX_ANY = re.compile(r'viewBox="(-?[\d.]+)\s+(-?[\d.]+)\s+([\d.]+)\s+([\d.]+)"')
SCH_SRC: dict[str, str] = {}      # board -> "live" | "plan": which sheet the served svg shows


def build_sch_easyeda(board: str, dest: Path) -> tuple[bool, str]:
    """The EasyEDA sheet as the chain's own renderers draw it -- no bridge, files only.

    LIVE wins when `live.json` exists: it is the sheet as EasyEDA actually has it (schwatch/
    schsync), and `schlive.py` draws it with every detected edit ringed. Otherwise the PLAN:
    `layout-preview.svg` (schpreview's output) when it is at least as new as `ir.json`, else
    schpreview is re-run on the IR into .tmp (25 s on a 300-part sheet -- the wiring solver, not
    the drawing -- which is why the svg on disk is preferred while it is current). The renderers
    are run as subprocesses so an import that reaches for the bridge can never take the panel
    down with it.
    """
    src = sources(board)
    work = dest / "_sheet"
    work.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    env.pop("AGENT_CACHE_DIR", None)          # the EasyEDA symbol cache, whatever the shell inherited
    svg_txt, tag, notes = None, "", []
    if src["live"].exists():
        out = work / "live.svg"
        cmd = [sys.executable, str(HERE / "schlive.py"), str(src["live"]), "-o", str(out)]
        if src["changes"].exists():
            cmd += ["--changes", str(src["changes"])]
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=str(ROOT), env=env)
        if r.returncode == 0 and out.exists():
            svg_txt = out.read_text(encoding="utf-8", errors="replace")
            tag = f"LIVE sheet (live.json {_hhmm(src['live'])})"
            SCH_SRC[board] = "live"
        else:
            notes.append("schlive failed: " + (r.stderr or r.stdout or "?").strip()[-160:])
    if svg_txt is None:
        ir, plan_svg = src["ir"], src["plan_svg"]
        fresh = plan_svg.exists() and (not ir.exists() or plan_svg.stat().st_mtime >= ir.stat().st_mtime)
        if ir.exists() and not fresh:
            out = work / "plan.svg"
            r = subprocess.run([sys.executable, str(HERE / "schpreview.py"), str(ir), "-o", str(out)],
                               capture_output=True, text=True, cwd=str(ROOT), env=env)
            if r.returncode == 0 and out.exists():
                svg_txt = out.read_text(encoding="utf-8", errors="replace")
                tag = f"PLAN (rendered from ir.json {_hhmm(ir)})"
            else:
                notes.append("schpreview failed: " + (r.stderr or r.stdout or "?").strip()[-160:])
        if svg_txt is None and plan_svg.exists():
            svg_txt = plan_svg.read_text(encoding="utf-8", errors="replace")
            tag = f"PLAN (layout-preview.svg {_hhmm(plan_svg)})" + ("" if fresh else " -- OLDER than ir.json")
        if svg_txt is not None:
            SCH_SRC[board] = "plan"
    if svg_txt is None:
        return False, "no live.json / ir.json / layout-preview.svg yet" + (" -- " + "; ".join(notes) if notes else "")
    (dest / "sch.svg").write_text(_sized(svg_txt), encoding="utf-8")
    return True, tag + (" · " + "; ".join(notes) if notes else "")


def _sized(svg_txt: str) -> str:
    """An explicit size on the root, so the <img>'s natural size IS the viewBox and one sheet
    unit is one pixel; the index then points at the picture without guessing the browser's
    intrinsic-size rule for a size-less svg."""
    m = SVG_BOX_ANY.search(svg_txt[:2000])
    if m and not re.search(r'<svg[^>]*\swidth=', svg_txt[:2000]):
        w, h = float(m.group(3)), float(m.group(4))
        svg_txt = svg_txt.replace("<svg ", f'<svg width="{w:.0f}" height="{h:.0f}" ', 1)
    return svg_txt


def _ir_page(ir: dict, key: str, first: str) -> dict:
    """The IR restricted to one page: its parts and frames (untagged ones belong to page 1, as
    schgen_k and schpreview's part filter have it). Pages restart at the origin, so an index
    built from the whole IR puts every other page's parts on top of this one's."""
    sub = dict(ir)
    sub["parts"] = [p for p in ir.get("parts") or [] if (p.get("page") or first) == key]
    sub["frames"] = [f for f in ir.get("frames") or [] if (f.get("page") or first) == key]
    return sub


def build_pages(board: str, dest: Path, man: list[dict], prev: dict) -> tuple[list[dict], dict, dict]:
    """Build every page whose inputs moved; reuse the rest. Returns (public rows, sch state,
    private rows keyed by page). Per-page files: p-<key>.svg + p-<key>.json in `dest`."""
    d = BOARDS / board
    ir_p = d / "ir.json"
    ir = _json(ir_p) or {}
    first = ((ir.get("pages") or [{}])[0] or {}).get("key", "")
    work = dest / "_sheet"
    work.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    env.pop("AGENT_CACHE_DIR", None)
    notes: list[str] = []
    irm = ir_p.stat().st_mtime if ir_p.exists() else 0.0

    # PLAN pages whose svg is older than the IR: one schpreview run renders EVERY page into .tmp
    # (plan.svg + plan-<key>.svg), and only when the IR changed since the last such run.
    stale = [e for e in man if e["live"] is None and e["plan"] is not None
             and not (e["plan"].exists() and e["plan"].stat().st_mtime >= irm)]
    alt_ok = False
    if stale and ir_p.exists():
        stamp = work / "plan.irsig"
        alt_ok = stamp.exists() and stamp.read_text(encoding="utf-8") == sig(ir_p)
        if not alt_ok:
            r = subprocess.run([sys.executable, str(HERE / "schpreview.py"), str(ir_p),
                                "-o", str(work / "plan.svg")],
                               capture_output=True, text=True, cwd=str(ROOT), env=env)
            alt_ok = r.returncode == 0
            if alt_ok:
                stamp.write_text(sig(ir_p), encoding="utf-8")
            else:
                notes.append("schpreview failed: " + (r.stderr or r.stdout or "?").strip()[-160:])

    last_u8 = str(((_json(d / "live.json") or {}).get("doc") or {}).get("uuid", ""))[:8]
    rows, priv = [], {}
    for e in man:
        plan_src, plan_note = e["plan"], ""
        if e in stale:
            alt = work / ("plan.svg" if e["key"] == first else f"plan-{e['key']}.svg")
            if alt_ok and alt.exists():
                plan_src, plan_note = alt, f"rendered from ir.json {_hhmm(ir_p)}"
            else:
                plan_note = "OLDER than ir.json"
        sk = safe_key(e["key"])
        psig = "|".join([sig(e["live"]) if e["live"] else "", sig(e["changes"]) if e["changes"] else "",
                         sig(plan_src) if plan_src else "", sig(ir_p), e["title"]])
        old = prev.get(e["key"])
        if old and old["sig"] == psig and (dest / f"p-{sk}.svg").exists():
            row = dict(old["row"], n=e["n"], last=bool(e["u8"]) and e["u8"] == last_u8)
            rows.append(row)
            priv[e["key"]] = {"sig": psig, "row": row}
            continue
        svg_txt, src, msg, live = None, "", "", None
        if e["live"] is not None:
            out = work / f"live-{sk}.svg"
            cmd = [sys.executable, str(HERE / "schlive.py"), str(e["live"]), "-o", str(out)]
            if e["changes"] is not None:
                cmd += ["--changes", str(e["changes"])]
            r = subprocess.run(cmd, capture_output=True, text=True, cwd=str(ROOT), env=env)
            if r.returncode == 0 and out.exists():
                svg_txt, src = out.read_text(encoding="utf-8", errors="replace"), "live"
                live = _json(e["live"])
                msg = f"LIVE -- EasyEDA mirror {e['u8']} synced {_hhmm(e['live'])}"
            else:
                notes.append(f"p{e['n']} schlive failed: " + (r.stderr or r.stdout or "?").strip()[-120:])
        if svg_txt is None and plan_src is not None and plan_src.exists():
            svg_txt, src = plan_src.read_text(encoding="utf-8", errors="replace"), "plan"
            msg = (f"PLAN -- {plan_src.name} {_hhmm(plan_src)}" + (f" ({plan_note})" if plan_note else "") +
                   " -- not mirrored from EasyEDA")
        row = {"key": e["key"], "title": e["title"], "n": e["n"], "u8": e["u8"],
               "last": bool(e["u8"]) and e["u8"] == last_u8,
               "lat": round(e["live"].stat().st_mtime, 3) if src == "live" else 0}
        if svg_txt is None:
            row.update(ok=False, src="", tok="", edits=None, blocks=0,
                       msg="nothing to draw yet -- no live mirror and no plan render for this page")
        else:
            svg_txt = _sized(svg_txt)
            idx = easyeda_index(svg_txt, _ir_page(ir, e["key"], first), live, src) or \
                {"w": 0, "h": 0, "frames": [], "labels": [], "units": "units", "src": src}
            ib = json.dumps(idx).encode("utf-8")
            sb = svg_txt.encode("utf-8")
            (dest / f"p-{sk}.svg").write_bytes(sb)
            (dest / f"p-{sk}.json").write_bytes(ib)
            edits = None
            if src == "live" and e["changes"] is not None:
                ch = _json(e["changes"]) or {}
                if ch.get("baseline"):
                    edits = len(ch.get("changes") or [])
            row.update(ok=True, src=src, msg=msg, edits=edits, blocks=len(idx["frames"]),
                       tok=hashlib.sha1(sb + b"\0" + ib).hexdigest()[:12])
        rows.append(row)
        priv[e["key"]] = {"sig": psig, "row": row}

    n_live = sum(1 for r in rows if r["src"] == "live")
    n_plan = sum(1 for r in rows if r["src"] == "plan")
    n_none = sum(1 for r in rows if not r["ok"])
    summary = f"{len(rows)} pages: {n_live} LIVE, {n_plan} PLAN" + (f", {n_none} empty" if n_none else "")
    sch = {"ok": any(r["ok"] for r in rows), "msg": summary + (" · " + "; ".join(notes) if notes else ""),
           "index": f"{sum(r['blocks'] for r in rows)} blocks over {len(rows)} pages", "slim": ""}
    return rows, sch, priv


def build_sch(board: str, dest: Path) -> tuple[bool, str]:
    if board_kind(board) == "easyeda":
        return build_sch_easyeda(board, dest)
    sch = sources(board)["sch"]
    if not sch.exists():
        return False, "no .kicad_sch yet"
    cli = kicad_cli()
    if not cli:
        return False, "kicad-cli not found"
    w, h = content_extent(sch)
    work = dest / "_sheet"
    work.mkdir(parents=True, exist_ok=True)
    copy = work / sch.name
    txt = sch.read_text(encoding="utf-8", errors="replace")
    new, n = re.subn(r'\(paper "[^"]*"(?:\s+[\d.]+\s+[\d.]+)?\)',
                     f'(paper "User" {w:.2f} {h:.2f})', txt, count=1)
    copy.write_text(new if n else txt, encoding="utf-8")
    r = subprocess.run([cli, "sch", "export", "svg", "-o", str(work),
                        "--no-background-color", "-e", str(copy)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return False, (r.stderr or r.stdout or "kicad-cli sch export failed").strip()[-300:]
    svgs = sorted(work.glob("*.svg"))
    if not svgs:
        return False, "kicad-cli produced no SVG"
    shutil.copyfile(svgs[0], dest / "sch.svg")
    return True, f"{w:.0f} x {h:.0f} mm"


# ---- the search index -------------------------------------------------------------
# kicad-cli's SVG export strokes every glyph as paths AND emits an invisible <text> for
# the same string (opacity="0"), so the drawing stays selectable/searchable. Those text
# elements are the gift that makes this panel navigable: their coordinates are the
# SHEET'S OWN MILLIMETRES, identical to the viewBox, verified against the .kicad_sch
# (R_ANT: property at x 113.03, text-anchor=middle x 115.95 - textLength/2 = 113.04).
# So a hit found here can be pointed at on screen without parsing the 4.7 MB SVG in the
# browser.
SVG_TEXT = re.compile(r'<text\s+x="(-?[\d.]+)"\s+y="(-?[\d.]+)"[^>]*>(.*?)</text>', re.S)
SVG_BOX = re.compile(r'viewBox="([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)"')
# A block frame: a TOP-LEVEL rectangle (one tab in) immediately followed by its title
# text. Symbol-internal rectangles are four tabs in and never match.
SCH_FRAME = re.compile(
    r'\n\t\(rectangle\s*\n\t\t\(start (-?[\d.]+) (-?[\d.]+)\)\s*\n\t\t\(end (-?[\d.]+) (-?[\d.]+)\)'
    r'.{0,400}?\n\t\)\n\t\(text "([^"]+)"', re.S)


SVG_DROP = re.compile(r'<(text|desc)\b[^>]*>.*?</\1>', re.S)
SVG_LONG = re.compile(r'(\d+\.\d\d)\d+')


# `kicad-cli` stamps the EXPORT TIME into the svg's <title>, so the file differs on every run
# even when the sheet has not changed. The served artifact's hash is the cache token, so a
# timestamp means the whole 1.7 MB sheet is re-fetched after every rebuild and the panel
# reloads the artwork for nothing. Drop the date; keep the title (fold_svg anchors on it).
SVG_DATE = re.compile(r'\s*date\s+\d{4}-\d\d-\d\dT[\d:.]+\s*(?=</title>)')
SVG_TOK = re.compile(r'<path\s+d="([^"]*)"\s*/>|<g\b([^>]*)>|</g>', re.S)
SVG_FILL = re.compile(r'fill\s*:\s*([^;"]+)')
SVG_STYLE = re.compile(r'<g style="([^"]*)"')


def fold_svg(raw: str) -> str:
    """Collapse the export's one-path-per-SEGMENT into one path per group, and its repeated
    style strings into classes.

    `kicad-cli` writes a separate `<path>` for every single line segment -- including every
    stroke of every stroked glyph -- so stratos2-comms arrives as **45,441 elements in 3,358
    groups**, and the browser pays element cost (parse, style resolution, layout, paint record)
    on every one of them. Each path in a group inherits that group's style, so concatenating
    their `d` data into subpaths of ONE path is the same drawing: `stroke-linecap` and
    `stroke-linejoin` are per-subpath properties, and with no fill there is no fill rule for
    subpaths to interact through.

    That last clause is the entire safety argument, so it is CHECKED rather than assumed: a run
    is folded only while the nearest enclosing `fill:` is `none`. The ~150 groups that really do
    fill (pin circles, the sheet background, a power symbol's green) are left exactly alone.
    """
    out, buf, fill = [], [], ['none']
    pos = 0

    def flush():
        if buf:
            out.append('<path d="' + ''.join(buf) + '"/>')
            buf.clear()

    for m in SVG_TOK.finditer(raw):
        tok = m.group(0)
        if m.start() > pos:
            seg = raw[pos:m.start()]
            if seg.strip():
                flush()
            out.append(seg)
        pos = m.end()
        if tok.startswith('<path'):
            if fill[-1] == 'none':
                buf.append(' '.join(m.group(1).split()) + ' ')
            else:
                flush()
                out.append(tok)
        elif tok.startswith('</g'):
            flush()
            if len(fill) > 1:
                fill.pop()
            out.append(tok)
        else:
            flush()
            f = SVG_FILL.search(m.group(2) or '')
            fill.append(f.group(1).strip() if f else fill[-1])
            out.append(tok)
    flush()
    out.append(raw[pos:])
    folded = ''.join(out)

    # 17 distinct style strings written out 2,725 times is ~300 KB of identical bytes that the
    # style engine also re-parses once per element.
    seen = {}

    def cls(m):
        st = ' '.join(m.group(1).split())
        return '<g class="%s"' % seen.setdefault(st, 's%d' % len(seen))

    folded = SVG_STYLE.sub(cls, folded)
    if seen:
        sheet = '<style>' + ''.join('.%s{%s}' % (n, st) for st, n in seen.items()) + '</style>'
        folded = folded.replace('</title>', '</title>\n' + sheet, 1)
    return folded


def slim_svg(dest: Path) -> str:
    """Take out of the SERVED svg everything only the SERVER needed.

    `kicad-cli` strokes every glyph as paths AND emits an invisible `<text>` carrying the same
    string, so the export stays searchable. `build_index` harvests those into `index.json` -- and
    after that they are pure ballast: the drawing is displayed in an `<img>`, whose SVG DOM the
    page cannot reach at all, so no script can ever read them. On stratos2-comms that is 1,189
    text runs and 1,190 `<desc>` the browser still has to parse and lay out.

    Coordinates are emitted at four decimals -- `1594.7898` -- which is 10 nm on a sheet whose
    finest feature is 0.1 mm. Two decimals is still 100x finer than anything drawn.

    Run AFTER build_index, never before: the index is built from exactly what this removes.

    NOT for an EasyEDA sheet: there the <text> elements ARE the visible labels (schpreview and
    schlive draw text as text, not as stroked paths), and the file is a few hundred KB.
    """
    svg = dest / "sch.svg"
    if not svg.exists() or board_kind(dest.name) == "easyeda":
        return ""
    raw = svg.read_text(encoding="utf-8", errors="replace")
    out = fold_svg(SVG_LONG.sub(r"\1", SVG_DATE.sub("", SVG_DROP.sub("", raw))))
    if len(out) < len(raw):
        svg.write_text(out, encoding="utf-8")
    return f"{len(raw) // 1024} KB -> {len(out) // 1024} KB"


def build_index_easyeda(board: str, dest: Path) -> tuple[bool, str]:
    """The same index.json for an EasyEDA sheet, in SHEET UNITS relative to the picture's
    top-left corner.

    The IR and live.json are y-UP; schpreview/schlive emit svg y = -sheet_y (schpreview.py,
    "sheet extents"), and their viewBox starts at a negative corner. So every coordinate here is
    `x - vx`, `-y - vy` -- the viewBox origin subtracted -- which is what the front end expects
    (it treats (0, 0) as the picture's corner, as kicad-cli's exports have it). Frames: the IR's
    `frames` (name, title, bbox) for the plan; live.json's real rectangles (top-left x/y, w, h)
    for the live sheet, named by the title text sitting inside them (else the IR frame they
    overlap most). Labels: the svg's own <text>, exactly as for KiCad.
    """
    svg = dest / "sch.svg"
    if not svg.exists():
        return False, "no schematic"
    txt = svg.read_text(encoding="utf-8", errors="replace")
    src = sources(board)
    ir = {}
    if src["ir"].exists():
        try:
            ir = json.loads(src["ir"].read_text(encoding="utf-8"))
        except ValueError:
            ir = {}
    live = None
    if SCH_SRC.get(board) == "live" and src["live"].exists():
        try:
            live = json.loads(src["live"].read_text(encoding="utf-8"))
        except ValueError:
            live = {}
    idx = easyeda_index(txt, ir, live, SCH_SRC.get(board, "plan"))
    if idx is None:
        return False, "svg has no viewBox"
    (dest / "index.json").write_text(json.dumps(idx), encoding="utf-8")
    return True, f"{len(idx['labels'])} labels, {len(idx['frames'])} blocks"


def easyeda_index(txt: str, ir: dict, live: dict | None, src: str) -> dict | None:
    """index.json for one EasyEDA sheet (see build_index_easyeda): `ir` is the IR -- or one
    page of it -- and `live` the mirror the svg was drawn from (None for a plan render)."""
    mb = SVG_BOX_ANY.search(txt[:2000])
    if not mb:
        return None
    vx, vy, w, h = (float(mb.group(i)) for i in range(1, 5))
    ir_frames = []
    for f in ir.get("frames") or []:
        b = f.get("bbox")
        if not b or len(b) < 4:
            continue
        ir_frames.append({"n": f.get("title") or f.get("name") or "?",
                          "x1": b[0] - vx, "y1": -b[3] - vy, "x2": b[2] - vx, "y2": -b[1] - vy})
    frames: list[dict] = []
    if src == "live" and live is not None:
        texts = [t for t in (live.get("texts") or []) if t.get("x") is not None and t.get("text")]
        for i, f in enumerate(live.get("frames") or []):
            if f.get("x") is None:
                continue
            fw, fh = abs(float(f["w"])), abs(float(f["h"]))
            top, left = float(f["y"]), float(f["x"])              # top-left, y-up
            r = {"x1": left - vx, "y1": -top - vy, "x2": left + fw - vx, "y2": -top + fh - vy}
            # the title is the text nearest the top-left corner, inside the frame
            inside = [t for t in texts if left <= t["x"] <= left + fw and top - fh <= t["y"] <= top]
            name = ""
            if inside:
                t = min(inside, key=lambda t: (t["x"] - left) ** 2 + (t["y"] - top) ** 2)
                name = str(t["text"])
            if not name:
                best, area = None, 0.0
                for g in ir_frames:
                    ov = (max(0.0, min(r["x2"], g["x2"]) - max(r["x1"], g["x1"])) *
                          max(0.0, min(r["y2"], g["y2"]) - max(r["y1"], g["y1"])))
                    if ov > area:
                        best, area = g, ov
                name = best["n"] if best else f"block {i + 1}"
            frames.append({"n": name, **r})
    else:
        frames = ir_frames
    frames.sort(key=lambda f: (f["y1"], f["x1"]))

    def frame_of(x: float, y: float) -> int:
        for i, f in enumerate(frames):
            if f["x1"] <= x <= f["x2"] and f["y1"] <= y <= f["y2"]:
                return i
        return -1

    seen: set[tuple] = set()
    labels: list[list] = []
    for m in SVG_TEXT.finditer(txt):
        s = html.unescape(re.sub(r"<[^>]+>|\s+", " ", m.group(3))).strip()
        if not s:
            continue
        x, y = round(float(m.group(1)) - vx, 2), round(float(m.group(2)) - vy, 2)
        key = (s, x, y)
        if key in seen:
            continue
        seen.add(key)
        labels.append([s, x, y, frame_of(x, y)])
    # the IR's parts by id, for a part the svg names only by a label that is not exactly its id
    for p in ir.get("parts") or []:
        if p.get("x") is None or not p.get("id"):
            continue
        x, y = round(float(p["x"]) - vx, 2), round(-float(p["y"]) - vy, 2)
        key = (str(p["id"]), x, y)
        if key not in seen and not any(L[0] == p["id"] for L in labels):
            seen.add(key)
            labels.append([str(p["id"]), x, y, frame_of(x, y)])
    return {"w": w, "h": h, "frames": frames, "labels": labels, "units": "units", "src": src}


def build_index(board: str, dest: Path) -> tuple[bool, str]:
    """Everything the front end needs to NAVIGATE the sheet: page size in mm, the block
    frames, and every drawn string with its position."""
    if board_kind(board) == "easyeda":
        return build_index_easyeda(board, dest)
    svg = dest / "sch.svg"
    if not svg.exists():
        return False, "no schematic"
    txt = svg.read_text(encoding="utf-8", errors="replace")
    mb = SVG_BOX.search(txt)
    w, h = (float(mb.group(3)), float(mb.group(4))) if mb else (0.0, 0.0)

    frames: list[dict] = []
    sch = sources(board)["sch"]
    if sch.exists():
        for m in SCH_FRAME.finditer(sch.read_text(encoding="utf-8", errors="replace")):
            x1, y1, x2, y2 = (float(m.group(i)) for i in range(1, 5))
            frames.append({"n": m.group(5),
                           "x1": min(x1, x2), "y1": min(y1, y2),
                           "x2": max(x1, x2), "y2": max(y1, y2)})
    frames.sort(key=lambda f: (f["y1"], f["x1"]))

    def frame_of(x: float, y: float) -> int:
        for i, f in enumerate(frames):
            if f["x1"] <= x <= f["x2"] and f["y1"] <= y <= f["y2"]:
                return i
        return -1

    seen: set[tuple] = set()
    labels: list[list] = []
    for m in SVG_TEXT.finditer(txt):
        s = html.unescape(re.sub(r"\s+", " ", m.group(3))).strip()
        if not s:
            continue
        x, y = round(float(m.group(1)), 2), round(float(m.group(2)), 2)
        key = (s, x, y)
        if key in seen:
            continue
        seen.add(key)
        labels.append([s, x, y, frame_of(x, y)])

    (dest / "index.json").write_text(
        json.dumps({"w": w, "h": h, "frames": frames, "labels": labels, "units": "mm"}),
        encoding="utf-8")
    return True, f"{len(labels)} labels, {len(frames)} blocks"


def build_pcb(board: str, dest: Path) -> tuple[bool, str]:
    easyeda = board_kind(board) == "easyeda"
    env = None
    if easyeda:
        snap = sources(board)["snap"]
        if not snap.exists():
            rel = snap.relative_to(ROOT).as_posix() if snap.is_relative_to(ROOT) else snap.as_posix()
            return False, (f"no {snap.name} yet -- `placescore.py --board {board} --save {rel}` "
                           "captures the live PCB (needs the bridge; the panel never calls it)")
        source = ["--snapshot", str(snap)]
        cop = sources(board)["copper"]
        if cop.exists():
            source += ["--geom", str(cop)]
        # the EasyEDA footprint cache, whatever AGENT_CACHE_DIR the shell inherited
        env = dict(os.environ, AGENT_CACHE_DIR=str(HERE / "cache"), PYTHONIOENCODING="utf-8")
    else:
        pcb = sources(board)["pcb"]
        if not pcb.exists():
            return False, "no .kicad_pcb yet -- board starts at stage B"
        source = []
    # `--fit near` and 2000 px: the board and the staging area beside it, sharp enough to read
    # a 0402's designator when zoomed. `--fit all` at 960 px drew a 75 mm board as a 90 px dot
    # whenever one part was left far away, and the picture was unreadable at any zoom.
    # The block boxes are NOT baked into the picture: they ship as frames (mm) plus the mm->px
    # map, and the panel draws them over the raster so any of them can be switched off.
    r = subprocess.run([sys.executable, str(HERE / "boardview_k.py"), "--board", board, *source,
                        "--ratsnest", "--fit", "near", "--size", "2000", "-o", str(dest / "pcb.png"),
                        "--frames-json", str(dest / "pcbblocks.json")],
                       capture_output=True, text=True, cwd=str(ROOT), env=env)
    if r.returncode != 0:
        # a native crash (a C extension faulting) exits non-zero with NO output; without the code the panel
        # said only "boardview_k failed" while the identical command run from a shell worked (2026-10-03)
        return False, (r.stderr or r.stdout or f"boardview_k failed (exit {r.returncode}, no output)").strip()[-300:]
    # Match the phrase, not the substring: a board called "st-RAT-os2" lives under a path
    # that contains "rat", and a bare `"rat" in line` returned the output FILE PATH as the
    # status note (seen 2026-09-13 on stratos2-avionics-kicad).
    note = []
    for line in (r.stdout or "").splitlines():
        low = line.lower()
        if "rat's nest" in low:
            note.append(line.strip())
        # A board mid-placement has every unplaced part seeded OUTSIDE the outline. The render
        # now shows them, but "why is my board empty" is a question a picture cannot answer, so
        # the panel says it in words too.
        elif "outside the board outline" in low:
            note.append(line.strip().split(" and are drawn")[0])
        # snapshot mode says which parts it could NOT draw from the cache; that is a fact about
        # the picture the picture cannot show
        elif "drawn from the snapshot's own pads" in low or "not in the cache" in low:
            note.append(line.strip()[:160])
        elif low.startswith("snapshot:"):
            note.append("snapshot " + line.strip().split(";")[-1].strip())
    return True, "   ·   ".join(note) or "ok"


class Preview(ThreadingHTTPServer):
    # ThreadingHTTPServer inherits allow_reuse_address = 1, and on WINDOWS SO_REUSEADDR
    # lets a second process bind a port that is already being listened on -- it does not
    # fail, it STEALS a share of the connections. So a duplicate instance silently ran
    # forever alongside the real one (seen 2026-09-13). Turn it off and probe first.
    allow_reuse_address = False
    daemon_threads = True


class Preview6(Preview):
    """The SAME panel on ::1.

    `localhost` is not an address, it is a NAME, and on Windows it resolves to `::1` BEFORE
    `127.0.0.1`. A server bound only to 127.0.0.1 therefore makes every client try IPv6 first,
    eat a refusal, and fall back -- measured at **215 ms of pure connect time, per connection**,
    against 1.1 ms to 127.0.0.1 (2026-09-14). Everything the panel does goes over HTTP, so that
    tax landed on the 1.5 s poll, the search index, the artwork and every board switch; it is
    the single largest cost in the hub and none of it is rendering.

    The fix is to answer on BOTH loopback addresses rather than to rewrite every URL, because
    the URL is typed by people and pasted into tasks.json. Loopback only, deliberately: a
    dual-stack wildcard bind (`::` with IPV6_V6ONLY off) would also answer the network.
    """
    address_family = socket.AF_INET6


def port_busy(port: int) -> bool:
    with socket.socket() as sk:
        sk.settimeout(0.5)
        return sk.connect_ex(("127.0.0.1", port)) == 0


STATE: dict[str, dict] = {}
LOCK = threading.Lock()


def artifact_token(dest: Path, pages: list[dict] | None = None) -> str:
    """A short hash of everything this board's panel serves.

    It is the cache-busting token in every artifact URL, so it has to mean "these exact bytes"
    and nothing else. A rebuild counter cannot: it lives in memory, so it restarts at 0 with the
    process and then re-issues URLs that a browser already holds -- immutably -- for different
    content. Hashing the built files makes the token survive a restart when nothing changed and
    change whenever anything did.

    A paged sheet serves p-<key>.svg/.json instead of sch.svg/index.json; each page row already
    carries the hash of its own bytes (`tok`), so those stand in for the single sheet.
    """
    h = hashlib.sha1()
    names = ("pcb.png", "pcbblocks.json") if pages else ("sch.svg", "pcb.png", "index.json", "pcbblocks.json")
    for name in names:
        f = dest / name
        h.update(name.encode())
        h.update(f.read_bytes() if f.exists() else b"-")
    # the whole public row, not just its picture's token: a re-sync with identical bytes still
    # moves the row's sync time, and the page strip must say so (the PICTURE reloads on `tok` only)
    for p in pages or []:
        h.update(json.dumps(p, sort_keys=True).encode())
    return h.hexdigest()[:12]


SNAP_L = {1: "F.Cu", 2: "B.Cu", 15: "In1.Cu", 16: "In2.Cu"}


def copper_layers_of(board: str) -> list[dict]:
    """The copper layers this board actually has something on, top-down, each
    with what is on it. Read from the copper file so the sidebar offers the
    three or four that are real rather than the thirty the format allows, and
    can say why a layer is worth looking at."""
    cop = sources(board).get("copper")
    if not cop or not cop.exists():
        return []
    try:
        d = json.loads(cop.read_text(encoding="utf-8"))
    except Exception:                                        # noqa: BLE001
        return []
    tr, po = {}, {}
    for x in d.get("segs") or []:
        i = int(x.get("layer") or 1)
        tr[i] = tr.get(i, 0) + 1
    for x in d.get("pours") or []:
        i = int(x.get("layer") or 1)
        po[i] = po.get(i, 0) + 1
    nv = len(d.get("vias") or [])
    ids = set(tr) | set(po)
    if nv:
        ids |= {1, 2}
    out = []
    for i in (1, 15, 16, 2):
        if i in ids and i in SNAP_L:
            out.append({"layer": SNAP_L[i], "tracks": tr.get(i, 0),
                        "pours": po.get(i, 0), "vias": nv if i in (1, 2) else 0})
    return out


def pcb_variant(board: str, layers: str, rev: str) -> Path | None:
    """`pcb.png` restricted to a set of copper layers, built on demand and cached
    under the rev token, so toggling a layer costs one render and then nothing."""
    dest = OUT / board
    key = hashlib.sha1((layers + "|" + rev).encode()).hexdigest()[:10]
    out = dest / f"pcb-{key}.png"
    if out.exists():
        return out
    easyeda = board_kind(board) == "easyeda"
    env = None
    if easyeda:
        snap = sources(board)["snap"]
        if not snap.exists():
            return None
        source = ["--snapshot", str(snap)]
        cop = sources(board)["copper"]
        if cop.exists():
            source += ["--geom", str(cop)]
        env = dict(os.environ, AGENT_CACHE_DIR=str(HERE / "cache"), PYTHONIOENCODING="utf-8")
    else:
        if not sources(board)["pcb"].exists():
            return None
        source = []
    r = subprocess.run([sys.executable, str(HERE / "boardview_k.py"), "--board", board, *source,
                        "--ratsnest", "--fit", "near", "--size", "2000", "--layers", layers,
                        "-o", str(out)],
                       capture_output=True, text=True, cwd=str(ROOT), env=env)
    return out if r.returncode == 0 and out.exists() else None


BUILD_LOCKS: dict[str, threading.Lock] = {}


def refresh(board: str, force: bool = False) -> dict:
    """Rebuild what moved, ONE build per board at a time. A plan re-render takes ~25 s inside a
    request thread; without the lock every poll that arrived meanwhile (a second tab, a curl) saw
    the inputs still stale and started its own copy of the same build into the same files. Now it
    waits, then finds the signatures current and returns the fresh state."""
    with LOCK:
        bl = BUILD_LOCKS.setdefault(board, threading.Lock())
    with bl:
        return _refresh(board, force)


def _refresh(board: str, force: bool = False) -> dict:
    dest = OUT / board
    dest.mkdir(parents=True, exist_ok=True)
    src = sources(board)
    cur = {k: sig(p) for k, p in src.items()}
    with LOCK:
        st = STATE.setdefault(board, {"sig": {}, "sch": {}, "pcb": {}, "rev": "0"})
        old = st["sig"]
        stale = force or old != cur
    if not stale:
        return st
    # The two halves rebuild on their OWN inputs: a page synced by schwatch must not re-rasterise
    # the board (boardview_k, ~1.5 s), and a placement snapshot must not re-render four sheets.
    moved = {k for k in set(old) | set(cur) if old.get(k) != cur.get(k)}
    first = not old or force
    do_s = first or bool(moved - PCB_SRC) or not st.get("sch")
    do_p = first or bool(moved & PCB_SRC) or not st.get("pcb")
    man = page_manifest(board)
    pages = st.get("pages") or []
    sch = st.get("sch") or {}
    if do_s:
        if man:
            pages, sch, priv = build_pages(board, dest, man, {} if force else st.get("_pages", {}))
            with LOCK:
                st["_pages"] = priv
            # the single-sheet artifacts of this board's un-paged past: left in place they are a
            # frozen picture of ONE page that anything asking for the un-paged URL would be given
            for stale in ("sch.svg", "index.json"):
                (dest / stale).unlink(missing_ok=True)
        else:
            pages = []
            ok_s, msg_s = build_sch(board, dest)
            ok_i, msg_i = build_index(board, dest) if ok_s else (False, "")
            slim = slim_svg(dest) if ok_s else ""      # AFTER the index: it is built from what this drops
            sch = {"ok": ok_s, "msg": msg_s, "index": msg_i if ok_i else "", "slim": slim}
    pcb = st.get("pcb") or {}
    if do_p:
        ok_p, msg_p = build_pcb(board, dest)
        pcb = {"ok": ok_p, "msg": msg_p}
    with LOCK:
        st = STATE.setdefault(board, {"sig": {}, "sch": {}, "pcb": {}, "rev": "0"})
        st["sig"] = cur
        st["sch"] = sch
        st["pcb"] = pcb
        st["pages"] = pages
        st["kind"] = board_kind(board) or "kicad"
        # CONTENT, not a count. See the note on artifact_token().
        st["rev"] = artifact_token(dest, pages)
        st["built"] = time.strftime("%H:%M:%S")
        return st


def public_state(st: dict) -> dict:
    """What /api/state and /api/refresh return: no watcher signatures, no private page rows."""
    return {k: v for k, v in st.items() if k not in ("sig", "_pages")}


PAGE = r"""<!doctype html><html><head><meta charset="utf-8">
<title>Board live preview</title><style>
#rside{border-right:none;border-left:1px solid var(--line);width:210px}
#rside .row{display:flex;align-items:center;gap:7px;padding:5px 6px;border-radius:5px;
  cursor:pointer;user-select:none}
#rside .row:hover{background:#ffffff0d}
#rside .row.off{opacity:.42}
#rside .sw{width:12px;height:12px;border-radius:3px;flex:0 0 auto;border:1px solid #0006}
#rside .nm{flex:1 1 auto;font-size:12px}
#rside .row.off .nm{text-decoration:line-through}
#rside .ct{font-size:10px;color:var(--dim);white-space:nowrap}
#rside .box{width:13px;height:13px;flex:0 0 auto;border:1px solid var(--line);border-radius:3px;
  display:grid;place-items:center;font-size:10px;line-height:1;background:#0003}
#rside .row.on .box{background:var(--acc);border-color:var(--acc);color:#06121c}
#rside .btns{display:flex;gap:6px;margin:8px 6px 4px}
#rside .btns button{flex:1;font-size:11px;padding:3px 0}
#rside .none{color:var(--dim);font-size:11px;padding:6px}

:root{
  --bg:#14161a; --panel:#1a1d23; --fg:#e8eaed; --dim:#9aa3ad; --line:#2a2f37;
  --ok:#4ec9a4; --bad:#e06c75; --acc:#5aa9e6; --warn:#e5c07b;
}
*{box-sizing:border-box}
/* Must come first and must be !important: several rules below set `display` on
   elements that are toggled with the `hidden` property, and an author display
   declaration silently defeats the UA's [hidden]{display:none}. */
[hidden]{display:none!important}
html,body{height:100%}
body{margin:0;background:var(--bg);color:var(--fg);overflow:hidden;
  font:13px/1.45 ui-sans-serif,system-ui,"Segoe UI",sans-serif;display:flex;flex-direction:column}

/* ---- header ---- */
header{display:flex;gap:6px;align-items:center;padding:7px 10px;flex:0 0 auto;
  border-bottom:1px solid var(--line);background:var(--panel);flex-wrap:wrap;
  position:relative;z-index:70}
select,button,input{background:#22262e;color:var(--fg);border:1px solid var(--line);
  border-radius:6px;padding:5px 9px;font:inherit}
button{cursor:pointer;white-space:nowrap}
button:hover{background:#2b313b}
button.on{background:var(--acc);border-color:var(--acc);color:#08121b;font-weight:600}
button:disabled{opacity:.4;cursor:default}
.seg{display:flex}
.seg button{border-radius:0;border-left-width:0}
.seg button:first-child{border-radius:6px 0 0 6px;border-left-width:1px}
.seg button:last-child{border-radius:0 6px 6px 0}
#zpct{min-width:62px;text-align:center;font-variant-numeric:tabular-nums}
#status{margin-left:auto;display:flex;gap:10px;align-items:center;color:var(--dim);
  white-space:nowrap;overflow:hidden}
#note{overflow:hidden;text-overflow:ellipsis;max-width:34vw}
.dot{width:8px;height:8px;border-radius:50%;background:var(--ok);display:inline-block;flex:0 0 auto}
.dot.stale{background:var(--acc);animation:pulse .8s infinite}
.dot.bad{background:var(--bad)}
@keyframes pulse{50%{opacity:.2}}

/* ---- agent activity strip: what is being done to which board, right now ---- */
#agent{display:flex;gap:8px;align-items:center;padding:4px 10px;flex:0 0 auto;font-size:12px;
  border-bottom:1px solid var(--line);background:#181c22;color:var(--dim);position:relative;z-index:60;
  white-space:nowrap}
#agent.live{color:var(--fg);background:#16241e}
#agent .adot{width:8px;height:8px;border-radius:50%;background:#555;flex:0 0 auto}
#agent.live .adot{background:var(--ok);animation:pulse 1.2s infinite}
#agent #amsg{overflow:hidden;text-overflow:ellipsis;flex:1 1 auto;min-width:0}
#agent #ascore{font-variant-numeric:tabular-nums;color:var(--warn);flex:0 0 auto}
#agent #aboard{color:var(--acc);flex:0 0 auto}
#agent #awhen{flex:0 0 auto;color:var(--dim)}
#agent button{padding:2px 7px;font-size:11px}
#alogbox{position:absolute;top:100%;left:0;right:0;max-height:45vh;overflow:auto;white-space:normal;
  background:var(--panel);border-bottom:1px solid var(--line);box-shadow:0 12px 32px #0009;
  padding:6px 10px;font-family:ui-monospace,Consolas,monospace;font-size:11px;color:var(--fg)}
#alogbox div{padding:2px 0;border-bottom:1px solid #22262e}
#alogbox .t{color:var(--dim);margin-right:8px}
#alogbox .b{color:var(--acc);margin-right:8px}

/* ---- schematic pages: one tab per page of a multi-page sheet, numbered as EasyEDA numbers
   them. Its own row, under the header: the header already wraps on a narrow pane, and the page
   is a property of the SHEET, so the row hides in board-only mode. ---- */
#pagebar{display:flex;align-items:center;gap:8px;padding:0 10px;flex:0 0 auto;min-height:35px;
  border-bottom:1px solid var(--line);background:#171a1f;position:relative;z-index:55}
#pagebar .plab{font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:var(--dim);flex:0 0 auto}
#ptabs{display:flex;gap:3px;overflow-x:auto;min-width:0;flex:1 1 auto;padding:4px 0;scrollbar-width:thin}
.ptab{display:flex;align-items:center;gap:6px;flex:0 0 auto;max-width:300px;padding:4px 10px;
  background:none;border:1px solid transparent;border-radius:6px;color:var(--dim);font-weight:400}
.ptab:hover{background:#ffffff0d;color:var(--fg)}
.ptab.cur{background:#232a35;border-color:#5aa9e688;color:var(--fg);box-shadow:inset 0 -2px 0 var(--acc)}
.ptab.dead{opacity:.5}
.ptab .pn{font-weight:700;color:var(--acc);font-variant-numeric:tabular-nums}
.ptab .pt{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.src{font-size:9.5px;font-weight:700;letter-spacing:.06em;padding:1px 5px;border-radius:4px;flex:0 0 auto}
.src.live{background:#4ec9a41f;color:var(--ok)}
.src.plan{background:#e5c07b1f;color:var(--warn)}
.src.none{background:#e06c751f;color:var(--bad)}
.ptab .ed{flex:0 0 auto;font-size:10.5px;font-weight:700;color:#14161a;background:var(--warn);
  border-radius:8px;padding:0 6px;line-height:16px}
.ptab .last{flex:0 0 auto;width:7px;height:7px;border-radius:50%;background:var(--ok);box-shadow:0 0 0 2px #4ec9a433}
#phint{flex:0 0 auto;display:flex;gap:6px;align-items:center;color:var(--dim);font-size:11px;white-space:nowrap}
#phint .warn{color:var(--warn);cursor:help;margin-right:4px}
#phint button{padding:1px 9px;font-size:14px;line-height:20px}
aside .sec.pg.cur > .sech .blk{color:var(--acc)}
aside .sech .pnum{display:inline-block;min-width:16px;color:var(--acc);font-variant-numeric:tabular-nums}
.hit .pg{flex:0 0 auto;font-size:10px;color:var(--acc);border:1px solid #5aa9e655;border-radius:4px;
  padding:0 5px;white-space:nowrap;max-width:120px;overflow:hidden;text-overflow:ellipsis}

/* ---- find ---- */
.find{position:relative;flex:0 1 260px;min-width:120px}
.find input{width:100%}
.find input:focus{outline:none;border-color:var(--acc)}
#hits{position:absolute;top:calc(100% + 5px);left:0;width:420px;max-width:calc(100vw - 24px);max-height:60vh;overflow:auto;
  background:var(--panel);border:1px solid var(--line);border-radius:8px;z-index:40;
  box-shadow:0 12px 32px #0009;padding:4px}
.hit{display:flex;gap:8px;align-items:baseline;padding:5px 8px;border-radius:5px;cursor:pointer}
.hit .t{font-family:ui-monospace,Consolas,monospace}
.hit .b{color:var(--dim);font-size:11px;margin-left:auto;white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis;max-width:170px}
.hit.sel,.hit:hover{background:#2b313b}
#hits .none{color:var(--dim);padding:8px}

/* ---- body ---- */
#body{flex:1 1 auto;display:flex;min-height:0}
aside{width:190px;flex:0 0 auto;border-right:1px solid var(--line);background:var(--panel);
  overflow:auto;padding:6px}
aside.hide{display:none}
aside h4{margin:6px 6px 4px;font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:var(--dim)}
.blk{display:block;width:100%;text-align:left;background:none;border:0;border-radius:5px;
  padding:4px 8px;color:var(--fg);font-size:12px}
.blk:hover{background:#2b313b}
main{flex:1 1 auto;display:flex;min-width:0;gap:1px;background:var(--line)}

/* ---- a pane ---- */
.pane{position:relative;flex:1 1 0;min-width:0;overflow:hidden;background:#0e1013}
.pane.focus::after{content:"";position:absolute;inset:0;pointer-events:none;
  box-shadow:inset 0 0 0 1px #5aa9e655}
main.one .pane.focus::after{display:none}
.surface{position:absolute;inset:0;cursor:grab;touch-action:none;user-select:none;-webkit-user-select:none}
.surface.drag{cursor:grabbing}
.inner{position:absolute;left:0;top:0;transform-origin:0 0;will-change:transform;pointer-events:none}
.art{display:block;background:#fff;box-shadow:0 0 0 1px var(--line);image-rendering:auto;-webkit-user-drag:none}
.pane.invert .art{filter:invert(1) hue-rotate(180deg)}
/* the block overlay rides ON the raster, never through the invert filter */
/* an <svg> in an HTML tree is display:inline and its width/height ATTRIBUTES gave it no layout
   box at all (0 x 0, so nothing painted while 33 rects sat in the DOM) -- the size has to be CSS */
.boxes{position:absolute;left:0;top:0;display:block;pointer-events:none;overflow:visible}
.boxes rect{fill:none;vector-effect:non-scaling-stroke}
.boxes text{font:600 11px system-ui,sans-serif;paint-order:stroke;stroke:#0b0d10;stroke-width:3px;
  stroke-linejoin:round;dominant-baseline:text-after-edge}
aside .row{display:flex;gap:4px;padding:4px 6px 2px}
aside .row button{flex:1 1 0;font:inherit;padding:3px 0;border-radius:6px;cursor:pointer;
  background:#20242c;color:var(--fg);border:1px solid var(--line)}
aside .blk.off{opacity:.42}
aside .sec{border-top:1px solid var(--line)}
aside .sec:first-of-type{border-top:0}
aside .sech{display:flex;align-items:stretch}
aside .sech .tw{flex:0 0 18px;padding:0;border:0;background:none;color:var(--dim);cursor:pointer;
  font:inherit;line-height:1}
aside .sech .blk{flex:1 1 auto;font-weight:600}
aside .sech .cnt{flex:0 0 auto;padding:4px 6px;color:var(--dim);cursor:pointer;font-size:11px}
aside .sech .cnt:hover{color:var(--fg)}
aside .secbody{padding-left:12px;border-left:2px solid var(--line);margin-left:8px}
aside .sec.shut .secbody{display:none}
aside .none{padding:6px;color:var(--dim)}
aside .blk .sw{display:inline-block;width:8px;height:8px;border-radius:2px;margin-right:6px;
  vertical-align:middle}
aside h4 .hint{float:right;font-weight:400;color:var(--dim)}
.mark{position:absolute;border:2px solid #ff4d6d;border-radius:50%;
  box-shadow:0 0 0 2px #0b0d1088;pointer-events:none;animation:ping 1.1s ease-out 2}
@keyframes ping{0%{opacity:1}70%{opacity:.35}100%{opacity:1}}
.empty{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;
  color:var(--dim);text-align:center;padding:24px;white-space:pre-wrap;line-height:1.7}
.tag{position:absolute;left:8px;top:8px;font-size:11px;color:var(--dim);
  background:#0e1013cc;border:1px solid var(--line);border-radius:5px;padding:2px 7px;
  pointer-events:none}
.mini{position:absolute;right:10px;bottom:10px;background:#0e1013e8;border:1px solid var(--line);
  border-radius:6px;padding:4px;cursor:crosshair}
.mini.off{display:none}
.minimap{display:block}
.minimap .fr{fill:#5aa9e622;stroke:#5aa9e6aa;stroke-width:1;vector-effect:non-scaling-stroke}
.minimap .vp{fill:#ffffff14;stroke:#e8eaed;stroke-width:1.5;vector-effect:non-scaling-stroke}

/* ---- help ---- */
#help{position:fixed;inset:0;background:#0b0d10d0;display:flex;align-items:center;
  justify-content:center;z-index:60;padding:62px 16px 16px}
#help .card{position:relative;background:var(--panel);border:1px solid var(--line);
  border-radius:10px;padding:18px 22px;max-width:560px;box-shadow:0 20px 60px #000a;
  max-height:100%;overflow:auto}
#help h3{margin:0 0 10px;padding-right:40px}
#help .x{position:absolute;top:12px;right:14px;font-size:16px;line-height:1;
  padding:4px 10px}
#help table{border-collapse:collapse;width:100%}
#help td{padding:3px 10px 3px 0;vertical-align:top}
#help td:first-child{white-space:nowrap;width:1%}
kbd{background:#22262e;border:1px solid var(--line);border-bottom-width:2px;border-radius:4px;
  padding:1px 6px;font:12px ui-monospace,Consolas,monospace}
#help p{color:var(--dim);margin:12px 0 0}
</style></head><body>

<header>
  <select id="board" title="Board  ( [ / ] )"></select>
  <span class="seg" id="modes">
    <button data-mode="sch" class="on">Schematic</button>
    <button data-mode="pcb">Board</button>
    <button data-mode="split">Split</button>
  </span>
  <span class="find">
    <input id="q" placeholder="Find part, value, net…   /" autocomplete="off" spellcheck="false">
    <div id="hits" hidden></div>
  </span>
  <span class="seg">
    <button id="zout" title="Zoom out  ( - )">&minus;</button>
    <button id="zpct" title="Reset to 100%  ( 1 )">100%</button>
    <button id="zin" title="Zoom in  ( + )">+</button>
  </span>
  <button id="fit" title="Fit whole sheet  ( 0 )">Fit</button>
  <button id="fitw" title="Fit width  ( w )">Fit&nbsp;W</button>
  <button id="invert" title="Invert colours  ( i )">&#9686;</button>
  <button id="boxbtn" class="on" title="Show/hide the block boxes on the board  ( x )">Boxes</button>
  <button id="layerbtn" class="on" title="Copper layers  ( l )">Layers</button>
  <button id="sidebtn" class="on" title="Block list  ( b )">Blocks</button>
  <button id="refresh" title="Rebuild now  ( r )">&#8635;</button>
  <button id="helpbtn" title="Shortcuts  ( ? )">?</button>
  <span id="status"><span id="note"></span><span class="dot" id="dot"></span><span id="when">—</span></span>
</header>

<div id="agent">
  <span class="adot" id="adot"></span>
  <button id="follow" class="on" title="Follow the board the agent is working on  ( f )">Follow</button>
  <span id="aboard"></span>
  <span id="amsg">no agent activity yet</span>
  <span id="ascore"></span>
  <span id="awhen"></span>
  <button id="alogbtn" title="Activity log">log</button>
  <div id="alogbox" hidden></div>
</div>

<div id="pagebar" hidden><span class="plab">Sheet</span><div id="ptabs"></div><span id="phint"></span></div>

<div id="body"><aside id="side"></aside><main id="panes"></main><aside id="rside"></aside></div>

<div id="help" hidden><div class="card">
  <button class="x" id="helpclose" title="Close  ( Esc )">&times;</button>
  <h3>Shortcuts</h3>
  <table>
    <tr><td><kbd>drag</kbd> / <kbd>&larr;&uarr;&darr;&rarr;</kbd></td><td>pan (hold <kbd>Shift</kbd> to pan fast)</td></tr>
    <tr><td><kbd>wheel</kbd> / <kbd>+</kbd> <kbd>-</kbd></td><td>zoom at the pointer</td></tr>
    <tr><td><kbd>double-click</kbd></td><td>zoom in — <kbd>Shift</kbd>+double-click zooms out</td></tr>
    <tr><td><kbd>0</kbd> / <kbd>w</kbd> / <kbd>1</kbd></td><td>fit sheet / fit width / 100%</td></tr>
    <tr><td><kbd>/</kbd></td><td>search — jumps to a part, value or net label</td></tr>
    <tr><td><kbd>s</kbd> <kbd>p</kbd> <kbd>d</kbd></td><td>schematic / board / split view</td></tr>
    <tr><td><kbd>[</kbd> <kbd>]</kbd></td><td>previous / next board</td></tr>
    <tr><td><kbd>PgUp</kbd> <kbd>PgDn</kbd> / <kbd>{</kbd> <kbd>}</kbd></td><td>previous / next schematic page (multi-page sheets)</td></tr>
    <tr><td><kbd>b</kbd> / <kbd>i</kbd> / <kbd>m</kbd></td><td>block list / invert colours / minimap</td></tr>
    <tr><td><kbd>x</kbd></td><td>block boxes on the board on/off (one at a time in the sidebar)</td></tr>
    <tr><td><kbd>r</kbd></td><td>force a rebuild</td></tr>
    <tr><td><kbd>f</kbd></td><td>follow the board the agent is working on (the strip under the header)</td></tr>
    <tr><td><kbd>Esc</kbd></td><td>close this / clear the search</td></tr>
  </table>
  <p>The panel watches the files. Save in eeschema or let an agent write, and the view
     follows on its own — the dot turns blue while a rebuild is in flight. An EasyEDA board
     (a <code>plan.json</code> with no KiCad files) is drawn from <code>live.json</code> /
     <code>ir.json</code> and <code>&lt;b&gt;.snapshot.json</code>: refresh those (schwatch,
     placescore --save) and the panel follows; it never talks to the bridge itself.</p>
  <p><b>Multi-page sheets</b> get a tab per page under the header, numbered as EasyEDA numbers
     them. <span class="src live">LIVE</span> = drawn from schwatch's mirror of that page in
     EasyEDA; <span class="src plan">PLAN</span> = EasyEDA has not been mirrored for that page,
     so it is drawn from the plan (<code>schwatch.py sync-pages --board &lt;b&gt;</code> mirrors
     every page). A yellow number = local edits on that page since its baseline; the green dot =
     the page synced most recently. Search and the block list cover every page, and each page
     keeps its own pan and zoom.</p>
</div></div>

<script>
const $ = s => document.querySelector(s);
const POLL = __POLL_MS__;
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
// ZMAX is a RASTER budget, not a preference. The schematic is an SVG inside an <img>,
// so the browser rasterises the whole sheet at the transform scale: stratos2-comms is
// 2960 x 9866 px natural, and 24x already asks for a 71k x 237k px surface. Past that
// Chromium degrades to blurry or blank. 24x shows ~13 mm across the pane -- far more
// than reading a designator needs.
const ZMIN = 0.01, ZMAX = 24;

// ---------------------------------------------------------------- one pannable pane
class Viewer {
  constructor(kind) {
    this.kind = kind;                 // 'sch' | 'pcb'
    this.z = 1; this.ox = 0; this.oy = 0;
    this.nat = [0, 0];                // artwork size in px
    this.mm = [0, 0];                 // sheet size in mm (schematic only)
    this.idx = null;
    this.rev = -1;
    this.loaded = false;
    this.el = document.createElement('section');
    this.el.className = 'pane';
    this.el.innerHTML =
      '<div class="surface"><div class="inner">' +
        '<img class="art" alt="" draggable="false" decoding="async">' +
        '<svg class="boxes" hidden></svg><div class="mark" hidden></div>' +
      '</div></div>' +
      '<div class="empty" hidden></div>' +
      '<div class="mini off"><svg class="minimap"></svg></div>' +
      '<div class="tag"></div>';
    this.surface = this.el.querySelector('.surface');
    this.inner = this.el.querySelector('.inner');
    this.img = this.el.querySelector('.art');
    this.boxes = this.el.querySelector('.boxes');
    this.frames = null;
    this.mark = this.el.querySelector('.mark');
    this.emptyEl = this.el.querySelector('.empty');
    this.mini = this.el.querySelector('.mini');
    this.minimap = this.el.querySelector('.minimap');
    this.tag = this.el.querySelector('.tag');
    this._box = null;
    // Fires for a window resize, a mode change and the sidebar toggle alike -- every way the
    // pane's box can move -- and before paint, so the cache is never read stale.
    if (window.ResizeObserver)
      new ResizeObserver(() => { this.unbox(); if (this.loaded) this.apply(); }).observe(this.el);
    this.bind();
  }

  // ---- geometry
  // getBoundingClientRect() is a READ of layout, so calling it while a transform is in flight
  // forces Blink to flush style+layout synchronously. It was called once per rAF (drawViewport)
  // and once per WHEEL EVENT, which a trackpad delivers in bursts -- 219 forced layouts during a
  // 1.7 s drag, measured off the renderer's own trace. The pane's box only changes when the
  // pane is RESIZED, so measure it then and never during a gesture.
  box() { return this._box || (this._box = this.el.getBoundingClientRect()); }
  unbox() { this._box = null; }
  pxPerMm() { return this.mm[0] ? this.nat[0] / this.mm[0] : 0; }

  // A pointermove fires far more often than the screen refreshes -- a 1 kHz mouse gives ~8
  // events per frame -- and this used to do three things on EVERY one of them: set the
  // transform (cheap, composited), call drawViewport(), which calls getBoundingClientRect()
  // and so forces a SYNCHRONOUS LAYOUT FLUSH of a pane holding 45,000 SVG paths, and then
  // JSON.stringify + sessionStorage.setItem, which is synchronous I/O. Layout thrash plus
  // sync storage, eight times a frame, on the biggest layout tree in the page: that -- not
  // the rasteriser -- is what made panning stratos2-comms feel heavy.
  //
  // Now the transform is still immediate (it is the thing the eye follows), the minimap
  // viewport is redrawn at most ONCE per frame, and the view memory is written when the
  // gesture stops.
  apply() {
    this.inner.style.transform =
      'translate(' + this.ox + 'px,' + this.oy + 'px) scale(' + this.z + ')';
    if (this === focused()) ui.zoomLabel(this.z);
    if (!this._raf) {
      this._raf = requestAnimationFrame(() => {
        this._raf = 0;
        if (!this.mini.classList.contains('off')) this.drawViewport();
        this.saveSoon();
      });
    }
  }

  saveSoon() {
    clearTimeout(this._saveT);
    this._saveT = setTimeout(() => this.save(), 200);
  }
  zoomAt(f, cx, cy) {
    const nz = clamp(this.z * f, ZMIN, ZMAX);
    if (nz === this.z) return;
    this.ox = cx - (cx - this.ox) * (nz / this.z);
    this.oy = cy - (cy - this.oy) * (nz / this.z);
    this.z = nz; this.apply();
  }
  zoomCentre(f) { const b = this.box(); this.zoomAt(f, b.width / 2, b.height / 2); }
  fit() {
    const b = this.box(); if (!this.nat[0]) return;
    if (!b.width || !b.height) { this.needFit = true; return; }   // not on screen yet
    this.needFit = false;
    this.z = clamp(Math.min(b.width / this.nat[0], b.height / this.nat[1]) * 0.96, ZMIN, ZMAX);
    this.ox = (b.width - this.nat[0] * this.z) / 2;
    this.oy = (b.height - this.nat[1] * this.z) / 2;
    this.apply();
  }
  fitWidth() {
    const b = this.box(); if (!this.nat[0]) return;
    this.z = clamp((b.width * 0.96) / this.nat[0], ZMIN, ZMAX);
    this.ox = (b.width - this.nat[0] * this.z) / 2;
    this.oy = 12; this.apply();
  }
  reset100() {
    const b = this.box();
    this.ox = (b.width - this.nat[0]) / 2; this.oy = (b.height - this.nat[1]) / 2;
    this.z = 1; this.apply();
  }
  /* Centre a point given in CONTENT PIXELS and zoom so `acrossPx` fills the pane. */
  centreOn(px, py, acrossPx) {
    const b = this.box();
    if (acrossPx) this.z = clamp(b.width / acrossPx, ZMIN, ZMAX);
    this.ox = b.width / 2 - px * this.z;
    this.oy = b.height / 2 - py * this.z;
    this.apply();
  }
  /* Same, in sheet millimetres — what the search index speaks. */
  goToMm(xmm, ymm, acrossMm) {
    const k = this.pxPerMm(); if (!k) return;
    this.centreOn(xmm * k, ymm * k, acrossMm ? acrossMm * k : 0);
    this.flash(xmm * k, ymm * k);
  }
  goToBoxMm(x1, y1, x2, y2) {
    const k = this.pxPerMm(); if (!k) return;
    const b = this.box(), w = (x2 - x1) * k, h = (y2 - y1) * k;
    this.z = clamp(Math.min(b.width / w, b.height / h) * 0.9, ZMIN, ZMAX);
    this.ox = b.width / 2 - (x1 + x2) / 2 * k * this.z;
    this.oy = b.height / 2 - (y1 + y2) / 2 * k * this.z;
    this.apply();
  }
  flash(px, py) {
    // A ring sized in SCREEN pixels, so it reads the same at any zoom.
    const r = 26 / this.z;
    const m = this.mark;
    m.style.left = (px - r) + 'px'; m.style.top = (py - r) + 'px';
    m.style.width = m.style.height = (r * 2) + 'px';
    m.style.borderWidth = (2 / this.z) + 'px';
    m.hidden = false;
    clearTimeout(this._mt);
    this._mt = setTimeout(() => { m.hidden = true; }, 2400);
  }

  // ---- minimap
  buildMinimap() {
    const [w, h] = this.nat;
    if (!w) { this.minimap.innerHTML = ''; return; }
    const BOXW = 170, BOXH = 240;
    const s = Math.min(BOXW / w, BOXH / h);
    this.minimap.setAttribute('width', Math.max(26, Math.round(w * s)));
    this.minimap.setAttribute('height', Math.max(26, Math.round(h * s)));
    this.minimap.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
    this.minimap.setAttribute('preserveAspectRatio', 'none');
    let body = '';
    if (this.kind === 'sch' && this.idx && this.idx.frames.length) {
      // The block map IS the minimap: a 2.6 m sheet reduced to a thumbnail of its own
      // artwork is an unreadable grey smear, but its blocks are legible at any size.
      const k = this.pxPerMm();
      for (const f of this.idx.frames)
        body += '<rect class="fr" x="' + (f.x1 * k) + '" y="' + (f.y1 * k) +
                '" width="' + ((f.x2 - f.x1) * k) + '" height="' + ((f.y2 - f.y1) * k) + '"/>';
    } else {
      body += '<image href="' + this.img.src + '" x="0" y="0" width="' + w +
              '" height="' + h + '" preserveAspectRatio="none"/>';
    }
    this.minimap.innerHTML = body + '<rect class="vp" x="0" y="0" width="0" height="0"/>';
    this.vpRect = this.minimap.querySelector('.vp');
    this.drawViewport();
  }
  drawViewport() {
    if (!this.vpRect || !this.nat[0]) return;
    const b = this.box();
    this.vpRect.setAttribute('x', -this.ox / this.z);
    this.vpRect.setAttribute('y', -this.oy / this.z);
    this.vpRect.setAttribute('width', b.width / this.z);
    this.vpRect.setAttribute('height', b.height / this.z);
  }
  miniJump(ev) {
    const r = this.minimap.getBoundingClientRect();
    if (!r.width || !this.nat[0]) return;
    this.centreOn((ev.clientX - r.left) / r.width * this.nat[0],
                  (ev.clientY - r.top) / r.height * this.nat[1], 0);
  }

  // ---- view memory, so switching tab, PAGE or board returns you where you were
  key() {
    return 'kv:' + state.board + ':' + this.kind +
           (this.kind === 'sch' && state.pages.length && state.page ? ':' + state.page : '');
  }
  save() {
    if (!this.loaded || this.needFit) return;
    try { sessionStorage.setItem(this.key(),
      JSON.stringify({ z: this.z, ox: this.ox, oy: this.oy })); } catch (e) {}
  }
  restore() {
    try {
      const v = JSON.parse(sessionStorage.getItem(this.key()) || 'null');
      if (v && v.z > 0) { this.z = v.z; this.ox = v.ox; this.oy = v.oy; this.apply(); return true; }
    } catch (e) {}
    return false;
  }

  // ---- input
  bind() {
    const sf = this.surface;
    this.el.addEventListener('pointerdown', () => setFocus(this), true);
    let drag = null;
    const stop = () => { drag = null; sf.classList.remove('drag'); };
    // A middle-button press opens Chromium's autoscroll widget and the pan never starts, so that
    // one default has to go -- but NOT the left button's, or preventing it would suppress the
    // compatibility mouse events and take the double-click zoom with it.
    sf.addEventListener('mousedown', e => { if (e.button === 1) e.preventDefault(); });
    sf.addEventListener('dragstart', e => e.preventDefault());
    sf.addEventListener('pointerdown', e => {
      if (e.button !== 0 && e.button !== 1) return;
      drag = [e.clientX - this.ox, e.clientY - this.oy];
      sf.classList.add('drag');
      try { sf.setPointerCapture(e.pointerId); } catch (err) {}
    });
    sf.addEventListener('pointermove', e => {
      if (!drag) return;
      // Capture can be taken away (a native drag, a devtools break, the window losing focus) and
      // the pointerup then never arrives here. Without this the board stays glued to the cursor
      // with no button held, which reads as "panning is broken" more than a dead drag does.
      if (!(e.buttons & 5)) { stop(); return; }
      this.ox = e.clientX - drag[0]; this.oy = e.clientY - drag[1]; this.apply();
    });
    sf.addEventListener('pointerup', stop);
    sf.addEventListener('pointercancel', stop);
    sf.addEventListener('lostpointercapture', stop);
    sf.addEventListener('wheel', e => {
      e.preventDefault();
      const b = this.box();
      this.zoomAt(Math.exp(-e.deltaY * (e.deltaMode === 1 ? 0.04 : 0.0016)),
                  e.clientX - b.left, e.clientY - b.top);
    }, { passive: false });
    sf.addEventListener('dblclick', e => {
      const b = this.box();
      this.zoomAt(e.shiftKey ? 1 / 1.8 : 1.8, e.clientX - b.left, e.clientY - b.top);
    });
    this.mini.addEventListener('pointerdown', e => { e.stopPropagation(); this.miniJump(e); });
    this.mini.addEventListener('pointermove', e => { if (e.buttons & 1) this.miniJump(e); });
  }

  // ---- content
  // ---- block overlay (board only): frames arrive in mm with the render's own mm->px map, so a
  // rectangle lands exactly where the baked picture used to draw it.
  setFrames(fr) {
    this.frames = fr && fr.frames && fr.frames.length ? fr : null;
    this.drawBoxes();
  }
  drawBoxes() {
    const fr = this.frames;
    // `hidden` is an HTMLElement property and this is an SVGElement, so `svg.hidden = false` sets
    // an expando and leaves the ATTRIBUTE from the markup in place -- the UA's [hidden]{display:none}
    // then kept a correct 33-rect overlay invisible while every debug read said hidden:false.
    if (!fr || !ui.boxesOn) { this.boxes.setAttribute('hidden', ''); return; }
    const shown = fr.frames.filter(f => !ui.boxOff.has(f.n));
    if (!shown.length) { this.boxes.setAttribute('hidden', ''); return; }
    const [w, h] = fr.img;
    this.boxes.setAttribute('width', w);
    this.boxes.setAttribute('height', h);
    this.boxes.style.width = w + 'px';
    this.boxes.style.height = h + 'px';
    this.boxes.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
    const px = (mm, o) => mm * fr.s + o;
    let out = '';
    shown.forEach(f => {
      const x0 = px(f.r[0], fr.ox), y0 = px(f.r[1], fr.oy);
      const x1 = px(f.r[2], fr.ox), y1 = px(f.r[3], fr.oy);
      const c = 'rgb(' + f.c.join(',') + ')', master = f.lvl === 'master';
      out += '<rect x="' + x0.toFixed(1) + '" y="' + y0.toFixed(1) + '" width="' + (x1 - x0).toFixed(1) +
             '" height="' + (y1 - y0).toFixed(1) + '" stroke="' + c + '" stroke-width="' +
             (master ? 2.4 : 1.4) + '"' + (master ? ' rx="2"' : '') + '/>';
      const fs = master ? 22 : 15;
      out += '<text x="' + (master ? (x0 + x1) / 2 : x0 + 3).toFixed(1) + '" y="' + (y0 - 3).toFixed(1) +
             '" fill="' + c + '" font-size="' + fs + '"' +
             (master ? ' text-anchor="middle"' : '') + '>' + esc(f.n) + '</text>';
    });
    this.boxes.innerHTML = out;
    this.boxes.removeAttribute('hidden');
  }

  setEmpty(msg) {
    this._seq = (this._seq || 0) + 1;          // a load still in flight must not paint over this
    this.rev = '';
    this.loaded = false; this.img.removeAttribute('src'); this.img.hidden = true;
    this.boxes.setAttribute('hidden', '');
    this.emptyEl.hidden = false; this.emptyEl.textContent = msg;
    this.mini.classList.add('off'); this.tag.textContent = '';
  }
  // `then` runs once the picture is on screen and fitted/restored -- a jump to a part on ANOTHER
  // page needs the new page's size before it can aim. Loads are sequenced: clicking through page
  // tabs faster than the sheets decode must not let an older page land under a newer tab.
  load(url, rev, idx, then) {
    this._seq = (this._seq || 0) + 1;
    const seq = this._seq;
    const img = new Image();
    img.decoding = 'async';
    img.onload = () => {
      if (seq !== this._seq) return;
      const first = !this.loaded;
      // the index travels WITH its picture: set before onload, a jump fired while the old page
      // was still showing would have aimed with the new page's size over the old page's pixels
      this.idx = idx || null;
      if (idx) this.mm = [idx.w, idx.h];
      this.nat = [img.naturalWidth, img.naturalHeight];
      this.img.src = url; this.img.hidden = false;
      this.emptyEl.hidden = true; this.loaded = true; this.rev = rev;
      this.buildMinimap();
      this.mini.classList.toggle('off', !ui.minimapOn);
      // an EasyEDA sheet is measured in its own units, not mm -- the index says which
      const units = (this.idx && this.idx.units) || 'mm';
      let tag = this.kind === 'sch'
        ? (this.mm[0] ? Math.round(this.mm[0]) + ' x ' + Math.round(this.mm[1]) + ' ' + units +
           (this.idx && this.idx.src ? ' · ' + this.idx.src.toUpperCase() : '') : '')
        : 'board';
      const pg = this.kind === 'sch' && pageRow(state.page);
      if (pg) tag = 'page ' + pg.n + '/' + state.pages.length + ' · ' + pg.title + (tag ? ' · ' + tag : '');
      this.tag.textContent = tag;
      if (first && !this.restore()) this.fit(); else this.apply();
      if (then) then();
    };
    img.onerror = () => { if (seq === this._seq) this.setEmpty('could not load\n' + url); };
    img.src = url;
  }
}

// ---------------------------------------------------------------- app state
const state = { board: null, boards: [], mode: 'sch', rev: -1, index: null, focus: null,
                act: { n: 0, events: [], last: null, follow: true },
                // multi-page sheets: the server's page rows ([] = one sheet), the key on screen,
                // every page's index (key -> {tok, idx}) so the sidebar and search span them all,
                // and a ?page= from the URL, used once
                pages: [], page: null, pidx: {},
                askPage: new URLSearchParams(location.search).get('page') };
function pageRow(k) { return state.pages.find(p => p.key === k) || null; }
const views = { sch: new Viewer('sch'), pcb: new Viewer('pcb') };
function focused() { return state.focus || views[state.mode === 'pcb' ? 'pcb' : 'sch']; }
function setFocus(v) {
  state.focus = v;
  for (const k in views) views[k].el.classList.toggle('focus', views[k] === v);
  ui.zoomLabel(v.z);
}
function visible() {
  return state.mode === 'split' ? [views.sch, views.pcb] : [views[state.mode]];
}

const ui = {
  minimapOn: true,
  boxesOn: true,
  boxOff: new Set(),
  secShut: new Set(),          // master sections folded closed
  saveBoxes() {
    try {
      sessionStorage.setItem('kboxes', JSON.stringify(
        { on: this.boxesOn, off: [...this.boxOff], shut: [...this.secShut] }));
    } catch (e) {}
  },
  loadBoxes() {
    try {
      const v = JSON.parse(sessionStorage.getItem('kboxes') || 'null');
      if (v) {
        this.boxesOn = v.on !== false;
        this.boxOff = new Set(v.off || []);
        this.secShut = new Set(v.shut || []);
      }
    } catch (e) {}
  },
  redrawBoxes() {
    this.saveBoxes();
    const b = $('#boxbtn');
    if (b) { b.classList.toggle('on', this.boxesOn); b.textContent = this.boxesOn ? 'Boxes' : 'Boxes off'; }
    Object.values(views).forEach(v => v.drawBoxes && v.drawBoxes());
    renderBlocks();
  },
  zoomLabel(z) { $('#zpct').textContent = Math.round(z * 100) + '%'; },
};

// ---------------------------------------------------------------- layout / mode
function setMode(m) {
  state.mode = m;
  document.querySelectorAll('#modes button')
    .forEach(b => b.classList.toggle('on', b.dataset.mode === m));
  const panes = $('#panes');
  panes.innerHTML = '';
  panes.classList.toggle('one', m !== 'split');
  visible().forEach(v => panes.appendChild(v.el));
  setFocus(visible()[0]);
  $('#side').classList.toggle('hide', !sideWanted);
  renderBlocks();               // the board's sidebar is the box switchboard
  Object.values(views).forEach(v => v.unbox());
  requestAnimationFrame(() => visible().forEach(v => {
    if (!v.loaded) return;
    if (v.needFit || !v.restore()) v.fit();
  }));
  try { sessionStorage.setItem('kmode', m); } catch (e) {}
  renderLayers();
  renderPages();
}

// ---------------------------------------------------------------- schematic pages
// A multi-page sheet is N pictures, not one: each page is built, cached (by its own content
// token) and remembered (pan/zoom) on its own, and the page strip, the block list and the search
// all span every page. A page whose picture has not changed is never re-downloaded when ANOTHER
// page syncs -- the board rev moves, the page's own `tok` does not.
function pickPage() {
  if (state.page && pageRow(state.page)) return state.page;
  const ask = state.askPage; state.askPage = null;
  if (ask && pageRow(ask)) return ask;
  let k = null;
  try { k = sessionStorage.getItem('kpage:' + state.board); } catch (e) {}
  if (k && pageRow(k)) return k;
  // NOT the `last` page: `sync-pages` walks every page in order, so "synced most recently" is
  // simply the last page, and a fresh open landed on 4/4. The green dot says which one it was.
  const f = state.pages.find(p => p.ok) || state.pages[0];
  return f ? f.key : null;
}
function syncUrl() {
  history.replaceState(null, '', '?board=' + qb() +
    (state.pages.length && state.page ? '&page=' + encodeURIComponent(state.page) : ''));
}
async function loadPageIndexes() {
  const b = state.board, got = {};
  await Promise.all(state.pages.map(async p => {
    if (!p.ok) return;
    const have = state.pidx[p.key];
    if (have && have.tok === p.tok) { got[p.key] = have; return; }
    const idx = await jget('/api/index?board=' + encodeURIComponent(b) + '&page=' +
                           encodeURIComponent(p.key) + '&r=' + p.tok);
    got[p.key] = { tok: p.tok, idx };
  }));
  if (b === state.board) state.pidx = got;
}
function showPage(then) {
  const p = pageRow(state.page);
  const ent = p && state.pidx[p.key];
  state.index = ent ? ent.idx : null;
  renderPages(); renderBlocks();
  if (!p) return;
  if (!p.ok) {
    views.sch.setEmpty('Page ' + p.n + ' · ' + p.title + '\n\n' + (p.msg || 'nothing to draw yet'));
    return;
  }
  const rev = p.key + ':' + p.tok;
  if (views.sch.rev === rev && views.sch.loaded) { if (then) then(); return; }
  views.sch.load('/sch.svg?board=' + qb() + '&page=' + encodeURIComponent(p.key) + '&r=' + p.tok,
                 rev, state.index, then);
}
function selectPage(k, then) {
  if (!pageRow(k)) return;
  if (state.mode === 'pcb') setMode('sch');
  if (k !== state.page) {
    views.sch.save(); clearTimeout(views.sch._saveT);   // the view memory belongs to the OLD page
    views.sch.loaded = false;                            // ...so the new one restores or fits
    state.page = k;
    try { sessionStorage.setItem('kpage:' + state.board, k); } catch (e) {}
    syncUrl();
  }
  showPage(then);
}
function stepPage(d) {
  if (!state.pages.length) return;
  const i = state.pages.findIndex(p => p.key === state.page);
  selectPage(state.pages[(i + d + state.pages.length) % state.pages.length].key);
}
function pageTip(p) {
  const t = [p.msg || ''];
  if (p.edits) t.push(p.edits + ' local edit(s) on this page in EasyEDA since its baseline');
  else if (p.edits === 0) t.push('no local edits since this page\'s baseline');
  else if (p.src === 'live') t.push('edits unknown: no baseline recorded for this page');
  if (p.last) t.push('the page synced most recently (EasyEDA\'s active tab at that sync)');
  return t.filter(Boolean).join('\n');
}
function renderPages() {
  const bar = $('#pagebar');
  const on = state.pages.length > 0 && state.mode !== 'pcb';
  if (bar.hidden === on) {
    bar.hidden = !on;
    requestAnimationFrame(() => visible().forEach(v => { v.unbox(); v.apply(); }));
  }
  if (!on) return;
  $('#ptabs').innerHTML = state.pages.map(p =>
    '<button class="ptab' + (p.key === state.page ? ' cur' : '') + (p.ok ? '' : ' dead') +
      '" data-k="' + esc(p.key) + '" title="' + esc(pageTip(p)) + '">' +
      '<span class="pn">' + p.n + '</span><span class="pt">' + esc(p.title) + '</span>' +
      (p.src ? '<span class="src ' + p.src + '">' + p.src.toUpperCase() + '</span>'
             : '<span class="src none">EMPTY</span>') +
      (p.edits ? '<span class="ed">' + p.edits + '</span>' : '') +
      (p.last ? '<span class="last"></span>' : '') +
    '</button>').join('');
  const notLive = state.pages.filter(p => p.src !== 'live').length;
  $('#phint').innerHTML =
    (notLive ? '<span class="warn" title="' + esc(notLive + ' page(s) are drawn from the PLAN, not ' +
      'from EasyEDA. Mirror every page with:\npython .claude/scripts/schwatch.py sync-pages --board ' +
      state.board) + '">' + notLive + ' not mirrored</span>' : '') +
    '<button data-step="-1" title="Previous page  ( PgUp / { )">&lsaquo;</button>' +
    '<button data-step="1" title="Next page  ( PgDn / } )">&rsaquo;</button>';
  const cur = $('#ptabs .ptab.cur');
  if (cur) cur.scrollIntoView({ block: 'nearest', inline: 'nearest' });
}
$('#ptabs').onclick = e => {
  const b = e.target.closest('.ptab');
  if (!b) return;
  if (b.dataset.k === state.page) views.sch.fit(); else selectPage(b.dataset.k);
};
$('#phint').onclick = e => {
  const b = e.target.closest('[data-step]');
  if (b) stepPage(+b.dataset.step);
};

let sideWanted = true;
function toggleSide() {
  sideWanted = !sideWanted;
  $('#sidebtn').classList.toggle('on', sideWanted);
  $('#side').classList.toggle('hide', !sideWanted || state.mode === 'pcb');
  requestAnimationFrame(() => visible().forEach(v => { v.unbox(); v.apply(); }));
}

// ---------------------------------------------------------------- blocks sidebar
function renderBlocks() {
  const side = $('#side');
  if (state.mode === 'pcb') return renderBoardBlocks(side);
  if (state.pages.length) return renderPageBlocks(side);
  const idx = state.index;
  if (!idx || !idx.frames.length) {
    side.innerHTML = '<h4>Blocks</h4><div style="padding:6px;color:#9aa3ad">none on this sheet</div>';
    return;
  }
  let h = '<h4>' + idx.frames.length + ' blocks</h4>';
  idx.frames.forEach((f, i) => {
    h += '<button class="blk" data-i="' + i + '">' + esc(f.n) + '</button>';
  });
  side.innerHTML = h;
  side.querySelectorAll('.blk').forEach(b => {
    b.onclick = () => {
      const f = idx.frames[+b.dataset.i];
      if (state.mode === 'pcb') setMode('sch');
      views.sch.goToBoxMm(f.x1, f.y1, f.x2, f.y2);
    };
  });
}
function esc(s) {
  return String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

// A multi-page sheet's blocks, one folding section per PAGE (the board's accordion, a different
// grouping): every block on every page is one click away, and a block on another page switches
// to that page and then frames the block.
function renderPageBlocks(side) {
  const fr = p => ((state.pidx[p.key] || {}).idx || {}).frames || [];
  const total = state.pages.reduce((a, p) => a + fr(p).length, 0);
  let h = '<h4>' + state.pages.length + ' pages <span class="hint">' + total + ' blocks</span></h4>';
  state.pages.forEach(p => {
    const sk = 'p:' + state.board + ':' + p.key, shut = ui.secShut.has(sk), rows = fr(p);
    h += '<div class="sec pg' + (p.key === state.page ? ' cur' : '') + (shut ? ' shut' : '') + '">' +
           '<div class="sech">' +
             '<button class="tw" data-tw="' + esc(sk) + '">' + (shut ? '▸' : '▾') + '</button>' +
             '<button class="blk" data-pg="' + esc(p.key) + '" title="' + esc(pageTip(p)) + '">' +
               '<span class="pnum">' + p.n + '</span>' + esc(p.title) + '</button>' +
             '<span class="cnt">' + rows.length + '</span>' +
           '</div>' +
           '<div class="secbody">' + (rows.map((f, i) =>
             '<button class="blk" data-pg="' + esc(p.key) + '" data-i="' + i + '">' + esc(f.n) + '</button>').join('') ||
             '<div class="none">' + (p.ok ? 'no blocks on this page' : 'nothing drawn yet') + '</div>') +
           '</div>' +
         '</div>';
  });
  side.innerHTML = h;
  side.querySelectorAll('[data-tw]').forEach(b => {
    b.onclick = () => {
      const k = b.dataset.tw;
      if (ui.secShut.has(k)) ui.secShut.delete(k); else ui.secShut.add(k);
      ui.saveBoxes(); renderBlocks();
    };
  });
  side.querySelectorAll('.sech .blk[data-pg]').forEach(b => {
    b.onclick = () => {
      if (b.dataset.pg === state.page) { setFocus(views.sch); views.sch.fit(); } else selectPage(b.dataset.pg);
    };
  });
  side.querySelectorAll('.secbody .blk[data-pg]').forEach(b => {
    b.onclick = () => {
      const k = b.dataset.pg, i = +b.dataset.i;
      selectPage(k, () => {
        const f = ((state.pidx[k] || {}).idx || { frames: [] }).frames[i];
        if (f) { setFocus(views.sch); views.sch.goToBoxMm(f.x1, f.y1, f.x2, f.y2); }
      });
    };
  });
}

// The board's boxes are switchable one by one, the way the schematic's block list is a list of
// places to go: same sidebar, different verb. Laid out as an ACCORDION -- a section per MASTER
// block with its sub-blocks folded inside it -- because a flat list of 33 names does not say
// which of them is a master and which belongs to it.
function renderBoardBlocks(side) {
  const fr = views.pcb.frames;
  if (!fr) {
    side.innerHTML = '<h4>Boxes</h4><div class="none">no block plan for this board</div>';
    return;
  }
  const rows = fr.frames;
  const shownCount = rows.filter(f => !ui.boxOff.has(f.n)).length;
  const on = f => ui.boxesOn && !ui.boxOff.has(f.n);

  // group by the schematic group: its master frames (a torn master has several pieces) and the
  // sub-blocks that belong to it; everything with no group falls to the end.
  const secs = new Map();
  rows.forEach((f, i) => {
    const key = f.grp || (f.lvl === 'master' ? f.n : '');
    if (!key) return;
    const g = secs.get(key) || { key, masters: [], kids: [] };
    (f.lvl === 'master' ? g.masters : g.kids).push(i);
    secs.set(key, g);
  });
  const loose = rows.map((f, i) => i).filter(i => !rows[i].grp && rows[i].lvl !== 'master');

  const chip = f => '<span class="sw" style="background:rgb(' + f.c.join(',') + ')"></span>';
  const row = i => {
    const f = rows[i];
    return '<button class="blk' + (on(f) ? '' : ' off') + '" data-i="' + i + '" title="sub-block">' +
           chip(f) + esc(f.n) + '</button>';
  };

  let h = '<h4>Boxes <span class="hint">' + (ui.boxesOn ? shownCount + '/' + rows.length : 'off') + '</span></h4>' +
          '<div class="row"><button data-all="1">All</button><button data-all="0">None</button>' +
          '<button data-all="m">Masters</button></div>';
  [...secs.values()].forEach(g => {
    const m = rows[g.masters[0]] || rows[g.kids[0]];
    const title = g.masters.length ? rows[g.masters[0]].n.replace(/ \(part\)$/, '') : g.key;
    const shut = ui.secShut.has(g.key);
    const lit = g.masters.some(i => on(rows[i])) || (!g.masters.length && g.kids.some(i => on(rows[i])));
    const kidsOn = g.kids.filter(i => on(rows[i])).length;
    h += '<div class="sec' + (shut ? ' shut' : '') + '" data-sec="' + esc(g.key) + '">' +
           '<div class="sech">' +
             '<button class="tw" data-tw="' + esc(g.key) + '">' + (shut ? '\u25b8' : '\u25be') + '</button>' +
             '<button class="blk' + (lit ? '' : ' off') + '" data-m="' + esc(g.key) + '" title="master block">' +
               chip(m) + esc(title) + '</button>' +
             '<span class="cnt" data-sall="' + esc(g.key) + '" title="all the boxes in this master">' +
               kidsOn + '/' + g.kids.length + '</span>' +
           '</div>' +
           '<div class="secbody">' + (g.kids.map(row).join('') || '<div class="none">no sub-blocks</div>') + '</div>' +
         '</div>';
  });
  if (loose.length) {
    const shut = ui.secShut.has('\u0000loose');
    h += '<div class="sec' + (shut ? ' shut' : '') + '">' +
           '<div class="sech"><button class="tw" data-tw="\u0000loose">' + (shut ? '\u25b8' : '\u25be') + '</button>' +
           '<button class="blk" data-noop="1" style="cursor:default" title="blocks in no master">' +
           'no master</button><span class="cnt">' + loose.filter(i => on(rows[i])).length + '/' + loose.length + '</span></div>' +
           '<div class="secbody">' + loose.map(row).join('') + '</div></div>';
  }
  side.innerHTML = h;

  const flip = (idxs, want) => {
    ui.boxesOn = true;
    idxs.forEach(i => { if (want) ui.boxOff.delete(rows[i].n); else ui.boxOff.add(rows[i].n); });
    ui.redrawBoxes();
  };
  side.querySelectorAll('[data-all]').forEach(b => {
    b.onclick = () => {
      const m = b.dataset.all;
      ui.boxesOn = true;
      if (m === '1') ui.boxOff.clear();
      else if (m === '0') rows.forEach(f => ui.boxOff.add(f.n));
      else { ui.boxOff.clear(); rows.forEach(f => { if (f.lvl !== 'master') ui.boxOff.add(f.n); }); }
      ui.redrawBoxes();
    };
  });
  side.querySelectorAll('[data-tw]').forEach(b => {
    b.onclick = () => {
      const k = b.dataset.tw;
      if (ui.secShut.has(k)) ui.secShut.delete(k); else ui.secShut.add(k);
      ui.saveBoxes(); renderBlocks();
    };
  });
  side.querySelectorAll('[data-m]').forEach(b => {
    b.onclick = () => {
      const g = secs.get(b.dataset.m);
      flip(g.masters, !g.masters.some(i => on(rows[i])));
    };
  });
  side.querySelectorAll('[data-sall]').forEach(b => {
    b.onclick = () => {
      const g = secs.get(b.dataset.sall);
      const all = g.masters.concat(g.kids);
      flip(all, !all.every(i => on(rows[i])));
    };
  });
  side.querySelectorAll('.secbody .blk').forEach(b => {
    b.onclick = () => {
      const f = rows[+b.dataset.i];
      if (!ui.boxesOn) { ui.boxesOn = true; rows.forEach(q => ui.boxOff.add(q.n)); }
      if (ui.boxOff.has(f.n)) ui.boxOff.delete(f.n); else ui.boxOff.add(f.n);
      ui.redrawBoxes();
    };
  });
}

// ---------------------------------------------------------------- agent activity
// The files tell the panel WHAT changed; the journal tells it WHO is doing WHAT to WHICH
// board. With Follow on the panel goes where the agent is -- the lab copy an iteration
// writes, not the board that sorts first -- so a placement run is watched as it happens.
try { state.act.follow = sessionStorage.getItem('kfollow') !== '0'; } catch (e) {}
ui.loadBoxes();
{ const b = $('#boxbtn'); if (b) { b.classList.toggle('on', ui.boxesOn); b.textContent = ui.boxesOn ? 'Boxes' : 'Boxes off'; } }
function setFollow(on) {
  state.act.follow = on; $('#follow').classList.toggle('on', on);
  try { sessionStorage.setItem('kfollow', on ? '1' : '0'); } catch (e) {}
  if (on && state.act.last) followTo(state.act.last).catch(() => {});
}
function fmtScore(ev) {
  const p = [];
  if (ev.iter != null) p.push('iter ' + ev.iter + (ev.max_iter ? '/' + ev.max_iter : ''));
  if (ev.hard != null) p.push('hard ' + ev.hard);
  if (ev.review != null) p.push('review ' + ev.review);
  if (ev.hpwl != null) p.push('HPWL ' + Math.round(ev.hpwl) + ' mm');
  if (ev.unconnected != null) p.push('open ' + ev.unconnected);
  if (ev.drc != null) p.push('DRC ' + ev.drc);
  return p.join(' \u00b7 ');
}
function hhmm(ts) { return new Date(ts * 1000).toTimeString().slice(0, 8); }
async function followTo(ev) {
  if (!ev.board) return;
  // a note naming a schematic PAGE (livehub.note(..., page="cm5")) takes the sheet to that page
  if (ev.board === state.board) {
    if (ev.page && ev.page !== state.page && pageRow(ev.page)) selectPage(ev.page);
    return;
  }
  if (!state.boards.includes(ev.board)) {
    const bs = await jget('/api/boards');           // a lab copy made since the page opened
    state.boards = bs.boards;
    $('#board').innerHTML = bs.boards.map(b => '<option>' + esc(b) + '</option>').join('');
    if (!state.boards.includes(ev.board)) return;   // not on disk (yet)
  }
  if (ev.page) state.askPage = ev.page;
  await selectBoard(ev.board);
  if (ev.view === 'pcb' && state.mode === 'sch') setMode('pcb');
  if (ev.view === 'sch' && state.mode === 'pcb') setMode('sch');
}
async function pullActivity(first) {
  const a = await jget('/api/activity?since=' + state.act.n);
  if (a.n < state.act.n) { state.act.n = 0; state.act.events = []; }   // journal was trimmed
  const fresh = a.events.filter(e => e.i > state.act.n);
  state.act.n = a.n;
  if (fresh.length) {
    state.act.events = state.act.events.concat(fresh).slice(-60);
    state.act.last = fresh[fresh.length - 1];
    renderActivity();
    // On page open only a RECENT note pulls the view along; yesterday's run should not.
    const recent = (Date.now() / 1000 - state.act.last.ts) < 600;
    if (state.act.follow && (!first || recent)) await followTo(state.act.last);
  }
  const live = state.act.last && (Date.now() / 1000 - state.act.last.ts) < 120;
  $('#agent').classList.toggle('live', !!live);
}
// ---------------------------------------------------------------- layers
// Which copper layers the board has, and which of them are hidden. The picture
// is a server-side raster, so hiding a layer is a re-render, not a CSS toggle
// -- the variant is cached under the same rev token, so the second visit to a
// layer set costs nothing.
const LCOL = { 'F.Cu': '#c83232', 'In1.Cu': '#3c8c3c', 'In2.Cu': '#a08040', 'B.Cu': '#4a7ad0' };
state.layers = [];        // [{layer, tracks, pours, vias}] present on this board
state.lhidden = [];       // hidden by the user
state.lshow = true;       // is the right sidebar open

function toggleLayers() {
  state.lshow = !state.lshow;
  const b = document.getElementById('layerbtn');
  if (b) b.classList.toggle('on', state.lshow);
  renderLayers();
}

function layerParam() {
  if (!state.layers.length || !state.lhidden.length) return '';
  const on = state.layers.map(l => l.layer).filter(l => state.lhidden.indexOf(l) < 0);
  return on.length ? '&layers=' + encodeURIComponent(on.join(',')) : '';
}

function saveLayers() {
  try { localStorage.setItem('lay:' + qb(), JSON.stringify(state.lhidden)); } catch (e) {}
}
function loadLayers() {
  try {
    const v = JSON.parse(localStorage.getItem('lay:' + qb()) || '[]');
    state.lhidden = Array.isArray(v) ? v : [];
  } catch (e) { state.lhidden = []; }
}

function renderLayers() {
  const box = document.getElementById('rside');
  if (!box) return;
  const show = state.lshow && state.mode !== 'sch';
  box.classList.toggle('hide', !show);
  if (!show) return;
  if (!state.layers.length) {
    box.innerHTML = '<h4>Layers</h4><div class="none">no copper captured yet</div>';
    return;
  }
  const rows = state.layers.map(L => {
    const off = state.lhidden.indexOf(L.layer) >= 0;
    const what = [];
    if (L.tracks) what.push(L.tracks + ' tr');
    if (L.pours) what.push(L.pours + ' pour');
    if (L.vias) what.push(L.vias + ' via');
    return '<div class="row ' + (off ? 'off' : 'on') + '" data-l="' + L.layer + '">'
      + '<span class="box">' + (off ? '' : '&#10003;') + '</span>'
      + '<span class="sw" style="background:' + (LCOL[L.layer] || '#888') + '"></span>'
      + '<span class="nm">' + L.layer + '</span>'
      + '<span class="ct">' + what.join(' &middot; ') + '</span></div>';
  }).join('');
  box.innerHTML = '<h4>Layers</h4>' + rows
    + '<div class="btns"><button data-all="1">All</button>'
    + '<button data-none="1">None</button></div>'
    + '<div class="none">hiding a layer hides its copper only &mdash; '
    + 'pads, outline and silk stay so the board is still readable</div>';
  box.querySelectorAll('.row').forEach(r => {
    r.onclick = () => {
      const l = r.dataset.l, i = state.lhidden.indexOf(l);
      if (i < 0) state.lhidden.push(l); else state.lhidden.splice(i, 1);
      saveLayers(); renderLayers(); reloadBoard();
    };
  });
  const all = box.querySelector('[data-all]'), none = box.querySelector('[data-none]');
  if (all) all.onclick = () => { state.lhidden = []; saveLayers(); renderLayers(); reloadBoard(); };
  if (none) none.onclick = () => {
    state.lhidden = state.layers.map(l => l.layer);
    saveLayers(); renderLayers(); reloadBoard();
  };
}

function reloadBoard() {
  if (!state.rev || state.rev === -1) return;
  views.pcb.load('/pcb.png?board=' + qb() + '&r=' + state.rev + layerParam(),
                 state.rev + ':' + state.lhidden.join(','), null);
}

async function loadCopperLayers() {
  const r = await jget('/api/copperlayers?board=' + qb());
  state.layers = (r && r.layers) || [];
  loadLayers();
  renderLayers();
}

function renderActivity() {
  const ev = state.act.last;
  if (!ev) return;
  $('#aboard').textContent = ev.board || '';
  $('#amsg').textContent = ev.msg; $('#amsg').title = ev.msg;
  $('#ascore').textContent = fmtScore(ev);
  $('#awhen').textContent = hhmm(ev.ts) + (ev.tool ? ' \u00b7 ' + ev.tool : '');
  $('#alogbox').innerHTML = state.act.events.slice().reverse().map(e =>
    '<div><span class="t">' + hhmm(e.ts) + '</span><span class="b">' + esc(e.board || '') + '</span>' +
    esc(e.msg) + (fmtScore(e) ? ' <span class="t">' + esc(fmtScore(e)) + '</span>' : '') + '</div>').join('');
}
$('#follow').onclick = () => setFollow(!state.act.follow);
$('#follow').classList.toggle('on', state.act.follow);
$('#alogbtn').onclick = () => { $('#alogbox').hidden = !$('#alogbox').hidden; };

// ---------------------------------------------------------------- search
let hitList = [], hitSel = 0;
// Every page of a multi-page sheet is searched, the page on screen first among equal matches:
// a part on page 3 must not "not exist" because page 1 is showing.
function search(term) {
  const box = $('#hits');
  const q = term.trim().toLowerCase();
  const srcs = state.pages.length
    ? state.pages.filter(p => state.pidx[p.key]).map(p => ({ p, idx: state.pidx[p.key].idx }))
    : (state.index ? [{ p: null, idx: state.index }] : []);
  if (!q || !srcs.length) { box.hidden = true; hitList = []; return; }
  const out = [];
  for (const { p, idx } of srcs) {
    const page = p ? p.key : null, away = p && p.key !== state.page ? 1 : 0;
    let n = 0;
    for (const f of idx.frames) {
      const s = f.n.toLowerCase();
      const r = s === q ? 0 : s.startsWith(q) ? 1 : s.includes(q) ? 3 : -1;
      if (r >= 0) out.push({ r, away, page, t: f.n, b: 'block', box: f });
    }
    for (const L of idx.labels) {
      const s = L[0].toLowerCase();
      const r = s === q ? 0 : s.startsWith(q) ? 2 : s.includes(q) ? 4 : -1;
      if (r < 0) continue;
      out.push({ r, away, page, units: idx.units, t: L[0], x: L[1], y: L[2],
                 b: L[3] >= 0 && idx.frames[L[3]] ? idx.frames[L[3]].n : '' });
      if (++n > 400) break;
    }
  }
  out.sort((a, b) => a.r - b.r || a.away - b.away || a.t.length - b.t.length || a.t.localeCompare(b.t));
  hitList = out.slice(0, 60); hitSel = 0;
  box.hidden = false;
  const chip = h => {
    const p = h.page && pageRow(h.page);
    return p ? '<span class="pg" title="page ' + p.n + ' · ' + esc(p.title) + '">' + p.n + ' · ' +
               esc(p.title) + '</span>' : '';
  };
  box.innerHTML = hitList.length
    ? hitList.map((h, i) => '<div class="hit' + (i === 0 ? ' sel' : '') + '" data-i="' + i +
        '"><span class="t">' + esc(h.t) + '</span><span class="b">' + esc(h.b) + '</span>' + chip(h) + '</div>').join('')
    : '<div class="none">nothing matches “' + esc(term) + '”' +
      (state.pages.length ? ' on any of the ' + state.pages.length + ' pages' : '') + '</div>';
  box.querySelectorAll('.hit').forEach(el => { el.onclick = () => go(+el.dataset.i); });
}
function go(i) {
  const h = hitList[i]; if (!h) return;
  $('#hits').hidden = true; $('#q').blur();
  const jump = () => {
    setFocus(views.sch);
    if (h.box) views.sch.goToBoxMm(h.box.x1, h.box.y1, h.box.x2, h.box.y2);
    // 55 mm across the pane on a KiCad sheet; an EasyEDA sheet is in its own units (a passive is
    // ~40 of them, a block frame hundreds), so the same view is ~220 of those
    else views.sch.goToMm(h.x, h.y, (h.units || (state.index && state.index.units)) === 'units' ? 220 : 55);
  };
  // another page: switch, and aim only once that page's picture (and so its size) is in
  if (h.page && h.page !== state.page) return selectPage(h.page, jump);
  if (state.mode === 'pcb') setMode('sch');
  jump();
}
function moveSel(d) {
  if (!hitList.length) return;
  hitSel = clamp(hitSel + d, 0, hitList.length - 1);
  const els = $('#hits').querySelectorAll('.hit');
  els.forEach((e, i) => e.classList.toggle('sel', i === hitSel));
  if (els[hitSel]) els[hitSel].scrollIntoView({ block: 'nearest' });
}

// ---------------------------------------------------------------- server sync
async function jget(u) { const r = await fetch(u); return r.json(); }
function qb() { return encodeURIComponent(state.board); }

async function pull(force) {
  const st = await jget('/api/' + (force ? 'refresh' : 'state') + '?board=' + qb());
  if (st.error) {   // a lab copy being torn down and rebuilt: keep the last picture, say so
    $('#note').textContent = qb() + ': ' + st.error + ' (being rewritten?)';
    $('#dot').className = 'dot stale';
    return st;
  }
  $('#when').textContent = st.built || '—';
  const s = st.sch || {}, p = st.pcb || {};
  $('#note').textContent = [st.kind === 'easyeda' ? 'EasyEDA' : null,
                            s.ok ? s.msg : ('schematic: ' + (s.msg || '—')),
                            p.ok ? p.msg : null].filter(Boolean).join('   ·   ');
  $('#note').title = $('#note').textContent;
  $('#dot').className = 'dot' + ((s.ok || p.ok) ? '' : ' bad');
  if (st.rev === state.rev) return st;
  state.rev = st.rev;
  if ((st.pages || []).length) {
    // A multi-page sheet. The board rev moved because SOMETHING changed -- maybe another page's
    // sync, maybe the board; the strip and the indexes follow, but the picture on screen reloads
    // only if its own page's bytes changed (showPage compares the page token).
    const b = state.board;
    state.pages = st.pages;
    const want = pickPage();
    if (want !== state.page) { views.sch.save(); views.sch.loaded = false; state.page = want; }
    await loadPageIndexes();
    if (b !== state.board) return st;
    syncUrl();
    showPage();
  } else {
    if (state.pages.length) { state.pages = []; state.pidx = {}; state.page = null; renderPages(); syncUrl(); }
    state.index = s.ok ? await jget('/api/index?board=' + qb() + '&r=' + st.rev) : null;
    renderBlocks();
    if (s.ok) views.sch.load('/sch.svg?board=' + qb() + '&r=' + st.rev, st.rev, state.index);
    else views.sch.setEmpty('No schematic yet\n\n' + (s.msg || ''));
  }
  if (p.ok) {
    views.pcb.load('/pcb.png?board=' + qb() + '&r=' + st.rev + layerParam(),
                   st.rev + ':' + state.lhidden.join(','), null);
    loadCopperLayers();
    jget('/api/pcbblocks?board=' + qb() + '&r=' + st.rev)
      .then(fr => { views.pcb.setFrames(fr); renderBlocks(); })
      .catch(() => { views.pcb.setFrames(null); renderBlocks(); });
  } else views.pcb.setEmpty('No board yet\n\n' + (p.msg || ''));
  return st;
}

async function selectBoard(b) {
  state.board = b; state.rev = -1;
  state.pages = []; state.pidx = {}; state.page = null;
  $('#board').value = b;
  views.sch.loaded = views.pcb.loaded = false;
  history.replaceState(null, '', '?board=' + qb());
  await pull(false);
}

// ---------------------------------------------------------------- keyboard
document.addEventListener('keydown', e => {
  const typing = e.target.tagName === 'INPUT';
  if (typing) {
    if (e.key === 'Enter') { e.preventDefault(); go(hitSel); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); moveSel(1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); moveSel(-1); }
    else if (e.key === 'Escape') { $('#q').value = ''; $('#hits').hidden = true; $('#q').blur(); }
    return;
  }
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const v = focused();
  const step = e.shiftKey ? 220 : 60;
  switch (e.key) {
    case '/': e.preventDefault(); $('#q').focus(); $('#q').select(); break;
    case '?': showHelp($('#help').hidden); break;
    case 'f': setFollow(!state.act.follow); break;
    case 'Escape': showHelp(false); break;
    case '+': case '=': v.zoomCentre(1.3); break;
    case '-': case '_': v.zoomCentre(1 / 1.3); break;
    case '0': v.fit(); break;
    case '1': v.reset100(); break;
    case 'w': v.fitWidth(); break;
    case 's': setMode('sch'); break;
    case 'p': setMode('pcb'); break;
    case 'd': setMode('split'); break;
    case 'b': toggleSide(); break;
    case 'l': toggleLayers(); break;
    case 'i': v.el.classList.toggle('invert'); break;
    case 'x': ui.boxesOn = !ui.boxesOn; ui.redrawBoxes(); break;
    case 'm': ui.minimapOn = !ui.minimapOn;
      Object.values(views).forEach(x => x.mini.classList.toggle('off', !ui.minimapOn || !x.loaded));
      break;
    case 'r': pull(true); break;
    case 'PageUp': case '{': if (state.pages.length) { e.preventDefault(); stepPage(-1); } break;
    case 'PageDown': case '}': if (state.pages.length) { e.preventDefault(); stepPage(1); } break;
    case 'ArrowLeft': v.ox += step; v.apply(); e.preventDefault(); break;
    case 'ArrowRight': v.ox -= step; v.apply(); e.preventDefault(); break;
    case 'ArrowUp': v.oy += step; v.apply(); e.preventDefault(); break;
    case 'ArrowDown': v.oy -= step; v.apply(); e.preventDefault(); break;
    case '[': case ']': {
      const i = state.boards.indexOf(state.board);
      const n = (i + (e.key === ']' ? 1 : -1) + state.boards.length) % state.boards.length;
      selectBoard(state.boards[n]); break;
    }
  }
});

// ---------------------------------------------------------------- wiring
$('#zin').onclick = () => focused().zoomCentre(1.3);
$('#zout').onclick = () => focused().zoomCentre(1 / 1.3);
$('#zpct').onclick = () => focused().reset100();
$('#fit').onclick = () => focused().fit();
$('#fitw').onclick = () => focused().fitWidth();
$('#invert').onclick = () => focused().el.classList.toggle('invert');
$('#sidebtn').onclick = toggleSide;
$('#layerbtn').onclick = toggleLayers;
$('#boxbtn').onclick = () => { ui.boxesOn = !ui.boxesOn; ui.redrawBoxes(); };
$('#refresh').onclick = () => pull(true);
function showHelp(on) {
  $('#help').hidden = !on;
  $('#helpbtn').classList.toggle('on', on);   // the button stays visible above the overlay
}
$('#helpbtn').onclick = () => showHelp($('#help').hidden);
$('#helpclose').onclick = () => showHelp(false);
$('#help').onclick = e => { if (e.target.id === 'help') showHelp(false); };
document.querySelectorAll('#modes button').forEach(b => { b.onclick = () => setMode(b.dataset.mode); });
$('#q').oninput = e => search(e.target.value);
$('#q').onfocus = e => { if (e.target.value) search(e.target.value); };
document.addEventListener('pointerdown', e => {
  if (!e.target.closest('.find')) $('#hits').hidden = true;
});
addEventListener('resize', () => visible().forEach(v => { v.unbox(); v.apply(); }));

// ---------------------------------------------------------------- boot
(async function boot() {
  const bs = await jget('/api/boards');
  state.boards = bs.boards;
  const sel = $('#board');
  sel.innerHTML = bs.boards.map(b => '<option>' + esc(b) + '</option>').join('');
  sel.onchange = () => selectBoard(sel.value);
  let m = 'sch';
  try { m = sessionStorage.getItem('kmode') || 'sch'; } catch (e) {}
  setMode(m);                      // panes into the DOM BEFORE any artwork can load
  const asked = new URLSearchParams(location.search).get('board');
  await selectBoard(bs.boards.includes(asked) ? asked : (bs.selected || bs.boards[0]));
  await pullActivity(true).catch(() => {});
  let busy = false;
  // A panel in a background VS Code tab was still rebuilding-checking every 1.5 s. Nobody is
  // looking; the catch-up pull on the way back is instant.
  addEventListener('visibilitychange', () => { if (!document.hidden) pull(false).catch(() => {}); });
  setInterval(async () => {
    if (busy || document.hidden) return;   // a rebuilding board can answer slower than the poll
    busy = true;
    // /api/state rebuilds synchronously when the files moved, so a SLOW answer is
    // exactly the signal that something is being redrawn. Show that, not every poll.
    const t = setTimeout(() => $('#dot').classList.add('stale'), 400);
    try { await pullActivity(false); await pull(false); }
    catch (e) { $('#dot').className = 'dot bad'; }
    finally { clearTimeout(t); $('#dot').classList.remove('stale'); busy = false; }
  }, POLL);
})();
</script></body></html>"""


ART: dict[Path, tuple[float, int, bytes, bytes]] = {}
ART_LOCK = threading.Lock()


def artifact(p: Path) -> tuple[bytes, bytes]:
    """The bytes of a built artifact, and a gzip of them, cached on (mtime, size).

    Two costs this removes from the request path. Re-reading sch.svg is 2.6 MB off disk for
    every fetch, and gzipping it is ~120 ms of CPU -- neither is work a *serving* thread should
    ever do, because the file only changes when a rebuild changes it. Compressing once per
    rebuild instead of once per request also makes the wire form ~8x smaller, which is what the
    browser actually has to read before it can start parsing.
    """
    st = p.stat()
    key = (st.st_mtime, st.st_size)
    with ART_LOCK:
        hit = ART.get(p)
        if hit and (hit[0], hit[1]) == key:
            return hit[2], hit[3]
    raw = p.read_bytes()
    gz = gzip.compress(raw, 6) if len(raw) > 4096 else b""
    if gz and len(gz) >= len(raw):
        gz = b""
    with ART_LOCK:
        ART[p] = (st.st_mtime, st.st_size, raw, gz)
    return raw, gz


class Handler(BaseHTTPRequestHandler):
    boards: list[str] = []
    selected: str | None = None

    # HTTP/1.0 -- the stdlib default -- closes the socket after every response, so the panel
    # opened a brand new TCP connection for each poll, each artifact and each index fetch, and
    # paid the ::1 fallback described on Preview6 on every one of them (130+ sockets sat in
    # TIME_WAIT at any moment). 1.1 keeps one connection and reuses it. Every response here
    # goes through _send, which always sets Content-Length, which is what 1.1 requires.
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True     # TCP_NODELAY: header write + body write must not wait
    timeout = 65                       # reap an idle keep-alive connection's thread

    def log_message(self, *a):  # quiet
        pass

    def _send(self, code, body, ctype, extra=None, immutable=False, etag=""):
        if isinstance(body, str):
            body = body.encode("utf-8")
        gz = b""
        if isinstance(body, tuple):        # (raw, gzip) from artifact()
            body, gz = body
        if gz and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            body, enc = gz, "gzip"
        else:
            enc = ""
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if enc:
            self.send_header("Content-Encoding", enc)
        # A rev-stamped artifact URL names one immutable build, so re-selecting a board must not
        # re-download it. Everything else -- the page, the state, the board list -- must not be
        # cached at all or a rebuild would never show.
        self.send_header("Cache-Control",
                         "public, max-age=31536000, immutable" if immutable else "no-store")
        if etag:
            # A second line of defence. `immutable` means the browser need never ask, so a wrong
            # token is a wrong picture with no way back; an ETag at least lets a revalidating
            # client (a hard refresh, a proxy) find out.
            self.send_header("ETag", etag)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError):
            self.close_connection = True

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        board = (q.get("board") or [self.selected or (self.boards[0] if self.boards else "")])[0]

        if u.path in ("/", "/index.html"):
            return self._send(200, PAGE.replace("__POLL_MS__", str(int(POLL_SECONDS * 1000))), "text/html; charset=utf-8")

        if u.path == "/api/boards":
            # RE-SCAN. discover() at startup means every board made since -- including the
            # `_lab-<board>` copy autolayout_k does all its work on -- is invisible for the life
            # of the server, so the panel shows a stale picture of the real board while the
            # interesting one is right there on disk.
            now = discover()
            if now != self.boards:
                type(self).boards = now
            return self._send(200, json.dumps({"boards": self.boards, "selected": self.selected}),
                              "application/json")

        if u.path == "/api/copperlayers":
            return self._send(200, json.dumps({"layers": copper_layers_of(board)}),
                              "application/json")

        if u.path == "/api/state":
            if board not in self.boards:
                type(self).boards = discover()
            if board not in self.boards:
                return self._send(404, json.dumps({"error": "unknown board"}), "application/json")
            st = refresh(board)
            return self._send(200, json.dumps(public_state(st)), "application/json")

        if u.path in ("/sch.svg", "/pcb.png", "/api/index", "/api/pcbblocks"):
            name = {"/sch.svg": "sch.svg", "/pcb.png": "pcb.png", "/api/pcbblocks": "pcbblocks.json",
                    "/api/index": "index.json"}[u.path]
            page = (q.get("page") or [""])[0]
            if not page and name in ("sch.svg", "index.json"):
                # a paged board asked for its un-paged sheet (a tab still running the pre-paging
                # page, a script): page 1, never a 404 and never a frozen leftover
                rows = (STATE.get(board) or {}).get("pages") or []
                page = next((r["key"] for r in rows if r.get("ok")), "")
            if page and name in ("sch.svg", "index.json"):
                # one page of a multi-page sheet (build_pages); the key is sanitised the same way
                # the file was named, so a URL can never reach outside the board's build folder
                name = f"p-{safe_key(page)}" + (".svg" if name == "sch.svg" else ".json")
            p = OUT / board / name
            want = (q.get("layers") or [""])[0]
            if name == "pcb.png" and want:
                v = pcb_variant(board, want, (q.get("r") or [""])[0] or "0")
                if v is not None:
                    p = v
            if not p.exists():
                if u.path == "/api/index":
                    return self._send(200, json.dumps({"w": 0, "h": 0, "frames": [],
                                                       "labels": []}), "application/json")
                return self._send(404, b"not built", "text/plain")
            ctype = {".svg": "image/svg+xml", ".png": "image/png",
                     ".json": "application/json"}[p.suffix]
            # `r=<token>` is a hash of the built artifacts, so the URL really does name one
            # set of bytes for ever -- which is what `immutable` claims.
            tok = (q.get("r") or [""])[0]
            return self._send(200, artifact(p), ctype, immutable=bool(tok),
                              etag=f'"{tok}"' if tok else "")

        if u.path == "/api/activity":
            # WHAT THE AGENT IS DOING, as it does it. livehub.note() appends a JSON line per
            # step (which board, which stage, the scorecard numbers); the page polls this with
            # the line count it has seen and, with Follow on, switches itself to the board
            # being worked on. The picture already tracked the files; this tracks the WORK.
            import livehub
            try:
                since = int((q.get("since") or ["0"])[0] or 0)
            except ValueError:
                since = 0
            return self._send(200, json.dumps(livehub.read(since)), "application/json")

        if u.path == "/api/refresh":
            st = refresh(board, force=True)
            return self._send(200, json.dumps(public_state(st)), "application/json")

        self._send(404, b"not found", "text/plain")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", help="restrict to one board (default: every board with a KiCad sheet/pcb "
                                    "or an EasyEDA plan.json)")
    ap.add_argument("--port", type=int, default=3838)
    ap.add_argument("--once", action="store_true", help="build artifacts and exit; do not serve")
    a = ap.parse_args()

    boards = discover()
    if a.board:
        if a.board not in boards:
            print(f"kicadpreview: no board '{a.board}' under boards/ (have: {', '.join(boards) or 'none'})")
            return 2
        boards = [a.board]
    if not boards:
        print("kicadpreview: no boards found under boards/ (a KiCad board has <b>.kicad_sch / "
              "<b>.kicad_pcb, an EasyEDA one plan.json)")
        return 2

    if a.once:
        for b in boards:
            st = refresh(b, force=True)
            print(f"  {b}: sch {'ok' if st['sch']['ok'] else 'FAIL'} ({st['sch']['msg']}) | "
                  f"pcb {'ok' if st['pcb']['ok'] else '--'} ({st['pcb']['msg']})")
        return 0

    Handler.boards = boards
    # Default to the board someone is actually working on -- the most recently touched
    # sheet or pcb -- not whichever sorts first alphabetically.
    def recency(b: str) -> float:
        return max((p.stat().st_mtime for p in sources(b).values() if p.exists()), default=0.0)
    Handler.selected = a.board or max(boards, key=recency)

    # BIND FIRST, build after. A duplicate instance (two folder-open tasks, a second
    # window, a stale detached process) must find out the port is taken in milliseconds
    # -- not after minutes of exporting every board's sheet, which is what a build-first
    # ordering did (seen 2026-09-13: the second instance ran >5 min before reporting).
    if port_busy(a.port):
        print(f"kicadpreview: http://localhost:{a.port} is already serving -- leaving it alone")
        return 0
    try:
        srv = Preview(("127.0.0.1", a.port), Handler)
    except OSError as e:
        # Already serving (two folder-open tasks, a stale detached process, a second
        # window). That is the normal case, not a failure: say so and exit 0 so the
        # caller's health check finds the panel that IS up.
        print(f"kicadpreview: port {a.port} already in use -- a panel is already serving there ({e.__class__.__name__})")
        return 0
    # ...and the SAME handler on ::1, because that is the address `localhost` actually resolves
    # to first. Bound second and never fatal: a machine with IPv6 switched off is still served.
    srv6 = None
    try:
        srv6 = Preview6(("::1", a.port), Handler)
        threading.Thread(target=srv6.serve_forever, daemon=True).start()
    except OSError as e:
        print(f"kicadpreview: no IPv6 loopback listener ({e.__class__.__name__}) -- "
              f"use http://127.0.0.1:{a.port} if localhost feels slow")
    print(f"kicadpreview: http://localhost:{a.port}  ({len(boards)} board(s): {', '.join(boards)})")
    print("  schematic + board, rebuilt whenever the files change. Ctrl+C to stop.")
    # Warm only the board that will be shown; the rest build on first request. Exporting
    # every sheet up front costs ~10 s per metre-tall board and delays the page for a
    # board nobody asked for.
    threading.Thread(target=refresh, args=(Handler.selected,), kwargs={"force": True},
                     daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nkicadpreview: stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
