"""Exact parametric part search over the local jlcparts SQLite.

WHY THIS EXISTS: the `jlcpcb-parts` MCP is not trustworthy for part selection.
Measured on 2026-07-20 against the same database it wraps:

  * stock is wrong -- it reported C25744 and C307331 as 0 units; the table says
    1,256,270 and 9,493,037. Eight of ten "out of stock" parts were false alarms.
  * search substring-matches: a query for "1k resistor 0402" returned 1.18k,
    1.2k, 1.3k and 1.96k parts and NOT ONE 1k part.
  * the Basic/Extended flag reads "Extended" for everything.

So: use the MCP for nothing that matters, and query the table directly.
`get_component_details` for a KNOWN code is still useful for datasheet/pricing,
but verify stock here.

  python jlc_find.py --value 4.7k --package 0402 --tol 1
  python jlc_find.py --value 100nF --package 0402 --extra C0G
  python jlc_find.py --code C25543               # what is this part?

Value matching is on the description's own value token, anchored, so "1k"
never matches "1.2k".
"""
import argparse
import os
import re
import sqlite3
import sys

DB = os.path.expandvars(
    r"%LOCALAPPDATA%\fastmcp\jlcpcb-mcp\components.sqlite").replace("\\", "/")

# NOTE: the `basic` column in this database is ALL ZERO -- 0 of 586,036 rows
# have basic=1. It is unusable; do not filter or report on it. Basic-vs-Extended
# must be confirmed on jlcpcb.com/partdetail/<code>.


def norm(v):
    """'4.7k' -> canonical tokens that may appear in a description."""
    v = v.strip().replace("R", ".").replace("Ω", "")
    m = re.match(r"^([\d.]+)\s*([pnumkKMG]?)$", v)
    if not m:
        return [v]
    num, mult = m.group(1), m.group(2)
    num = num.rstrip(".") if "." in num else num
    out = {num + mult, num + mult.upper(), num + mult.lower()}
    if num.endswith(".0"):
        out.add(num[:-2] + mult)
    return sorted(out)


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--value", help="e.g. 4.7k, 100nF, 27.4, 220m")
    p.add_argument("--package", default="0402")
    p.add_argument("--tol", help="tolerance percent, e.g. 1 or 5")
    p.add_argument("--extra", action="append", default=[],
                   help="substring that must appear (C0G, X7R, ...)")
    p.add_argument("--min-stock", type=int, default=5000)
    p.add_argument("--code", help="just look up one LCSC code")
    p.add_argument("--limit", type=int, default=10)
    a = p.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    if not os.path.exists(DB):
        raise SystemExit("database not found at %s -- is the jlcpcb-parts MCP installed?" % DB)
    con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    cur = con.cursor()

    if a.code:
        r = cur.execute("select lcsc,mfr_part,manufacturer,stock,description"
                        " from components where lcsc=?", (a.code,)).fetchone()
        if not r:
            raise SystemExit("%s not in database" % a.code)
        print("%s  %s  (%s)" % (r[0], r[1], r[2] or "?"))
        print("  stock: {:,}".format(r[3] or 0))
        print("  %s" % r[4])
        pr = cur.execute("select qty_from,price from prices where lcsc=?"
                         " order by qty_from limit 4", (a.code,)).fetchall()
        if pr:
            print("  price: " + ", ".join("%s+ $%.4f" % x for x in pr))
        return

    if not a.value:
        raise SystemExit("need --value or --code")

    toks = norm(a.value)
    rows = cur.execute(
        "select lcsc,mfr_part,manufacturer,stock,description from components"
        " where stock >= ? and description like ?",
        (a.min_stock, "%" + a.package + "%")).fetchall()

    # anchored match on the value token, so 1k never matches 1.2k / 11k
    pats = [re.compile(r"(?<![\d.])" + re.escape(t) + r"(?:Ω|F|H)?(?![\d.Ω\w])")
            for t in toks]
    hits = []
    for lcsc, mfr, man, stock, desc in rows:
        d = desc or ""
        if not any(p.search(d) for p in pats):
            continue
        if a.tol and ("±%s%%" % a.tol) not in d:
            continue
        if any(e.lower() not in d.lower() for e in a.extra):
            continue
        hits.append((stock, lcsc, mfr, man, d))

    hits.sort(reverse=True)
    print("value=%s package=%s tol=%s extra=%s  min-stock=%s"
          % (a.value, a.package, a.tol or "any", a.extra or "-", a.min_stock))
    print("matched %d parts (value token matched exactly, not substring)\n" % len(hits))
    for stock, lcsc, mfr, man, d in hits[:a.limit]:
        pr = cur.execute("select price from prices where lcsc=? order by qty_from"
                         " limit 1", (lcsc,)).fetchone()
        print("%-11s %-26s %12s  %s" % (lcsc, str(mfr)[:26], "{:,}".format(stock),
                                        ("$%.4f" % pr[0]) if pr else "-"))
        print("     %s" % d[:118])


if __name__ == "__main__":
    main()
