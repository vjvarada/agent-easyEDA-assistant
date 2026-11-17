#!/usr/bin/env python3
"""circuitcheck.py -- interface support-circuit verifier (design-rule review).

Enforces the CHECK:auto rules of knowledge/circuit-support-rules.md against a
board's plan.json: every interface class present on the board (I2C, SPI, CAN,
UART, SD, RF, ADC inputs, FET gates, off-board connectors, power rails, coin
cells, LEDs...) is detected and its required support components verified from
the netlist. MANUAL rules are listed per instance so the reviewer's datasheet
lookups are targeted, never skipped silently.

    python .claude/scripts/circuitcheck.py --board stratos2-avionics
    python .claude/scripts/circuitcheck.py --board <b> --json

Division of labour: this judges the DESIGN (plan.json is the source of truth
for nets + parts + DNP); `schlint.py expected.json` proves the drawn sheet IS
that design. Run both before calling a schematic reviewed.

Part identity comes from the JLCPCB SQLite mirror (same source dsdb.py uses;
zero MCP calls), with fallbacks to plan search_query and designator/pin-name
heuristics (the Pico 2 module and JLC test points are absent from the mirror).

DNP semantics: dnp:true = footprint exists, electrically ABSENT. A DNP
pull-up is a missing pull-up; fitted-but-DNP CAN termination on a mid-bus
node is the CORRECT state and is reported as such, not as a failure.

Exit codes: 0 clean / 1 ERROR-level findings / 2 WARN-level only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
DB_PATH = os.environ.get(
    "JLCPCB_DB",
    os.path.expandvars(r"%LOCALAPPDATA%\fastmcp\jlcpcb-mcp\components.sqlite"))

# ---------------------------------------------------------------- utilities

def console_utf8():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except Exception:
            pass


def norm(text):
    """Normalize the unicode traps that change component values."""
    return (text or "").replace("Ω", "Ω").replace("µ", "u") \
                       .replace("μ", "u").replace("−", "-")


R_MULT = {"": 1.0, "k": 1e3, "K": 1e3, "M": 1e6, "m": 1e-3}
C_MULT = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3, "": 1.0}
L_MULT = {"n": 1e-9, "u": 1e-6, "m": 1e-3}


def parse_res(text):
    t = norm(text)
    m = re.search(r"(\d+(?:\.\d+)?)\s*([kKMm]?)\s*(?:Ω|ohm|R\b)", t)
    return float(m.group(1)) * R_MULT[m.group(2)] if m else None


def parse_cap(text):
    t = norm(text)
    m = re.search(r"(\d+(?:\.\d+)?)\s*([pnum]?)F\b", t)
    return float(m.group(1)) * C_MULT[m.group(2)] if m else None


def parse_ind(text):
    t = norm(text)
    m = re.search(r"(\d+(?:\.\d+)?)\s*([num])H\b", t)
    return float(m.group(1)) * L_MULT[m.group(2)] if m else None


def fmt_val(v, unit):
    if v is None:
        return "?"
    for mult, pre in ((1e6, "M"), (1e3, "k"), (1, ""), (1e-3, "m"),
                      (1e-6, "u"), (1e-9, "n"), (1e-12, "p")):
        if v >= mult * 0.999:
            s = f"{v / mult:.4g}"
            return f"{s}{pre}{unit}"
    return f"{v:g}{unit}"


# ----------------------------------------------------------- classification

POWER_PIN = re.compile(
    r"^(VDD\w*|VCC|VBAT\w*|V\+|VSYS|DVDD|AVDD|V_IO|VDDIO|V_BCKP|VIN|VDDA)$", re.I)
# pins that SOURCE power (regulator/bias outputs) -- never demand decaps here
OUTPUT_PIN = re.compile(r"^(VCC_RF|VREG\w*|VOUT|3V3_OUT|VCAP|VDDOUT)$", re.I)


class Part:
    def __init__(self, pid, block, lcsc, dnp, query, note):
        self.id, self.block, self.lcsc = pid, block, lcsc
        self.dnp, self.query, self.note = dnp, query, note
        self.cls, self.tags = "unknown", set()
        self.value = None            # ohms / farads / henries by cls
        self.mfr = self.subcat = self.desc = ""
        self.pins = {}               # pin name -> net name

    @property
    def pop(self):
        return not self.dnp

    def __repr__(self):
        return self.id


def classify(part):
    s = (part.subcat or "").lower()
    d = norm(part.desc)
    q = (part.query or "").lower()
    # letters only: 'TP_SDA' -> 'TP', 'R_UTX' -> 'R', 'D_RF' -> 'D'
    des = re.match(r"[A-Za-z]+", part.id).group(0).upper()
    if des == "TP":
        # designator wins for test points: the chosen device may be
        # catalogued as a probe/connector, but its ROLE here is the pad
        part.cls = "TP"
        return

    if des in ("JP", "SJ") or "solder jumper" in (d + " " + q).lower():
        # A solder jumper / 0R link is a SERIES ELEMENT, not a component with
        # a function of its own -- rules that walk a net (CAN termination,
        # pull-up chains) have to be able to pass through it. Value 0 so any
        # future ampacity or DC-drop check treats it as a short.
        part.cls, part.value = "LINK", 0.0
        part.tags.add("jumper")
        return

    def is_r():
        return "resistor" in s or q.startswith("resistor") or \
            re.match(r"^\d+(\.\d+)?\s*[km]?\s*r\b", q) or "0r " in q or \
            re.match(r"^\d+(\.\d+)?k\s", q)

    if "chip resistor" in s or ("resistor" in s) or (not s and is_r()):
        part.cls = "R"
        part.value = parse_res(d) or parse_res(part.query or "")
    elif "capacitor" in s or (not s and "capacitor" in q):
        part.cls = "C"
        part.value = parse_cap(d) or parse_cap(part.query or "")
    elif "ferrite" in s or (not s and "ferrite" in q):
        part.cls = "FB"
    elif "inductor" in s or (not s and re.search(r"\dnh\b|\duh\b", q)):
        part.cls = "L"
        part.value = parse_ind(d) or parse_ind(part.query or "")
    elif "tvs" in s or "esd" in s or (not s and "esd" in q):
        part.cls = "ESD"
        if "can" in (part.mfr or "").lower() or " can" in d.lower():
            part.tags.add("can_rated")
        c = re.search(r"(\d+(?:\.\d+)?)pF", d)
        if c:
            part.value = float(c.group(1)) * 1e-12
    elif "mosfet" in s or (not s and ("mosfet" in q or "2n7002" in q)):
        part.cls = "FET"
        part.tags.add("p" if "p-channel" in d.lower() or "p-mosfet" in q
                      else "n")
    elif "crystal" in s:
        part.cls = "XTAL"
    elif "rgb led" in s and "built-in" in s or re.search(r"WS28|SK68", d + (part.mfr or "")):
        part.cls = "LED_ADDR"
    elif re.search(r"\bled", s):
        part.cls = "LED"
    elif "diode" in s or "schottky" in s:
        part.cls = "D"
    elif "battery" in s and des != "U":
        # des U: a battery-MANAGEMENT IC (charger, eFuse) is catalogued under
        # "battery" too; classed BAT it fired the coin-cell rule on every one
        # of its nets (30 false errors on stratos2-eps, 2026-11-17)
        part.cls = "BAT"
    elif "wire to board" in s:
        part.cls = "CONN"
        part.tags.add("offboard")
    elif "coaxial" in s:
        part.cls = "CONN"
        part.tags.update(("rf", "offboard"))
    elif "sd card" in s or "memory card" in s:
        part.cls = "CONN"
        part.tags.update(("card", "human"))
    elif "header" in s or "ffc" in s or "connector" in s:
        part.cls = "CONN"
        part.tags.add("header")
    elif "battery" in s and des != "U":
        part.cls = "BAT"
    elif "test point" in q or des == "TP":
        part.cls = "TP"
    elif s or des == "U":
        part.cls = "IC"
        for pat, tag in (("can transceiver", "can_xcvr"),
                         ("rs-485", "rs485_xcvr"), ("rs485", "rs485_xcvr"),
                         ("analog to digital", "adc"),
                         ("real-time clock", "rtc"), ("gnss", "gnss"),
                         ("buffer", "buffer"), ("sensor", "sensor"),
                         ("accelerometer", "sensor"), ("magnetic", "sensor"),
                         ("microcontroller", "mcu"), ("mcu", "mcu"),
                         ("usb", "usb")):
            if pat in s:
                part.tags.add(tag)
    else:
        part.cls = {"R": "R", "C": "C", "L": "L", "FB": "FB", "D": "D",
                    "Q": "FET", "J": "CONN", "TP": "TP", "U": "IC",
                    "BT": "BAT", "LED": "LED"}.get(des, "unknown")
    # pin-name heuristic: a part with GPxx / SWDIO pins is an MCU (module)
    if part.cls == "IC" and any(re.match(r"GP\d+$|SWDIO$", p)
                                for p in part.pins):
        part.tags.update(("mcu", "module"))


# ------------------------------------------------------------------- model

class Net:
    def __init__(self, name, cls, pins, pullup_declared=None,
                 bulk_exempt=None):
        self.name, self.cls, self.pins = name, cls, pins  # pins: [(des,pin)]
        # A pull-up that EXISTS but is not a part on this board -- inside a
        # module (CM5 SDA0/SCL0: 1.8k to CM5_3.3V on the module). Plan field
        # `pullup_declared: {"where","value","rail","cite"}`. Honoured only
        # WITH a citation (see declared_pullup); without one the finding
        # stays an ERROR, so a bare assertion cannot silence the gate.
        self.pullup_declared = pullup_declared or None
        # Bulk DELIBERATELY absent: the input node of an inrush limiter (hot-
        # swap / ideal-diode controller), where bulk would charge straight
        # from the connector with nothing limiting it. Plan field
        # `bulk_exempt: {"reason","cite"}`; same contract -- no cite, no pass.
        self.bulk_exempt = bulk_exempt or None


def declared_bulk_exempt(net):
    """(ok, text) for a net's bulk_exempt, or (False, None) if absent."""
    d = getattr(net, "bulk_exempt", None)
    if not d:
        return False, None
    cite = str(d.get("cite") or "").strip()
    text = str(d.get("reason") or "bulk deliberately absent")
    return bool(cite), (f"{text} [{cite}]" if cite else text)


