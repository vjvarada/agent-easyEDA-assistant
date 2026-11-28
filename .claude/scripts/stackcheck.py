#!/usr/bin/env python3
"""stackcheck.py -- does every board in a stack agree on the stack connector?

A board can pass every gate of its own and still not work in the stack: the pin map is a
contract between BOARDS, and nothing per-board can check the other side of it. This reads
each board's netlist, finds its stack connector, and answers four questions:

  1. pin matrix   -- the same physical pin on every board carries the same signal (names are
                     compared through alias groups: PPS / PPS_STACK / PPS_IN are one signal);
                     optionally against the ICD's pin-map table;
  2. pull-ups     -- for each open-drain stack line, which boards fit a pull-up and how many
                     (an ICD that says "pull-up on the power board only" is checked here);
  3. CAN ends     -- how many terminators the stack fits (fitted R, solder jumpers listed
                     separately because their state is an ASSEMBLY fact, not a netlist fact);
  4. unused pins  -- a pin one board drives and another leaves NC is listed, not judged.

Written 2026-11-28 for Stratos 2 (EPS -> Avionics -> Comms -> Compute), where the board that
owns the pull-ups and a terminator changed (PDB -> EPS) and the ICD copies had drifted.

    python .claude/scripts/stackcheck.py \
        --board eps=../.../stratos2-eps/plan.json --board avionics=boards/stratos2-avionics/expected.json \
        --board compute=boards/stratos2-compute/expected.json --icd stack_bus_icd.md
    --board NAME=git:<repo>:<ref>:<path>   reads a netlist straight from a git ref (no checkout)

Netlist formats: expected.json ({net: ["REF.PIN", ...]}) or plan.json ({"nets": [{name, pins}],
"blocks": [{parts: [{id, lcsc, dnp, value}]}]}). DNP is known only from a plan/ir; pass
`--parts NAME=<ir.json|plan.json>` to add it to an expected.json board.
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import subprocess
import sys

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ALIASES = [  # signal groups: any name matching one regex is that signal
    ("GND", r"^(A|D|P)?GND$"),
    ("VBAT", r"^VBAT|^\+?19V_STK$|^VBAT_STK$"),
    ("+5V", r"^\+5V(_SW|_STK)?$"),
    ("+3V3", r"^\+3V3(_SW|_STK)?$|^STACK_3V3$"),
    ("CANH", r"^CANH(_A2?)?$"),
    ("CANL", r"^CANL(_A2?)?$"),
    ("PPS", r"^PPS(_STACK|_IN)?$"),
    ("I2C_SDA", r"(^|_)(I2C_)?SDA$"),
    ("I2C_SCL", r"(^|_)(I2C_)?SCL$"),
]
OPEN_DRAIN = ("ARM_N", "SYS_RST_N", "PWR_FAIL_N", "I2C_SDA", "I2C_SCL")


RAIL = re.compile(r"^\+|3V3|5V|VCC|VDD|VREF|VBAT|VIO", re.I)   # a pull-up's far side


def canon(net: str | None) -> str:
    if not net:
        return "NC"
    net = net.replace(" ", "")                  # ICD prose writes "+5 V"
    for name, rx in ALIASES:
        if re.search(rx, net, re.I):
            return name
    return net.upper()


def load(spec: str) -> dict:
    if spec.startswith("git:"):
        _, repo, ref, path = spec.split(":", 3) if spec.count(":") >= 3 else (None,) * 4
        # Windows drive letters contain ':' -- re-split from the right
        head, path = spec[4:].rsplit(":", 1)
        repo, ref = head.rsplit(":", 1)
        txt = subprocess.run(["git", "-C", repo, "cat-file", "-p", f"{ref}:{path}"],
                             capture_output=True, text=True, encoding="utf-8", check=True).stdout
        return json.loads(txt)
    with open(spec, encoding="utf-8") as f:
        return json.load(f)


def netlist_and_parts(doc: dict) -> tuple[dict, dict]:
    if "nets" in doc and isinstance(doc["nets"], list):
        nl = {n["name"]: list(n["pins"]) for n in doc["nets"]}
    else:
        nl = {k: list(v) for k, v in doc.items() if isinstance(v, list)}
    parts = {}
    for b in doc.get("blocks", []) or []:
        for p in b.get("parts", []):
            parts[p["id"]] = p
    for p in doc.get("parts", []) or []:          # ir.json
        if isinstance(p, dict) and "id" in p:
            parts[p["id"]] = p
    return nl, parts


def stack_connector(nl: dict, ref: str | None):
    pins = collections.defaultdict(dict)
    for net, ps in nl.items():
        for p in ps:
            r, pin = p.split(".", 1)
            pins[r][pin] = net
    if ref:
        return ref, pins.get(ref, {})
    # Pins 17/18 on CAN is the signature. Do NOT also demand a netted-pin count: the top board
    # (stratos2-compute) leaves 16 of 40 pins NC by design, and a ">= 30 netted" rule silently
    # returned "no connector" -- its whole column read NC and every pin "agreed".
    for r, pm in sorted(pins.items()):
        if canon(pm.get("17")) == "CANH" and canon(pm.get("18")) == "CANL" and len(pm) >= 8:
            return r, pm
    return None, {}


def parse_icd(path: str) -> dict:
    txt = open(path, encoding="utf-8").read()
    i = txt.find("Pin map")
    seg = txt[i:i + 20000] if i >= 0 else txt
    want = {}
    for row in re.findall(r"^\|\s*\d+\s*\|(.+)$", seg, re.M):
        c = [x.strip() for x in row.split("|")]
        if len(c) < 4:
            continue
        for p, n in ((c[0], c[1]), (c[2], c[3])):
            num = re.sub(r"\D", "", p)
            if num:
                want[int(num)] = re.sub(r"\*|\(.*|/.*", "", n).strip()
    return want


def two_pin_bridges(nl: dict, parts: dict, net: str):
    """2-pin parts with one pin on `net`: [(ref, other_net, dnp)]."""
    pin_net = collections.defaultdict(dict)
    for n, ps in nl.items():
        for p in ps:
            r, pin = p.split(".", 1)
            pin_net[r][pin] = n
    out = []
    for r, pm in pin_net.items():
        if len(pm) == 2 and net in pm.values():
            other = [n for n in pm.values() if n != net]
            out.append((r, other[0] if other else net, bool(parts.get(r, {}).get("dnp"))))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--board", action="append", required=True, help="NAME=netlist (path or git:repo:ref:path)")
    ap.add_argument("--parts", action="append", default=[], help="NAME=ir.json/plan.json for DNP info")
    ap.add_argument("--ref", action="append", default=[], help="NAME=REF if the stack connector is not auto-found")
    ap.add_argument("--icd", help="ICD markdown with a 'Pin map' table")
    ap.add_argument("--pins", type=int, default=40)
    ap.add_argument("--json", help="write the matrix + findings here")
    a = ap.parse_args()
    refs = dict(x.split("=", 1) for x in a.ref)
    boards = {}
    for spec in a.board:
        name, src = spec.split("=", 1)
        nl, parts = netlist_and_parts(load(src))
        boards[name] = {"nl": nl, "parts": parts}
    for spec in a.parts:
        name, src = spec.split("=", 1)
        boards[name]["parts"].update(netlist_and_parts(load(src))[1])
    for name, b in boards.items():
        b["ref"], b["pm"] = stack_connector(b["nl"], refs.get(name))
        if not b["ref"]:
            # a board with no connector found must FAIL loudly, never read as an all-NC column
            print(f"ERROR: {name}: no stack connector found (pins 17/18 not on CAN) -- pass --ref {name}=<REF>")
            return 2
    icd = parse_icd(a.icd) if a.icd else {}
    names = list(boards)
    w = max(10, *(len(n) for n in names)) + 2
    print(f"{'pin':>3}  {'ICD':<14}" + "".join(f"{n:>{w}}" for n in names))
    print(f"{'':>3}  {'(connector)':<14}" + "".join(f"{(boards[n]['ref'] or 'NOT FOUND'):>{w}}" for n in names))
    findings, matrix = [], {}
    for k in range(1, a.pins + 1):
        row = {n: boards[n]["pm"].get(str(k)) for n in names}
        matrix[k] = row
        used = {canon(v) for v in row.values() if v}
        flag = ""
        if len(used) > 1:
            flag = "  <-- MISMATCH"
            findings.append(f"pin {k}: boards disagree {sorted(used)}")
        if icd.get(k) and used and canon(icd[k]) not in used and not icd[k].upper().startswith("SPARE"):
            flag += "  <-- not the ICD's " + icd[k]
            findings.append(f"pin {k}: ICD says {icd[k]}, boards carry {sorted(used)}")
        print(f"{k:>3}  {icd.get(k, '')[:14]:<14}" + "".join(f"{(row[n] or 'NC')[:w-2]:>{w}}" for n in names) + flag)

    print("\nOPEN-DRAIN PULL-UPS (2-pin parts from the line to a non-GND net; DNP in brackets)")
    for sig in OPEN_DRAIN:
        cells = []
        for n in names:
            nets = {v for v in boards[n]["pm"].values() if v and canon(v) == canon(sig)}
            pu = [f"{r}{'[DNP]' if d else ''}" for net in nets
                  for r, o, d in two_pin_bridges(boards[n]["nl"], boards[n]["parts"], net)
                  if r.upper().startswith("R") and RAIL.search(o) and o != net]   # series R excluded
            cells.append(f"{n}:{'+'.join(pu) or '-'}")
        print(f"  {sig:<11} " + "  ".join(cells))

    print("\nCAN TERMINATION (resistors CANH->X and CANL->X, or CANH->CANL; jumpers listed apart)")
    total = 0
    for n in names:
        b = boards[n]
        hnets = {v for v in b["pm"].values() if v and canon(v) == "CANH"}
        lnets = {v for v in b["pm"].values() if v and canon(v) == "CANL"}
        hb = [x for h in hnets for x in two_pin_bridges(b["nl"], b["parts"], h)]
        lb = [x for l in lnets for x in two_pin_bridges(b["nl"], b["parts"], l)]
        rs = [(r, o, d) for r, o, d in hb + lb if r.upper().startswith("R")]
        jps = [r for r, o, d in hb + lb if r.upper().startswith("JP")]
        mids = collections.Counter(o for r, o, d in rs if not d)
        fitted = sum(1 for m, c in mids.items() if c >= 2) + sum(1 for r, o, d in rs if not d and canon(o) == "CANL")
        total += fitted
        desc = ", ".join(f"{r}->{o}{'[DNP]' if d else ''}" for r, o, d in rs) or "none"
        print(f"  {n:<14} fitted terminators: {fitted}   resistors: {desc}" +
              (f"   solder jumpers (assembly state!): {', '.join(sorted(set(jps)))}" if jps else ""))
    print(f"  stack total from fitted resistors: {total} (a jumpered board adds one only if its jumpers are closed; ISO 11898 wants exactly 2)")

    print(f"\n{len(findings)} pin finding(s)" + (":" if findings else " -- every pin agrees across boards" +
          (" and with the ICD" if icd else "")))
    for f_ in findings:
        print("  - " + f_)
    if a.json:
        json.dump({"matrix": matrix, "findings": findings,
                   "connectors": {n: boards[n]["ref"] for n in names}}, open(a.json, "w"), indent=1)
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
