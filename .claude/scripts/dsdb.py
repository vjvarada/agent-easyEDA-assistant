#!/usr/bin/env python3
"""dsdb.py — build a board's datasheet database: resolve -> download -> markdown -> index.

One command per board. Reads the BOM straight out of the board's plan, resolves
every LCSC code to a vendor datasheet, downloads it, converts it to markdown, and
writes an index that records the source URL and a sha256 for each document.

    python .claude/scripts/dsdb.py build  --board stratos2-avionics
    python .claude/scripts/dsdb.py verify --board stratos2-avionics
    python .claude/scripts/dsdb.py bom    --board stratos2-avionics

WHY MARKDOWN IS THE PRODUCT
    The PDFs are ~50 MB per board and do not delta-compress, so committing them
    bloats a repo permanently. The converted markdown is ~4 MB, greps, and diffs
    when a vendor changes a spec. So: markdown + sources.json are the tracked
    record; `pdf/` and `figures/` are build products this script can rebuild.

WHY THE HASHES MATTER
    Vendors re-issue datasheets under the same URL without renaming the file. A
    design decision that cites "Table 12" is only meaningful against a known
    revision. `verify` re-hashes what is on disk and reports CHANGED loudly; that
    is a signal to re-read the citation, not a download error.

RESOLUTION
    LCSC code -> datasheet URL comes from the jlcpcb-parts MCP's local SQLite
    mirror (~2 GB, downloaded by that server on first use). No network round-trip
    per part and no MCP calls, so a 40-part board resolves in milliseconds.
    Set JLCPCB_DB to override the path. Codes the mirror does not carry (consigned
    modules, JLC in-house parts) are reported for manual entry in sources.json --
    a hand-written entry is never overwritten.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
import urllib.request
from collections import OrderedDict
from datetime import date
from pathlib import Path

# LCSC part names are Chinese, and a Windows console is cp1252: printing a progress line with a
# part name in it raised UnicodeEncodeError and took the whole download run down after 8 of 44
# datasheets -- with the failure looking like a fetch bug rather than a print bug. Every other
# script in this directory already does this; this one did not.
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if sys.stderr.encoding and sys.stderr.encoding.lower() != "utf-8":
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent.parent
BOARDS = ROOT / "boards"

DB = Path(os.environ.get(
    "JLCPCB_DB",
    Path(os.environ.get("LOCALAPPDATA", Path.home())) / "fastmcp" / "jlcpcb-mcp" / "components.sqlite"))
PDF2MD = Path(os.environ.get(
    "PDF2MD_HOME",
    Path.home() / "OneDrive" / "Documents" / "GitHub" / "PDF-to-Markdown"))

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


# ---------------------------------------------------------------- board / BOM

def board_dir(name: str) -> Path:
    d = BOARDS / name
    if not d.is_dir():
        sys.exit(f"no such board: {d}\nboards: {', '.join(sorted(p.name for p in BOARDS.iterdir() if p.is_dir()))}")
    return d


def out_dir(name: str, override: str | None) -> Path:
    """Where the database lives.

    Boards are often junctions into a product repo (see the target repo's
    hardware/README.md). When the board resolves inside a `hardware/` tree, the
    database belongs beside `design/`, not inside it -- one datasheets folder per
    product, not per board revision. Otherwise it sits under the board folder.
    """
    if override:
        return Path(override)
    real = board_dir(name).resolve()
    for parent in real.parents:
        if parent.name == "hardware":
            return parent / "datasheets"
    return real / "datasheets"


def read_bom(name: str) -> "OrderedDict[str, list[str]]":
    """LCSC code -> designators, from the board's plan (falling back to the IR)."""
    d = board_dir(name)
    for fn in ("plan.json", "ir.json"):
        p = d / fn
        if not p.exists():
            continue
        data = json.loads(p.read_text(encoding="utf-8"))
        bom: "OrderedDict[str, list[str]]" = OrderedDict()
        if "blocks" in data:
            for b in data["blocks"]:
                for part in b.get("parts", []):
                    if part.get("lcsc"):
                        bom.setdefault(part["lcsc"], []).append(part.get("id", "?"))
        else:  # IR shape: flat components list
            for part in data.get("components", []):
                code = part.get("lcsc") or part.get("supplierId")
                if code:
                    bom.setdefault(code, []).append(part.get("id") or part.get("designator", "?"))
        if bom:
            return bom
    sys.exit(f"no plan.json/ir.json with LCSC codes under {d}")


def slugify(s: str) -> str:
    s = re.sub(r"[^\w.+-]+", "-", (s or "").strip()).strip("-.")
    return (s[:48] or "unknown").lower()