def declared_pullup(net):
    """(ok, text) for a net's pullup_declared, or (False, None) if absent.
    ok only when `cite` is a non-empty string -- the declaration is a claim
    about a datasheet and has to say which one."""
    d = getattr(net, "pullup_declared", None)
    if not d:
        return False, None
    cite = str(d.get("cite") or "").strip()
    text = (f"{d.get('value', '?')} to {d.get('rail', '?')} "
            f"{d.get('where', 'off-board')}")
    return bool(cite), (f"{text} [{cite}]" if cite else text)


def rail_voltage(name):
    n = name.upper()
    m = re.search(r"(\d+)V(\d+)", n)
    if m:
        return float(f"{m.group(1)}.{m.group(2)}")
    m = re.search(r"(?:^|[^\d])(\d+(?:\.\d+)?)V(?:$|[^\d\w])", n + " ")
    if m:
        return float(m.group(1))
    return None


class Board:
    def __init__(self, plan):
        self.parts = {}
        for b in plan["blocks"]:
            for p in b["parts"]:
                self.parts[p["id"]] = Part(
                    p["id"], b["name"], p.get("lcsc"), bool(p.get("dnp")),
                    p.get("search_query", ""), p.get("_note", ""))
        self.nets = {}
        for n in plan["nets"]:
            pins = []
            for ref in n["pins"]:
                des, pin = ref.split(".", 1)
                pins.append((des, pin))
                if des in self.parts:
                    self.parts[des].pins[pin] = n["name"]
            self.nets[n["name"]] = Net(n["name"], n.get("class"), pins,
                                       n.get("pullup_declared"),
                                       n.get("bulk_exempt"))
        self._enrich()
        for p in self.parts.values():
            classify(p)
        self.gnd = {n.name for n in self.nets.values()
                    if n.cls == "ground" or n.name.upper().startswith("GND")}
        self.rails = {n.name for n in self.nets.values()
                      if n.cls == "power" and n.name not in self.gnd}
        self.rail_alias = self._strap_aliases()
        self.rails |= set(self.rail_alias)

    @staticmethod
    def _is_zero_ohm(p):
        """A FITTED 0R link. parse_res() does not read '0Ω' (it returns None,
        the same as an unknown value), so test the catalogue text itself."""
        if p.cls != "R" or not p.pop:
            return False
        if p.value == 0:
            return True
        txt = f"{p.desc} {p.query}"
        return bool(re.search(r"(?<![\d.])0\s*(Ω|ohm\b|R\b)", txt, re.I))

    def _strap_aliases(self):
        """Nets joined to a power rail through a FITTED 0R are that rail.

        stratos2-compute 2026-11-16: GPIO_VREF = CM5_3V3 through R_VREF1 (0R,
        fitted; the 1V8 option R_VREF2 is DNP). GPIO_VREF is drawn as a port,
        so it is not power-class, and the camera-1 I2C pull-ups to it were
        reported as "NO populated pull-up" -- two false errors. Only a fitted
        0R counts (a DNP strap is an option, not a connection), and a net
        strapped to two DIFFERENT rails is left alone: that is a short to
        report, not an alias to invent. Returns {alias_net: rail}."""
        alias: dict = {}
        for p in self.parts.values():
            if not self._is_zero_ohm(p) or len(set(p.pins.values())) != 2:
                continue
            a, b = sorted(set(p.pins.values()))
            for rail, other in ((a, b), (b, a)):
                if rail in self.rails and other not in self.rails \
                        and other not in self.gnd:
                    if alias.get(other, rail) != rail:
                        alias[other] = None      # two rails: not an alias
                    else:
                        alias[other] = rail
        return {k: v for k, v in alias.items() if v}

    def _enrich(self):
        codes = sorted({p.lcsc for p in self.parts.values() if p.lcsc})
        if not codes or not os.path.exists(DB_PATH):
            return
        con = sqlite3.connect(DB_PATH)
        cur = con.cursor()
        q = ",".join("?" * len(codes))
        for lcsc, mfr, sub, desc in cur.execute(
                f"SELECT lcsc, mfr_part, subcategory, description "
                f"FROM components WHERE lcsc IN ({q})", codes):
            for p in self.parts.values():
                if p.lcsc == lcsc:
                    p.mfr, p.subcat, p.desc = mfr or "", sub or "", desc or ""
        con.close()

    # --- graph helpers -----------------------------------------------------
    def parts_on(self, net, pop_only=True):
        out = []
        for des, pin in self.nets[net].pins:
            p = self.parts.get(des)
            if p and (p.pop or not pop_only):
                out.append((p, pin))
        return out

    def other_pin_net(self, part, pin):
        """For a 2-pin passive: the net on its other pin (None if not 2-pin)."""
        others = [n for pn, n in part.pins.items() if pn != pin]
        return others[0] if len(others) == 1 else None

    def series_on(self, net):
        """Populated 2-pin R/L/FB on this net whose other pin is elsewhere."""
        out = []
        for p, pin in self.parts_on(net):
            if p.cls in ("R", "L", "FB") and len(p.pins) == 2:
                o = self.other_pin_net(p, pin)
                if o and o != net:
                    out.append((p, o))
        return out

    def pull_to(self, net, targets):
        """Populated resistors from `net` to any net in `targets`."""
        return [(p, o) for p, o in self.series_on(net)
                if p.cls == "R" and o in targets]

    def shunt_caps(self, net):
        return [p for p, pin in self.parts_on(net)
                if p.cls == "C" and self.other_pin_net(p, pin) in self.gnd]

    def esd_on(self, net):
        return [p for p, _ in self.parts_on(net) if p.cls == "ESD"]

    def ics_on(self, net):
        return [(p, pin) for p, pin in self.parts_on(net) if p.cls == "IC"]

    def ic_rails(self, part):
        """Power rails feeding this IC via power-named input pins."""
        rails = set()
        for pin, net in part.pins.items():
            if POWER_PIN.match(pin) and not OUTPUT_PIN.match(pin) \
                    and net in self.rails:
                rails.add(net)
        return rails


