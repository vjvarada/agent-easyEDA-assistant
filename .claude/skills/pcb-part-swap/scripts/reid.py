"""Restore the identity a device replacement blanks.

    python reid.py            # report
    python reid.py --apply    # write

Replacing a part's device -- Device Standardisation, or picking the recommended
device by hand -- leaves the schematic component carrying the LIBRARY device's
identity instead of the board's:

  * designator becomes the device's unnumbered template: `R?`, `C?`, `U?`
  * schematic uniqueId is blanked, so the symbol no longer pairs with its
    footprint; the PCB keeps its own

The `?` is not a fallback, and the letter is not always right. Every LCSC
device stores `Designator` as a template, and the letter is whatever the vendor
typed -- C261937 is a fuse whose device says `U?`, and MBR0520L (a Schottky)
says `U?` too. So the correct designator cannot be inferred from the new
device. It has to come from the board.

This needs no snapshot. Device replacement never touches the PCB side, so the
PCB still holds both the right designator and the right uniqueId -- match the
unpaired footprint to the blanked symbol by LCSC code and copy them back.
Matching refuses whenever a code is not unique on both sides, because a board
carrying two identical parts mid-replacement cannot be resolved this way.

Run it after every replacement, and always before Update PCB from Schematic:
while a symbol is unpaired that sync reads the footprint as deleted and the
blanked symbol as a new part.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from edabridge import DOC_PCB, DOC_SCH, ensure_doc, exj  # noqa: E402

STATE = Path(os.environ.get("PARTSWAP_DIR") or (Path.cwd() / ".partswap"))

SCAN = """
const ids = await eda.%(k)s_PrimitiveComponent.getAllPrimitiveId();
const out = [];
for (const id of ids) {
  const c = await eda.%(k)s_PrimitiveComponent.get(id);
  if (!c) continue;
  out.push([id, c.designator || '', c.uniqueId || '', c.supplierId || '',
            String(c.name || '')]);
}
return JSON.stringify(out);
"""

FIELDS = ("id", "des", "uid", "lcsc", "name")


def scan(kind: str) -> list[dict]:
    # Rows come back as arrays rather than delimiter-joined strings: a
    # designator or a name is free text, and any separator we picked could
    # legitimately appear inside one.
    rows = exj(SCAN % {"k": kind}, timeout=400)
    return [dict(zip(FIELDS, r)) for r in rows]


def docs() -> dict:
    cfg = STATE / "docs.json"
    if not cfg.exists():
        raise SystemExit(f"no {cfg}; run `partswap.py docs` first")
    return json.loads(cfg.read_text(encoding="utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser(prog="reid")
    ap.add_argument("--apply", action="store_true", help="write the repairs")
    ap.add_argument("--only", help="restrict to one LCSC code")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    d = docs()
    ensure_doc(d["sch"], DOC_SCH, "schematic")
    sch = scan("sch")
    ensure_doc(d["pcb"], DOC_PCB, "PCB")
    pcb = scan("pcb")

    # An empty read is a read failure, not a clean board -- refuse to interpret
    # it. Reading the wrong field once produced a page of false alarms here.
    if not sch or not pcb:
        raise SystemExit(
            "degenerate read (sch=%d pcb=%d) -- nothing reported"
            % (len(sch), len(pcb)))
    print("schematic %d components, pcb %d" % (len(sch), len(pcb)))

    sch_uids = {c["uid"] for c in sch if c["uid"]}
    # Net flags and power symbols legitimately carry no uniqueId and no LCSC
    # code; only a BOM part with a code is expected to be paired.
    broken = [c for c in sch if ("?" in c["des"] or not c["uid"]) and c["lcsc"]]
    orphans = [c for c in pcb if c["uid"] and c["uid"] not in sch_uids]
    if args.only:
        broken = [c for c in broken if c["lcsc"] == args.only]
        orphans = [c for c in orphans if c["lcsc"] == args.only]

    print("blanked symbols %d, unpaired footprints %d"
          % (len(broken), len(orphans)))
    if not broken:
        print("nothing to repair.")
        return

    by_code: dict[str, list] = {}
    for o in orphans:
        by_code.setdefault(o["lcsc"], []).append(o)

    fixes, stuck = [], []
    for b in broken:
        # A symbol that kept its uniqueId needs only its designator, and its
        # own partner says what that is -- no code matching required.
        if b["uid"]:
            mate = [p for p in pcb if p["uid"] == b["uid"]]
            if len(mate) == 1:
                fixes.append((b, mate[0]))
            else:
                stuck.append((b, "uniqueId %s matches %d footprints"
                              % (b["uid"], len(mate))))
            continue
        cand = by_code.get(b["lcsc"], [])
        peers = [x for x in broken if x["lcsc"] == b["lcsc"]]
        if len(cand) == 1 and len(peers) == 1:
            fixes.append((b, cand[0]))
        else:
            stuck.append((b, "%d unpaired footprint(s) and %d blanked symbol(s) "
                          "share %s -- resolve by hand"
                          % (len(cand), len(peers), b["lcsc"])))

    print("\nrepairs (%d):" % len(fixes))
    for b, p in fixes:
        bits = []
        if b["des"] != p["des"]:
            bits.append("designator %s -> %s" % (b["des"] or "EMPTY", p["des"]))
        if b["uid"] != p["uid"]:
            bits.append("uniqueId %s -> %s" % (b["uid"] or "EMPTY", p["uid"]))
        print("   %-12s %-8s %s" % (b["id"], p["des"], "; ".join(bits)))
        if b["name"].startswith("="):
            print("   %-12s %-8s name is the literal template %r "
                  "(cosmetic, not repaired)" % ("", "", b["name"]))

    if stuck:
        print("\ncannot resolve (%d):" % len(stuck))
        for b, why in stuck:
            print("   %-12s %-8s %s" % (b["id"], b["des"] or "EMPTY", why))

    if not args.apply:
        print("\nDRY RUN -- pass --apply to write")
        return

    items = [{"id": b["id"], "des": p["des"], "uid": p["uid"],
              "lcsc": b["lcsc"]} for b, p in fixes]
    ensure_doc(d["sch"], DOC_SCH, "schematic")
    r = exj("""
    const items = %s, out = [];
    for (const it of items) {
      // supplierId must be passed explicitly or schematic modify() silently
      // replaces it with subPartName
      await eda.sch_PrimitiveComponent.modify(it.id, {
          designator: it.des, uniqueId: it.uid,
          supplier: 'LCSC', supplierId: it.lcsc});
      const a = await eda.sch_PrimitiveComponent.get(it.id);
      out.push([it.id, a.designator || 'EMPTY', a.uniqueId || 'EMPTY',
                a.supplierId || 'EMPTY']);
    }
    return JSON.stringify(out);
    """ % json.dumps(items), timeout=300)

    print("\nread back:")
    bad = 0
    want = {i["id"]: i for i in items}
    for pid, des, uid, lcsc in r:
        w = want[pid]
        ok = des == w["des"] and uid == w["uid"] and lcsc == w["lcsc"]
        bad += 0 if ok else 1
        print("   %s %-12s %-8s %-18s %s"
              % ("ok  " if ok else "BAD ", pid, des, uid, lcsc))
    if bad:
        raise SystemExit("%d component(s) did not read back as written" % bad)

    print("\n%d repaired. Nothing is saved -- review, then Ctrl+S." % len(items))


if __name__ == "__main__":
    main()
