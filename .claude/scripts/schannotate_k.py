#!/usr/bin/env python3
"""schannotate_k.py -- a part's NAME, its VALUE and its DESCRIPTION as three separate fields, and
one stable record of which designator belongs to which plan id.

    python schannotate_k.py --board <b>                   # what it would write
    python schannotate_k.py --board <b> --apply           # sheet + board, in step
    python schannotate_k.py --board <b> --style numbered --apply

Three problems, one pass:

1. **Value was the manufacturer's part number.** 87-98% of parts on these boards print
   `CL05B104KO5NNNC` where a schematic should print `100nF` -- a 15-character string set vertically
   beside an 0402, which is most of what makes a dense sheet unreadable. The local JLCPCB mirror
   carries the real quantity as a structured attribute (`Capacitance: 1e-07`), so resolve it and
   format it the way an engineer writes it. Fallbacks, in order: the mirror's numeric attribute,
   the plan's own `search_query` ("capacitor 100nF 0402 16V X7R"), the manufacturer part number.

2. **Why a part exists was written down nowhere the sheet could show it.** The plan's `_note`
   ("W25Q32JV 4.1: the /CS input must track VCC at power-up...") is the reason the part is on the
   board, and it was being dropped on the floor. It goes in `Description`, which KiCad already has
   and already hides.

3. **Which designator belongs to which plan id was implicit.** `annotation.json` makes it explicit
   and STABLE: once a part has a designator it keeps it for the life of the board, so regenerating
   the sheet can never renumber a part that is already fabricated, already in a BOM, or already
   referenced in `placement-constraints.json`.

**On `--style numbered`, and why `semantic` is the default.** Stratos 2's avionics board is already
FABRICATED, and its silkscreen reads `C_IO1`, `R_PPS_PU`, `C_QIO` -- the plan ids, all 135 of them.
Renumbering to R1/C1 would make the model disagree with the hardware on the bench, and would leave
two boards of one stack using two conventions. R1/C1 is the better convention and gives far neater
silk (n600 averages 2.2 characters against comms' 5.0); it is the right choice for a board that has
not been built yet, and the wrong one to retrofit. So it is a per-board decision, recorded in the
plan as `"designators": "numbered"`, and the default preserves the stack.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import kicaddoc as kd                                           # noqa: E402
import kicadlib                                                 # noqa: E402
import kicadboard as kb                                         # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    # LCSC rows carry Chinese text and degree signs; a cp1252 console kills the whole run
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DB = Path(os.environ.get("JLCPCB_DB",
                         Path(os.environ.get("LOCALAPPDATA", Path.home())) / "fastmcp"
                         / "jlcpcb-mcp" / "components.sqlite"))

# plan-id prefix -> the designator letter a numbered scheme would use
PREFIX = {"C": "C", "R": "R", "L": "L", "U": "U", "Q": "Q", "D": "D", "J": "J", "X": "Y",
          "Y": "Y", "SW": "SW", "TP": "TP", "FB": "FB", "LED": "D", "JP": "JP", "BT": "BT",
          "F": "F", "K": "K", "M": "M", "RS": "R", "BUZ": "BZ", "BZ": "BZ", "ANT": "ANT"}


# --------------------------------------------------------------------------- values --
def eng(v: float, unit: str, decimals: int = 2) -> str:
    """1e-7, 'F' -> '100nF'. Engineering notation, trailing zeros dropped."""
    if v == 0:
        return "0" + unit
    steps = [(1e12, "T"), (1e9, "G"), (1e6, "M"), (1e3, "k"), (1.0, ""),
             (1e-3, "m"), (1e-6, "u"), (1e-9, "n"), (1e-12, "p")]
    for mul, suf in steps:
        if abs(v) >= mul * 0.999:
            q = v / mul
            s = f"{q:.{decimals}f}".rstrip("0").rstrip(".")
            return f"{s}{suf}{unit}"
    q = v / 1e-12
    return f"{q:.{decimals}f}".rstrip("0").rstrip(".") + "p" + unit


def _mirror_row(con, lcsc: str) -> dict | None:
    cols = [r[1] for r in con.execute("pragma table_info(components)")]
    r = con.execute("select * from components where lcsc=?", (lcsc,)).fetchone()
    return dict(zip(cols, r)) if r else None


# Which quantity, if any, IS the value of a part of this class. A part not listed here has no
# single value and its part number is the right thing to print -- that is what a schematic shows
# for an IC, a connector, a FET or a diode. Reading any numeric attribute that happened to be
# present gave `J3` (a u.FL connector) the value "6GHz", which is its RF rating, not its value.
CLASS_VALUE = {"R": ("Resistance",), "C": ("Capacitance",), "L": ("Inductance",),
               "FB": ("Inductance", "Resistance"), "Y": ("Frequency",), "BZ": ("Frequency",)}


def value_from_mirror(row: dict, cls: str | None = None) -> str | None:
    """The ONE quantity a schematic wants for this part, or None if it has no single value."""
    try:
        at = json.loads(row.get("attributes") or "{}")
    except ValueError:
        return None

    def num(name):
        v = at.get(name) or {}
        for _k, pair in (v.get("values") or {}).items():
            if isinstance(pair, list) and pair and isinstance(pair[0], (int, float)):
                return float(pair[0])
        return None

    if cls is not None and cls not in CLASS_VALUE:
        return None            # this class has no single value; its part number IS the value
    allowed = CLASS_VALUE.get(cls)
    for key, unit, dp in (("Resistance", "", 2), ("Capacitance", "F", 2),
                          ("Inductance", "H", 2), ("Frequency", "Hz", 3)):
        if allowed is not None and key not in allowed:
            continue
        v = num(key)
        if v is not None:
            s = eng(v, unit, dp)
            return s + "R" if key == "Resistance" and s and s[-1].isdigit() else s
    return None


# NO whitespace between the number and its SI prefix. With `\s*` there and IGNORECASE, the `N` of
# "N-MOSFET" parsed as nano and every AO3400A on the board took the value "23N" -- out of
# "SOT-23 N-MOSFET". A real value is always written closed up: `100nF`, `10k`, `4.7uH`.
VAL_RE = re.compile(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)([pnuµmk]?)(F|H|R|Hz|ohm|Ω)?(?![A-Za-z])",
                    re.IGNORECASE)


def value_from_query(q: str, cls: str | None = None) -> str | None:
    """`"capacitor 100nF 0402 16V X7R"` -> `100nF`. The plan's own words, when the mirror is not
    there -- a board must still annotate on a machine with no 2 GB parts mirror."""
    if not q or (cls is not None and cls not in CLASS_VALUE):
        return None
    for m in VAL_RE.finditer(q):
        num, mul, unit = m.group(1), m.group(2) or "", (m.group(3) or "")
        if not unit and not mul:
            continue                                  # a bare number is a package or a voltage
        if unit.lower() in ("ohm", "Ω"):
            unit = ""
        return f"{num}{mul}{unit}"
    m = re.search(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*([kKmM])(?![A-Za-z])", q)
    return f"{m.group(1)}{m.group(2).lower()}" if m else None


# --------------------------------------------------------------------------- plan --
def plan_parts(board: str) -> dict:
    """{id: {lcsc, note, query, block}} straight from the plan."""
    bd = kicadlib.board_dir(board)
    plan = json.loads((bd / "plan.json").read_text(encoding="utf-8"))
    out = {}
    for blk in plan.get("blocks", []):
        for p in blk.get("parts", []) or []:
            if not p.get("id"):
                continue
            out[p["id"]] = {"lcsc": p.get("lcsc", ""), "note": (p.get("_note") or "").strip(),
                            "query": p.get("search_query", ""), "block": blk.get("name", ""),
                            "value": p.get("value", "")}
    return out, plan


def prefix_of(pid: str) -> str:
    m = re.match(r"([A-Za-z]+)", pid)
    head = (m.group(1) if m else "U").upper()
    for n in (3, 2, 1):
        if head[:n] in PREFIX:
            return PREFIX[head[:n]]
    return "U"


def assign(board: str, parts: dict, style: str, existing: dict) -> dict:
    """{id: designator}. An id that already HAS a designator keeps it, always -- that is the whole
    value of the record. Only new parts are given numbers, and only from the next free one."""
    out = {pid: existing[pid]["ref"] for pid in parts if pid in existing and existing[pid].get("ref")}
    if style == "semantic":
        for pid in parts:
            out.setdefault(pid, pid)
        return out
    used = {v for v in out.values()}
    counters: dict[str, int] = {}
    for ref in used:
        m = re.match(r"([A-Za-z]+)(\d+)$", ref)
        if m:
            counters[m.group(1)] = max(counters.get(m.group(1), 0), int(m.group(2)))
    for pid in sorted(parts, key=lambda q: (prefix_of(q), q)):
        if pid in out:
            continue
        pre = prefix_of(pid)
        n = counters.get(pre, 0) + 1
        while f"{pre}{n}" in used:
            n += 1
        counters[pre] = n
        out[pid] = f"{pre}{n}"
        used.add(out[pid])
    return out


# --------------------------------------------------------------------------- apply --
def build(board: str, style: str, renumber: bool = False) -> dict:
    parts, plan = plan_parts(board)
    bd = kicadlib.board_dir(board)
    ann_p = bd / "annotation.json"
    existing = {}
    if ann_p.exists() and not renumber:
        existing = json.loads(ann_p.read_text(encoding="utf-8")).get("parts", {})
    refs = assign(board, parts, style, existing)

    con = None
    if DB.exists():
        try:
            con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True)
        except sqlite3.Error:
            con = None
    man = kicadlib.load_manifest(board)

    rec, no_value = {}, []
    for pid, info in sorted(parts.items()):
        cls = prefix_of(pid)
        row = _mirror_row(con, info["lcsc"]) if (con and info["lcsc"]) else None
        # An explicit `value` in the plan wins over everything. The escape hatch exists because
        # the MPN fallback prints whatever LCSC holds, and for some parts that is Chinese --
        # `2.54-2*20P母长PC104` on the stack header. Correct, traceable, and not what anyone wants
        # printed on a flight schematic.
        val, src = info.get("value") or None, "plan"
        if not val:
            val = value_from_mirror(row, cls) if row else None
            src = "mirror"
        if not val:
            val = value_from_query(info["query"], cls)
            src = "plan"
        if not val:
            val = (row or {}).get("mfr_part") or man.get(info["lcsc"], {}).get("value", "") or ""
            src = "mpn"
            no_value.append(pid)
        desc = info["note"] or (row or {}).get("description", "") or ""
        rec[pid] = {"ref": refs[pid], "value": str(val)[:32], "lcsc": info["lcsc"],
                    "description": _clip(desc), "block": info["block"],
                    "value_from": src}
    if con:
        con.close()
    return {"board": board, "style": style,
            "_doc": "id -> designator/value/description. A designator here is PERMANENT: it is what "
                    "the silkscreen, the BOM and the CPL say, and on a fabricated board it is what "
                    "the copper in someone's hand says. Never reassign one; only add.",
            "mirror": str(DB) if DB.exists() else None,
            "parts": rec}, no_value


def _clip(desc: str, limit: int = 220) -> str:
    """A note, normalised and shortened to fit a KiCad field.

    Cutting at exactly `limit` characters lands wherever it lands, and when that is a space the
    field ends in one. KiCad strips trailing whitespace from a schematic field but not from a
    footprint field, so the same string on both sides is then reported as a schematic-parity
    mismatch -- which stopped the placement engine dead on stratos2-avionics. Cut on a word
    boundary and strip, so the two copies can never differ by invisible characters.
    """
    text = " ".join((desc or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    space = cut.rfind(" ")
    if space > limit * 0.6:            # only back up to a word break if one is reasonably near
        cut = cut[:space]
    return cut.rstrip()


def designators(board: str, style: str | None = None) -> dict[str, str]:
    """{plan id: designator} -- the map the SHEET has to be DRAWN with.

    In KiCad 8+ a symbol's reference lives in its `(instances ...)` block; the `Reference` property
    is display text that the netlister does not read. So renaming a part after the fact -- setting
    the property and nothing else -- changes what you see in a text editor and NOTHING that KiCad
    uses: 112 of the comms board's 124 symbols had a property saying `C18` and an instance saying
    `C_IO1`, and the sheet rendered, netlisted and exported as `C_IO1`. `--style numbered` had
    never actually renumbered anything.

    The fix is not to patch harder afterwards; it is to know the designator before drawing. This
    is a pure function of the plan, the style and the existing record, so schgen_k can ask for it
    up front and the reference is right in both places from the start.
    """
    parts, plan = plan_parts(board)
    style = style or plan.get("designators") or "semantic"
    ann = kicadlib.board_dir(board) / "annotation.json"
    existing = {}
    if ann.exists():
        existing = json.loads(ann.read_text(encoding="utf-8")).get("parts", {})
    return assign(board, parts, style, existing)


def _claim(by_ref, by_plan, claimed, pid, new_ref):
    """The symbol that IS this plan id -- matched by identity, never by the name we are about to
    give it.

    `by_ref[new_ref]` looks reasonable and is a trap on any renumber: the new designator can be
    some OTHER part's CURRENT reference. Annotating the comms board wrote the SIM holder's part
    number and Plan ID onto the u.FL antenna connector, because plan id `J5` was being renamed to
    `J3` while `J3` was still the u.FL's own reference. Nothing downstream could see it -- the
    netlist is by pin and did not change, ERC passed, and the BOM quantity stayed right; only the
    part number printed next to the symbol was wrong.

    So: the `Plan ID` field first (it is exactly this identity, written by an earlier run), then
    the reference the GENERATOR gave it (schgen_k names every symbol by its plan id), and only
    then the annotated name. Each symbol is claimed once.
    """
    # `Plan ID` first and, in practice, always: schgen_k stamps it when it creates the symbol.
    # The reference fallbacks are for a sheet drawn by an older generator, and they are ordered
    # designator-first because that is what the current one writes.
    for key, table in ((pid, by_plan), (new_ref, by_ref), (pid, by_ref)):
        sym = table.get(key)
        if sym is not None and id(sym) not in claimed:
            claimed.add(id(sym))
            return sym
    return None


def apply_to_sheet(board: str, rec: dict, style: str) -> tuple[int, list]:
    bd = kicadlib.board_dir(board)
    sch = bd / f"{board}.kicad_sch"
    doc = kd.Sch(sch)
    by_ref, by_plan = {}, {}
    for sym in doc.symbols():
        r = kd.prop(sym, "Reference")
        if r:
            by_ref.setdefault(r, sym)
        pl = kd.prop(sym, "Plan ID")
        if pl:
            by_plan.setdefault(pl, sym)
    claimed: set = set()
    changed, missing = 0, []
    for pid, info in rec.items():
        sym = _claim(by_ref, by_plan, claimed, pid, info["ref"])
        if sym is None:
            missing.append(pid)
            continue
        if (kd.prop(sym, "Value") or "") != info["value"]:
            kd.set_prop(sym, "Value", info["value"])
            changed += 1
        if info["description"] and (kd.prop(sym, "Description") or "") != info["description"]:
            kd.set_prop(sym, "Description", info["description"], hide=True)
            changed += 1
        if (kd.prop(sym, "Plan ID") or "") != pid:
            kd.set_prop(sym, "Plan ID", pid, hide=True)
            changed += 1
        if style == "numbered" and (kd.prop(sym, "Reference") or "") != info["ref"]:
            kd.set_prop(sym, "Reference", info["ref"])
            # ... and in the `instances` block, which is the one KiCad actually reads
            for r in kd.walk(kd.first(sym, "instances"), "reference"):
                r[1] = info["ref"]
            changed += 1
    if changed:
        # RE-TIDY, because this pass just replaced the very text schgen_k laid out. The generator
        # tidies against the values it drew -- part numbers like `CL05B104KO5NNNC` -- and this
        # turns them into `100nF`. Every box changes length, so a sheet tidied before annotation
        # is a sheet tidied for text that is no longer on it. Tidying is cosmetic (it moves
        # properties and slides labels along their own stub, with the swept run cleared against
        # every other net first), and the netlist is re-proved by the caller.
        try:
            import schtidy_k
            moved, left, _ = schtidy_k.relieve(doc.root)
            if moved or left:
                print(f"  tidy after annotation: relieved {moved} overlap(s), {left} left")
        except Exception as e:
            print(f"  tidy: skipped ({e})")
        doc.save(sch)
    return changed, missing


def apply_to_board(board: str, rec: dict, style: str) -> tuple[int, list]:
    bd = kicadlib.board_dir(board)
    pcb_p = bd / f"{board}.kicad_pcb"
    if not pcb_p.exists():
        return 0, []
    pcb = kd.Pcb(pcb_p)
    by_ref, by_plan = {}, {}
    for fp in pcb.footprints():
        r = kd.prop(fp, "Reference")
        if r:
            by_ref.setdefault(r, fp)
        pl = kd.prop(fp, "Plan ID")
        if pl:
            by_plan.setdefault(pl, fp)
    claimed: set = set()
    changed, missing = 0, []
    for pid, info in rec.items():
        fp = _claim(by_ref, by_plan, claimed, pid, info["ref"])
        if fp is None:
            missing.append(pid)
            continue
        if (kd.prop(fp, "Value") or "") != info["value"]:
            kd.set_prop(fp, "Value", info["value"], hide=True)
            changed += 1
        # KiCad's schematic-parity check wants every symbol field mirrored on the footprint, so a
        # field added to the symbol alone reads as 47 parity issues ("Missing symbol field
        # 'Plan ID' in footprint") on a board that is otherwise perfect.
        if (kd.prop(fp, "Plan ID") or "") != pid:
            kd.set_prop(fp, "Plan ID", pid, hide=True)
            changed += 1
        if info["description"] and (kd.prop(fp, "Description") or "") != info["description"]:
            kd.set_prop(fp, "Description", info["description"], hide=True)
            changed += 1
        if style == "numbered" and (kd.prop(fp, "Reference") or "") != info["ref"]:
            kd.set_prop(fp, "Reference", info["ref"])
            changed += 1
    if changed:
        pcb.save(pcb_p)
    return changed, missing


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--style", choices=("semantic", "numbered"), default=None,
                    help="default: the plan's `designators` key, else semantic (what the stack uses)")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--renumber", action="store_true",
                    help="DELIBERATELY reassign every designator from scratch (the only way to "
                         "change style, since a designator once assigned is otherwise permanent)")
    a = ap.parse_args()
    bd = kicadlib.board_dir(a.board)
    parts, plan = plan_parts(a.board)
    style = a.style or plan.get("designators") or "semantic"

    if a.renumber and (bd / f"{a.board}.kicad_pcb").exists():
        # Refuse rather than half-do it. Renaming a reference renames the footprint, and the
        # reference is the key that placement-constraints.json, the lock list, silkname_k's
        # output, the CPL and anything already fabricated all use. Changing style is free before
        # the board exists and expensive afterwards.
        print(f"REFUSED: {a.board} already has a .kicad_pcb, and --renumber renames every "
              f"footprint with it.\n  A reference is the key used by placement-constraints.json, "
              f"the lock list, the silkscreen, the CPL and any fabricated hardware.\n  Choose the "
              f"style before the board exists, or renumber deliberately and re-do those by hand.")
        return 1

    data, no_value = build(a.board, style, a.renumber)
    rec = data["parts"]
    print(f"{a.board}: {len(rec)} part(s), style={style}, "
          f"mirror={'yes' if data['mirror'] else 'ABSENT (plan text only)'}")
    src = {}
    for v in rec.values():
        src[v["value_from"]] = src.get(v["value_from"], 0) + 1
    print(f"  value source: {src}")
    if a.renumber:
        print(f"  RENUMBERED from scratch, style={style}. The plan id survives as the `Plan ID` "
              f"field on every symbol, so a cross-board reference still resolves:")
        for pid in sorted(rec)[:6]:
            print(f"    {pid:14s} -> {rec[pid]['ref']}")
        print(f"    ... {len(rec)} part(s); annotation.json is the full, permanent map")
    # An IC or connector falling back to its part number is CORRECT -- that is its value. A
    # resistor, capacitor or inductor doing so is a GAP: the mirror had no attribute and the plan
    # never said. Those are worth naming separately, or the real ones hide in the noise.
    gaps = [p for p in no_value if prefix_of(p) in ("R", "C", "L", "FB", "Y")]
    normal = [p for p in no_value if p not in gaps]
    if normal:
        print(f"  {len(normal)} part(s) keep their part number as the value (correct for an IC "
              f"or a connector): {', '.join(normal[:6])}")
    if gaps:
        print(f"  {len(gaps)} PASSIVE(S) WITH NO VALUE -- put one in the plan's search_query: "
              f"{', '.join(gaps)}")
    for pid, v in list(rec.items())[:8]:
        print(f"    {pid:12s} -> ref {v['ref']:10s} value {v['value']:10s} "
              f"{'| ' + v['description'][:44] if v['description'] else ''}")
    if not a.apply:
        print("  (dry run; --apply writes annotation.json, the sheet and the board)")
        return 0

    (bd / "annotation.json").write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n",
                                        encoding="utf-8")
    s_changed, s_missing = apply_to_sheet(a.board, rec, style)
    b_changed, b_missing = apply_to_board(a.board, rec, style)
    print(f"  wrote annotation.json; sheet {s_changed} field(s), board {b_changed} field(s)")
    if s_missing:
        print(f"  NOT ON THE SHEET: {', '.join(s_missing[:8])}")
    if b_missing:
        print(f"  not on the board: {', '.join(b_missing[:8])}")
    if s_changed:
        import schsync_k
        schsync_k.rebaseline(a.board)      # our own write, not a human edit
        print("  baseline refreshed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