# ---------------------------------------------------------------- findings

SEV_ORDER = {"ERROR": 0, "WARN": 1, "INFO": 2}


class Report:
    def __init__(self):
        self.rows = []          # (domain, rule, sev, status, msg)

    def add(self, domain, rule, sev, status, msg):
        self.rows.append({"domain": domain, "rule": rule, "sev": sev,
                          "status": status, "msg": msg})

    def fail_level(self):
        worst = 0
        for r in self.rows:
            if r["status"] == "FAIL":
                worst = max(worst, {"ERROR": 2, "WARN": 1}.get(r["sev"], 0))
        return {2: 1, 1: 2, 0: 0}[worst]


# ------------------------------------------------------------------ checks

def check_power(bd: Board, rep: Report):
    dom = "POWER"
    # decoupling per IC per rail, attributed within the IC's block
    for p in bd.parts.values():
        if p.cls not in ("IC", "LED_ADDR") or not p.pop:
            continue
        rails = bd.ic_rails(p) if p.cls == "IC" else {
            net for pin, net in p.pins.items()
            if POWER_PIN.match(pin) or pin.upper() in ("VDD", "VCC")}
        for rail in rails:
            local = [c for c in bd.parts.values()
                     if c.cls == "C" and c.pop and c.block == p.block
                     and rail in c.pins.values()
                     and any(n in bd.gnd for n in c.pins.values())]
            hf = [c for c in local if c.value and 5e-9 <= c.value <= 5e-7]
            if hf:
                rep.add(dom, "PWR-DECAP-IC", "ERROR", "PASS",
                        f"{p.id} on {rail}: {'+'.join(c.id for c in hf)} "
                        f"({'+'.join(fmt_val(c.value,'F') for c in hf)}) in "
                        f"block {p.block}")
            elif local:
                rep.add(dom, "PWR-DECAP-IC", "ERROR", "INFO",
                        f"{p.id} on {rail}: only "
                        f"{'+'.join(c.id for c in local)} locally -- no "
                        f"100nF-class HF cap in block {p.block}")
            else:
                rep.add(dom, "PWR-DECAP-IC", "ERROR", "FAIL",
                        f"{p.id} on {rail}: NO local decoupling cap in "
                        f"block {p.block}")
        for pin, net in p.pins.items():
            if OUTPUT_PIN.match(pin):
                rep.add(dom, "PWR-OUT-PIN", "INFO", "INFO",
                        f"{p.id}.{pin} sources power onto {net} -- decouple "
                        f"per datasheet only (not held to PWR-DECAP-IC)")
    # bulk per rail
    bat_rails = {net for p in bd.parts.values() if p.cls == "BAT"
                 for net in p.pins.values() if net not in bd.gnd}
    # a 0R-strapped alias IS its parent rail, whose bulk is judged once there
    for rail in sorted(bd.rails - set(bd.rail_alias)):
        # A J-designator part is a connector, never a CONSUMER of the rail it
        # carries: an unrecognised catalogue category makes it cls "IC" (the
        # XT30 "Plug", the CM5 receptacles "Global Sourcing Parts"), and then
        # the supply side of a rail -- +5V_IN at the input connector, CM5_1V8
        # which only the module drives -- was asked for bulk (stratos2-compute
        # 2026-11-16). Scoped to this rule: reclassifying J parts as CONN
        # globally made the CM5's I2C/UART/SPI checks go N/A, so it was not done.
        consumers = [
            p for p, pin in bd.parts_on(rail)
            if p.cls == "IC" and not OUTPUT_PIN.match(pin)
            and re.match(r"[A-Za-z]+", p.id).group(0).upper() != "J"]
        if not consumers:
            rep.add(dom, "PWR-BULK-RAIL", "WARN", "INFO",
                    f"{rail}: no IC consumers (pass-through/bias rail) -- "
                    f"bulk N/A")
            continue
        if rail in bat_rails:
            rep.add(dom, "PWR-BULK-RAIL", "WARN", "INFO",
                    f"{rail}: battery-backed rail -- bulk N/A (keep "
                    f"decoupling small to limit battery surge)")
            continue
        bulk = [p for p, pin in bd.parts_on(rail)
                if p.cls == "C" and p.value and p.value >= 4e-6
                and bd.other_pin_net(p, pin) in bd.gnd]
        if bulk:
            rep.add(dom, "PWR-BULK-RAIL", "WARN", "PASS",
                    f"{rail}: bulk {'+'.join(p.id for p in bulk)} "
                    f"({'+'.join(fmt_val(p.value,'F') for p in bulk)})")
            continue
        ok, decl = declared_bulk_exempt(bd.nets.get(rail))
        if ok:
            rep.add(dom, "PWR-BULK-RAIL", "INFO", "DECLARED",
                    f"{rail}: no bulk by design -- {decl}")
        else:
            rep.add(dom, "PWR-BULK-RAIL", "WARN", "FAIL",
                    f"{rail}: no bulk cap >=4.7uF on the rail"
                    + (f" -- bulk_exempt has NO citation ({decl})"
                       if decl else ""))
    # dual-supply meet point: an MCU module with its own USB (VBUS->VSYS
    # diode on-module) whose VSYS/VIN is tied to a system rail back-feeds
    # that rail when USB is plugged
    for p in bd.parts.values():
        if "module" not in p.tags or not p.pop:
            continue
        for pin, net in p.pins.items():
            if pin.upper() in ("VSYS", "VIN") and net in bd.rails:
                others = [f"{q.id}.{qp}" for q, qp in bd.parts_on(net)
                          if q.cls == "CONN"]
                if others:
                    rep.add(dom, "PWR-BACKFEED", "WARN", "MANUAL",
                            f"{p.id}.{pin} tied to {net}, also fed via "
                            f"{', '.join(others)} -- if the module has USB, "
                            f"plugging it back-feeds {net} through the "
                            f"module's VBUS diode; add Schottky/ideal-diode "
                            f"into {pin} or write down the operational rule")
    # coin cell charge path
    for bat in [p for p in bd.parts.values() if p.cls == "BAT"]:
        coin = [n for n in bat.pins.values() if n not in bd.gnd]
        for net in coin:
            bridges = []
            for p, pin in bd.parts_on(net):
                if p.cls in ("R", "L", "FB", "D") and len(p.pins) == 2:
                    o = bd.other_pin_net(p, pin)
                    if o in bd.rails and o != net:
                        bridges.append(f"{p.id} to {o}")
            if bridges:
                rep.add(dom, "PWR-COIN-NOCHARGE", "ERROR", "FAIL",
                        f"{net}: possible charge path into coin cell: "
                        f"{', '.join(bridges)} (UL1642)")
            else:
                rep.add(dom, "PWR-COIN-NOCHARGE", "ERROR", "PASS",
                        f"{net} ({bat.id}): no charging path from any rail; "
                        f"loads: "
                        f"{', '.join(f'{p.id}.{pin}' for p, pin in bd.ics_on(net))}")


