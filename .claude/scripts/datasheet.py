#!/usr/bin/env python3
"""Datasheet ingestion: fetch/cache PDF datasheets, locate the pages that
matter, and extract the parts a figure cannot be trusted to convey by eye.

THE EXTRACTION CONTRACT — split by artifact, since each fails differently:

  * FIGURES (layout diagrams, land patterns, application circuits) — LOOK at
    them. `figures --render` crops the figure and blows it up; then Read the
    PNG. Never reconstruct a diagram from extracted text.
  * NUMBERS (electrical characteristics, absolute maxima, timing) — do NOT
    read them off an image. `tables` pulls the real cell grid out of the text
    layer, so MIN/TYP/MAX are exact instead of transcribed.
  * CURVES (derating, RDS(on) vs VGS, efficiency) — `curve` digitizes the
    vector polyline against a fitted axis and prints real (x, y) samples.
    Reading a value off a plot by eye is a guess; this is arithmetic.

Every datasheet in this cache except a 1-page mechanical drawing has a real
embedded text layer, so OCR is the exception, not the pipeline.

Commands:
  python datasheet.py fetch   <C####|URL> [--name x]  # download + register
  python datasheet.py list
  python datasheet.py toc     <name>                  # PDF bookmarks
  python datasheet.py find    <name> [re] [--layout]  # page hits + context
  python datasheet.py text    <name> --pages 26-28    # normalized text
  python datasheet.py tables  <name> --pages 4-5      # exact cell grids
  python datasheet.py figures <name> --pages 77       # figure bboxes/crops
  python datasheet.py curve   <name> --page 7         # digitize a chart
  python datasheet.py render  <name> --page 26        # whole page -> PNG

`find --layout` uses a preset regex for layout/thermal/land-pattern guidance.
Cache: datasheets/ (gitignored) + index.json. LCSC ids resolve via the public
wwwapi endpoint; if that fails, get the URL from the jlcpcb-parts MCP
(search_components / get_component_details both return a Datasheet link).

Methodology + the verified text-layer traps: knowledge/datasheet-reading.md
"""
import argparse
import csv
import json
import math
import os
import re
import sqlite3
import sys
import urllib.request
from pathlib import Path

import fitz  # PyMuPDF

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

REPO = Path(__file__).resolve().parent.parent.parent
CACHE = REPO / "datasheets"
INDEX = CACHE / "index.json"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) datasheet-cache"}

LAYOUT_RE = (r"layout|thermal|exposed\s*(die\s*)?pad|land\s*pattern|"
             r"heat\s*sink|heatsink|dissipat|copper|via[s]?\b|GND\s*plane|"
             r"PCB|footprint|solder\s*mask|paste|RDSON|junction")

