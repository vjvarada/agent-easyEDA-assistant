"""Moisture sensitivity (MSL) of every BOM part, read from its own datasheet -- the bake question.

JLC's assembly form has a "Bake Components" option with a free-text remark, and nobody on the
design side knows which parts need it until someone asks "doesn't the LED need baking?"
(stratos2-comms-v2, 2026-10-09: D6 WS2812B is MSL 5a -- 24 h floor life -- and its datasheet
limits the bake to 70-75 C, so a standard 125 C IC bake would damage it). This answers it from
the datasheets the board already has (dsdb.py database: sources.json + *.md, else pdf/*.pdf).

For each BOM line it prints MSL, J-STD-020 floor life, the datasheet sentence it came from, any
bake temperature/time the datasheet states, and the action:
  MSL 4 / 5 / 5a / 6   BAKE -- name the part in the assembler's bake remark, with ITS temperature
  MSL 2a / 3           standard dry-pack handling (the assembler's normal process)
  MSL 1 / 2            nothing
  UNKNOWN              the datasheet is silent or missing -- a GAP, not a pass (printed)

usage:
  python mslcheck.py --bom <bom.csv> --datasheets <board>/datasheets [--also hardware/datasheets]
  python mslcheck.py --board stratos2-comms-v2 --bom <bom.csv>     # boards/<b>/datasheets
Passives (R/C/L/FB) are summarised, not listed, unless --all.
"""
import argparse, csv, io, json, os, pathlib, re, sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = pathlib.Path(__file__).resolve().parents[2]

FLOOR = {"1": "unlimited", "2": "1 year", "2a": "4 weeks", "3": "168 h", "4": "72 h",
         "5": "48 h", "5a": "24 h", "6": "bake before use"}
RANK = {"1": 1, "2": 2, "2a": 2.5, "3": 3, "4": 4, "5": 5, "5a": 5.5, "6": 6}

# ordered: the most specific statement first
PATS = [
    # TI/JEDEC packaging tables: "Level-3-260C-168 HR"
    re.compile(r"\bLevel-([1-6]a?)-\d{3}\s*[°]?C", re.I),
    # "MSL 3", "MSL: 3", "MSL Level 3", "MSL rating 1", "MSL3"
    re.compile(r"\bMSL\s*(?:level|rating|class)?\s*[:=\-]?\s*(?:level\s*)?([1-6]a?)\b", re.I),
    # "moisture sensitivity level (MSL) 3", "moisture resistance rating ... is: LEVEL 5a"
    re.compile(r"moisture[^|]{0,80}?\b(?:level|rating|class)\b[^|]{0,50}?\blevel\s*([1-6]a?)\b"
               r"|moisture sensitivity level[^|]{0,12}?\b([1-6]a?)\b", re.I),
]
BAKE = re.compile(r"[^.|]{0,80}\bbak(?:e|ing)\b[^.|]{0,120}?\d{2,3}\s*(?:°\s*C|℃|ºC|C\b)[^.|]{0,80}", re.I)


def rows(p):
    t = pathlib.Path(p).read_bytes()
    s = t.decode("utf-16") if t[:2] in (b"\xff\xfe", b"\xfe\xff") else t.decode("utf-8-sig")
    first = s.splitlines()[0]
    return list(csv.reader(io.StringIO(s), delimiter="\t" if "\t" in first else ","))


def text_for(slug, dirs, cache={}):
    if slug in cache: return cache[slug]
    txt = None
    for d in dirs:
        md = d / f"{slug}.md"
        if md.exists():
            txt = md.read_text(encoding="utf-8", errors="replace"); break
    if txt is None:
        for d in dirs:
            pdf = d / "pdf" / f"{slug}.pdf"
            if pdf.exists():
                try:
                    import fitz
                    fitz.TOOLS.mupdf_display_errors(False)   # damaged vendor PDFs spam stderr
                    with fitz.open(pdf) as doc:
                        txt = "\n".join(pg.get_text() for pg in doc)
                except Exception as e:  # noqa: BLE001
                    txt = f"__unreadable__ {e}"
                break
    cache[slug] = txt
    return txt


