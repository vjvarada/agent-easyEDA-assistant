#!/usr/bin/env python3
"""ringdesign_k.py -- where a fine-pitch IC's satellites go: the DATASHEET distance per pin
FUNCTION, with the fan-out room of the pins they shadow priced, not bulldozed.

Used by `anchorplace_k --master`. It is a library, not a command: `design_ring()` takes the
anchor's pose and geometry plus callbacks for "what box does this part have here" and "is that
legal", and returns a pose per satellite with a report.

THE RULE IT EXISTS FOR. The per-part layout rules in `knowledge/component-layout-rules.json` are
error-severity and measured PAD CENTRE TO PAD CENTRE (that is what `dsrules.py` compares): on the
RP2350, DVDD-NEAR 2.0 mm, VREGVIN-CIN 2.0, ADCAVDD 2.0, USBOTP 2.0, DVDD-FAR 3.0. A blanket
fan-out corridor round the package -- every satellite pushed out until a two-row dog-bone ring
fits -- puts those caps at 3.5 mm and fails every one of them to buy routing convenience. A
domain rule beats a placement metric: the cap goes where its datasheet says, and the escape of
the pins it stands in front of jogs round it (fanout_k turns a stub up to 45 degrees and can push
its via further out). What each satellite shadows is measured and REPORTED per side, so the cost
of that choice is visible instead of hidden.

The distances themselves are DATA, in `boards/<b>/block-templates.json` under `rules.ring`:

    "ring": {"default": {"target": 2.0, "max": 2.5},
             "by_function": {"DVDD": {"target": 2.0, "max": 2.0, "rule": "RP2350-DVDD-NEAR"}, ...}}

keyed by the pin NAME the schematic symbol carries (a pin role is not its net), with `_far` /
`_near` suffixes selected by which of a function's pins is furthest from a named reference pin.
"""
from __future__ import annotations

import math

STEP_LAT = 0.1        # mm, lateral search step along the package edge
STEP_RAD = 0.1        # mm, radial search step
LAT_REACH = 2.0       # mm, how far along the edge a satellite may slide off its own pin
ESCAPE_MM = 2.8       # mm of clear run a dog-bone escape wants from the pad's outer edge
W_SHADOW = 8.0        # cost of standing in front of one escaping pin
W_SHADOW_CRIT = 60.0  # ... and of standing in front of a CRITICAL one. A tie between "shadow the
                      # crystal's XIN lane" and "slide 2 mm along the edge" was going to the slide
                      # being cheap, and xtalcheck then found no single-layer path from the XIN pin
                      # to the crystal at all: some lanes are worth any amount of lateral slide.
W_OVER = 2.5          # cost per mm beyond the datasheet target
W_LAT = 0.6           # cost per mm slid along the edge
W_TURN = 0.4          # cost of turning the part tangential instead of radial


def pad_local(entry, n):
    for p in entry.get("pads", []):
        if str(p["n"]) == str(n):
            return p
    return None


def side_of(lx, ly):
    if abs(lx) >= abs(ly):
        return "E" if lx > 0 else "W"
    return "S" if ly > 0 else "N"


def targets_for(rules: dict, pin_fn: dict, serves: dict, far_of: dict | None = None) -> dict:
    """{des: (target_mm, max_mm, rule_id)} from the `ring` rules, by the pin's FUNCTION."""
    byfn = (rules or {}).get("by_function") or {}
    dflt = (rules or {}).get("default") or {"target": 2.0, "max": 2.5}
    out = {}
    for des, pin in serves.items():
        fn = pin_fn.get(str(pin), "")
        key = None
        if far_of and des in far_of:
            key = f"{fn}{far_of[des]}"
        spec = byfn.get(key) if key else None
        spec = spec or byfn.get(fn) or dflt
        out[des] = (float(spec.get("target", 2.0)), float(spec.get("max", spec.get("target", 2.0) + 0.5)),
                    str(spec.get("rule", "default")))
    return out


def escape_boxes(entry, anchor_at, anchor_rot, rot_pt, exits: set, clearance: float) -> dict:
    """{pin: world rect} -- the clear run a dog-bone escape wants, per pin that must leave."""
    out = {}
    for p in entry.get("pads", []):
        n = str(p["n"])
        if n not in exits or p.get("kind", "smd") != "smd":
            continue
        lx, ly = p["at_mm"]
        w = float(p.get("w_mm", 0.875)); h = float(p.get("h_mm", 0.2))
        sd = side_of(lx, ly)
        if sd in ("E", "W"):
            tipx = (abs(lx) + w / 2)
            x0, x1 = tipx, tipx + ESCAPE_MM
            y0, y1 = ly - h / 2 - clearance, ly + h / 2 + clearance
            if sd == "W":
                x0, x1 = -x1, -x0
        else:
            tipy = (abs(ly) + w / 2)
            y0, y1 = tipy, tipy + ESCAPE_MM
            x0, x1 = lx - h / 2 - clearance, lx + h / 2 + clearance
            if sd == "N":
                y0, y1 = -y1, -y0
        pts = [rot_pt(x0, y0, anchor_rot), rot_pt(x0, y1, anchor_rot),
               rot_pt(x1, y0, anchor_rot), rot_pt(x1, y1, anchor_rot)]
        out[n] = [anchor_at[0] + min(q[0] for q in pts), anchor_at[1] + min(q[1] for q in pts),
                  anchor_at[0] + max(q[0] for q in pts), anchor_at[1] + max(q[1] for q in pts)]
    return out