# ------------------------------------------------------- text normalization
# Datasheet text layers are dirty in ways that change NUMBERS and UNITS, which
# is the one category of error that reaches copper. Every substitution here is
# lossless-by-intent: it never merges distinct glyphs into one meaning.
LIGATURES = {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl",
             "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "st", "ﬆ": "st"}
# Minus-like glyphs -> ASCII. U+2212 MINUS is what most vendor tools emit;
# leaving it in breaks float() and every numeric regex.
MINUSES = {"−": "-", "‐": "-", "‑": "-", "–": "-",
           "˗": "-", "－": "-"}
# Canonicalize the micro/ohm families so a grep for "µF" or "Ω" finds all.
SYMBOLS = {"µ": "μ", "Ω": "Ω",
           "“": '"', "”": '"', "‘": "'", "’": "'",
           "…": "...", " ": " ", " ": " ", " ": " ",
           " ": " ", "−−": "--"}
MINUS_WORD = re.compile(r"^[-−‐‑–˗]$")
NUM_WORD = re.compile(r"^[-+−]?\d*\.?\d+$")
# A Symbol-font micro sign frequently survives as a bare "m" orphaned next to
# a unit in parentheses: "Integral Nonlinearity ( V)" + a stray "m" (ADS1115
# p7, verified). Silently rewriting would be a 1000x unit error either way, so
# this only WARNS.
MU_SUSPECT = re.compile(r"\(\s+(?=[VAWFSsHΩΩ])|\(\s*[mM]\s*[VAWFS]\s*\)")


def normalize(text):
    """Repair the text layer without changing any value's meaning."""
    for src, dst in LIGATURES.items():
        text = text.replace(src, dst)
    for src, dst in MINUSES.items():
        text = text.replace(src, dst)
    for src, dst in SYMBOLS.items():
        text = text.replace(src, dst)
    # Spaced decimals: "1 . 25" / "0. 275" / "4 .7" -> joined. Bounded to a
    # digit-dot-digit core so it cannot glue a sentence to a list item.
    text = re.sub(r"(?<=\d)\s*\.\s*(?=\d)", ".", text)
    return text


def page_text(page, raw=False):
    """Reading-order text. sort=True fixes multi-column datasheet pages, where
    the raw stream interleaves the two columns line by line."""
    t = page.get_text("text", sort=not raw)
    return t if raw else normalize(t)


def warn_text_layer(page, pno):
    """Emit the traps that would otherwise be read as fact."""
    out = []
    t = page.get_text("text")
    if len(t.strip()) < 100:
        drawn = len(page.get_drawings()) + len(page.get_images())
        out.append(f"p{pno}: no usable text layer"
                   + (f" ({drawn} vector/image objects) — render and LOOK"
                      if drawn else " — page may be blank"))
    if MU_SUSPECT.search(t):
        out.append(f"p{pno}: a unit in parentheses is missing its prefix "
                   f"glyph — likely a Symbol-font micro the text layer "
                   f"dropped. CONFIRM the unit on the rendered page "
                   f"before using it (mV vs μV is 1000x).")
    return out


def load_index():
    if INDEX.is_file():
        return json.loads(INDEX.read_text(encoding="utf-8"))
    return {}


def save_index(idx):
    CACHE.mkdir(exist_ok=True)
    INDEX.write_text(json.dumps(idx, indent=2), encoding="utf-8")


def http_get(url, timeout=60):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


JLCPCB_DB = Path(os.environ.get(
    "JLCPCB_DB",
    Path(os.environ.get("LOCALAPPDATA", Path.home()))
    / "fastmcp" / "jlcpcb-mcp" / "components.sqlite"))


def resolve_lcsc(code):
    """LCSC product code -> datasheet pdf URL.

    Reads the jlcpcb-parts MCP's local SQLite mirror (~2 GB, downloaded by that
    server on first use; JLCPCB_DB overrides the path). Keys are `C4153167`-style
    and the `datasheet` column holds the URL, so this is a local lookup with no
    network round-trip and no MCP call.

    This replaced `wwwapi.lcsc.com/v1/products/detail`, which **no longer resolves
    as a domain** — every `fetch C####` had been failing with a DNS error, not an
    HTTP one, so the old code's "no pdfUrl" message never even printed.
    """
    if not JLCPCB_DB.exists():
        sys.exit(f"LCSC mirror not found at {JLCPCB_DB}.\n"
                 f"Run any jlcpcb-parts MCP search once to download it, set JLCPCB_DB,\n"
                 f"or pass an explicit URL: datasheet.py fetch <url> --name <name>")
    con = sqlite3.connect(f"file:{JLCPCB_DB.as_posix()}?mode=ro", uri=True)
    try:
        row = con.execute(
            "select datasheet from components where lcsc = ?", (code,)).fetchone()
    finally:
        con.close()
    if not row or not row[0]:
        sys.exit(f"{code} has no datasheet in the LCSC mirror (consigned modules and "
                 f"JLC in-house parts often do not).\n"
                 f"Pass the URL directly: datasheet.py fetch <url> --name <name>\n"
                 f"For a whole board, use: .claude/scripts/dsdb.py build --board <name>")
    return row[0]


def doc_path(idx, name):
    entry = idx.get(name)
    if not entry:
        sys.exit(f"no cached datasheet '{name}' — run fetch first. "
                 f"Have: {', '.join(idx) or '(none)'}")
    return CACHE / entry["file"]


def parse_pages(spec, page_count):
    out = []
    for part in spec.split(","):
        if "-" in part:
            a, b = part.split("-", 1)
            out.extend(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    return [p for p in out if 1 <= p <= page_count]


# ---------------------------------------------------------------- commands

def cmd_fetch(args):
    idx = load_index()
    src = args.source
    lcsc = None
    if re.fullmatch(r"C\d+", src):
        lcsc = src
        url = resolve_lcsc(src)
    else:
        url = src
    name = args.name or (lcsc.lower() if lcsc else
                         re.sub(r"\W+", "-", Path(url.split("?")[0]).stem)[:40])
    CACHE.mkdir(exist_ok=True)
    blob = http_get(url)
    if not blob.startswith(b"%PDF"):
        sys.exit(f"downloaded content is not a PDF ({len(blob)} bytes, "
                 f"starts {blob[:12]!r}) — check the URL")
    fname = f"{name}.pdf"
    (CACHE / fname).write_bytes(blob)
    with fitz.open(CACHE / fname) as doc:
        pages = doc.page_count
        title = doc.metadata.get("title") or ""
    idx[name] = {"file": fname, "lcsc": lcsc, "url": url,
                 "pages": pages, "title": title}
    save_index(idx)
    print(f"cached '{name}': {pages} pages, {len(blob)//1024} KB -> "
          f"datasheets/{fname}")
    print(f"next: python .claude/scripts/datasheet.py find {name} --layout")


def cmd_list(_args):
    idx = load_index()
    for name, e in idx.items():
        print(f"{name:24} {e['pages']:4}p  {e.get('lcsc') or '-':10} "
              f"{e.get('title','')[:60]}")
    if not idx:
        print("(cache empty)")


def cmd_toc(args):
    idx = load_index()
    with fitz.open(doc_path(idx, args.name)) as doc:
        toc = doc.get_toc()
    if not toc:
        print("no PDF outline — use: find", args.name, "--layout")
        return
    for level, title, page in toc:
        print(f"{'  ' * (level - 1)}p{page:<4} {title}")


def cmd_find(args):
    idx = load_index()
    pattern = LAYOUT_RE if args.layout else args.regex
    if not pattern:
        sys.exit("give a regex or --layout")
    rx = re.compile(pattern, re.IGNORECASE)
    hits = {}
    with fitz.open(doc_path(idx, args.name)) as doc:
        for pno in range(doc.page_count):
            # normalized so a search for "µF", "Ω" or "-40" matches whichever
            # codepoint the vendor's PDF generator happened to emit
            lines = page_text(doc[pno]).splitlines()
            matched = [ln.strip() for ln in lines if rx.search(ln)]
            if matched:
                hits[pno + 1] = matched
    if not hits:
        print("no matches")
        return
    # rank pages by hit density so the agent reads the best pages first
    ranked = sorted(hits.items(), key=lambda kv: -len(kv[1]))
    dense = [p for p, m in ranked if len(m) >= max(3, len(ranked[0][1]) // 3)]
    print(f"pages by hit count: "
          f"{', '.join(f'p{p}({len(m)})' for p, m in ranked[:12])}")
    if dense:
        print(f"READ THESE VISUALLY: Read(..., pages=\"{min(dense)}-{max(dense)}\")"
              if max(dense) - min(dense) <= 19 else
              f"READ THESE VISUALLY (chunks of <=20): {sorted(dense)}")
    for page, matched in sorted(hits.items()):
        shown = matched if args.all else matched[:4]
        for ln in shown:
            print(f"p{page:<4} {ln[:110]}")
        if len(matched) > len(shown):
            print(f"p{page:<4} ... +{len(matched) - len(shown)} more")


def cmd_text(args):
    idx = load_index()
    with fitz.open(doc_path(idx, args.name)) as doc:
        for pno in parse_pages(args.pages, doc.page_count):
            page = doc[pno - 1]
            print(f"===== page {pno} =====")
            for w in warn_text_layer(page, pno):
                print(f"[warn] {w}")
            print(page_text(page, raw=args.raw))


# ------------------------------------------------------------------ tables

def _clean_grid(rows):
    """Drop all-empty rows and columns; collapse newlines inside cells."""
    grid = [[(c or "").replace("\n", " ").strip() for c in r] for r in rows]
    grid = [r for r in grid if any(r)]
    if not grid:
        return grid
    ncol = max(len(r) for r in grid)
    grid = [r + [""] * (ncol - len(r)) for r in grid]
    keep = [i for i in range(ncol) if any(r[i] for r in grid)]
    return [[r[i] for i in keep] for r in grid]


def _print_grid(grid):
    if not grid:
        return
    widths = [min(30, max(len(r[i]) for r in grid))
              for i in range(len(grid[0]))]
    for r in grid:
        print("  " + " | ".join(c[:w].ljust(w) for c, w in zip(r, widths)))


def cmd_tables(args):
    idx = load_index()
    path = doc_path(idx, args.name)
    rx = re.compile(args.grep, re.IGNORECASE) if args.grep else None
    out_dir = REPO / ".tmp" / "datasheet-tables"
    found = 0
    with fitz.open(path) as doc:
        pages = (parse_pages(args.pages, doc.page_count) if args.pages
                 else range(1, doc.page_count + 1))
        for pno in pages:
            page = doc[pno - 1]
            tables, strategy = [], "lines"
            for strat in ("lines", "text"):
                try:
                    tables = page.find_tables(strategy=strat).tables
                except Exception:
                    tables = []
                if tables:
                    strategy = strat
                    break
            for ti, t in enumerate(tables, 1):
                grid = _clean_grid(t.extract())
                if not grid or len(grid) < 2:
                    continue
                flat = normalize(" ".join(" ".join(r) for r in grid))
                if rx and not rx.search(flat):
                    continue
                found += 1
                grid = [[normalize(c) for c in r] for r in grid]
                print(f"===== p{pno} table {ti} — {len(grid)}x{len(grid[0])}"
                      f"  (strategy={strategy})")
                if strategy == "text":
                    print("  [warn] borderless table: recovered by text "
                          "alignment, so columns may split mid-word. The "
                          "VALUES are exact; the grouping is a guess — "
                          "cross-check the header on the rendered page.")
                for w in warn_text_layer(page, pno):
                    print(f"  [warn] {w}")
                _print_grid(grid)
                if args.csv:
                    out_dir.mkdir(parents=True, exist_ok=True)
                    dest = out_dir / f"{args.name}-p{pno}-t{ti}.csv"
                    with dest.open("w", encoding="utf-8", newline="") as fh:
                        csv.writer(fh).writerows(grid)
                    print(f"  -> {dest.relative_to(REPO)}")
    if not found:
        print("no tables matched. Vendors that draw specs as plain aligned "
              "text defeat both strategies — fall back to: "
              f"datasheet.py figures {args.name} --pages <p> --render, "
              "then read the crop.")


# ----------------------------------------------------------------- figures

def _cluster_boxes(page, gap=8.0, min_side=60.0):
    """Merge vector + raster primitives into figure-sized regions."""
    boxes = []
    for g in page.get_drawings():
        r = fitz.Rect(g["rect"])
        if r.width > 0 and r.height > 0:
            boxes.append(r)
    for im in page.get_images(full=True):
        try:
            r = fitz.Rect(page.get_image_bbox(im))
        except Exception:
            continue
        if r.width > 0 and r.height > 0:
            boxes.append(r)
    clusters = []
    for b in boxes:
        grown = fitz.Rect(b.x0 - gap, b.y0 - gap, b.x1 + gap, b.y1 + gap)
        for c in [c for c in clusters if c.intersects(grown)]:
            clusters.remove(c)
            b = fitz.Rect(b) | c
        clusters.append(fitz.Rect(b))
    for _ in range(6):                       # settle transitive merges
        merged = []
        for c in clusters:
            grown = fitz.Rect(c.x0 - gap, c.y0 - gap, c.x1 + gap, c.y1 + gap)
            for m in [m for m in merged if m.intersects(grown)]:
                merged.remove(m)
                c = c | m
            merged.append(fitz.Rect(c))
        if len(merged) == len(clusters):
            break
        clusters = merged
    clusters = [c for c in clusters
                if c.width > min_side and c.height > min_side]
    clusters.sort(key=lambda r: (round(r.y0), round(r.x0)))
    return clusters


CAPTION_RE = re.compile(r"^\s*(Figure|Fig\.?|Table|Diagram|Chart)\s*[\d.]+",
                        re.IGNORECASE)


CAPTION_WORD = re.compile(r"^(Figure|Fig\.?|Table|Diagram|Chart)$",
                          re.IGNORECASE)


def _caption_for(page, box):
    """Caption words below the box, on the line of the nearest 'Figure' token.

    Word-level, not block-level: a two-column page puts both columns'
    captions in one block, so a block match returns "Figure 8. Figure 9."
    for each of them.
    """
    words = page.get_text("words")
    cands = [w for w in words if CAPTION_WORD.match(w[4])
             and -12 < w[1] - box.y1 < 46
             and box.x0 - 20 < (w[0] + w[2]) / 2 < box.x1 + 20]
    if not cands:
        return ""
    cx = (box.x0 + box.x1) / 2
    head = min(cands, key=lambda w: abs((w[0] + w[2]) / 2 - cx))
    line = [w for w in words
            if abs(w[1] - head[1]) < 4 and w[0] >= head[0] - 0.5
            and (w[0] + w[2]) / 2 < box.x1 + 30]
    line.sort(key=lambda w: w[0])
    return normalize(" ".join(w[4] for w in line)).strip()[:80]


def cmd_figures(args):
    idx = load_index()
    out_dir = Path(args.out) if args.out else CACHE / "renders"
    with fitz.open(doc_path(idx, args.name)) as doc:
        pages = (parse_pages(args.pages, doc.page_count) if args.pages
                 else range(1, doc.page_count + 1))
        for pno in pages:
            page = doc[pno - 1]
            figs = _cluster_boxes(page)
            if not figs:
                continue
            print(f"===== p{pno}: {len(figs)} figure region(s)")
            for fi, box in enumerate(figs, 1):
                cap = _caption_for(page, box)
                print(f"  fig{fi} bbox={[round(v) for v in box]} "
                      f"{round(box.width)}x{round(box.height)}pt  {cap}")
                if args.render:
                    out_dir.mkdir(parents=True, exist_ok=True)
                    pad = 6
                    clip = fitz.Rect(box.x0 - pad, box.y0 - pad,
                                     box.x1 + pad, box.y1 + pad) & page.rect
                    pix = page.get_pixmap(dpi=args.dpi, clip=clip)
                    dest = (out_dir /
                            f"{args.name}-p{pno}-fig{fi}-{args.dpi}dpi.png")
                    pix.save(dest)
                    print(f"       -> {dest}  ({pix.width}x{pix.height}px)")


# ------------------------------------------------------------- curve digitize

def _fit(ticks):
    """Least squares value = a*pixel + b over [(value, pixel)] -> a, b, r2."""
    n = len(ticks)
    if n < 3:
        return None
    sx = sum(p for _, p in ticks)
    sy = sum(v for v, _ in ticks)
    den = n * sum(p * p for _, p in ticks) - sx * sx
    if abs(den) < 1e-9:
        return None
    a = (n * sum(v * p for v, p in ticks) - sx * sy) / den
    b = (sy - a * sx) / n
    mean = sy / n
    ss_tot = sum((v - mean) ** 2 for v, _ in ticks)
    if ss_tot < 1e-12:
        return None
    r2 = 1 - sum((v - (a * p + b)) ** 2 for v, p in ticks) / ss_tot
    return a, b, r2


def _axis(ticks, name):
    """Fit linear; if that fails badly, try log10. -> (mapper, desc, r2)"""
    lin = _fit(ticks)
    if lin and lin[2] > 0.9995:
        a, b, r2 = lin
        return (lambda p: a * p + b), "linear", r2
    pos = [(v, p) for v, p in ticks if v > 0]
    if len(pos) >= 3:
        log = _fit([(math.log10(v), p) for v, p in pos])
        if log and log[2] > 0.9995:
            a, b, r2 = log
            return (lambda p: 10 ** (a * p + b)), "log10", r2
    best = max((f[2] for f in (lin,) if f), default=float("nan"))
    print(f"  [skip] {name} axis does not fit (best r2={best:.4f}). "
          f"Ticks read: {sorted(v for v, _ in ticks)}")
    return None, None, best


def _ticks(words, lo, hi, along, cross_lo, cross_hi, horizontal):
    """Numeric tick labels in a band beside the plot frame, with a detached
    leading minus glyph re-attached (vendor PDFs emit it as its own word)."""
    nums, mins = [], []
    for w in words:
        if NUM_WORD.match(w[4]):
            nums.append(w)
        elif MINUS_WORD.match(w[4]):
            mins.append(w)
    out = []
    for w in nums:
        cx, cy = (w[0] + w[2]) / 2, (w[1] + w[3]) / 2
        pos, cross = (cx, w[1]) if horizontal else (cy, w[2])
        if not (lo <= pos <= hi and cross_lo <= cross <= cross_hi):
            continue
        val = float(w[4].replace("−", "-"))
        for m in mins:
            if abs(m[3] - w[3]) < 3 and -1.0 <= w[0] - m[2] <= 6.0:
                val = -abs(val)
                break
        out.append((val, pos))
    return out


def cmd_curve(args):
    idx = load_index()
    with fitz.open(doc_path(idx, args.name)) as doc:
        pno = parse_pages(args.page, doc.page_count)[0]
        page = doc[pno - 1]
        drawings = page.get_drawings()
        frames = []
        for g in drawings:
            for it in g["items"]:
                if it[0] == "re":
                    r = fitz.Rect(it[1])
                    if r.width > 80 and r.height > 60:
                        frames.append(r)
        frames.sort(key=lambda r: (round(r.y0), round(r.x0)))
        if not frames:
            sys.exit(f"p{pno}: no plot frame found. This page's charts may "
                     f"be raster — use: figures {args.name} "
                     f"--pages {pno} --render")
        print(f"p{pno}: {len(frames)} plot frame(s)")
        words = page.get_text("words")
        targets = ([frames[args.frame]] if args.frame is not None
                   else frames)
        base = args.frame if args.frame is not None else 0
        for fi, fr in enumerate(targets, start=base):
            print(f"\n=== frame {fi} bbox={[round(v) for v in fr]}")
            xt = _ticks(words, fr.x0 - 25, fr.x1 + 25,
                        None, fr.y1 - 2, fr.y1 + 22, True)
            yt = _ticks(words, fr.y0 - 8, fr.y1 + 8,
                        None, fr.x0 - 60, fr.x0 + 4, False)
            fx, kx, rx2 = _axis(xt, "x")
            fy, ky, ry2 = _axis(yt, "y")
            if not (fx and fy):
                print("  Refusing to emit numbers from an uncalibrated axis. "
                      f"Render and read it: figures {args.name} "
                      f"--pages {pno} --render --dpi 300")
                continue
            xv = [v for v, _ in xt]
            yv = [v for v, _ in yt]
            print(f"  x: {kx} r2={rx2:.6f} over [{min(xv)}, {max(xv)}]   "
                  f"y: {ky} r2={ry2:.6f} over [{min(yv)}, {max(yv)}]")
            print("  [warn] axis UNITS come from the axis title, which this "
                  "script does not read — confirm them on the render.")
            pad = fitz.Rect(fr.x0 - 2, fr.y0 - 2, fr.x1 + 2, fr.y1 + 2)
            curves = 0
            for g in drawings:
                its = g["items"]
                if len(its) < args.min_segments:
                    continue
                if not all(i[0] == "l" for i in its):
                    continue
                if not pad.contains(fitz.Rect(g["rect"])):
                    continue
                pts = [its[0][1]] + [i[2] for i in its]
                # PATH order, never sorted by x: a curve that doubles back
                # (hysteresis, S-shape) would be silently rewritten by a sort.
                data = [(fx(q.x), fy(q.y)) for q in pts]
                curves += 1
                col = g.get("color") or ()
                xs = [x for x, _ in data]
                mono = (all(a <= b for a, b in zip(xs, xs[1:]))
                        or all(a >= b for a, b in zip(xs, xs[1:])))
                print(f"  curve {curves}: {len(pts)} points, "
                      f"rgb={tuple(round(c, 2) for c in col)}"
                      + ("" if mono else
                         "  [non-monotonic in x — path order, not sorted]"))
                step = max(1, (len(data) - 1) // max(1, args.samples - 1))
                shown = data[::step]
                if shown[-1] != data[-1]:
                    shown.append(data[-1])
                for x, y in shown:
                    print(f"     {x:12.5g} {y:12.5g}")
            if not curves:
                print(f"  no polyline with >={args.min_segments} segments "
                      f"inside this frame (try --min-segments 6; a dashed or "
                      f"bezier curve will not match).")


def cmd_render(args):
    idx = load_index()
    out_dir = Path(args.out) if args.out else CACHE / "renders"
    out_dir.mkdir(parents=True, exist_ok=True)
    with fitz.open(doc_path(idx, args.name)) as doc:
        for pno in parse_pages(args.page, doc.page_count):
            pix = doc[pno - 1].get_pixmap(dpi=args.dpi)
            out = out_dir / f"{args.name}-p{pno}-{args.dpi}dpi.png"
            pix.save(out)
            print(f"{out}  ({pix.width}x{pix.height})")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("source", help="LCSC code (C####) or direct PDF URL")
    f.add_argument("--name", help="cache name (default: lcsc code / url stem)")
    sub.add_parser("list")
    t = sub.add_parser("toc")
    t.add_argument("name")
    s = sub.add_parser("find")
    s.add_argument("name")
    s.add_argument("regex", nargs="?")
    s.add_argument("--layout", action="store_true",
                   help="preset layout/thermal/land-pattern regex")
    s.add_argument("--all", action="store_true", help="print every hit line")
    x = sub.add_parser("text")
    x.add_argument("name")
    x.add_argument("--pages", required=True, help="e.g. 26-28 or 5,7,26-28")
    x.add_argument("--raw", action="store_true",
                   help="skip reading-order sort + glyph normalization")
    b = sub.add_parser("tables")
    b.add_argument("name")
    b.add_argument("--pages", help="default: every page (slow on big PDFs)")
    b.add_argument("--grep", help="only tables whose text matches this regex")
    b.add_argument("--csv", action="store_true",
                   help="also write .tmp/datasheet-tables/<name>-p#-t#.csv")
    g = sub.add_parser("figures")
    g.add_argument("name")
    g.add_argument("--pages", help="default: every page")
    g.add_argument("--render", action="store_true",
                   help="crop each region to PNG")
    g.add_argument("--dpi", type=int, default=300)
    g.add_argument("--out", help="output dir (default datasheets/renders)")
    c = sub.add_parser("curve")
    c.add_argument("name")
    c.add_argument("--page", required=True)
    c.add_argument("--frame", type=int,
                   help="only this frame index (as printed); default all")
    c.add_argument("--samples", type=int, default=20,
                   help="points to print per curve (default 20)")
    c.add_argument("--min-segments", type=int, default=12,
                   help="shortest polyline treated as a curve (default 12)")
    r = sub.add_parser("render")
    r.add_argument("name")
    r.add_argument("--page", required=True, help="page or range, e.g. 26 / 26-28")
    r.add_argument("--dpi", type=int, default=200)
    r.add_argument("--out", help="output dir (default datasheets/renders)")
    args = p.parse_args()
    {"fetch": cmd_fetch, "list": cmd_list, "toc": cmd_toc, "find": cmd_find,
     "text": cmd_text, "tables": cmd_tables, "figures": cmd_figures,
     "curve": cmd_curve, "render": cmd_render}[args.cmd](args)


if __name__ == "__main__":
    main()