# ---------------------------------------------------------------- resolution

def resolve(bom, sources: dict) -> tuple[dict, list[str]]:
    """Fill sources['parts'] from the local mirror. Never overwrites a hand entry."""
    parts = sources.setdefault("parts", {})
    unresolved = []
    con = None
    if DB.exists():
        con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True)

    url_to_slug = {v[2]: v[0] for v in parts.values() if v[2]}
    for code in bom:
        if code in parts and parts[code][2]:
            continue  # already known (hand-written entries included)
        row = None
        if con:
            row = con.execute(
                "select mfr_part, datasheet from components where lcsc = ?", (code,)).fetchone()
        if not row or not row[1]:
            parts.setdefault(code, [slugify(code), code, None])
            unresolved.append(code)
            continue
        mfr, url = row
        # Several codes legitimately share one series datasheet -- reuse its slug so
        # the file is downloaded and converted once.
        slug = url_to_slug.get(url) or slugify(mfr)
        url_to_slug.setdefault(url, slug)
        parts[code] = [slug, mfr, url]
    if con:
        con.close()
    return sources, unresolved


# ---------------------------------------------------------------- fetch

def jobs_of(sources: dict) -> dict:
    jobs = {}
    for _code, (slug, label, url) in sources.get("parts", {}).items():
        if url:
            jobs.setdefault(slug, (label, url))
    for slug, (label, url) in sources.get("reference_docs", {}).items():
        jobs.setdefault(slug, (label, url))
    return jobs


