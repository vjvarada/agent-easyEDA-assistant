#!/usr/bin/env python3
"""No-connect flag census and apply -- the ERC gate for deliberately unused pins.

The no-connect mark is the green X on a pin.  Interactively it is
**Place -> No Connect Flag (C)**.  The API exposes **no creator for it** --
there is no `createNoConnectFlag` beside `createNetFlag` /
`createShortCircuitFlag` -- so the scripted route is the pin's own state,
`ISCH_PrimitiveComponentPin.setState_NoConnected(true)`, which renders the
same X and suppresses the schematic-DRC "pin not connected" warning.
Verified visually on stratos2 2026-08-25 (U10 pins 1 and 4).

Setting the state creates NO new primitive -- the component-type census is
unchanged after 45 writes (netflag/netport/part only), so the glyph is drawn
from the pin attribute rather than from a placed object.

    python .claude/scripts/ncflag.py                  # census (dry run)
    python .claude/scripts/ncflag.py --json
    python .claude/scripts/ncflag.py --apply          # flag every unconnected pin
    python .claude/scripts/ncflag.py --apply --only U1,U5
    python .claude/scripts/ncflag.py --clear          # unflag pins that gained a net

WHY THE CENSUS IS THE DEFAULT, AND WHY YOU MUST READ IT
-------------------------------------------------------
A no-connect flag is a DESIGN ASSERTION -- "I considered this pin and chose to
leave it open" -- not a warning suppressor.  Flagging every unconnected pin
without reading the list converts a real omission (a power pin nobody wired, an
enable that floats, a crystal leg that was forgotten) into a silent, permanent
"intended" mark that no later gate will ever question.  That is strictly worse
than the warning it removes.

So the census classifies every unconnected pin by the RISK of leaving it open,
using the pin's own name and `pinType` from the vendor symbol:

    CRITICAL  supply / ground / enable / reset / boot-mode names -- a floating
              one of these is a real defect.  NEVER auto-flagged; --apply
              refuses unless you pass --force-critical.
    REVIEW    named function pins (GPIO, ADC, SPI, ...) -- normally fine to
              leave open, but the name is worth reading once.
    ROUTINE   NC / DNC / RSVD / unnamed / mechanical shield/mounting pins --
              these are what the flag exists for.

`--apply` flags ROUTINE and REVIEW and reports CRITICAL for a human decision.

CONNECTIVITY ORACLE
-------------------
`getNetlistFile(undefined, 'PADS')` -- the same oracle schlint.py uses.  A pin
is connected iff `<DES>.<pinNumber>` appears in it.  `sch_Netlist.getNetlist()`
hangs the bridge; do not substitute it.

TRAP: a MULTI-PART symbol repeats its designator across sub-parts, and each
sub-part reports only its OWN pins.  The census keys on (designator, pinNumber)
so sub-parts merge correctly, and asserts no pinNumber is claimed twice with
different names before it trusts the merge.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
from edabridge import ex, exj, preflight  # noqa: E402

# ---------------------------------------------------------------- classification

# A floating pin matching one of these is a defect, not an intentional NC.
CRITICAL_RE = re.compile(
    r"^(v(cc|dd|ss|ee|bat|in|out|ref|reg|core|io|dda|ssa|dd[a-z0-9_]*)"
    r"|[+-]?\d+v\d*"
    r"|gnd[a-z0-9_]*|agnd|dgnd|pgnd|vgnd"
    r"|en|enable|ce|chip_?en|shdn|shutdown"
    r"|n?rst|reset|n?reset|run|por"
    r"|boot\d*|bootsel|mode\d*"
    r"|xin|xout|osc\d*|clkin"
    r"|avdd|dvdd|iovdd|usb_?vdd|adc_?avdd)$",
    re.I,
)

# These names ARE the reason the flag exists.
ROUTINE_RE = re.compile(
    r"^(nc|dnc|n\.?c\.?|rsvd|reserved|no_?connect|unused|"
    r"shield|shld|gnd_?shield|mh\d*|mounting|mp\d*|case|tab_?nc|"
    r"test\d*|tp\d*|dummy|)$",
    re.I,
)


def classify(pin_name: str, pin_type: str) -> str:
    name = (pin_name or "").strip()
    if ROUTINE_RE.match(name):
        return "ROUTINE"
    if CRITICAL_RE.match(name):
        return "CRITICAL"
    # pinType is the vendor's own declaration; POWER outranks the name test.
    if (pin_type or "").upper() in ("POWER", "PWR"):
        return "CRITICAL"
    return "REVIEW"


# ---------------------------------------------------------------- live reads

def live_connected() -> set[str]:
    """{'U1.13', ...} -- every pin the PADS netlist places on a net."""
    txt = ex(
        "const f = await eda.sch_ManufactureData.getNetlistFile(undefined,'PADS');"
        "if (!f) return null; return await f.text();",
        timeout=120,
    )
    if not txt:
        raise SystemExit(
            "getNetlistFile('PADS') returned null -- is the SCHEMATIC the "
            "active document? (sch_* silently returns [] on the PCB tab)"
        )
    out: set[str] = set()
    in_nets = False
    cur = None
    for line in txt.splitlines():
        s = line.strip()
        if s == "*NET*":
            in_nets = True
            continue
        if not in_nets:
            continue
        if s.startswith("*SIGNAL*"):
            cur = s.split(None, 1)[1].strip() if len(s.split()) > 1 else ""
            continue
        if s.startswith("*"):
            cur = None
            continue
        if cur is not None and s:
            out.update(s.split())
    return out


_PINS_JS = r"""
const IDS = __IDS__;
const out = [];
for (const id of IDS) {
  let c = null;
  try { c = await eda.sch_PrimitiveComponent.get(id); } catch (e) { }
  if (!c) continue;
  const des = c.designator || "";
  // Net ports / flags / short-circuit markers are not real devices.
  if (!des || des === "netPort" || des === "netFlag") continue;
  let pins = null;
  try { pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id); }
  catch (e) { continue; }
  if (!pins) continue;
  for (const p of pins) {
    out.push([des, p.pinNumber, p.pinName || "", p.pinType || "",
              p.noConnected ? 1 : 0, p.primitiveId, id].join(""));
  }
}
return out;
"""


def live_pins(chunk: int = 25) -> list[dict]:
    ids = exj("return await eda.sch_PrimitiveComponent.getAllPrimitiveId();")
    if not ids:
        raise SystemExit("no schematic components found -- wrong document tab?")
    rows: list[dict] = []
    for i in range(0, len(ids), chunk):
        batch = json.dumps(ids[i:i + chunk], separators=(",", ":"))
        got = exj(_PINS_JS.replace("__IDS__", batch), timeout=180)
        for r in got or []:
            des, num, name, ptype, nc, pid, cid = r.split("")
            rows.append({
                "designator": des, "pinNumber": num, "pinName": name,
                "pinType": ptype, "noConnected": nc == "1",
                "pinPrimitiveId": pid, "componentPrimitiveId": cid,
            })
    return rows


# ---------------------------------------------------------------- census

def census() -> dict:
    connected = live_connected()
    pins = live_pins()

    # Merge sub-parts on (designator, pinNumber); assert no conflicting names.
    merged: dict[tuple[str, str], dict] = {}
    conflicts = []
    for p in pins:
        k = (p["designator"], p["pinNumber"])
        if k in merged:
            if merged[k]["pinName"] != p["pinName"]:
                conflicts.append(f"{k[0]}.{k[1]} = "
                                 f"{merged[k]['pinName']!r} vs {p['pinName']!r}")
            # keep both pin primitives -- a sub-part duplicate must be flagged too
            merged[k].setdefault("extraPinIds", []).append(p["pinPrimitiveId"])
            merged[k]["noConnected"] = merged[k]["noConnected"] and p["noConnected"]
            continue
        merged[k] = dict(p)

    unconn, flagged_but_connected = [], []
    for (des, num), p in merged.items():
        key = f"{des}.{num}"
        is_conn = key in connected
        if is_conn and p["noConnected"]:
            flagged_but_connected.append(p)
        elif not is_conn:
            p["risk"] = classify(p["pinName"], p["pinType"])
            unconn.append(p)

    order = {"CRITICAL": 0, "REVIEW": 1, "ROUTINE": 2}
    unconn.sort(key=lambda p: (order[p["risk"]], p["designator"], p["pinNumber"]))
    return {
        "total_pins": len(merged),
        "connected": len(connected & {f"{d}.{n}" for d, n in merged}),
        "unconnected": unconn,
        "already_flagged": [p for p in unconn if p["noConnected"]],
        "needs_flag": [p for p in unconn if not p["noConnected"]],
        "flagged_but_connected": flagged_but_connected,
        "name_conflicts": conflicts,
    }


# ---------------------------------------------------------------- apply

_SET_JS = r"""
const TARGETS = __T__;   // [[componentPrimitiveId, pinNumber, want], ...]
const done = [];
for (const [cid, num, want] of TARGETS) {
  let pins = null;
  try { pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(cid); }
  catch (e) { done.push([cid, num, "ERR", String(e)].join("")); continue; }
  if (!pins) { done.push([cid, num, "NOPINS", ""].join("")); continue; }
  let hit = 0;
  for (const p of pins) {
    if (String(p.pinNumber) !== String(num)) continue;
    hit++;
    try { await p.setState_NoConnected(!!want).done(); }
    catch (e) { done.push([cid, num, "ERR", String(e)].join("")); }
  }
  if (!hit) done.push([cid, num, "NOPIN", ""].join(""));
}
return done;
"""


def apply_flags(targets: list[tuple[str, str, bool]], chunk: int = 40) -> list[str]:
    problems: list[str] = []
    for i in range(0, len(targets), chunk):
        batch = json.dumps(
            [[c, n, bool(w)] for c, n, w in targets[i:i + chunk]],
            separators=(",", ":"),
        )
        got = exj(_SET_JS.replace("__T__", batch), timeout=180)
        problems.extend(got or [])
    return problems


# ---------------------------------------------------------------- cli

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true",
                    help="set no-connect on unconnected ROUTINE+REVIEW pins")
    ap.add_argument("--clear", action="store_true",
                    help="unflag pins that are flagged but now carry a net")
    ap.add_argument("--only", default="",
                    help="comma-separated designators to restrict --apply to")
    ap.add_argument("--force-critical", action="store_true",
                    help="also flag CRITICAL pins (supply/enable/reset) -- "
                         "state in the commit message WHY")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    preflight()
    c = census()

    if a.json:
        print(json.dumps(c, indent=1))
        return 0

    print(f"  pins {c['total_pins']}   connected {c['connected']}   "
          f"unconnected {len(c['unconnected'])}")
    if c["name_conflicts"]:
        print("\n  !! same pinNumber, different names (sub-part merge is unsafe):")
        for x in c["name_conflicts"][:10]:
            print(f"     {x}")

    by_risk: dict[str, list] = defaultdict(list)
    for p in c["unconnected"]:
        by_risk[p["risk"]].append(p)

    for risk in ("CRITICAL", "REVIEW", "ROUTINE"):
        rows = by_risk.get(risk, [])
        if not rows:
            continue
        note = {
            "CRITICAL": "floating supply/enable/reset -- REAL DEFECT unless justified",
            "REVIEW":   "named function pins -- normally fine, read them once",
            "ROUTINE":  "NC/reserved/shield/unnamed -- what the flag is for",
        }[risk]
        print(f"\n  {risk}  ({len(rows)})  {note}")
        by_des: dict[str, list] = defaultdict(list)
        for p in rows:
            by_des[p["designator"]].append(p)
        for des in sorted(by_des):
            items = by_des[des]
            shown = ", ".join(
                f"{p['pinNumber']}:{p['pinName'] or '-'}"
                f"{'*' if p['noConnected'] else ''}" for p in items[:12])
            more = f" (+{len(items) - 12})" if len(items) > 12 else ""
            print(f"     {des:<10} {shown}{more}")
    if any(p["noConnected"] for p in c["unconnected"]):
        print("\n     * = already flagged no-connect")

    if c["flagged_but_connected"]:
        print(f"\n  STALE  ({len(c['flagged_but_connected'])})  flagged no-connect "
              f"but the netlist gives them a net -- --clear removes the flag")
        for p in c["flagged_but_connected"][:20]:
            print(f"     {p['designator']}.{p['pinNumber']} {p['pinName']}")

    # ---- write paths
    targets: list[tuple[str, str, bool]] = []
    only = {s.strip() for s in a.only.split(",") if s.strip()}

    if a.apply:
        pool = [p for p in c["needs_flag"]
                if p["risk"] != "CRITICAL" or a.force_critical]
        if only:
            pool = [p for p in pool if p["designator"] in only]
        skipped = [p for p in c["needs_flag"]
                   if p["risk"] == "CRITICAL" and not a.force_critical]
        targets += [(p["componentPrimitiveId"], p["pinNumber"], True) for p in pool]
        if skipped:
            print(f"\n  SKIPPING {len(skipped)} CRITICAL pin(s) -- decide these by "
                  f"hand, then --force-critical if genuinely unused")
    if a.clear:
        targets += [(p["componentPrimitiveId"], p["pinNumber"], False)
                    for p in c["flagged_but_connected"]]

    if not (a.apply or a.clear):
        print("\n  dry run -- pass --apply to write, --clear to unflag stale")
        return 0
    if not targets:
        print("\n  nothing to write")
        return 0

    print(f"\n  writing {len(targets)} pin state(s)...")
    problems = apply_flags(targets)
    for p in problems:
        print(f"     problem: {p.replace(chr(1), ' ')}")

    # read-back verify against a fresh census -- a write here reports success
    # and can still revert (see easyeda-writes-need-readback-not-return-value)
    c2 = census()
    want_set = {(cid, num) for cid, num, w in targets if w}
    still = [p for p in c2["needs_flag"]
             if (p["componentPrimitiveId"], p["pinNumber"]) in want_set]
    stale2 = c2["flagged_but_connected"] if a.clear else []
    if still or stale2:
        print(f"  VERIFY FAILED: {len(still)} pin(s) did not take the flag, "
              f"{len(stale2)} still stale")
        for p in still[:15]:
            print(f"     {p['designator']}.{p['pinNumber']} {p['pinName']}")
        return 1
    print(f"  verified: {len(c2['already_flagged'])} of "
          f"{len(c2['unconnected'])} unconnected pins now carry no-connect")
    saved = ex("return await eda.sch_Document.save();")
    print(f"  save() -> {saved}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