def _bus_prefix(name, suffixes):
    for suf in suffixes:
        if name.upper().endswith(suf):
            return name[: len(name) - len(suf)].rstrip("_") or name
    return None


def check_i2c(bd: Board, rep: Report):
    dom = "I2C"
    buses = defaultdict(dict)
    for net in bd.nets:
        for suf, kind in (("SDA", "sda"), ("SCL", "scl")):
            pre = _bus_prefix(net, [suf])
            if pre is not None:
                buses[pre][kind] = net
    if not buses:
        rep.add(dom, "-", "INFO", "NA", "no I2C buses detected")
        return
    for pre, lines in sorted(buses.items()):
        if "sda" not in lines or "scl" not in lines:
            rep.add(dom, "I2C-PU-PRESENT", "ERROR", "FAIL",
                    f"bus {pre}: only {list(lines.values())} -- missing "
                    f"partner line (or naming breaks SDA/SCL pairing)")
            continue
        devs = {p.id: p for n in lines.values()
                for p, _ in bd.ics_on(n) if "mcu" not in p.tags}
        masters = {p.id for n in lines.values()
                   for p, _ in bd.ics_on(n) if "mcu" in p.tags}
        if not devs and not masters:
            rep.add(dom, "I2C-STUB-BUS", "INFO", "INFO",
                    f"bus {pre} ({lines['sda']}/{lines['scl']}): no ICs -- "
                    f"pass-through/test stub, pull-up rules N/A (terminate "
                    f"at the real bus ends)")
            continue
        for kind in ("sda", "scl"):
            net = lines[kind]
            pus = bd.pull_to(net, bd.rails)
            if not pus:
                ok, decl = declared_pullup(bd.nets.get(net))
                if ok:
                    rep.add(dom, "I2C-PU-PRESENT", "INFO", "DECLARED",
                            f"{net}: no part on this board; pull-up "
                            f"declared: {decl}")
                    continue
                rep.add(dom, "I2C-PU-PRESENT", "ERROR", "FAIL",
                        f"{net}: NO populated pull-up (devices: "
                        f"{', '.join(sorted(devs)) or 'master only'})"
                        + (f" -- pullup_declared has NO citation ({decl})"
                           if decl else ""))
                continue
            if len(pus) > 1:
                rep.add(dom, "I2C-PU-PRESENT", "WARN", "FAIL",
                        f"{net}: {len(pus)} pull-ups "
                        f"({', '.join(p.id for p, _ in pus)}) -- combined "
                        f"value too strong")
            for p, rail in pus:
                ok = p.value and 1e3 <= p.value <= 1e4
                rep.add(dom, "I2C-PU-VALUE", "WARN", "PASS" if ok else "FAIL",
                        f"{net}: {p.id} {fmt_val(p.value, 'ohm')} to {rail}"
                        + ("" if ok else " -- outside 1k-10k"))
                dev_rails = {r for d in devs.values() for r in bd.ic_rails(d)}
                vs = {rail_voltage(r) for r in dev_rails if rail_voltage(r)}
                vpu = rail_voltage(rail)
                if vpu and vs and vpu > min(vs) + 0.05:
                    rep.add(dom, "I2C-PU-RAIL", "ERROR", "FAIL",
                            f"{net}: pull-up to {rail} ({vpu}V) exceeds "
                            f"lowest device rail ({min(vs)}V)")
                elif dev_rails and rail not in dev_rails:
                    rep.add(dom, "I2C-PU-RAIL", "INFO", "INFO",
                            f"{net}: pull-up rail {rail} differs from device "
                            f"rail(s) {sorted(dev_rails)} (same nominal V -- "
                            f"note the back-power path through bus pins)")
        if devs:
            rep.add(dom, "I2C-ADDR-UNIQUE", "ERROR", "MANUAL",
                    f"bus {pre}: verify distinct addresses for "
                    f"{', '.join(sorted(devs))}")