def rmtree(path: Path) -> bool:
    """shutil.rmtree that survives OneDrive.

    These repos live under OneDrive, whose sync client holds directory handles and
    marks files read-only while syncing; a plain rmtree raises WinError 5 mid-run.
    Clear the read-only bit, then retry briefly for the transient handle.
    """
    def force(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError:
            pass

    for attempt in range(4):
        try:
            shutil.rmtree(path, onexc=force)
            return True
        except OSError:
            if attempt == 3:
                return False
            time.sleep(0.4)
    return False


def dedupe(sources: dict, ds: Path) -> int:
    """Collapse byte-identical documents onto one slug.

    Series datasheets (an 0402 resistor family, an MLCC range) cover many LCSC
    codes. The local mirror stores the jlcpcb `downloadByFileSystemAccessId/<id>`
    form, whose id is **per code even when the PDF is identical**, so URL-keyed
    dedup does not catch them -- verified on n600-fan-controller, where one 7.6 MB
    Samsung datasheet arrived under three slugs. Content hash is the only reliable
    key, so this runs after download and before conversion.
    """
    hashes = sources.get("sha256", {})
    keep: dict[str, str] = {}          # sha -> winning slug
    alias: dict[str, str] = {}         # dropped slug -> winning slug
    for slug in sorted(hashes, key=lambda s: (len(s), s)):
        sha = hashes[slug]
        if sha in keep:
            alias[slug] = keep[sha]
        else:
            keep[sha] = slug
    if not alias:
        return 0

    for slug, winner in alias.items():
        for victim in (ds / "pdf" / f"{slug}.pdf", ds / f"{slug}.md"):
            if victim.exists():
                victim.unlink()
        figs = ds / "figures" / slug
        if figs.is_dir():
            rmtree(figs)
        hashes.pop(slug, None)
        print(f"  dedup    {slug:28} -> {winner}")

    for code, (slug, label, url) in sources.get("parts", {}).items():
        if slug in alias:
            sources["parts"][code] = [alias[slug], label, url]
    for slug in list(sources.get("reference_docs", {})):
        if slug in alias:
            sources["reference_docs"].pop(slug)
    return len(alias)


def fetch_all(sources: dict, pdf_dir: Path, verify_only=False) -> int:
    pdf_dir.mkdir(parents=True, exist_ok=True)
    hashes = sources.setdefault("sha256", {})
    ok = 0
    for slug, (_label, url) in sorted(jobs_of(sources).items()):
        dest = pdf_dir / f"{slug}.pdf"
        if dest.exists() and dest.stat().st_size > 1000:
            blob = dest.read_bytes()
        elif verify_only:
            print(f"  MISSING  {slug}")
            continue
        else:
            try:
                req = urllib.request.Request(url, headers=UA)
                with urllib.request.urlopen(req, timeout=90) as r:
                    blob = r.read()
            except Exception as e:  # noqa: BLE001 - one dead URL must not stop the run
                print(f"  FAIL     {slug}: {type(e).__name__}: {e}")
                continue
            if not blob.startswith(b"%PDF"):
                print(f"  NOT-PDF  {slug} (vendor served something else)")
                continue
            dest.write_bytes(blob)
        got = hashlib.sha256(blob).hexdigest()
        want = hashes.get(slug)
        if want and got != want:
            print(f"  CHANGED  {slug}\n           was {want[:16]}  now {got[:16]}\n"
                  f"           Vendor re-issued this datasheet - re-read anything citing it.")
        else:
            hashes[slug] = got
            print(f"  ok       {slug:28} {len(blob)//1024:6} KB")
        ok += 1
    return ok


# ---------------------------------------------------------------- convert

def convert_all(sources: dict, ds: Path) -> dict:
    py = PDF2MD / ".venv" / "Scripts" / "python.exe"
    if not py.exists():
        py = PDF2MD / ".venv" / "bin" / "python"
    conv = PDF2MD / "convert.py"
    if not (py.exists() and conv.exists()):
        print(f"  skip: PDF-to-Markdown not found at {PDF2MD} (set PDF2MD_HOME)")
        return {}
    outroot = PDF2MD / "output"
    (ds / "figures").mkdir(parents=True, exist_ok=True)
    report = {}
    jobs = sorted(jobs_of(sources))
    for i, slug in enumerate(jobs, 1):
        pdf = ds / "pdf" / f"{slug}.pdf"
        md = ds / f"{slug}.md"
        if md.exists() or not pdf.exists():
            continue
        r = subprocess.run([str(py), str(conv), str(pdf), "-o", str(outroot)],
                           capture_output=True, text=True, timeout=2400)
        src_md = outroot / slug / f"{slug}.md"
        if r.returncode != 0 or not src_md.exists():
            print(f"  [{i}/{len(jobs)}] FAIL {slug}")
            report[slug] = {"ok": False}
            continue
        shutil.copy2(src_md, md)
        figs = outroot / slug / "images"
        n = 0
        if figs.is_dir():
            dst = ds / "figures" / slug
            if dst.exists():
                rmtree(dst)
            shutil.copytree(figs, dst)
            n = len(list(dst.glob("*")))
        report[slug] = {"ok": True, "figures": n, "md_bytes": md.stat().st_size}
        print(f"  [{i}/{len(jobs)}] ok {slug:28} {md.stat().st_size//1024:5} KB md, {n:3} figs")
    return report


# ---------------------------------------------------------------- index

def write_index(board: str, bom, sources: dict, ds: Path, conv: dict) -> None:
    hashes = sources.get("sha256", {})
    parts = sources.get("parts", {})
    L = [f"# Datasheets — {board}\n",
         "Every component on this board paired with the vendor datasheet it was designed\n"
         f"against. Generated by `.claude/scripts/dsdb.py` on **{date.today().isoformat()}**.\n",
         "## What is tracked\n",
         "| Path | Tracked? | What |", "|---|---|---|",
         "| `*.md` | **yes** | datasheets as markdown — greppable, diffable |",
         "| `sources.json` | **yes** | URL + sha256 for every document |",
         "| `pdf/` | no | vendor originals |",
         "| `figures/<slug>/` | no | auto-extracted images |", "",
         "Rebuild the untracked folders:\n",
         f"```bash\npython .claude/scripts/dsdb.py build  --board {board}\n"
         f"python .claude/scripts/dsdb.py verify --board {board}\n```\n",
         "`verify` re-hashes each PDF. A `CHANGED` line means the vendor re-issued the\n"
         "datasheet — every citation against it needs re-reading.\n",
         "> Codes sharing one **series** datasheet (0402 resistor families, MLCC series)\n"
         "> point at the same file deliberately.\n",
         "\n## Components\n",
         "| Ref(s) | Part | LCSC | Datasheet | PDF KB | sha256 |", "|---|---|---|---|---|---|"]
    missing = []
    for code, ids in bom.items():
        slug, label, url = parts.get(code, [None, code, None])
        refs = ", ".join(ids)
        if len(refs) > 52:
            refs = refs[:49] + "…"
        md_p = ds / f"{slug}.md" if slug else None
        pdf_p = ds / "pdf" / f"{slug}.pdf" if slug else None
        if md_p and md_p.exists():
            link = f"[{slug}.md]({slug}.md)" + ("" if md_p.stat().st_size > 800 else " ⚠ drawing-only")
        else:
            link = "—"
        kb = pdf_p.stat().st_size // 1024 if pdf_p and pdf_p.exists() else 0
        sha = f"`{hashes[slug][:12]}`" if slug in hashes else "—"
        L.append(f"| {refs} | {label} | [{code}](https://jlcpcb.com/partdetail/{code}) "
                 f"| {link} | {kb or '—'} | {sha} |")
        if not url:
            missing.append((code, ids))

    L.append("\n⚠ **drawing-only** — mechanical drawing with no extractable text; the content is\n"
             "in `figures/<slug>/`, restored by the build command above.\n")

    if sources.get("reference_docs"):
        L += ["\n## Reference documents\n",
              "Not BOM lines — documents circuits were *derived* from.\n",
              "| Document | Markdown | Source |", "|---|---|---|"]
        for slug, (label, url) in sources["reference_docs"].items():
            link = f"[{slug}.md]({slug}.md)" if (ds / f"{slug}.md").exists() else "—"
            L.append(f"| {label} | {link} | <{url}> |")

    L += ["\n## Source URLs\n", "| LCSC | Source |", "|---|---|"]
    seen = set()
    for code in bom:
        slug, _lbl, url = parts.get(code, [None, None, None])
        if url and slug not in seen:
            seen.add(slug)
            L.append(f"| {code} | <{url}> |")

    if missing:
        L += ["\n## No datasheet resolved\n",
              "Consigned modules and JLC in-house parts are not in the LCSC mirror. Add a URL\n"
              "by hand in `sources.json` — `dsdb.py` never overwrites a hand-written entry.\n"]
        for code, ids in missing:
            L.append(f"- **{', '.join(ids)}** ({code})")

    rc = ds.parent / "reference-circuits"
    if rc.exists():
        L.append("\n---\n\nCircuit-level provenance — which reference schematic each block came\n"
                 f"from — is in [../{rc.name}/](../{rc.name}/).\n")

    (ds / "index.md").write_text("\n".join(L) + "\n", encoding="utf-8")


def load_sources(ds: Path) -> dict:
    p = ds / "sources.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"_note": "LCSC code -> [slug, part, datasheet URL]. sha256 pins the revision "
                     "this board was designed against. Rebuild: dsdb.py build --board <name>",
            "parts": {}, "reference_docs": {}, "sha256": {}}