def find_msl(txt):
    """(level, evidence). Searched with whitespace collapsed, because PDF extraction breaks a
    sentence across lines ("...rating of WORLDSEMI's LED is:\\nLEVEL 5a."). The packaging-table
    form (Level-3-260C) takes the HIGHEST level listed (several package variants); the prose
    forms take the FIRST statement, because a J-STD-020 definition table that follows it lists
    every level 1..6 and is not this part's rating. Markdown table rows are dropped first."""
    flat = re.sub(r"\s+", " ", re.sub(r"^\s*\|.*\|\s*$", " ", txt, flags=re.M))
    for k, pat in enumerate(PATS):
        hits = [(next(g for g in m.groups() if g).lower(), m) for m in pat.finditer(flat)]
        if not hits:
            continue
        lv, m = max(hits, key=lambda h: RANK[h[0]]) if k == 0 else hits[0]
        return lv, flat[max(0, m.start() - 60): m.end() + 40].strip()
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--bom", required=True)
    ap.add_argument("--datasheets", help="dsdb datasheet dir (sources.json, *.md, pdf/)")
    ap.add_argument("--board", help="boards/<b>/datasheets")
    ap.add_argument("--also", action="append", default=[], help="extra dirs to look for <slug>.md / pdf")
    ap.add_argument("--all", action="store_true", help="list passives too")
    a = ap.parse_args()
    dsdir = pathlib.Path(a.datasheets) if a.datasheets else ROOT / "boards" / a.board / "datasheets"
    src = json.loads((dsdir / "sources.json").read_text(encoding="utf-8"))
    parts = src.get("parts", src)
    dirs = [dsdir] + [pathlib.Path(x) for x in a.also]

    r = rows(a.bom); h = [x.strip() for x in r[0]]
    di = h.index("Designator"); li = next(i for i, x in enumerate(h) if x in ("Supplier Part", "LCSC", "LCSC Part #"))
    mi = h.index("Manufacturer Part") if "Manufacturer Part" in h else None
    bake, std, none, unknown, passive_unknown = [], [], [], [], []
    for row in r[1:]:
        des, code = row[di], row[li].strip()
        mpn = row[mi] if mi is not None else ""
        ent = parts.get(code)
        txt = text_for(ent[0], dirs) if ent else None
        hit = find_msl(txt) if txt and not txt.startswith("__unreadable__") else None
        is_passive = all(re.match(r"^(R|C|L|FB)\d+$", d.strip()) for d in des.split(","))
        rec = (des, mpn, code, hit, txt)
        if not hit:
            (passive_unknown if is_passive and not a.all else unknown).append(
                (des, mpn, code, "no datasheet in the database" if not txt else "datasheet states no MSL"))
            continue
        (bake if RANK[hit[0]] >= 4 else std if RANK[hit[0]] >= 2.5 else none).append(rec)

    print(f"MSL check: {len(r) - 1} BOM lines, datasheets {dsdir}")
    if bake:
        print("\n== BAKE (MSL >= 4): name these in the assembler's bake remark, with the datasheet's own limit")
        for des, mpn, code, (lv, ev), txt in bake:
            print(f"  {des:10s} {mpn:22s} {code:10s} MSL {lv}  floor life {FLOOR[lv]}")
            print(f"      evidence: ...{ev}...")
            bk = [re.sub(r"\s+", " ", m.group(0)).strip() for m in BAKE.finditer(re.sub(r"\s+", " ", txt))][:3]
            for b in bk: print(f"      bake text: {b}")
            if not bk: print("      bake text: none found -- read the datasheet's storage section before writing the remark")
    if std:
        print("\n== standard dry-pack handling (MSL 2a/3)")
        for des, mpn, code, (lv, ev), _ in std:
            print(f"  {des:10s} {mpn:22s} {code:10s} MSL {lv}  floor life {FLOOR[lv]}")
    if none:
        print("\n== no handling (MSL 1/2): " + ", ".join(f"{d}" for d, *_ in none))
    print(f"\n== UNKNOWN ({len(unknown)}) -- a gap, not a pass: check these datasheets by hand")
    for des, mpn, code, why in unknown:
        print(f"  {des:10s} {mpn:22s} {code:10s} {why}")
    if passive_unknown:
        print(f"  (+{len(passive_unknown)} passive line(s) with no MSL statement -- chip R/C/L are MSL 1 by "
              f"construction; --all lists them)")
    sys.exit(0)


if __name__ == "__main__":
    main()
