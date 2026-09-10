#!/usr/bin/env python3
"""bomcheck_k.py -- BOM freeze check for a KiCad board against the local JLCPCB parts mirror:
stock, Basic/Extended, unit price at the build quantity, and the mirror's own age.

    python bomcheck_k.py --board <b> [--qty 10] [--json]

Reads the sheet's parts (LCSC Part # field) and the ~2 GB SQLite mirror the jlcpcb-parts MCP
keeps at %LOCALAPPDATA%/fastmcp/jlcpcb-mcp/components.sqlite (JLCPCB_DB overrides) -- zero
MCP calls. THE MIRROR IS A SNAPSHOT: its file date is printed first and anything older than
30 days is a warning on every row, because a stock figure from a stale mirror is not a stock
figure. A live per-code check (the jlcpcb-parts MCP `get_component_details`, or JLCPCB's web
endpoint) is the user's decision (plan §9) and is not made here.

Exit 1 when a part is out of stock or absent from the mirror; Extended parts are listed (each
costs a feeder fee) but do not fail.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import kicaddoc as kd  # noqa: E402
import kicadlib  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DB = Path(os.environ.get("JLCPCB_DB", Path(os.environ.get("LOCALAPPDATA", Path.home())) / "fastmcp" / "jlcpcb-mcp" / "components.sqlite"))


def sheet_bom(board: str) -> dict[str, list[str]]:
    sch = kd.Sch(kicadlib.board_dir(board) / f"{board}.kicad_sch")
    out: dict[str, list[str]] = {}
    for s in sch.symbols():
        ref = kd.prop(s, "Reference") or ""
        if not ref or ref.startswith("#"):
            continue
        dnp = kd.first(s, "dnp")
        if dnp is not None and str(kd.atoms(dnp)[0]) == "yes":
            continue
        code = kd.prop(s, "LCSC Part #") or kd.prop(s, "LCSC") or ""
        out.setdefault(code, []).append(ref)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--qty", type=int, default=10, help="boards to build (price break lookup)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if not DB.exists():
        sys.exit(f"parts mirror not found at {DB}; run the jlcpcb-parts MCP once (or set JLCPCB_DB)")
    age = (time.time() - DB.stat().st_mtime) / 86400
    bom = sheet_bom(a.board)
    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True)
    cur = con.cursor()
    rows, fail = [], 0
    for code, refs in sorted(bom.items()):
        n = len(refs) * a.qty
        if not code:
            rows.append({"lcsc": "", "refs": refs, "status": "NO CODE"}); fail += 1
            continue
        r = cur.execute("select mfr_part, stock, basic, package, description from components where lcsc = ?", (code,)).fetchone()
        if not r:
            rows.append({"lcsc": code, "refs": refs, "status": "NOT IN MIRROR"}); fail += 1
            continue
        mfr_part, stock, basic, package, desc = r
        price = None
        for qf, qt, pr in cur.execute("select qty_from, qty_to, price from prices where lcsc = ? order by qty_from", (code,)):
            if qf <= n and (qt in (None, 0) or n <= qt):
                price = pr
            elif price is None:
                price = pr
        status = "OK" if (stock or 0) >= n else ("LOW STOCK" if (stock or 0) > 0 else "OUT OF STOCK")
        if status == "OUT OF STOCK":
            fail += 1
        rows.append({"lcsc": code, "refs": refs, "mpn": mfr_part, "stock": stock, "need": n,
                     "basic": bool(basic), "package": package, "unit_price": price, "status": status})
    if a.json:
        print(json.dumps({"mirror": str(DB), "mirror_age_days": round(age, 1), "rows": rows}, indent=1))
    else:
        print(f"parts mirror {DB.name} dated {time.strftime('%Y-%m-%d', time.localtime(DB.stat().st_mtime))} "
              f"({age:.0f} days old{' -- STALE, refresh before trusting stock' if age > 30 else ''})")
        for r in rows:
            if r["status"] in ("NO CODE", "NOT IN MIRROR"):
                print(f"  {r['lcsc'] or '-':12} {r['status']:13} {','.join(r['refs'])}")
                continue
            print(f"  {r['lcsc']:12} {r['status']:13} stock {r['stock']:>9} need {r['need']:>4} "
                  f"{'Basic   ' if r['basic'] else 'Extended'} {(r['unit_price'] or 0):.4f} USD  {r['mpn'][:28]:28} {','.join(r['refs'])[:40]}")
        ext = [r for r in rows if r.get("basic") is False]
        total = sum((r.get("unit_price") or 0) * r.get("need", 0) for r in rows)
        print(f"{len(rows)} line(s), {len(ext)} Extended (feeder fee each), parts ~{total:.2f} USD for {a.qty} board(s); {fail} blocking")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