def check_spi_sd(bd: Board, rep: Report):
    dom = "SPI/SD"
    # CS nets: nets landing on an IC/connector pin named CS*/CSB*/DAT3
    cs_nets = {}
    for net in bd.nets.values():
        for des, pin in net.pins:
            p = bd.parts.get(des)
            if p and p.cls in ("IC", "CONN") and \
                    re.match(r"^CS\w*$|^CSB\d*$|^SS$|^DAT3$", pin, re.I):
                if "mcu" not in (p.tags if p else set()):
                    cs_nets.setdefault(net.name, (p, pin))
    for net, (target, pin) in sorted(cs_nets.items()):
        pus = bd.pull_to(net, bd.rails)
        is_card = "card" in target.tags
        if pus:
            rep.add(dom, "SPI-CS-DEFINED", "ERROR", "PASS",
                    f"{net} -> {target.id}.{pin}: pull-up "
                    f"{'+'.join(p.id for p, _ in pus)} "
                    f"({'+'.join(fmt_val(p.value,'ohm') for p, _ in pus)})")
        elif is_card:
            rep.add(dom, "SPI-CS-DEFINED", "ERROR", "FAIL",
                    f"{net} -> {target.id}.{pin}: card CS floats before "
                    f"host boot -- add pull-up")
        else:
            rep.add(dom, "SPI-CS-DEFINED", "INFO", "MANUAL",
                    f"{net} -> {target.id}.{pin}: no external pull-up -- "
                    f"verify internal pull-up or floating-CS tolerance in "
                    f"the {target.mfr or target.id} datasheet")
    # shared MISO
    for net in bd.nets.values():
        if re.search(r"MISO$|SDO$", net.name.upper()):
            sharers = [f"{p.id}.{pin}" for p, pin in bd.ics_on(net.name)
                       if "mcu" not in p.tags]
            if len({s.split('.')[0] for s in sharers}) > 1:
                rep.add(dom, "SPI-MISO-SHARE", "INFO", "INFO",
                        f"{net.name} shared by {', '.join(sharers)} -- all "
                        f"must tristate when deselected (CS discipline)")
    # SD card connector rules
    for card in [p for p in bd.parts.values()
                 if p.cls == "CONN" and "card" in p.tags and p.pop]:
        for pin, need in (("DAT1", "WARN"), ("DAT2", "WARN")):
            net = card.pins.get(pin)
            if net is None:
                continue
            pus = bd.pull_to(net, bd.rails)
            rep.add(dom, "SD-PULLUPS", need, "PASS" if pus else "FAIL",
                    f"{card.id}.{pin} ({net}): "
                    + (f"pull-up {'+'.join(p.id for p, _ in pus)}" if pus
                       else "unused SPI-mode pin floating -- pull up"))
        vdd_nets = [n for pn, n in card.pins.items()
                    if POWER_PIN.match(pn) and n in bd.rails]
        for rail in vdd_nets:
            local = [c for c in bd.parts.values()
                     if c.cls == "C" and c.pop and c.block == card.block
                     and rail in c.pins.values()]
            hf = [c for c in local if c.value and c.value <= 5e-7]
            blk = [c for c in local if c.value and c.value >= 4e-6]
            st = "PASS" if hf and blk else "FAIL"
            rep.add(dom, "SD-DECAP", "ERROR", st,
                    f"{card.id} on {rail}: "
                    f"{'+'.join(c.id + ' ' + fmt_val(c.value,'F') for c in local) or 'nothing local'}"
                    + ("" if st == "PASS" else " -- need 100nF + >=10uF at socket"))
        sig_nets = [n for pn, n in card.pins.items()
                    if n not in bd.gnd and n not in bd.rails]
        unesd = [n for n in sig_nets if not bd.esd_on(n)]
        if unesd:
            rep.add(dom, "SD-ESD", "WARN", "MANUAL",
                    f"{card.id}: card lines {', '.join(sorted(set(unesd)))} "
                    f"have no ESD parts -- fine if the slot is enclosure-"
                    f"protected; add a low-cap array if field-swapped")


def check_can(bd: Board, rep: Report):
    dom = "CAN"
    xcvrs = [p for p in bd.parts.values() if "can_xcvr" in p.tags and p.pop]
    canh = [n for n in bd.nets if n.upper().endswith("CANH") or n.upper() == "CANH"]
    canl = [n for n in bd.nets if n.upper().endswith("CANL") or n.upper() == "CANL"]
    if not xcvrs and not canh:
        rep.add(dom, "-", "INFO", "NA", "no CAN interface detected")
        return
    if canh and not xcvrs:
        rep.add(dom, "CAN-XCVR", "ERROR", "FAIL",
                f"CANH/CANL nets exist but no CAN transceiver found")
        return
    for x in xcvrs:
        h = next((n for p, n in x.pins.items() if "CANH" in p.upper()), None)
        l = next((n for p, n in x.pins.items() if "CANL" in p.upper()), None)
        rep.add(dom, "CAN-XCVR", "ERROR", "PASS",
                f"{x.id} {x.mfr} drives {h}/{l}")
        if not h or not l:
            continue
        # termination: direct 120R across H/L, or split via a mid node.
        # The terminator may sit BEHIND a solder jumper or 0R link, which is
        # the normal way to make termination field-selectable -- so walk one
        # series link out from each bus node first. Without this the check
        # reports a board carrying a perfectly good split terminator as
        # carrying none (stratos2, 2026-08-26).
        def through_links(net):
            nets, links = {net}, []
            for p, pin in bd.parts_on(net, pop_only=False):
                if p.cls != "LINK" or len(p.pins) != 2:
                    continue
                o = bd.other_pin_net(p, pin)
                if o:
                    nets.add(o)
                    links.append(p.id)
            return nets, links

        h_nets, h_links = through_links(h)
        l_nets, l_links = through_links(l)
        links = h_links + l_links

        def r_on(nets):
            return [(p, pin) for n in nets
                    for p, pin in bd.parts_on(n, pop_only=False)
                    if p.cls == "R"]

        direct, split = [], []
        for p, pin in r_on(h_nets):
            if bd.other_pin_net(p, pin) in l_nets:
                direct.append(p)
                continue
            mid = bd.other_pin_net(p, pin)
            if mid and any(bd.other_pin_net(q, qp) == mid
                           for q, qp in r_on(l_nets)):
                cap = [c for c, cp in bd.parts_on(mid, pop_only=False)
                       if c.cls == "C" and bd.other_pin_net(c, cp) in bd.gnd]
                split.append((p, mid, cap))
        if direct:
            for p in direct:
                ok = p.value and 100 <= p.value <= 140
                popnote = "populated" if p.pop else "fitted-but-DNP"
                rep.add(dom, "CAN-TERM-120", "ERROR", "PASS" if ok else "FAIL",
                        f"direct termination {p.id} "
                        f"{fmt_val(p.value,'ohm')} ({popnote})")
        elif split:
            p, mid, cap = split[0]
            ok = p.value and 55 <= p.value <= 65 and cap
            partners = [q.id for q, qp in r_on(l_nets)
                        if bd.other_pin_net(q, qp) == mid]
            allp = [p.id] + partners + [c.id for c in cap]
            pops = {bd.parts[i].pop for i in allp if i in bd.parts}
            # A jumper-selected terminator is POPULATED by design and switched
            # by the links, so mixed population is only a defect among the
            # passives themselves -- the links are the intended DNP/open part.
            popnote = ("POPULATED" if pops == {True} else
                       "fitted-but-DNP" if pops == {False} else
                       "MIXED population -- fix: all-or-nothing")
            via = f" behind link {'+'.join(links)}" if links else ""
            rep.add(dom, "CAN-TERM-120", "ERROR",
                    "PASS" if ok and "MIXED" not in popnote else "FAIL",
                    f"split termination {'+'.join(allp)} via {mid}{via} "
                    f"({fmt_val(p.value,'ohm')} x2 + "
                    f"{'+'.join(fmt_val(c.value,'F') for c in cap)}), "
                    f"{popnote}")
            rep.add(dom, "CAN-TERM-120", "ERROR", "MANUAL",
                    (f"bridge ALL of {'+'.join(links)} (or none) " if links
                     else "populate ")
                    + "ONLY if this node is a physical bus end; "
                    "bus must total exactly two terminations (~60 ohm "
                    "measured)")
        else:
            rep.add(dom, "CAN-TERM-120", "ERROR", "FAIL",
                    f"no termination footprint on {h}/{l} -- carry one even "
                    f"if DNP (topology decided at integration)")
        esd = set(bd.esd_on(h)) | set(bd.esd_on(l))
        if esd:
            rep.add(dom, "CAN-ESD", "WARN", "PASS",
                    f"bus ESD: {', '.join(p.id + ' ' + p.mfr for p in esd)}")
        else:
            rep.add(dom, "CAN-ESD", "WARN", "FAIL",
                    f"no TVS on {h}/{l} at the connector entry")
        # RS / mode pin
        rs_pin = next((p for p in x.pins if re.match(r"^(RS|S|STB\w*|SILENT)$", p, re.I)), None)
        if rs_pin:
            net = x.pins[rs_pin]
            if net in bd.gnd or net in bd.rails:
                rep.add(dom, "CAN-RS-MODE", "ERROR", "PASS",
                        f"{x.id}.{rs_pin} tied to {net}")
            else:
                ties = [(p, o) for p, o in bd.series_on(net)
                        if o in bd.gnd or o in bd.rails]
                if ties:
                    p, o = ties[0]
                    mode = ("high-speed" if (p.value or 0) < 1e3 and o in bd.gnd
                            else "slope-control" if o in bd.gnd else "standby")
                    rep.add(dom, "CAN-RS-MODE", "ERROR", "PASS",
                            f"{x.id}.{rs_pin}: {p.id} "
                            f"{fmt_val(p.value,'ohm')} to {o} ({mode} mode)")
                else:
                    rep.add(dom, "CAN-RS-MODE", "ERROR", "FAIL",
                            f"{x.id}.{rs_pin} on {net} is FLOATING -- tie it")


