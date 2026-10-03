#!/usr/bin/env python3
"""dsrules.py -- check a board against the DATASHEET-derived layout rules.

knowledge/component-layout-rules.json holds, per component type, what that
part's own datasheet requires of the layout -- quoted, with a section
reference. This applies those rules to one board: matches the BOM, resolves
each rule against real pins and real geometry, and separates

    CHECKED   a number was computed and compared
    MANUAL    the rule is real but needs a human or a later stage
    FIGURE    the rule lives in a figure and must be LOOKED at, not grepped
    GAP       no datasheet authority was found -- recorded, never invented

The distinction is the point. A checklist that mixes "verified 1.36 mm" with
"probably fine" is worth less than one that says which is which.

Why this exists: on stratos2 the RP2350 datasheet asks for 100nF on the two
DVDD pins CLOSEST to the regulator and 4.7uF on the FURTHEST. The board had it
inverted, and the closest DVDD pin decoupled by nothing at all, through a full
placement session in which every geometric gate read green. No gate was wrong;
none of them had ever been told what the part requires.

Usage:
    dsrules.py --board <name> [--snapshot <snap.json>] [--json]
    dsrules.py --board <name> --emit-intent   # proximity rules for placescore
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import math
import pathlib
import re
import sys

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
DB = ROOT / "knowledge" / "component-layout-rules.json"


def load_bom(board):
    """{designator: {value, lcsc}} for the designators the BOARD actually carries.

    The plan keys parts by PLAN ID (`C_DV1`), the board by DESIGNATOR (`C13`), and on a KiCad
    `semantic` board the two never look alike. Reading only the plan therefore resolved no value
    at all and every `value+proximity` rule printed `?` and FAILED -- on 2026-09-15 that reported
    three correct RP2350 decouplers (100nF/100nF/4.7uF, all inside their distance) as datasheet
    violations, and would have reported a genuinely wrong cap identically. `annotation.json` is the
    stable id->designator record, so it is read FIRST and the plan fills in behind it.
    """
    out = {}
    ann = ROOT / "boards" / board / "annotation.json"
    if ann.exists():
        for pid, rec in (json.loads(ann.read_text(encoding="utf-8")).get("parts") or {}).items():
            des = rec.get("ref") or rec.get("designator")
            if des:
                out[des] = {"lcsc": rec.get("lcsc"), "q": rec.get("description") or "",
                            "value": rec.get("value")}
    p = ROOT / "boards" / board / "plan.json"
    if not p.exists():
        return out

    def walk(o):
        if isinstance(o, dict):
            if "id" in o and ("lcsc" in o or "search_query" in o) and o["id"] not in out:
                out[o["id"]] = {
                    "lcsc": o.get("lcsc"),
                    "q": o.get("search_query") or "",
                    "value": o.get("value")}
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(json.loads(p.read_text(encoding="utf-8")))
    return out


def cap_value(entry):
    """nF from a BOM search_query / value string, or None."""
    s = (entry.get("value") or "") + " " + (entry.get("q") or "")
    m = re.search(r"(\d+(?:\.\d+)?)\s*([pmunµ]?)F", s, re.I)
    if not m:
        return None
    v = float(m.group(1))
    # `p` was missing until 2026-09-16, so every pF part read as "not a capacitor" and the
    # SIM800C's 33 pF / 10 pF rule failed as "no cap on +4V0 near U5"
    return {"p": 0.001, "u": 1000.0, "µ": 1000.0, "n": 1.0, "m": 1e6, "": 1e9}[
        m.group(2).lower().replace("μ", "u") if m.group(2) else ""] * v


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--board", required=True)
    ap.add_argument("--snapshot", help="placescore snapshot; else live via placescore")
    ap.add_argument("--emit-intent", action="store_true")
    a = ap.parse_args()

    db = json.loads(DB.read_text(encoding="utf-8"))
    bom = load_bom(a.board)
    # A decoupling cap can satisfy exactly ONE supply pin. The pin is resolved through the pin_map
    # so that three pins on a shared rail cannot all point at one cap -- but the SEARCH still took
    # the nearest cap on the net, so the same thing came back the other way round: on 2026-09-15 a
    # 0.8 mm slide of C35 pushed C10 to 2.46 mm from the USB_OTP pin it serves (max 2.0) and the
    # gate still read `ok`, because C35 had drifted close enough to answer for BOTH pins. A cap
    # counted twice is a decoupler the board does not have.
    claimed: dict[str, str] = {}
    # WHICH cap the rule is about. The design says so: pcbplan's `serves` names the satellite that
    # exists to decouple a given pin. Measuring the NEAREST cap on the net instead answers a
    # weaker question -- is some cap near this pin -- and on 2026-09-15 that let a 0.8 mm slide
    # push C10 to 2.46 mm from the USB_OTP pin it serves (max 2.0) while the gate read `ok`,
    # because a neighbouring rail cap had drifted within 1.74 mm and answered in its place. The
    # assigned part is measured when there is one, and named in the line so the two cannot be
    # confused; with no assignment the nearest cap is still the best available answer.
    serves: dict[str, str] = {}      # "U1.53" -> "C10"  (the first assignment; the DVDD path uses it)
    serves_all: dict[str, list] = {}  # "U5.35" -> ["C57", "C56", "D7", "C45"]: a pin may carry several
    _pp = ROOT / "boards" / a.board / "pcbplan.json"
    if _pp.exists():
        for _b in (json.loads(_pp.read_text(encoding="utf-8")).get("blocks") or []):
            for _q in _b.get("parts") or []:
                if _q.get("serves"):
                    serves.setdefault(str(_q["serves"]), _q["id"])
                    serves_all.setdefault(str(_q["serves"]), []).append(_q["id"])
    _ann = ROOT / "boards" / a.board / "annotation.json"
    if _ann.exists() and serves:
        _map = {k: (v.get("ref") or k) for k, v in
                (json.loads(_ann.read_text(encoding="utf-8")).get("parts") or {}).items()}
        # pcbplan.json is DESIGNATOR-keyed; a token that is already a board designator must NOT be
        # remapped as a plan id -- `U5` is both the SIM800C's designator and the TXS0108E's plan
        # id, and remapping it to `U7` erased every SIM800C assignment (2026-09-16, E12.15 class)
        _refs = set(_map.values())
        _m = lambda tok: tok if tok in _refs else _map.get(tok, tok)
        serves = {f"{_m(k.split('.')[0])}.{k.split('.', 1)[1]}": _m(v) for k, v in serves.items()}
        serves_all = {f"{_m(k.split('.')[0])}.{k.split('.', 1)[1]}": [_m(v) for v in vs] for k, vs in serves_all.items()}

    snapf = a.snapshot
    if not snapf:
        sys.exit("pass --snapshot <placescore snapshot>; live read not wired yet")
    snap = json.loads(pathlib.Path(snapf).read_text(encoding="utf-8"))
    comps = {c["des"]: c for c in snap["components"]}

    def pads_on(des, net):
        return [p["at_mm"] for p in comps[des]["pads"] if p.get("net") == net]

    def nets_of(des):
        return {p.get("net") for p in comps[des]["pads"] if p.get("net")}

    # --- which designators match which rule set ---------------------------
    # a MODULE has no `search_query` in the plan (it is bought by LCSC code), so `q` is empty
    # and its footprint name is the package, not the part: SIM800C on jlc:GSM-SMD_42P matched
    # nothing for three days and its rule set was never measured (2026-09-16). The annotated
    # VALUE carries the MPN.
    import json as _json
    _ann_p = Path("boards") / a.board / "annotation.json"
    _val = {}
    if _ann_p.exists():
        for _v in (_json.loads(_ann_p.read_text(encoding="utf-8")).get("parts") or {}).values():
            _val[_v.get("ref")] = (_v.get("value") or "").upper()
    matched = []
    for spec in db["components"]:
        m = spec["match"]
        for des, c in comps.items():
            fp = (c.get("footprint_name") or "").upper()
            q = ((bom.get(des, {}).get("q") or "") + " " + _val.get(des, "")).upper()
            mpn = (m.get("mpn") or "").upper()
            hit = False
            if m.get("footprint_like") and m["footprint_like"].upper() in fp:
                hit = True
            if mpn and (mpn in q or mpn in fp):
                hit = True
            if hit and len(c["pads"]) >= 4:
                matched.append((des, spec))
                break

    print(f"datasheet layout rules -- board {a.board}")
    print(f"  {len(db['components'])} component rule set(s) in the database; "
          f"{len(matched)} matched on this board: "
          f"{', '.join(d for d, _ in matched)}\n")

    checked, manual, figure, fails = [], [], [], []
    intent = []

    for des, spec in matched:
        print(f"=== {des}  ({spec['match'].get('mpn')}, {spec['datasheet']})")
        c = comps[des]
        for r in spec["rules"]:
            rid, kind = r["id"], r["kind"]
            sev = r.get("severity", "warn")

            # ---- RP2350 DVDD near/far value assignment -------------------
            if rid in ("RP2350-DVDD-NEAR", "RP2350-DVDD-FAR"):
                # Pin ROLES come from the datasheet pin table, never from the
                # net a given board happens to put on a pin: this board ties
                # VREG_FB (pin 50) to +1V1, and a net-based read called it a
                # DVDD pin and then reported it as undecoupled.
                pm = spec.get("pin_map") or {}
                dvpins = {str(n) for n in pm.get("DVDD", [])}
                lxpins = {str(n) for n in pm.get("VREG_LX", [])}
                if not dvpins:
                    manual.append((rid, "no pin_map DVDD list -- cannot resolve "
                                        "roles from nets, refusing to guess"))
                    continue
                lx = [p["at_mm"] for p in c["pads"] if str(p["n"]) in lxpins]
                dv = [p for p in c["pads"] if str(p["n"]) in dvpins]
                if not lx or not dv:
                    fails.append((rid, "pin_map names DVDD/VREG_LX pins that "
                                       "this footprint does not expose"))
                    continue
                order = sorted(dv, key=lambda p: math.dist(p["at_mm"], lx[0]))
                want = order[:2] if rid.endswith("NEAR") else order[-1:]
                need_nf = 100.0 if rid.endswith("NEAR") else 4700.0
                for p in want:
                    # nearest cap on +1V1 with a GND pad
                    want_d = serves.get(f"{des}.{p['n']}")
                    best = taken = None
                    for d2, c2 in comps.items():
                        if len(c2["pads"]) != 2 or not d2.startswith("C"):
                            continue
                        if want_d and d2 != want_d:
                            continue
                        if nets_of(d2) != {"+1V1", "GND"}:
                            continue
                        for q2 in pads_on(d2, "+1V1"):
                            dd = math.dist(q2, p["at_mm"])
                            if d2 in claimed:
                                if taken is None or dd < taken[0]:
                                    taken = (dd, d2)
                                continue
                            if best is None or dd < best[0]:
                                best = (dd, d2)
                    if best is None:
                        if taken:
                            fails.append((rid, f"pin {p['n']}: its only near +1V1 decap is {taken[1]} "
                                               f"@ {taken[0]:.2f} mm, already counted for "
                                               f"{claimed[taken[1]]} -- one cap cannot decouple two pins"))
                        else:
                            fails.append((rid, f"pin {p['n']}: no +1V1 decap at all"))
                        continue
                    dd, d2 = best
                    claimed[d2] = f"{rid} pin {p['n']}"
                    got = cap_value(bom.get(d2, {}))
                    ok_v = got is not None and abs(got - need_nf) < need_nf * 0.3
                    ok_d = dd <= r.get("max_mm", 3.0)
                    line = (f"pin {p['n']} -> {d2} "
                            f"{'%.0fnF' % got if got else '?'} @ {dd:.2f} mm "
                            f"(want {need_nf:.0f}nF <= {r.get('max_mm')} mm)")
                    (checked if (ok_v and ok_d) else fails).append((rid, line))

            # ---- generic proximity: a named net's cap near its pin --------
            elif kind.startswith("value+proximity") and rid not in (
                    "RP2350-DVDD-NEAR", "RP2350-DVDD-FAR"):
                # A rule naming a specific SUPPLY PIN is resolved through the
                # pin_map and measured from THAT pin. Matching by net instead
                # made USB_OTP_VDD and ADC_AVDD both "pass" against C_VIN --
                # three shared-rail pins, one cap, three false greens.
                ROLE = {"RP2350-VREGVIN-CIN": "VREG_VIN",
                        "RP2350-USBOTP-DECAP": "USB_OTP_VDD",
                        "RP2350-ADCAVDD-DECAP": "ADC_AVDD",
                        # the AMS1117's compensation cap belongs at VOUT, and in SOT-223 VOUT is
                        # BOTH pin 2 and the tab (pad 4) -- measuring to the nearer of the two is
                        # correct, they are the same node
                        "AMS1117-COUT-NEAR": "VOUT",
                        # the SIM800C and Ra-01SH proximity rules fell to MANUAL for three days
                        # because nothing here named their pin (2026-09-16): every value+proximity
                        # rule needs a ROLE, or it is not measured and the board reads green
                        "SIM800C-VBAT-BYPASS": "VBAT",
                        "SIM800C-VBAT-RF-ZENER": "VBAT",
                        "RA01SH-SUPPLY-DECAP": "3V3",
                        # 2026-10-03: the TPS62933 bench buck read "near" on every satellite while CIN sat half
                        # a pitch off and COUT's return 7 mm from CIN's -- the vendor's rules, now measured
                        "TPS62933-CIN-HF": "VIN", "TPS62933-CIN-BULK": "VIN",
                        "TPS62933-SS-CAP": "SS", "TPS62933-FB-DIVIDER": "FB",
                        "LM66100-CIN": "VIN", "LM66100-COUT": "VOUT"}.get(rid)
                pm = spec.get("pin_map") or {}
                anchor_pads = None
                if ROLE:
                    if ROLE not in pm:
                        manual.append((rid, f"needs pin_map[{ROLE}] to resolve "
                                            f"which pin -- refusing to guess"))
                        continue
                    want = {str(n) for n in pm[ROLE]}
                    anchor_pads = [p["at_mm"] for p in c["pads"]
                                   if str(p["n"]) in want]
                    net = next((p.get("net") for p in c["pads"]
                                if str(p["n"]) in want and p.get("net")), None)
                elif rid == "RP2350-COUT":
                    # COUT belongs to the INDUCTOR's output, not to a chip pin
                    ind = [d2 for d2, c2 in comps.items()
                           if "VREG_LX" in nets_of(d2) and d2 != des]
                    if not ind:
                        manual.append((rid, "no inductor on VREG_LX found"))
                        continue
                    net = "+1V1"
                    anchor_pads = pads_on(ind[0], net)
                    des_label = ind[0]
                else:
                    net = {"MS5611-VDD-DECAP": "3V3_SENS",
                           "SHT31-VDD-DECAP": "3V3_SENS",
                           "DS3231-VBAT-DECAP": "VBAT_COIN"}.get(rid)
                    if net:
                        anchor_pads = pads_on(des, net)
                if not net or not anchor_pads:
                    manual.append((rid, r["rule"][:74]))
                    continue
                def qualifies(d2):
                    c2 = comps[d2]
                    if len(c2["pads"]) != 2 or d2 == des:
                        return False
                    if net not in nets_of(d2) or "GND" not in nets_of(d2):
                        return False
                    # a rule may bound the VALUE it is about: without this the SIM800C's 100 uF
                    # tantalum rule read "ok" against the 33 pF RF shunt beside the same pin
                    # (2026-09-16) -- nearest is not the same as the part the rule names
                    if r.get("min_nf") is not None or r.get("max_nf") is not None:
                        _v = cap_value(bom.get(d2, {}))
                        if _v is None or (r.get("min_nf") is not None and _v < r["min_nf"])                                 or (r.get("max_nf") is not None and _v > r["max_nf"]):
                            return False
                    return True
                # the parts the DESIGN assigns to this pin -- all of them, filtered by what this
                # rule is about; one pin carries the 33 pF, the 10 pF, the zener AND a tantalum,
                # and taking the first assignment made the zener rule "see" only the 100 uF
                assigned = None
                if ROLE:
                    _cands = [d2 for _pin in (pm.get(ROLE) or []) for d2 in serves_all.get(f"{des}.{_pin}", [])
                              if d2 in comps and qualifies(d2)]
                    assigned = set(_cands) or None
                best = taken = None
                for d2, c2 in comps.items():
                    if d2 not in comps or not qualifies(d2):
                        continue
                    if assigned and d2 not in assigned:
                        continue
                    for q2 in pads_on(d2, net):
                        for p in anchor_pads:
                            dd = math.dist(q2, p)
                            if ROLE and d2 in claimed:
                                if taken is None or dd < taken[0]:
                                    taken = (dd, d2)
                                continue
                            if best is None or dd < best[0]:
                                best = (dd, d2)
                if best is None:
                    if taken:
                        fails.append((rid, f"its only near cap on {net} is {taken[1]} @ {taken[0]:.2f} mm, "
                                           f"already counted for {claimed[taken[1]]} -- "
                                           f"one cap cannot decouple two pins"))
                    else:
                        fails.append((rid, f"no cap on {net} near {des}"))
                    continue
                dd, d2 = best
                if ROLE:
                    claimed[d2] = rid
                cap = r.get("max_mm", 2.0)
                line = (f"{d2} @ {dd:.2f} mm on {net} (want <= {cap})"
                        + ("" if assigned else "  [nearest cap; no `serves` assignment]"))
                (checked if dd <= cap else fails).append((rid, line))
                intent.append({"id": rid, "from": des, "to": d2, "net": net,
                               "max_mm": cap, "severity": sev,
                               "why": r["rule"] + " [" +
                                      r["source"]["section"] + "]"})

            # ---- backside check ------------------------------------------
            elif rid == "RP2350-NO-BACKSIDE-BUCK":
                bad = [d2 for d2, c2 in comps.items()
                       if c2.get("layer") == 2
                       and (nets_of(d2) & {"VREG_LX", "+1V1"})]
                line = ("all buck parts top-side" if not bad
                        else "on bottom: " + ", ".join(bad))
                (checked if not bad else fails).append((rid, line))

            elif r.get("needs_figure"):
                figure.append((rid, r["rule"][:78], r["needs_figure"]))
            else:
                manual.append((rid, r["rule"][:78]))

    def dump(title, rows, mark):
        print(f"\n{title} ({len(rows)})")
        for row in rows:
            print(f"  {mark} {row[0]:26} {row[1]}")

    dump("CHECKED -- verified against real geometry", checked, "ok  ")
    dump("FAILING -- datasheet requirement not met", fails, "FAIL")
    dump("FIGURE -- must be rendered and looked at", figure, "img ")
    dump("MANUAL -- real, needs a human or a later stage", manual, "--  ")

    for g, why in (db.get("_gaps") or {}).items():
        if g.startswith("_"):
            continue
        print(f"\n  GAP  {g}: {why[:150]}")

    if a.emit_intent:
        out = ROOT / "boards" / a.board / "datasheet-proximities.json"
        out.write_text(json.dumps({"_doc": "compiled by dsrules.py from "
                                   "knowledge/component-layout-rules.json -- "
                                   "merge into placement-intent.json proximities",
                                   "proximities": intent}, indent=1),
                       encoding="utf-8")
        print(f"\nwrote {out} ({len(intent)} proximity rule(s))")

    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