def save_sources(ds: Path, sources: dict) -> None:
    (ds / "sources.json").write_text(
        json.dumps(sources, indent=2, ensure_ascii=False), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["build", "verify", "bom", "index"])
    ap.add_argument("--board", required=True)
    ap.add_argument("--out", help="database directory (default: <hardware>/datasheets)")
    ap.add_argument("--no-convert", action="store_true")
    a = ap.parse_args()

    bom = read_bom(a.board)
    ds = out_dir(a.board, a.out)

    if a.cmd == "bom":
        print(f"{a.board}: {len(bom)} unique LCSC codes, "
              f"{sum(len(v) for v in bom.values())} placements")
        for code, ids in bom.items():
            print(f"  {code:14} {', '.join(ids)}")
        print(f"\ndatabase would live in: {ds}")
        return 0

    ds.mkdir(parents=True, exist_ok=True)
    sources = load_sources(ds)

    if a.cmd == "verify":
        n = fetch_all(sources, ds / "pdf", verify_only=True)
        print(f"\n{n}/{len(jobs_of(sources))} PDFs present and hashed")
        return 0

    if a.cmd in ("build", "index"):
        if a.cmd == "build":
            if not DB.exists():
                print(f"note: LCSC mirror not at {DB} — resolving nothing new.\n"
                      f"      Run any jlcpcb-parts MCP search once to download it, "
                      f"or set JLCPCB_DB.")
            sources, unresolved = resolve(bom, sources)
            save_sources(ds, sources)
            print(f"resolved {len(bom) - len(unresolved)}/{len(bom)} codes"
                  + (f"; {len(unresolved)} need a hand-written URL: {', '.join(unresolved)}"
                     if unresolved else ""))
            print(f"\ndownloading -> {ds / 'pdf'}")
            fetch_all(sources, ds / "pdf")
            n_dup = dedupe(sources, ds)
            if n_dup:
                print(f"  ({n_dup} duplicate document(s) collapsed - series datasheets)")
            save_sources(ds, sources)
            if not a.no_convert:
                print("\nconverting to markdown")
                conv = convert_all(sources, ds)
            else:
                conv = {}
        else:
            conv = {}
        write_index(a.board, bom, sources, ds, conv)
        save_sources(ds, sources)
        print(f"\nindex -> {ds / 'index.md'}")
        n_md = len(list(ds.glob('*.md'))) - 1
        print(f"{len(bom)} components, {len(jobs_of(sources))} documents, {n_md} markdown files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