def conn_role(bd: Board, p: Part):
    if "rf" in p.tags:
        return "rf"
    if "card" in p.tags:
        return "card"
    if "offboard" in p.tags:
        return "harness"
    nets = set(p.pins.values())
    if any(re.match(r"SWDIO|SWCLK|TMS|TCK", n.upper()) for n in nets):
        return "debug"
    if len(p.pins) >= 20 or len(nets & bd.rails) >= 2:
        return "stack"
    return "header"


def check_connectors(bd: Board, rep: Report):
    dom = "OFF-BOARD"
    for p in sorted((p for p in bd.parts.values() if p.cls == "CONN"),
                    key=lambda p: p.id):
        role = conn_role(bd, p)
        gnd_pins = [pin for pin, n in p.pins.items() if n in bd.gnd]
        if gnd_pins:
            rep.add(dom, "ESD-CONN-GND", "ERROR", "PASS",
                    f"{p.id} ({role}): GND return on pin(s) "
                    f"{','.join(sorted(gnd_pins))}")
        else:
            rep.add(dom, "ESD-CONN-GND", "ERROR", "FAIL",
                    f"{p.id} ({role}): NO ground return pin")
        if role in ("stack", "debug"):
            sig = sorted({n for n in p.pins.values()
                          if n not in bd.gnd and n not in bd.rails})
            if role == "stack" and sig:
                rep.add(dom, "SYS-ICD-LEDGER", "WARN", "MANUAL",
                        f"{p.id} inter-board signals -- ICD must name the "
                        f"pull-up/termination owner for: {', '.join(sig)}")
            continue
        if role in ("harness", "rf") and not p.pop:
            continue
        if role == "harness":
            for pin, net in sorted(p.pins.items()):
                if net in bd.gnd or net in bd.rails:
                    continue
                ser = bd.series_on(net)
                esd = bd.esd_on(net)
                if ser or esd:
                    how = ", ".join([f"series {q.id} "
                                     f"{fmt_val(q.value,'ohm') if q.cls=='R' else q.cls}"
                                     for q, _ in ser] +
                                    [f"ESD {q.id}" for q in esd])
                    rep.add(dom, "ESD-OFFBOARD", "WARN", "PASS",
                            f"{p.id}.{pin} ({net}): {how}")
                else:
                    drivers = [f"{q.id}.{qp}" for q, qp in bd.ics_on(net)]
                    rep.add(dom, "ESD-OFFBOARD", "WARN", "FAIL",
                            f"{p.id}.{pin} ({net}): bare line to "
                            f"{', '.join(drivers) or 'net'} -- no series R, "
                            f"no ESD part")


def check_uart(bd: Board, rep: Report):
    dom = "UART"
    pairs = defaultdict(dict)
    for net in bd.nets:
        m = re.match(r"^(.*?)_?(TXD?|RXD?)$", net.upper())
        if m:
            pairs[m.group(1)][m.group(2)[:2]] = net
    found = False
    for pre, lines in sorted(pairs.items()):
        if "TX" not in lines or "RX" not in lines:
            continue
        members = [(p, pin) for n in lines.values()
                   for p, pin in bd.parts_on(n)]
        # a CAN xcvr's D/R pair is not a UART; a TP-only pair is a stub
        if any("can_xcvr" in p.tags for p, _ in members):
            continue
        found = True
        if not any(p.cls == "IC" for p, _ in members):
            rep.add(dom, "UART-CROSS", "INFO", "INFO",
                    f"{lines['TX']}/{lines['RX']}: no ICs -- pass-through/"
                    f"test stub, crossover owned by the endpoint boards")
            continue
        ends = {f"{p.id}.{pin}" for p, pin in members
                if p.cls in ("IC", "CONN")}
        rep.add(dom, "UART-CROSS", "ERROR", "MANUAL",
                f"{lines['TX']}/{lines['RX']} ({', '.join(sorted(ends))}): "
                f"verify TX->RX crossover at the far end")
    if not found:
        rep.add(dom, "-", "INFO", "NA", "no UART pairs detected")


