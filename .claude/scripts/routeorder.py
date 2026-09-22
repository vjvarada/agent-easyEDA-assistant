#!/usr/bin/env python3
"""routeorder.py -- THE ROUTING HIERARCHY: every net of a board ranked from the most
critical to the least, so that hand routing and every autoroute pass walk the same
ladder, top down.  USER DIRECTIVE 2026-09-18 (stratos2-comms):

    "create a hierarchy of nets from the most critical to the least critical from a
     routing point of view, so that you follow the same process in routing ... the
     flash chip or the power circuitry first, before the other GPIOs ... added as a
     standard part of your workflow."

Why a ladder and not a list: routing resource is consumed irreversibly and the escape
ring of the finest-pitch part is the scarcest resource on the board (pcb-layout-
methodology 0.1).  Whoever is routed first takes the ring, so the order in which nets
are drawn IS a design decision.  A width tier says how wide a net is; the hierarchy
says WHEN it gets its copper and by WHAT method (pour, polygon, hand, router pass).

The ladder (tier 0 first):

  0  plane         nets carried by POURS, never traces (netclasses `plane`).  Stage F.
  1  shape         `hand_route_first` -- the shape IS the requirement.  Drawn by hand
                   and LOCKED before any router runs.  Ordered inside the tier:
                   rf -> burst power polygons -> switching node -> its feedback/filter
                   -> crystal -> sense taps / terminations.
  2  fine-pitch bus  multi-net buses on the finest-pitch part (QSPI flash, USB pair):
                   they own the escape ring, so they go before every rail crosses it.
  3  rail          the remaining power classes, WIDEST FIRST (the router necks only at
                   a pad; a wide rail routed late threads nothing).
  4  bus           every other multi-net bus, clocked buses first (SPI, SIM, I2C,
                   UART), then the CAN pair and the stack receivers.
  5  control       single control lines: resets, enables, gate drives, status, LEDs.
  6  leftover      dead / single-pad nets -- left visible as unrouted, never suppressed.

Sources (all data, no prose): boards/<b>/netclasses.json (classes, widths, plane,
hand_route_first, polygon_terminals, an optional `route_priority` override block),
plan.json (nets -> pins, blocks -> parts), annotation.json (plan id -> designator),
the placement snapshot (finest pitch, per-net span).  A bus is DERIVED: nets that
connect the same pair of blocks, two or more of them, one of which is a clock or a
data line by name.

    python routeorder.py --board <b>                  # print the ladder
    python routeorder.py --board <b> --write          # + boards/<b>/routing-order.{json,md}
    python routeorder.py --board <b> --check          # exit 1 if the written ladder is
                                                      #   stale or misses a net (stage E gate)

Override, in netclasses.json:

    "route_priority": {"NET": {"tier": 2, "why": "..."}, ...}

The written ladder is what boardstate's stage E brief prints and what the pre-autoroute
briefing walks: one router pass per tier (Routing Nets = Selected Nets), every lower
tier's copper kept.  On KiCad boards run it through kicadrun.py.
"""
import argparse
import json
import math
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
MIL = 0.0254

TIER_NAMES = {0: "plane", 1: "shape", 2: "fine-pitch bus", 3: "rail", 4: "bus",
              5: "control", 6: "leftover"}

# tier-1 sub-order: the shape kinds, most fragile first.  Matched on class name and
# net name, in this order; the first hit wins.
SHAPE_KINDS = [
    ("rf",          lambda n, c: c.startswith("rf") or "ANT" in n),
    ("burst-power", lambda n, c: c.startswith("pwr") and n in POLY_NETS),
    ("switch-node", lambda n, c: "LX" in n or "SW" in n.split("_")),
    ("feedback",    lambda n, c: "FB" in n or "AVDD" in n or n in ("+1V1", "+1V8", "+0V9")),
    ("crystal",     lambda n, c: c.startswith("xtal") or n.startswith(("XIN", "XOUT", "XTAL"))),
    ("sense",       lambda n, c: "SENSE" in n or "SNS" in n or c.startswith("analog")),
    ("termination", lambda n, c: "TERM" in n),
    ("other",       lambda n, c: True),
]
POLY_NETS = set()

