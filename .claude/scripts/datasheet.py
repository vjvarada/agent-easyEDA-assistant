#!/usr/bin/env python3
"""Datasheet ingestion: fetch/cache PDF datasheets and locate the pages that
matter (layout, thermal, land pattern) so the agent can READ THEM VISUALLY.

The extraction contract: this script finds and preps pages; the agent's Read
tool views PDF pages *as images* (figures included, max 20 pages/request):
    Read(datasheets/tmc2209.pdf, pages="26-28")
Never try to reconstruct a layout diagram from extracted text — look at it.

Commands:
  python datasheet.py fetch  <C####|URL> [--name tmc2209]   # download + register
  python datasheet.py list
  python datasheet.py toc    <name>                          # PDF bookmarks
  python datasheet.py find   <name> [regex] [--layout]       # page hits + context
  python datasheet.py text   <name> --pages 26-28            # raw text dump
  python datasheet.py render <name> --page 26 [--dpi 300]    # page -> PNG (zoom)

`find --layout` uses a preset regex for layout/thermal/land-pattern guidance.
Cache: datasheets/ (gitignored) + index.json. LCSC ids resolve via the public
wwwapi endpoint; if that fails, get the URL from the jlcpcb-parts MCP
(search_components / get_component_details both return a Datasheet link).
"""
import argparse
import json
import re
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


def resolve_lcsc(code):
    """LCSC product code -> datasheet pdf URL via the public detail API."""
    url = f"https://wwwapi.lcsc.com/v1/products/detail?product_code={code}"
    data = json.loads(http_get(url, timeout=30))
    pdf = (data or {}).get("pdfUrl") or (data or {}).get("dataManualUrl")
    if not pdf:
        sys.exit(f"no pdfUrl for {code} via wwwapi — ask the jlcpcb-parts MCP "
                 f"(search_components '{code}') for the Datasheet link and "
                 f"re-run: datasheet.py fetch <url> --name <name>")
    return pdf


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
            lines = doc[pno].get_text().splitlines()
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
            print(f"===== page {pno} =====")
            print(doc[pno - 1].get_text())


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
    r = sub.add_parser("render")
    r.add_argument("name")
    r.add_argument("--page", required=True, help="page or range, e.g. 26 / 26-28")
    r.add_argument("--dpi", type=int, default=200)
    r.add_argument("--out", help="output dir (default datasheets/renders)")
    args = p.parse_args()
    {"fetch": cmd_fetch, "list": cmd_list, "toc": cmd_toc, "find": cmd_find,
     "text": cmd_text, "render": cmd_render}[args.cmd](args)


if __name__ == "__main__":
    main()
