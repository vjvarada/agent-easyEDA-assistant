"""Live JLCPCB assembly-parts search with stock: "is there anything else we could use?"

Queries the same endpoint jlcpcb.com/parts uses (selectSmtComponentList), so the stock and
Basic/Extended flag are JLC's own, today. It enumerates far more than the jlcpcb-parts MCP
database or EasyEDA's library search (memory finding-a-part-jlc-api-beats-lcsc-and-easyeda-search;
LCSC's API returns 403). Several keywords are unioned, de-duplicated by LCSC code, filtered by a
regex over the whole record, and sorted by stock.

Built for the stratos2-comms-v2 U12 question (2026-10-06): 20 keywords, 674 unique SAW parts,
filter 86x MHz -> no in-stock substitute for the B4377 in 865-868 MHz; the stocked ones were
869 MHz / 2 MHz wide or a 600 kHz passband. A substitute is only a candidate until its
datasheet's passband, package and pinout are checked -- the search reads descriptions.

usage:
  python jlcsearch.py "SAW filter 868" "SAW filter 866" B39871 --filter "86[5-8]|868" --min-stock 1
  python jlcsearch.py C5446802                       # one code: stock + price + type
  python jlcsearch.py "WS2812B" --json .tmp/ws.json
"""
import argparse, json, re, sys, time, urllib.request

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
URL = "https://jlcpcb.com/api/overseas-pcb-order/v1/shoppingCart/smtGood/selectSmtComponentList"
FIELDS = ("componentModelEn", "describe", "componentSpecificationEn", "componentTypeEn",
          "firstSortName", "secondSortName", "erpComponentName", "componentBrandEn")


def query(kw, page=1, size=100):
    body = json.dumps({"keyword": kw, "currentPage": page, "pageSize": size,
                       "searchSource": "search"}).encode()
    req = urllib.request.Request(URL, data=body, headers={
        "content-type": "application/json", "user-agent": "Mozilla/5.0"})
    d = json.loads(urllib.request.urlopen(req, timeout=40).read().decode("utf-8"))
    pi = (d.get("data") or {}).get("componentPageInfo") or {}
    return pi.get("list") or [], pi.get("total") or 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("keywords", nargs="+")
    ap.add_argument("--filter", help="regex over the whole record (case-insensitive)")
    ap.add_argument("--min-stock", type=int, default=0)
    ap.add_argument("--pages", type=int, default=3, help="pages of 100 per keyword")
    ap.add_argument("--json", help="write every unique record here")
    ap.add_argument("--limit", type=int, default=60)
    a = ap.parse_args()
    seen = {}
    for kw in a.keywords:
        for page in range(1, a.pages + 1):
            try:
                lst, _ = query(kw, page)
            except Exception as e:  # noqa: BLE001
                print(f"ERR {kw!r} page {page}: {e}", file=sys.stderr); break
            for x in lst:
                seen[x.get("componentCode")] = x
            if len(lst) < 100: break
            time.sleep(0.4)
        time.sleep(0.4)
    rx = re.compile(a.filter, re.I) if a.filter else None
    rows = []
    for code, x in seen.items():
        blob = " ".join(str(x.get(k) or "") for k in FIELDS)
        if rx and not rx.search(blob): continue
        stock = x.get("stockCount") or 0
        if stock < a.min_stock: continue
        price = ""
        pl = x.get("componentPrices") or x.get("prices") or []
        if pl and isinstance(pl, list) and isinstance(pl[0], dict):
            price = pl[0].get("productPrice") or pl[0].get("price") or ""
        rows.append((stock, code, x.get("componentModelEn") or "", x.get("componentBrandEn") or "",
                     x.get("componentSpecificationEn") or "", x.get("componentLibraryType") or "",
                     price, (x.get("describe") or "")[:110]))
    rows.sort(key=lambda r: -r[0])
    print(f"{len(seen)} unique parts from {len(a.keywords)} keyword(s); {len(rows)} after filters")
    print(f"{'stock':>8}  {'LCSC':10s} {'model':24s} {'brand':14s} {'package':14s} {'type':9s} price  description")
    for r in rows[:a.limit]:
        print(f"{r[0]:>8}  {r[1]:10s} {r[2][:24]:24s} {r[3][:14]:14s} {r[4][:14]:14s} {str(r[5])[:9]:9s} {r[6]!s:6s} {r[7]}")
    if a.json:
        json.dump(list(seen.values()), open(a.json, "w", encoding="utf-8"), ensure_ascii=False, indent=0)
        print("wrote", a.json)


if __name__ == "__main__":
    main()