CLOCK_RE = re.compile(r"(SCK|SCLK|CLK|MCLK|BCLK)")
DATA_RE = re.compile(r"(MOSI|MISO|SDI|SDO|SD[0-9]|DATA|TX|RX|SDA|D[PN]|IO[0-9])")
FINE_PITCH_MM = 0.65
# a class whose NAME says it is a bus is one bus, whole, whatever blocks its members
# touch (QSPI_SS reaches the boot button; USB_DM/DP reach the MCU, _R the ESD, _J the
# jack -- one bus, three block pairs)
BUS_CLASS_RE = re.compile(r"^(qspi|spi|usb|i2c|uart|sdio|sd|can|lvds|mipi|eth|rmii|jtag|swd)", re.I)
# within tier 4: sense nodes before clocked buses before the named classes before the rest
TIER4_RANK = [("sense", lambda r: r["class"].startswith("analog") or "SENSE" in r["net"]),
              ("clocked bus", lambda r: r.get("_clocked")),
              ("class", lambda r: r["class"] != "default"),
              ("bus", lambda r: True)]


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def board_dir(board):
    return os.path.join(ROOT, "boards", board)


def read_inputs(board, snap_path=None):
    bd = board_dir(board)
    nc = load_json(os.path.join(bd, "netclasses.json"))
    plan = load_json(os.path.join(bd, "plan.json"))
    ann_p = os.path.join(bd, "annotation.json")
    ann = load_json(ann_p)["parts"] if os.path.exists(ann_p) else {}
    snap = None
    sp = snap_path or os.path.join(bd, f"{board}.snapshot.json")
    if os.path.exists(sp):
        snap = load_json(sp)
    return nc, plan, ann, snap