def check_gates(bd: Board, rep: Report):
    dom = "GATES/OD"
    for q in [p for p in bd.parts.values() if p.cls == "FET" and p.pop]:
        gpin = next((pin for pin in q.pins if pin.upper() == "G"), None)
        if not gpin:
            continue
        net = q.pins[gpin]
        driven = any("mcu" in p.tags for p, _ in bd.ics_on(net))
        want_gnd = "n" in q.tags
        pulls = bd.pull_to(net, bd.gnd if want_gnd else bd.rails)
        kind = "pulldown" if want_gnd else "pull-up-to-source"
        if pulls:
            rep.add(dom, "DRV-GATE-DEFINED", "ERROR", "PASS",
                    f"{q.id} gate ({net}): {kind} "
                    f"{'+'.join(p.id + ' ' + fmt_val(p.value,'ohm') for p, _ in pulls)}")
        elif driven:
            rep.add(dom, "DRV-GATE-DEFINED", "ERROR", "FAIL",
                    f"{q.id} gate ({net}) driven by MCU with NO {kind} -- "
                    f"load undefined during reset/boot")
        else:
            rep.add(dom, "DRV-GATE-DEFINED", "ERROR", "MANUAL",
                    f"{q.id} gate ({net}): not MCU-driven -- verify the "
                    f"driver defines the off state")
    # open-drain-ish nets
    gate_nets = {q.pins[p] for q in bd.parts.values() if q.cls == "FET"
                 for p in q.pins if p.upper() == "G"}
    for net in sorted(bd.nets):
        if net in gate_nets or net in bd.gnd or net in bd.rails:
            continue
        if not re.search(r"(_N$|INT|IRQ|ALERT|RDY|FAULT)", net.upper()):
            continue
        if re.search(r"CS|CAN[HL]", net.upper()):
            continue
        if len(bd.nets[net].pins) < 2:
            continue
        pus = bd.pull_to(net, bd.rails)
        if pus:
            rep.add(dom, "DRV-OD-PULLUP", "WARN", "PASS",
                    f"{net}: pull-up "
                    f"{'+'.join(p.id + ' ' + fmt_val(p.value,'ohm') for p, _ in pus)}")
        else:
            members = ", ".join(f"{d}.{pin}" for d, pin in bd.nets[net].pins)
            rep.add(dom, "DRV-OD-PULLUP", "WARN", "MANUAL",
                    f"{net} ({members}): no on-board pull-up -- verify "
                    f"push-pull driver, internal/remote pull-up, or ICD "
                    f"owner")


def check_adc(bd: Board, rep: Report):
    dom = "ADC"
    adcs = [p for p in bd.parts.values() if "adc" in p.tags and p.pop]
    if not adcs:
        rep.add(dom, "-", "INFO", "NA", "no discrete ADC detected")
        return
    for a in adcs:
        for pin, net in sorted(a.pins.items()):
            if not re.match(r"^(AIN\d+|CH\d+|IN\d+)$", pin, re.I):
                continue
            ser = [s for s in bd.series_on(net) if s[0].cls == "R"]
            cap = bd.shunt_caps(net)
            if ser and cap:
                rep.add(dom, "ADC-RC", "WARN", "PASS",
                        f"{a.id}.{pin} ({net}): R "
                        f"{'+'.join(p.id for p, _ in ser)} + C "
                        f"{'+'.join(c.id for c in cap)}")
            elif ser:
                rep.add(dom, "ADC-RC", "WARN", "FAIL",
                        f"{a.id}.{pin} ({net}): series R only "
                        f"({'+'.join(p.id for p, _ in ser)}), no filter/"
                        f"kickback cap to GND")
            else:
                rep.add(dom, "ADC-RC", "WARN", "FAIL",
                        f"{a.id}.{pin} ({net}): no RC conditioning")


def check_leds(bd: Board, rep: Report):
    dom = "LED"
    for led in [p for p in bd.parts.values()
                if p.cls in ("LED", "LED_ADDR") and p.pop]:
        if led.cls == "LED":
            nets = [n for n in led.pins.values()
                    if n not in bd.gnd and n not in bd.rails]
            ser = [s for n in nets for s in bd.series_on(n) if s[0].cls == "R"]
            direct_rail = any(n in bd.rails for n in led.pins.values())
            if ser:
                rep.add(dom, "LED-SERIES-R", "ERROR", "PASS",
                        f"{led.id}: series {'+'.join(p.id for p, _ in ser)}")
            elif direct_rail and not nets:
                rep.add(dom, "LED-SERIES-R", "ERROR", "FAIL",
                        f"{led.id}: strapped rail-to-rail with no series R")
            else:
                rep.add(dom, "LED-SERIES-R", "ERROR", "FAIL",
                        f"{led.id}: no series resistor found")
        else:
            din = next((n for pin, n in led.pins.items()
                        if pin.upper() in ("DIN", "DI", "SDI")), None)
            if din:
                ser = [s for s in bd.series_on(din) if s[0].cls == "R"]
                st = "PASS" if ser else "INFO"
                rep.add(dom, "LED-WS2812", "INFO", st,
                        f"{led.id} DIN ({din}): "
                        + (f"series {ser[0][0].id}" if ser else
                           "no series R -- fine for a short on-board run; "
                           "add 33-500 ohm if the data line ever leaves the "
                           "board"))
            rep.add(dom, "LED-WS2812-VIH", "ERROR", "MANUAL",
                    f"{led.id}: verify driver VOH >= VIH of the ACTUAL part "
                    f"revision (not 0.7*VDD folklore)")


def check_rf(bd: Board, rep: Report):
    dom = "RF"
    rf_conns = [p for p in bd.parts.values()
                if p.cls == "CONN" and "rf" in p.tags and p.pop]
    if not rf_conns:
        rep.add(dom, "-", "INFO", "NA", "no RF connectors detected")
        return
    for j in rf_conns:
        sig = [n for n in j.pins.values() if n not in bd.gnd]
        for net in sig:
            # walk one series C toward the radio (DC block)
            blocks = [(p, o) for p, pin in bd.parts_on(net)
                      if p.cls == "C" and (o := bd.other_pin_net(p, pin))
                      and o != net]
            chokes = [(p, o) for p, o in bd.series_on(net) if p.cls == "L"]
            esd_here = bd.esd_on(net)
            esd_after = [e for _, o in blocks for e in bd.esd_on(o)]
            if blocks and chokes:
                p, o = blocks[0]
                rep.add(dom, "RF-DCBLOCK", "ERROR", "PASS",
                        f"{j.id} ({net}): DC block {p.id} "
                        f"{fmt_val(p.value,'F')} toward {o}; bias choke "
                        f"{'+'.join(q.id for q, _ in chokes)}")
                mid = chokes[0][1]
                byp = bd.shunt_caps(mid)
                rep.add(dom, "RF-BIAS-T", "ERROR",
                        "PASS" if byp else "FAIL",
                        f"bias-T midpoint {mid}: "
                        + (f"bypass {'+'.join(c.id for c in byp)}" if byp
                           else "no bypass cap"))
            elif blocks:
                rep.add(dom, "RF-DCBLOCK", "INFO", "INFO",
                        f"{j.id} ({net}): DC block present, no bias "
                        f"structure (passive antenna)")
            else:
                rep.add(dom, "RF-DCBLOCK", "ERROR", "MANUAL",
                        f"{j.id} ({net}): no series DC block -- required "
                        f"only if a bias voltage sits on this node")
            allesd = esd_here + esd_after
            if allesd:
                lowcap = [e for e in allesd
                          if e.value and e.value <= 1.5e-12]
                rep.add(dom, "ESD-RF", "WARN",
                        "PASS" if lowcap else "FAIL",
                        f"{j.id}: ESD {'+'.join(e.id for e in allesd)}"
                        + ("" if lowcap else " -- capacitance not verified "
                           "ultra-low, check pF rating"))
            else:
                # The REMEDY differs by direction and this check cannot tell
                # them apart, so it names both: on a receive path fit the
                # ultra-low-cap part (ESD-RF); on a TRANSMIT port that part
                # conducts on every burst and dies, and the qualifying class is
                # >15 V standoff / <1 pF, 0603+ (ESD-RF-TX). "Leave it empty,
                # recorded as a decision" is a legitimate close on a TX port.
                rep.add(dom, "ESD-RF", "WARN", "FAIL",
                        f"{j.id} ({net}): no ESD protection on the RF path -- "
                        f"if this port TRANSMITS see ESD-RF-TX (a receive-grade "
                        f"clamp conducts on every burst); an empty land is a "
                        f"valid close only when recorded as a decision")


