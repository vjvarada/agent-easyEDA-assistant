#!/usr/bin/env python3
"""pincap.py -- can that GPIO actually BE that peripheral?

THE GAP THIS CLOSES. Nothing else in this toolchain checks it:

  * `circuitcheck.py` verifies the SUPPORT CIRCUIT exists (pull-ups, series R),
  * `schlint.py` verifies the net REACHES the pin,
  * `pinswap.py`'s own docstring says it "does NOT know the per-peripheral GPIO
    tables".

So a board can pass every gate with I2C on a pin that has no I2C hardware and
fail at first boot -- memory `no-gate-checks-peripheral-pin-capability`. It is
also the named blocker for rung 8 of the routing-escalation ladder
(knowledge/pcb-layout-methodology.md section 10): you cannot let a solver
reassign pins to win a route until something can say which reassignments are
legal.

Capability data: knowledge/mcu-pin-capability.json (device -> package pinout +
per-GPIO function list). It is DATA, generated from formulas whose source is
cited in the file; this script never guesses a capability.

Board input: boards/<b>/pin-intent.json

    {"mcu": {"designator": "U1", "device": "RP2350", "package": "QFN-60"},
     "intent": {"STACK_SDA": "I2C.SDA", "LORA_MISO": "SPI.MISO", ...}}

The INSTANCE is optional and usually should be omitted -- write "I2C.SDA", not
"I2C1.SDA". pincap then infers which instance each pin gives you and checks the
thing that actually bites: **every net of one bus must land on the SAME
instance**. SDA on I2C0 and SCL on I2C1 is legal per-pin and a dead bus.

Usage:
    python .claude/scripts/pincap.py --board <b>            # check (exit 1 on error)
    python .claude/scripts/pincap.py --board <b> --propose I2C.SDA
    python .claude/scripts/pincap.py --device RP2350 --gpio 4
    python .claude/scripts/pincap.py --device RP2350 --can I2C.SDA
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
CAPS = ROOT / "knowledge" / "mcu-pin-capability.json"

# Roles that are software-driven on most MCUs: a chip select can sit anywhere.
SOFT_ROLES = {"CS", "CSN", "CS_N", "NSS", "SS"}
# Aliases so a plan can say MISO/MOSI and the table can say RX/TX.
ROLE_ALIAS = {"MISO": "RX", "MOSI": "TX", "CS": "CSn", "CSN": "CSn",
              "NSS": "CSn", "SS": "CSn", "CS_N": "CSn"}


def load_caps() -> dict:
    if not CAPS.is_file():
        sys.exit(f"no capability table at {CAPS}")
    caps = json.loads(CAPS.read_text(encoding="utf-8"))
    for dev in caps.get("devices", {}).values():
        KNOWN_FAMS.update(k.upper() for k in dev.get("_formulas", {}))
        KNOWN_FAMS.update(k.upper() for k in dev.get("_no_hardware", {}))
    return caps


# Populated from the capability table at load. A family name can CONTAIN a digit
# ("I2C"), so the instance can only be split off by knowing the family names --
# a trailing-digit regex turns "I2C" into ("I", "2") and silently matches nothing.
KNOWN_FAMS: set[str] = set()


def norm(fn: str) -> tuple[str, str | None, str | None]:
    """'I2C.SDA' -> ('I2C', None, 'SDA');  'SPI0.MISO' -> ('SPI', '0', 'RX')."""
    fn = fn.strip()
    head, _, role = fn.partition(".")
    head = head.upper()
    role = role.strip()
    if role:
        role = ROLE_ALIAS.get(role.upper(), role)
    role = role or None

    if head in KNOWN_FAMS:                      # "I2C", "SPI", "ADC"
        return head, None, role
    m = re.match(r"^(.*?)(\d+)$", head)         # "I2C1" -> ("I2C", "1")
    if m and m.group(1) in KNOWN_FAMS:
        return m.group(1), m.group(2), role
    return head, None, role


def pin_functions(dev: dict, gpio: int) -> list[str]:
    return dev["gpio_functions"].get(str(gpio), [])


def matches(fns: list[str], fam: str, inst: str | None, role: str | None):
    """Return the list of capability strings on this pin satisfying the ask."""
    out = []
    for f in fns:
        ffam, finst, frole = norm(f)
        if ffam != fam:
            continue
        if inst is not None and finst != inst:
            continue
        if role is not None and frole is not None and frole.upper() != role.upper():
            continue
        if role is not None and frole is None and fam not in ("ADC",):
            # bare capability like "PWM"/"PIO"/"GPIO" satisfies any role
            pass
        out.append(f)
    return out


def net_to_pin(expected: dict, mcu: str) -> dict[str, str]:
    """net -> package pin number (as str), for pins on the MCU."""
    nets = expected.get("nets", expected)
    out = {}
    for net, pins in nets.items():
        for p in pins:
            m = re.match(rf"^{re.escape(mcu)}\.(\w+)$", str(p))
            if m:
                out[net] = m.group(1)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--board")
    ap.add_argument("--device")
    ap.add_argument("--gpio", type=int, help="what can this GPIO do")
    ap.add_argument("--can", metavar="FUNC", help="which GPIOs can be FUNC")
    ap.add_argument("--propose", metavar="FUNC",
                    help="free GPIOs that can be FUNC (needs --board)")
    a = ap.parse_args()

    caps = load_caps()

    # ---- pure table queries -------------------------------------------------
    if a.device and (a.gpio is not None or a.can):
        dev = caps["devices"].get(a.device)
        if not dev:
            sys.exit(f"unknown device {a.device}; have {list(caps['devices'])}")
        if a.gpio is not None:
            print(f"{a.device} GP{a.gpio}: " + ", ".join(pin_functions(dev, a.gpio)))
        if a.can:
            fam, inst, role = norm(a.can)
            hits = [g for g in range(len(dev["gpio_functions"]))
                    if matches(pin_functions(dev, g), fam, inst, role)]
            print(f"{a.device} can be {a.can} on: " +
                  (", ".join("GP%d" % g for g in hits) or "(none)"))
        return 0

    if not a.board:
        ap.error("need --board, or --device with --gpio/--can")

    bd = ROOT / "boards" / a.board
    intent_f = bd / "pin-intent.json"
    if not intent_f.is_file():
        print(f"pincap: no {intent_f.relative_to(ROOT)} -- nothing declared, nothing checked.")
        print("        This is a GAP, not a pass: write one before trusting any pin assignment.")
        return 0
    intent = json.loads(intent_f.read_text(encoding="utf-8"))
    mcu = intent["mcu"]
    dev = caps["devices"].get(mcu["device"])
    if not dev:
        sys.exit(f"unknown device {mcu['device']}")
    pkg = dev["packages"].get(mcu["package"])
    if not pkg:
        sys.exit(f"unknown package {mcu['package']} for {mcu['device']}")

    expected = json.loads((bd / "expected.json").read_text(encoding="utf-8"))
    n2p = net_to_pin(expected, mcu["designator"])

    print(f"pincap -- {a.board}: {mcu['device']} {mcu['package']} as {mcu['designator']}")
    errors, warns, notes, oks = [], [], [], []
    bus_inst: dict[str, dict[str, str]] = {}   # family -> {instance: first net}

    for net, want in sorted(intent["intent"].items()):
        pin = n2p.get(net)
        if pin is None:
            errors.append(f"{net}: declared as {want} but is not on {mcu['designator']}")
            continue
        gpio = pkg.get(str(pin))
        if gpio is None:
            errors.append(f"{net}: {mcu['designator']}.{pin} is not a GPIO on this package")
            continue
        fam, inst, role = norm(want)
        fns = pin_functions(dev, gpio)
        hit = matches(fns, fam, inst, role)

        if fam in dev.get("_no_hardware", {}):
            notes.append(f"{net}: GP{gpio} -- {fam} has NO hardware on this part "
                         f"({dev['_no_hardware'][fam].split('.')[0]}); any GPIO is legal, "
                         f"but it is a FIRMWARE dependency")
            continue
        if role and role.upper() in SOFT_ROLES:
            oks.append(f"{net}: GP{gpio} {want} (software-driven select -- any GPIO)")
            continue
        if not hit:
            errors.append(f"{net}: GP{gpio} CANNOT be {want}. It can be: " + ", ".join(fns))
            continue

        got_inst = norm(hit[0])[1]
        if got_inst is not None:
            seen = bus_inst.setdefault(fam, {})
            seen.setdefault(got_inst, net)
        oks.append(f"{net}: GP{gpio} -> {hit[0]}")

    # the check that actually bites: one bus, one instance
    for fam, seen in bus_inst.items():
        if len(seen) > 1:
            where = "; ".join(f"{fam}{i} ({n})" for i, n in sorted(seen.items()))
            errors.append(f"{fam}: nets are split across instances -- {where}. "
                          f"Legal per-pin, DEAD as a bus.")

    for x in oks:
        print("  ok    " + x)
    for x in notes:
        print("  note  " + x)
    for x in warns:
        print("  WARN  " + x)
    for x in errors:
        print("  ERROR " + x)

    if a.propose:
        fam, inst, role = norm(a.propose)
        used = {pkg.get(str(p)) for p in n2p.values()}
        free = [g for g in range(len(dev["gpio_functions"]))
                if g not in used and matches(pin_functions(dev, g), fam, inst, role)]
        print(f"\n  free GPIOs that can be {a.propose}: " +
              (", ".join("GP%d" % g for g in free) or "(none)"))

    print(f"\n  {len(oks)} ok, {len(notes)} firmware-dependency note(s), {len(errors)} error(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