def classify(nc, plan, ann, snap):
    global POLY_NETS
    id2des = {k: (v["ref"] if isinstance(v, dict) else v) for k, v in ann.items()}
    part_block = {}
    for b in plan.get("blocks", []):
        for p in b.get("parts", []):
            part_block[p["id"]] = b.get("name")
    cls_of, width_of, why_of = {}, {}, {}
    for c in nc.get("classes", []):
        for n in c.get("nets", []):
            cls_of[n] = c["name"]
            width_of[n] = c.get("width_mil")
            why_of[n] = c.get("why", "")
    plane_nets = set((nc.get("plane") or {}).get("nets", []))
    hand = (nc.get("hand_route_first") or {}).get("nets", {}) or {}
    POLY_NETS = {t.split(".", 1)[1] for t in nc.get("polygon_terminals", []) if "." in t}
    overrides = nc.get("route_priority") or {}

    # snapshot: finest-pitch parts and per-net pad span
    pitch = {}
    pads = {}
    if snap:
        for comp in snap.get("components", []):
            pts = [tuple(p["at_mm"]) for p in comp["pads"]]
            best = None
            for i in range(len(pts)):
                for j in range(i + 1, len(pts)):
                    d = math.dist(pts[i], pts[j])
                    if d > 0.05 and (best is None or d < best):
                        best = d
            pitch[comp["des"]] = best
            for p in comp["pads"]:
                pads[(comp["des"], str(p["n"]))] = tuple(p["at_mm"])
    fine = {d for d, p in pitch.items() if p is not None and p <= FINE_PITCH_MM and
            len([1 for k in pads if k[0] == d]) >= 8}

    rows = []
    for net in plan["nets"]:
        name = net["name"]
        pins = net["pins"]
        blocks = sorted({part_block.get(p.rsplit(".", 1)[0], "?") for p in pins})
        des_pins = [(id2des.get(p.rsplit(".", 1)[0], p.rsplit(".", 1)[0]), p.rsplit(".", 1)[1])
                    for p in pins]
        touches_fine = sorted({d for d, _ in des_pins if d in fine})
        pts = [pads[k] for k in des_pins if k in pads]
        span = None
        if len(pts) >= 2:
            xs, ys = [q[0] for q in pts], [q[1] for q in pts]
            span = round((max(xs) - min(xs)) + (max(ys) - min(ys)), 1)
        cls = cls_of.get(name, "default")
        rows.append({"net": name, "class": cls, "width_mil": width_of.get(name),
                     "pins": len(pins), "blocks": blocks, "fine_pitch": touches_fine,
                     "span_mm": span, "pin_list": [f"{d}.{n}" for d, n in des_pins]})

    # bus derivation.  (a) a class named like a bus is one bus, whole;  (b) otherwise
    # nets of the default class that connect the same block pair, >= 2 of them, with a
    # clock or two data lines by name, form a bus.
    bus_of, clocked_bus = {}, set()
    by_class = {}
    for r in rows:
        if BUS_CLASS_RE.match(r["class"]) and r["net"] not in plane_nets and r["net"] not in hand:
            by_class.setdefault(r["class"], []).append(r)
    for cname, members in by_class.items():
        for m in members:
            bus_of[m["net"]] = cname
        if any(CLOCK_RE.search(m["net"]) for m in members):
            clocked_bus.add(cname)
    by_pair = {}
    for r in rows:
        if r["class"] == "default":
            by_pair.setdefault(tuple(r["blocks"]), []).append(r)
    for key, members in by_pair.items():
        if len(members) < 2:
            continue
        names = [m["net"] for m in members]
        if any(CLOCK_RE.search(n) for n in names) or sum(bool(DATA_RE.search(n)) for n in names) >= 2:
            label = "/".join(k for k in key if k != "?")
            for m in members:
                bus_of[m["net"]] = label
            if any(CLOCK_RE.search(n) for n in names):
                clocked_bus.add(label)
    # a bus is fine-pitch if ANY member touches a finest-pitch part: the whole bus owns
    # that escape, not just the net that lands on the pin
    fine_bus = {bus_of[r["net"]] for r in rows if r["net"] in bus_of and r["fine_pitch"]}

    for r in rows:
        n, c = r["net"], r["class"]
        kind, method, verify, why = "", "", "", ""
        if n in plane_nets:
            tier, kind, method = 0, "plane", "pour (stage F) + a via at every plane pad"
            verify, why = "fillcheck / orphan-island audit", why_of.get(n, "")
        elif n in hand:
            tier = 1
            for k, test in SHAPE_KINDS:
                if test(n, c):
                    kind = k
                    break
            method = ("polygon (coppergen), terminals declared" if n in POLY_NETS
                      else "hand-route + LOCK")
            verify = ("xtalcheck" if kind == "crystal" else
                      "routecheck + plancheck")
            why = hand[n]
        elif n in bus_of and bus_of[n] in fine_bus and c != "default":
            tier, kind = 2, bus_of[n]
            r["_clocked"] = bus_of[n] in clocked_bus
            method = "hand, or one router pass on this bus alone; its escapes first"
            verify, why = "DRC + return-path walk", why_of.get(n, "")
        elif c.startswith("pwr") or c in ("rail",):
            tier, kind = 3, c
            method = "router pass, this class alone (Selected Nets), widest class first"
            verify, why = "DRC + width readback", why_of.get(n, "")
        elif n in bus_of:
            tier, kind = 4, bus_of[n]
            r["_clocked"] = bus_of[n] in clocked_bus
            method = "router pass, one bus at a time" + (" (clocked)" if r["_clocked"] else "")
            verify, why = "DRC", why_of.get(n, "")
        elif c not in ("default",):
            tier, kind = 4, c
            method = "router pass, this class alone"
            verify, why = "DRC", why_of.get(n, "")
        elif r["pins"] <= 1:
            tier, kind, method = 6, "dead", "leave visibly unrouted"
        else:
            tier, kind, method = 5, "control", "router pass, everything left (Selected Nets)"
            verify = "DRC"
        ov = overrides.get(n)
        if ov:
            tier = int(ov.get("tier", tier))
            why = ov.get("why", why) + " [route_priority override]"
        r.update({"tier": tier, "tier_name": TIER_NAMES[tier], "kind": kind,
                  "method": method, "verify": verify, "why": why})

    # sort: tier, then within tier by kind order (tier 1), class width desc (tier 3),
    # bus label then clock-first (tier 2/4), then span desc
    kind_rank = {k: i for i, (k, _) in enumerate(SHAPE_KINDS)}
    fine_kinds = {r["kind"] for r in rows if r["fine_pitch"]}

    def key(r):
        t = r["tier"]
        if t == 1:
            return (t, kind_rank.get(r["kind"], 99), r["net"])
        if t == 3:
            return (t, -(r["width_mil"] or 0), r["net"])
        if t == 2:
            # clocked bus first (the flash before the USB pair), clock line first inside it
            return (t, 0 if r.get("_clocked") else 1, r["kind"], 0 if CLOCK_RE.search(r["net"]) else 1, r["net"])
        if t == 4:
            rank = next(i for i, (_, test) in enumerate(TIER4_RANK) if test(r))
            # inside a rank: buses that touch a finest-pitch part first (they still
            # spend its ring), then by bus label, clock line first, longest first
            fine_first = 0 if r["kind"] in fine_kinds else 1
            return (t, rank, fine_first, r["kind"], 0 if CLOCK_RE.search(r["net"]) else 1, -(r["span_mm"] or 0), r["net"])
        return (t, -(r["span_mm"] or 0), r["net"])
    rows.sort(key=key)
    for r in rows:
        r.pop("_clocked", None)
    finest = sorted(fine, key=lambda d: pitch[d])
    return rows, {"finest_pitch_parts": [(d, round(pitch[d], 3)) for d in finest],
                  "hand_route_first": sorted(hand), "plane": sorted(plane_nets)}