def check_misc(bd: Board, rep: Report):
    dom = "SYSTEM"
    # crystals
    xtals = [p for p in bd.parts.values() if p.cls == "XTAL" and p.pop]
    if not xtals:
        rep.add(dom, "CLK-XTAL-CAPS", "ERROR", "NA",
                "no discrete crystals (modules/integrated oscillators)")
    for x in xtals:
        nets = [n for n in x.pins.values() if n not in bd.gnd]
        caps = [c for n in nets for c in bd.shunt_caps(n)]
        rep.add(dom, "CLK-XTAL-CAPS", "ERROR",
                "PASS" if len(caps) >= 2 else "FAIL",
                f"{x.id}: {len(caps)} load caps found "
                f"({'+'.join(c.id for c in caps) or 'none'})")
    # USB / RS-485 presence
    usb = [n for n in bd.nets if re.search(r"USB|_DP$|_DM$|^D\+$|^D-$", n.upper())]
    if usb:
        rep.add(dom, "USB", "ERROR", "MANUAL",
                f"USB nets {usb}: run USB-* rules (series R per PHY "
                f"datasheet, ESD array, VBUS caps, CC pulldowns)")
    else:
        rep.add(dom, "USB", "INFO", "NA",
                "no on-board USB nets (module connectors exempt -- see "
                "PWR-BACKFEED for module VBUS vs system rail)")
    if any("rs485_xcvr" in p.tags for p in bd.parts.values()):
        rep.add(dom, "RS485", "ERROR", "MANUAL",
                "RS-485 transceiver present: check TERM/BIAS/DIR/PROT rules")
    # test points -- dnp counts: a bare-pad TP (footprint-only, part never
    # assembled) is still a test point; the copper is the deliverable
    tps = [p for p in bd.parts.values() if p.cls == "TP"]
    covered = {n for p in tps for n in p.pins.values()}
    missing_rails = sorted(r for r in bd.rails | bd.gnd
                           if r not in covered and bd.nets[r].pins)
    if tps:
        rep.add(dom, "SYS-TP", "INFO", "INFO",
                f"{len(tps)} test points; rails without a TP: "
                f"{', '.join(missing_rails) or 'none of the main rails'}")
    # coverage: unclassified parts
    unk = [p.id for p in bd.parts.values() if p.cls == "unknown"]
    if unk:
        rep.add(dom, "COVERAGE", "WARN", "MANUAL",
                f"unclassified parts (no rules applied): {', '.join(unk)}")


# -------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--all", action="store_true",
                    help="show PASS/NA rows too (default: only findings)")
    args = ap.parse_args()
    console_utf8()

    plan_path = ROOT / "boards" / args.board / "plan.json"
    if not plan_path.exists():
        sys.exit(f"no plan at {plan_path}")
    bd = Board(json.loads(plan_path.read_text(encoding="utf-8")))
    rep = Report()
    for fn in (check_power, check_i2c, check_spi_sd, check_can,
               check_connectors, check_uart, check_gates, check_adc,
               check_leds, check_rf, check_misc):
        fn(bd, rep)

    if args.json:
        print(json.dumps(rep.rows, indent=1))
        return sys.exit(rep.fail_level())

    ndev = sum(1 for p in bd.parts.values() if p.cls == "IC")
    print(f"circuitcheck: {args.board} -- {len(bd.parts)} parts "
          f"({ndev} ICs), {len(bd.nets)} nets, "
          f"{len(bd.rails)} rails\n")
    order = {"FAIL": 0, "DECLARED": 1, "MANUAL": 2, "INFO": 3, "PASS": 4,
             "NA": 5}
    for domain in dict.fromkeys(r["domain"] for r in rep.rows):
        rows = [r for r in rep.rows if r["domain"] == domain]
        shown = rows if args.all else [
            r for r in rows
            if r["status"] in ("FAIL", "DECLARED", "MANUAL", "INFO")]
        npass = sum(1 for r in rows if r["status"] == "PASS")
        print(f"== {domain} ({npass} pass"
              f"{', ' + str(len(rows) - npass) + ' other' if len(rows) - npass else ''}) ==")
        for r in sorted(shown, key=lambda r: (order[r["status"]],
                                              SEV_ORDER[r["sev"]])):
            flag = {"FAIL": {"ERROR": "ERROR", "WARN": "WARN ",
                             "INFO": "note "}.get(r["sev"], "FAIL"),
                    "MANUAL": "manual", "INFO": "info ",
                    "DECLARED": "decl ",
                    "PASS": "pass ", "NA": "n/a  "}[r["status"]]
            print(f"  [{flag}] {r['rule']}: {r['msg']}")
        print()
    fails = [r for r in rep.rows if r["status"] == "FAIL"]
    err = sum(1 for r in fails if r["sev"] == "ERROR")
    wrn = sum(1 for r in fails if r["sev"] != "ERROR")
    man = sum(1 for r in rep.rows if r["status"] == "MANUAL")
    dec = sum(1 for r in rep.rows if r["status"] == "DECLARED")
    if dec:
        # never silent: every finding closed by a plan declaration is counted
        # in the verdict, not just listed in its domain
        print(f"accepted by declaration: {dec} (each one cites its source "
              "above -- re-check the citation, not the board)")
    print(f"VERDICT: {err} error(s), {wrn} warning(s), "
          f"{man} manual check(s) listed. "
          + ("FIX ERRORS before layout." if err else
             "review warnings + work the manual list."))
    sys.exit(rep.fail_level())


if __name__ == "__main__":
    main()