def _overlap(a, b):
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


def design_ring(*, anchor, anchor_at, anchor_rot, entry, pads_world, sat_pads, box_of, legal,
                serves, targets, exits, clearance, rot_pt, report, commit=None, critical=()):
    """Pose every satellite that serves `anchor`, tightest datasheet rule first.

    `pads_world`  {pin: (x, y)} of the anchor's pads, already in board coordinates
    `sat_pads`    des -> [(x, y), ...] pad centres in the part's OWN frame at rot 0, ONLY the pads
                  on the pin's own net: a decap's GND pad can be the nearer one, which both flatters
                  the datasheet distance and hides the part being turned back to front
    `box_of`      (des, (x, y), rot) -> courtyard box in board coordinates
    `legal`       (des, box) -> bool, courtyards and keep-outs the caller owns
    `commit`      (des, (x, y), rot) -> None, called as each satellite is fixed -- WITHOUT it the
                  caller's `legal` never learns about the satellites already posed and the ring
                  lays every part over its neighbours (seven overlapping caps, 2026-09-15)
    Returns {des: (x, y, rot)}; `report` collects one line per satellite.
    """
    esc = escape_boxes(entry, anchor_at, anchor_rot, rot_pt, set(str(e) for e in exits), clearance)
    poses, shadows = {}, {}
    order = sorted(serves, key=lambda d: (targets.get(d, (2.0, 2.5, ""))[1], targets.get(d, (2.0, 2.5, ""))[0]))
    for des in order:
        pin = str(serves[des])
        if pin not in pads_world:
            continue
        px, py = pads_world[pin]
        lp = pad_local(entry, pin)
        if lp is None:
            continue
        sd = side_of(*lp["at_mm"])
        nl = {"E": (1.0, 0.0), "W": (-1.0, 0.0), "S": (0.0, 1.0), "N": (0.0, -1.0)}[sd]
        nx, ny = rot_pt(nl[0], nl[1], anchor_rot)
        tx, ty = -ny, nx
        tgt, mx, rule = targets.get(des, (2.0, 2.5, "default"))
        best = None
        for rot_off in (0.0, 180.0, 90.0, 270.0):
            rot = (anchor_rot + (0.0 if nx else 90.0) + rot_off) % 360
            for i in range(0, int((mx - tgt) / STEP_RAD) + 6):
                d = tgt + i * STEP_RAD
                for k in range(0, int(LAT_REACH / STEP_LAT) + 1):
                    for sgn in ((1,) if k == 0 else (1, -1)):
                        lat = sgn * k * STEP_LAT
                        # put the part so its NEAREST pad sits d from the anchor pad, then measure
                        cx = px + nx * (d + 0.6) + tx * lat
                        cy = py + ny * (d + 0.6) + ty * lat
                        for _ in range(14):        # walk in until the measured pad gap is d
                            meas = _nearest_pad(sat_pads, des, (cx, cy), rot, rot_pt, (px, py))
                            if meas is None:
                                break
                            err = meas - d
                            if abs(err) <= 0.02:
                                break
                            cx -= nx * err * 0.9
                            cy -= ny * err * 0.9
                        meas = _nearest_pad(sat_pads, des, (cx, cy), rot, rot_pt, (px, py))
                        if meas is None or meas > mx + 0.02:
                            continue
                        bx = box_of(des, (cx, cy), rot)
                        if not legal(des, bx):
                            continue
                        sh = [q for q, r in esc.items() if q != pin and _overlap(bx, r)]
                        crit = [q for q in sh if q in critical]
                        cost = (W_SHADOW * (len(sh) - len(crit)) + W_SHADOW_CRIT * len(crit)
                                + W_OVER * max(0.0, meas - tgt)
                                + W_LAT * abs(lat) + (W_TURN if rot_off in (90.0, 270.0) else 0.0))
                        if best is None or cost < best[0]:
                            best = (cost, cx, cy, rot, meas, sh, sd)
                if best is not None and best[0] < 0.05:
                    break
        if best is None:
            report.append(f"    {des:<5} serves {anchor}.{pin:<3} {rule:<22} NO LEGAL POSE within {mx:.1f} mm")
            continue
        _c, cx, cy, rot, meas, sh, sd = best
        poses[des] = (cx, cy, rot)
        if commit:
            commit(des, (cx, cy), rot)
        if sh:
            shadows.setdefault(sd, []).extend(sh)
        crit = [q for q in sh if q in critical]
        report.append(f"    {des:<5} serves {anchor}.{pin:<3} {rule:<22} {meas:.2f} mm pad-to-pad (max {mx:.1f}), "
                      f"side {sd}" + (f", in front of pin(s) {','.join(sorted(sh, key=int))}" if sh else "")
                      + (f"  CRITICAL LANE {','.join(sorted(crit, key=int))}" if crit else ""))
    return poses, shadows


def _nearest_pad(sat_pads, des, at, rot, rot_pt, target):
    pts = sat_pads.get(des) or []
    best = None
    for lx, ly in pts:
        rx, ry = rot_pt(lx, ly, rot)
        d = math.hypot(at[0] + rx - target[0], at[1] + ry - target[1])
        if best is None or d < best:
            best = d
    return best