def render_md(board, rows, meta, stamp):
    out = [f"# {board} -- routing order (generated {stamp} by routeorder.py; do not hand-edit, edit netclasses.json `route_priority`)", ""]
    out.append("Most critical first. One router pass per tier, `Routing Nets = Selected Nets`, every "
               "earlier tier's copper kept; tier 0 is poured at stage F, tier 1 is drawn by hand "
               "and locked before any router runs. Finest-pitch parts: " +
               ", ".join(f"{d} ({p} mm)" for d, p in meta["finest_pitch_parts"]) + ".")
    cur = None
    for r in rows:
        if r["tier"] != cur:
            cur = r["tier"]
            n = sum(1 for x in rows if x["tier"] == cur)
            out += ["", f"## Tier {cur} -- {TIER_NAMES[cur]} ({n} net{'s' if n != 1 else ''})", "",
                    "| # | net | class / width | pins | span mm | kind | method | verify | why |",
                    "|---|---|---|---|---|---|---|---|---|"]
        idx = rows.index(r) + 1
        w = f"{r['class']} / {r['width_mil']} mil" if r["width_mil"] else r["class"]
        fp = (" **[" + ",".join(r["fine_pitch"]) + "]**") if r["fine_pitch"] else ""
        out.append(f"| {idx} | `{r['net']}`{fp} | {w} | {r['pins']} | {r['span_mm'] or ''} | "
                   f"{r['kind']} | {r['method']} | {r['verify']} | {(r['why'] or '')[:160].replace('|', '/')} |")
    out += ["", "Legend: **[U1]** = the net touches a finest-pitch part and consumes its escape ring."]
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--snapshot", help="placement snapshot (default boards/<b>/<b>.snapshot.json)")
    ap.add_argument("--write", action="store_true", help="write boards/<b>/routing-order.{json,md}")
    ap.add_argument("--check", action="store_true",
                    help="stage E gate: the written ladder exists, is newer than its sources and names every net")
    ap.add_argument("--tier", type=int, help="print only this tier (net names, one per line)")
    a = ap.parse_args(argv)
    nc, plan, ann, snap = read_inputs(a.board, a.snapshot)
    rows, meta = classify(nc, plan, ann, snap)
    bd = board_dir(a.board)
    jp, mp = os.path.join(bd, "routing-order.json"), os.path.join(bd, "routing-order.md")

    if a.check:
        if not os.path.exists(jp):
            print(f"routeorder: FAIL -- {jp} missing; run routeorder.py --board {a.board} --write")
            return 1
        srcs = [os.path.join(bd, "netclasses.json"), os.path.join(bd, "plan.json")]
        stale = [s for s in srcs if os.path.exists(s) and os.path.getmtime(s) > os.path.getmtime(jp)]
        written = load_json(jp)
        have = {r["net"] for r in written.get("nets", [])}
        want = {r["net"] for r in rows}
        miss, extra = sorted(want - have), sorted(have - want)
        if stale or miss or extra:
            print("routeorder: FAIL -- ladder is stale" + (f" (newer: {', '.join(os.path.basename(s) for s in stale)})" if stale else "")
                  + (f"; missing {miss}" if miss else "") + (f"; extra {extra}" if extra else "")
                  + f"; run routeorder.py --board {a.board} --write")
            return 1
        tiers = {}
        for r in written["nets"]:
            tiers[r["tier"]] = tiers.get(r["tier"], 0) + 1
        print("routeorder: ok -- " + ", ".join(f"tier {t} {TIER_NAMES[t]}: {n}" for t, n in sorted(tiers.items()))
              + f" ({len(written['nets'])} nets, written {written['generated']})")
        return 0

    if a.tier is not None:
        for r in rows:
            if r["tier"] == a.tier:
                print(r["net"])
        return 0

    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    cur = None
    for i, r in enumerate(rows, 1):
        if r["tier"] != cur:
            cur = r["tier"]
            print(f"\n== tier {cur} {TIER_NAMES[cur]}")
        fp = f" [{','.join(r['fine_pitch'])}]" if r["fine_pitch"] else ""
        print(f"  {i:3} {r['net']:16} {r['class']:13} {str(r['width_mil'] or '-'):>4} mil  "
              f"{r['pins']:3} pins  span {str(r['span_mm'] or '-'):>6}  {r['kind']:18} {r['method']}{fp}")
    print(f"\n{len(rows)} nets; finest pitch: " + ", ".join(f"{d} {p} mm" for d, p in meta["finest_pitch_parts"]))
    if a.write:
        with open(jp, "w", encoding="utf-8") as f:
            json.dump({"board": a.board, "generated": stamp, "tiers": TIER_NAMES,
                       "finest_pitch_parts": meta["finest_pitch_parts"], "nets": rows}, f, indent=1)
        with open(mp, "w", encoding="utf-8") as f:
            f.write(render_md(a.board, rows, meta, stamp))
        print(f"wrote {jp}\n      {mp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
