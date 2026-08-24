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
    """{designator: {value, lcsc}} from the board plan."""
    p = ROOT / "boards" / board / "plan.json"
    if not p.exists():
        return {}
    out = {}

    def walk(o):
        if isinstance(o, dict):
            if "id" in o and ("lcsc" in o or "search_query" in o):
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
    m = re.search(r"(\d+(?:\.\d+)?)\s*([munµ]?)F", s, re.I)
    if not m:
        return None
    v = float(m.group(1))
    return {"u": 1000.0, "µ": 1000.0, "n": 1.0, "m": 1e6, "": 1e9}[
        m.group(2).lower().replace("μ", "u") if m.group(2) else ""] * v


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--board", required=True)
    ap.add_argument("--snapshot", help="placescore snapshot; else live via placescore")
    ap.add_argument("--emit-intent", action="store_true")
    a = ap.parse_args()

    db = json.loads(DB.read_text(encoding="utf-8"))
    bom = load_bom(a.board)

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
    matched = []
    for spec in db["components"]:
        m = spec["match"]
        for des, c in comps.items():
            fp = (c.get("footprint_name") or "").upper()
            q = (bom.get(des, {}).get("q") or "").upper()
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
                    best = None
                    for d2, c2 in comps.items():
                        if len(c2["pads"]) != 2 or not d2.startswith("C"):
                            continue
                        if nets_of(d2) != {"+1V1", "GND"}:
                            continue
                        for q2 in pads_on(d2, "+1V1"):
                            dd = math.dist(q2, p["at_mm"])
                            if best is None or dd < best[0]:
                                best = (dd, d2)
                    if best is None:
                        fails.append((rid, f"pin {p['n']}: no +1V1 decap at all"))
                        continue
                    dd, d2 = best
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
                        "RP2350-ADCAVDD-DECAP": "ADC_AVDD"}.get(rid)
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
                best = None
                for d2, c2 in comps.items():
                    if len(c2["pads"]) != 2 or d2 == des:
                        continue
                    if net not in nets_of(d2) or "GND" not in nets_of(d2):
                        continue
                    for q2 in pads_on(d2, net):
                        for p in anchor_pads:
                            dd = math.dist(q2, p)
                            if best is None or dd < best[0]:
                                best = (dd, d2)
                if best is None:
                    fails.append((rid, f"no cap on {net} near {des}"))
                    continue
                dd, d2 = best
                cap = r.get("max_mm", 2.0)
                line = f"{d2} @ {dd:.2f} mm on {net} (want <= {cap})"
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
