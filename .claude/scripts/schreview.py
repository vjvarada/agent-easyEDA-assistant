#!/usr/bin/env python3
"""schreview.py -- per-SUBSYSTEM schematic review: crop, rasterise, score.

The offline gates we already had (schplan / schpreview's overlap lint /
schcheck) answer "is this drawing legal?" -- no shorts, no overlaps, no
unnamed nets. They are all silent about "is this drawing GOOD?", which is a
different question and the one a human asks first. The N600 reverse-polarity
block passed every gate while being drawn as four MOSFETs in a horizontal
strip with twelve markers and no visible current path.

So this adds the missing layer, in three parts:

1. **CROP** the sheet to one block frame (the IR carries an exact bbox per
   block) and **RASTERISE** it, so the block can actually be LOOKED at
   instead of inferred from coordinates. Same principle as the
   datasheet-layout skill: you cannot review a picture by reading numbers
   about it.
2. **SCORE** it against explicit, measurable drafting rules (below). Every
   finding names the offending objects and the solver knob that fixes it, so
   a review turns into a work list rather than an impression.
3. **PUBLISH** a contact sheet the preview server serves, so all N blocks are
   comparable side by side and re-running the tool updates every open tab.

The rules are the conventions the sources agree on -- Lathrop's guide, the
Bucknell/IEEE-315 house style, and the pattern-placement stage of the Weave
netlist->schematic paper -- restricted to the ones that are decidable from
geometry we already solve. A rule that needs taste is a comment, not a check.

    python .claude/scripts/schreview.py n600-fan-controller
    python .claude/scripts/schreview.py n600-fan-controller --only "reverse"
    python .claude/scripts/schreview.py n600-fan-controller --no-png   # fast

Output: .tmp/schreview/<board>/{index.html,report.json,blocks/*.png,*.svg}
Served at http://localhost:3737/review?board=<board>
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import schgen                                            # noqa: E402
import schlayout                                         # noqa: E402
import schpreview                                        # noqa: E402

REPO = HERE.parent.parent
OUT = REPO / ".tmp" / "schreview"

# --- rule thresholds (tuned against the N600 + Stratos-2 sheets) ------------
PANCAKE = 4.5        # block aspect ratio beyond which a block reads as a strip
MARKER_RATIO = 1.6   # markers per part above which the block is marker soup
DUP_MARKER = 2       # same net named more than this many times in one block
NEAR = 1.0           # coordinate equality tolerance (grid is 5)

SEV = {"error": 0, "warn": 1, "info": 2}


def _find(sev, rule, msg, fix=""):
    return {"sev": sev, "rule": rule, "msg": msg, "fix": fix}


# ---------------------------------------------------------------- rules ----
def rule_rail_direction(ctx):
    """Positive rails point UP, grounds point DOWN.

    The most universally agreed convention in every source, and the one that
    lets a reader find the supply without tracing. A power flag drawn
    downward in a field of ground symbols reads as a ground at a glance.
    """
    out = []
    for m in ctx["markers"]:
        net = m["net"]
        if m["kind"] != "flag":
            continue
        if not m.get("pid"):
            # A BUSSED rail's flag sits on a spur, so it has no owning pin.
            # Judge it against the net's own pin cloud instead -- skipping
            # these hid an entire decoupling bank drawn upside down (ground
            # bar on top, supply bar underneath).
            pts = ctx["net_pts"].get(net) or []
            if not pts:
                continue
            mid = sum(c[1] for c in pts) / len(pts)
            got = 1 if m["y"] > mid else -1
            want = -1 if schlayout.net_is_gnd(net, ctx["flag_nets"]) else 1
            if got != want:
                word = "ground" if want < 0 else "rail"
                out.append(_find(
                    "warn", "RAIL-DIRECTION",
                    f"{net} is a {word} but its bus bar runs "
                    f"{'above' if got > 0 else 'below'} the parts it feeds",
                    "orient the parts so supplies sit above, grounds below"))
            continue
        # Direction from GEOMETRY (marker y vs its pin y), not from the
        # marker's `rot`. Flags use a different rotation convention than
        # pins -- 180 means "points down", so reading rot as a pin direction
        # gave a zero vertical component and this rule silently passed on
        # every downward rail on the sheet.
        # A 2-pin part strung between TWO supplies (a charge-pump flying cap
        # across VBB/VCP) has no "up" the convention can name, so neither end
        # can be wrong. Mirrors the same exemption in schlayout._rail_orient;
        # without it the rule demands a fix that does not exist.
        peers = [n for n in (ctx["pin_nets"].get(m["pid"]) or {}).values()]
        if (len(peers) == 2 and all(n in ctx["flag_nets"] for n in peers)
                and not any(schlayout.net_is_gnd(n, ctx["flag_nets"])
                            for n in peers)):
            continue
        pin = ctx["pin_of"].get(id(m))
        if pin is None or abs(m["y"] - pin[1]) < NEAR:
            continue
        got = 1 if m["y"] > pin[1] else -1
        want = -1 if schlayout.net_is_gnd(net, ctx["flag_nets"]) else 1
        if got != want:
            word = "ground" if want < 0 else "rail"
            # An IC's pin exits where the vendor drew it: a ground pad on top
            # of a 29-pin symbol cannot be moved below without rotating the
            # whole IC. Report it, but not as something to go fix.
            fixable = len(ctx["pin_nets"].get(m["pid"]) or {}) <= 2
            # ...and when the solver turned this part to face a net partner,
            # the convention was TRADED, not missed (schlayout W_PARTNER >
            # W_RAIL). Scoring a deliberate trade as a defect is how a
            # warning becomes permanent noise on work that is right.
            if ctx["orient_partner"].get(m["pid"]):
                out.append(_find(
                    "info", "RAIL-DIRECTION",
                    f"{net} on {m['pid']} points "
                    f"{'up' if got > 0 else 'down'} against convention",
                    "traded deliberately so its signal pin faces its "
                    "partner and the wire runs straight"))
                continue
            out.append(_find(
                "warn" if fixable else "info", "RAIL-DIRECTION",
                f"{net} is a {word} on {m['pid']} but its symbol sits "
                f"{'above' if got > 0 else 'below'} the pin",
                "orient the part so rails escape upward, grounds downward"
                if fixable else "forced by the symbol's pin direction"))
    return out


def _names_per_group(net, markers, ctx):
    """Most names attached to any one connected wired group of `net` in this
    block. Groups = union of the net's segments that touch (an endpoint of one
    lying on the other); a marker belongs to the group whose wire it sits on."""
    segs = [s for w in ctx["wires"] if w["net"] == net for s in schgen._segs_of(w["line"])]
    if not segs:
        return len(markers)

    def on(px, py, s):
        x0, y0, x1, y1 = s
        return (min(x0, x1) - NEAR <= px <= max(x0, x1) + NEAR
                and min(y0, y1) - NEAR <= py <= max(y0, y1) + NEAR)
    parent = list(range(len(segs)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i, a in enumerate(segs):
        for j in range(i + 1, len(segs)):
            b = segs[j]
            if (on(a[0], a[1], b) or on(a[2], a[3], b)
                    or on(b[0], b[1], a) or on(b[2], b[3], a)):
                parent[find(i)] = find(j)
    count: dict = {}
    for m in markers:
        hit = next((find(i) for i, s in enumerate(segs) if on(m["x"], m["y"], s)), None)
        key = hit if hit is not None else ("free", id(m))
        count[key] = count.get(key, 0) + 1
    return max(count.values(), default=0)


def rule_duplicate_markers(ctx):
    """One net, one name inside a block.

    Repeating a rail symbol per pin is what turns a 4-device block into a
    12-marker block. The solver already collapses a multi-pin net on ONE
    part side into a collector rail; it does not collapse the same net
    across SEPARATE parts, which is exactly the parallel-device case.
    """
    out = []
    for net, ms in ctx["by_net"].items():
        # A net that is DRAWN as a wire in this block needs exactly one name;
        # a second is redundant text on a connection the reader can already
        # see. The >2 threshold missed this: VBAT_RAW came out wired AND
        # flagged at both ends, the two labels overlapping, and neither this
        # rule nor schcheck's MARKER-CLASH (which only compared DIFFERENT
        # nets) said a word.
        # Scope: a net ENTIRELY INSIDE this block. A distributed rail is
        # drawn with a symbol per collector rail on purpose, and a net that
        # leaves the block needs a name at each departure -- neither is a
        # defect. Without this scope the rule fired 44 times on Stratos-2,
        # a sheet that is correct, which is precisely the failure recorded
        # in observation 32 and which I had just repeated.
        # Exclude DISTRIBUTED rails only, not every rail. Excluding all of
        # them also excluded VBAT_RAW -- a local two-pin power link, and the
        # exact net this rule was written for. A guard that cannot fire on
        # its own motivating case is decoration.
        local = net not in ctx["crossing"] and net not in ctx["distributed"]
        if local and net in ctx["wired"] and len(ms) > 1:
            # Count names per CONNECTED wired group, not per net (2026-11-29):
            # schgen now wires each CLUSTER of a net (pins within 57 mm, the
            # Raspberry Pi CM5 IO Board p99 run) and names each cluster once,
            # letting the names carry the link between clusters. One name per
            # cluster is the intended drawing; two names on ONE connected
            # group is still the defect this rule was written for.
            worst = _names_per_group(net, ms, ctx)
            if worst > 1:
                out.append(_find(
                    "warn", "WIRED-NET-DOUBLE-NAMED",
                    f"{net}: one wired group carries {worst} names",
                    "one marker per wired group -- see the junction spur"))
            continue
        if len(ms) <= DUP_MARKER:
            continue
        # Only a defect when a BAR is geometrically possible. Decouplers
        # flanking an IC in two side columns cannot share one; a bar through
        # them would run through their bodies, so a symbol each is the
        # correct drawing and demanding otherwise is demanding a wrong fix.
        # This is the same collinearity test the solver gates bussing on.
        pts = ctx["net_pts"].get(net) or []
        if len(pts) < 2:
            continue
        xs = {round(c[0], 1) for c in pts}
        ys = {round(c[1], 1) for c in pts}
        if len(xs) > 1 and len(ys) > 1:
            continue
        out.append(_find(
            "warn", "DUPLICATE-MARKER",
            f"{net} is named {len(ms)}x in this block and its pins are "
            f"collinear", "set the block's `rail_bus` -- one bar, one symbol"))
    return out


def rule_parallel_devices(ctx):
    """Parallel MULTI-TERMINAL devices stack ACROSS the flow, not along it.

    Two parts are electrically parallel when their pin->net maps are equal
    up to pin identity. Drawn side by side along the current path they read
    as a series chain -- the reader has to check the net names to discover
    they are one switch. Stacked perpendicular they share both terminal
    rails and the block collapses to its true schematic shape.

    Restricted to parts with >=3 pins, deliberately. A row of parallel
    2-pin parts between a rail above and a ground below is the CONVENTIONAL
    drawing of a decoupling bank -- flagging that would be flagging correct
    work, and a checker that fires on correct work gets ignored. A 3-pin
    device has a control terminal that must escape somewhere, and that is
    what a row of them makes impossible.
    """
    out, seen = [], set()
    groups: dict = {}
    for p in ctx["parts"]:
        if len(ctx["pin_nets"].get(p["id"]) or {}) < 3:
            continue
        key = (p["lcsc"], tuple(sorted((ctx["pin_nets"].get(p["id"]) or {})
                                       .values())))
        groups.setdefault(key, []).append(p)
    for key, ps in groups.items():
        if len(ps) < 2 or key in seen:
            continue
        seen.add(key)
        ids = [p["id"] for p in ps]
        xs = {round(p["x"], 1) for p in ps}
        ys = {round(p["y"], 1) for p in ps}
        # stacked = they share one axis; strung out = they share neither
        if len(xs) > 1 and len(ys) > 1:
            out.append(_find("warn", "PARALLEL-SCATTERED",
                             f"{'/'.join(ids)} are electrically parallel but "
                             f"share no axis", "template `series-pass`"))
        elif len(ys) > 1 and len(xs) == 1:
            pass                                    # stacked vertically: good
        elif len(xs) > 1 and len(ys) == 1:
            out.append(_find(
                "warn", "PARALLEL-INLINE",
                f"{'/'.join(ids)} are electrically parallel but drawn in a "
                f"row, so they read as a series chain",
                "template `series-pass` stacks parallel copies across flow"))
    return out


def rule_series_path(ctx):
    """The block's through-path must be visible and must run left to right.

    A power block exists to get energy from its input net to its output net.
    If those two nets are not separated along x, the reader cannot see the
    path at all -- which is the difference between a schematic and a parts
    list. Input/output are inferred from block order in the plan: a net
    shared with an EARLIER block is an input, with a LATER block an output.
    """
    out = []
    ins, outs = ctx["in_nets"], ctx["out_nets"]
    # A net that is BOTH (a phase node feeding the IC and the connector) has
    # no direction, and a block whose in/out sets overlap has no through-path
    # to check. Judging those produced a warning on all three half-bridges,
    # which are drawn correctly.
    if not ins or not outs or (ins & outs):
        return out

    def span(nets):
        xs = [pt[0] for n in nets for pt in ctx["net_pts"].get(n, [])]
        return (min(xs), max(xs)) if xs else None

    a, b = span(ins), span(outs)
    if not a or not b:
        return out
    if a[0] > b[1] + NEAR:
        out.append(_find("warn", "FLOW-REVERSED",
                         f"input {sorted(ins)} sits right of output "
                         f"{sorted(outs)}", "reverse the row order"))
    elif not (b[0] > a[1] - NEAR):
        out.append(_find("info", "FLOW-MIXED",
                         f"input {sorted(ins)} and output {sorted(outs)} "
                         f"overlap in x -- through-path is not visible",
                         "template `series-pass`"))
    return out


def rule_shape(ctx):
    """A block that is 5x wider than tall reads as a strip, not a circuit."""
    x0, y0, x1, y1 = ctx["bbox"]
    w, h = max(1.0, x1 - x0), max(1.0, y1 - y0)
    ar = max(w / h, h / w)
    if ar > PANCAKE:
        return [_find("info", "PANCAKE",
                      f"block is {w:.0f}x{h:.0f} (aspect {ar:.1f}:1)",
                      "wrap the row, or stack parallel devices")]
    return []


def rule_local_net_unwired(ctx):
    """A net wholly INSIDE one block should be a wire, not a pair of names.

    First cut of this rule counted markers per PART, which fired on every
    correct block on the sheet -- a 29-pin IC legitimately needs 28 names, a
    4-pin connector needs 4. Marker count is not the defect; an unwired
    LOCAL net is. If every pin of a net sits in this block, the reader
    should see a line, because nothing outside can explain the connection.

    Nets that leave the block are exempt: those need a name by definition.
    Rails are exempt: a rail is drawn as a symbol on purpose (standing rule
    1) and a block-local ground is still drawn as a ground symbol.
    """
    out = []
    local = set(ctx["net_pts"]) - ctx["in_nets"] - ctx["out_nets"]
    for net in sorted(local):
        if net in ctx["flag_nets"] or net in ctx["crossing"]:
            continue
        if len(ctx["net_pts"][net]) < 2:
            continue
        if net not in ctx["wired"]:
            out.append(_find(
                "warn", "LOCAL-NET-UNWIRED",
                f"{net} lives entirely in this block "
                f"({len(ctx['net_pts'][net])} pins) but is only named, "
                f"not drawn", "wire the group; see _wire_group_ok"))
    return out


def rule_caption_node(ctx):
    """A node that took a text caption had no clear spur -- a layout defect.

    schgen warns about this globally; attributing it to a block makes it
    actionable.
    """
    # A name placed ON the wire by `net_names: "on-wire"` is the drawing style,
    # not a failure: 36 % of professional short nets are named that way
    # (schcorpus). Counting it here scored the compute sheet 85 -> 136 for
    # adopting the professional style (2026-11-29).
    return [_find("warn", "CAPTION-NODE",
                  f"{lb['net']} is a node but got a text caption, not a "
                  f"symbol", "open a spur lane: stack or re-orient the group")
            for lb in ctx["labels"] if not lb.get("on_wire")]


def rule_decoupler_upright(ctx):
    """A part bridging a rail and a ground STANDS UP between them.

    A decoupler on its side puts its supply pin left and its ground pin
    right, so the bank cannot share a rail above and a ground below -- it
    reads as a series chain and the two busses would have to be collinear.

    This caught a real plan bug: `"rot": 90` was applied to every 2-pin part
    on the assumption that 90 means vertical, which is only true for a
    natively HORIZONTAL symbol. C138687's symbol is natively vertical, so
    the same 90 laid all seven of its instances -- including the whole bulk
    decoupling bank -- on their sides. Rotation is relative to the symbol,
    so intent ("stand it up") cannot be expressed as a fixed angle.
    """
    out = []
    for p in ctx["parts"]:
        nets = ctx["pin_nets"].get(p["id"]) or {}
        if len(nets) != 2:
            continue
        vals = list(nets.values())
        fl = ctx["flag_nets"]
        gnd = [n for n in vals if schlayout.net_is_gnd(n, fl)]
        rail = [n for n in vals if n in fl and n not in gnd]
        if not (gnd and rail):
            continue
        pins = (ctx["placed"].get(p["id"]) or {}).get("pins") or {}
        cs = list(pins.values())
        if len(cs) != 2:
            continue
        # A CONNECTOR's two pins exit the SAME way (both leftward on a 2-pin
        # header); a passive's exit opposite ways. Standing a connector up is
        # meaningless, and the rule flagged J1 -- the board's power inlet --
        # as a decoupler on its side.
        if len(cs[0]) > 2 and len(cs[1]) > 2 and cs[0][2] == cs[1][2]:
            continue
        if abs(cs[0][0] - cs[1][0]) > abs(cs[0][1] - cs[1][1]):
            out.append(_find(
                "warn", "DECOUPLER-ON-ITS-SIDE",
                f"{p['id']} bridges {rail[0]} and {gnd[0]} but its pins are "
                f"horizontal", "drop the `rot` -- this symbol is natively "
                               "vertical; 90 lays it down"))
    return out


def rule_wire_through_body(ctx):
    """No wire may cross a symbol's BODY.

    A line running under a part reads as connecting to it, and on a dense
    sheet it is indistinguishable from a pin stub. schlint has this check
    (`--geom`) but only against the LIVE sheet, which is far too late: by
    then the wipe has happened. The router costs body entry (`BOX 300`) as a
    SOFT penalty, so it will still route through a body when nothing cheaper
    exists -- which became common the moment rails started bussing across a
    block, because a bus bar spans parts it does not belong to.

    A part's own pins are exempt: every stub legitimately starts on one.
    """
    out = []
    bodies = {}
    for p in ctx["parts"]:
        cs = list(((ctx["placed"].get(p["id"]) or {}).get("pins") or {})
                  .values())
        if not cs:
            continue
        bodies[p["id"]] = (min(c[0] for c in cs), min(c[1] for c in cs),
                           max(c[0] for c in cs), max(c[1] for c in cs))
    seen = set()
    for w in ctx["wires"]:
        for s in schgen._segs_of(w["line"]):
            for pid, bb in bodies.items():
                # skip the part this segment starts or ends on
                if any(abs(s[i] - c[0]) < NEAR and abs(s[i + 1] - c[1]) < NEAR
                       for i in (0, 2)
                       for c in (ctx["placed"][pid]["pins"] or {}).values()):
                    continue
                if not _seg_in_box(s, bb):
                    continue
                k = (w["net"], pid)
                if k in seen:
                    continue
                seen.add(k)
                out.append(_find(
                    "error", "WIRE-THROUGH-BODY",
                    f"{w['net']} runs through {pid}'s body",
                    "route around it: the body is a soft cost, not a wall"))
    return out


def _seg_in_box(s, bb, shrink=6.0):
    """Does an axis-aligned segment pass through the interior of bb?"""
    x0, y0, x1, y1 = (bb[0] + shrink, bb[1] + shrink,
                      bb[2] - shrink, bb[3] - shrink)
    if x1 <= x0 or y1 <= y0:
        return False
    ax, ay, bx, by = s
    if abs(ay - by) < NEAR:                        # horizontal
        return y0 < ay < y1 and min(ax, bx) < x1 and max(ax, bx) > x0
    if abs(ax - bx) < NEAR:                        # vertical
        return x0 < ax < x1 and min(ay, by) < y1 and max(ay, by) > y0
    return False


def _block_segs(ctx):
    """(net, x0, y0, x1, y1) for every wire segment inside this frame."""
    fb = ctx["bbox"]
    out = []
    for w in ctx["wires"]:
        for s in schgen._segs_of(w["line"]):
            if (fb[0] - 1 <= min(s[0], s[2]) and max(s[0], s[2]) <= fb[2] + 1
                    and fb[1] - 1 <= min(s[1], s[3]) and max(s[1], s[3]) <= fb[3] + 1):
                out.append((w["net"],) + tuple(s))
    return out


def rule_wire_crossings(ctx):
    """Wires of DIFFERENT nets crossing inside one block.

    A crossing is electrically safe (standing rule 8 -- never contort a layout to
    dodge one), but a block whose satellites sit far from the pins they serve
    produces DOZENS, and that is what reads as a tangle. Added 2026-11-28 after
    the stratos2-compute LM74900 block scored 6 here while the owner called it a
    mess: nothing in this file looked at the wires' own geometry.
    One finding per block: info up to 2 crossings, warn beyond.
    """
    segs = _block_segs(ctx)
    hs = [s for s in segs if abs(s[2] - s[4]) < NEAR and abs(s[1] - s[3]) >= NEAR]
    vs = [s for s in segs if abs(s[1] - s[3]) < NEAR and abs(s[2] - s[4]) >= NEAR]
    pts = set()
    for h in hs:
        y, xa, xb = h[2], min(h[1], h[3]), max(h[1], h[3])
        for v in vs:
            if v[0] == h[0]:
                continue
            x, ya, yb = v[1], min(v[2], v[4]), max(v[2], v[4])
            if xa + NEAR < x < xb - NEAR and ya + NEAR < y < yb - NEAR:
                pts.add((round(x), round(y)))
    if not pts:
        return []
    return [_find("warn" if len(pts) > 2 else "info", "WIRE-CROSSINGS",
                  f"{len(pts)} wire crossing(s) between different nets",
                  "place each satellite at the pin it serves, ordered by pin")]


def _mst_len(pts):
    """Manhattan minimum spanning tree length (Prim, O(n^2))."""
    if len(pts) < 2:
        return 0.0
    inn, total = [pts[0]], 0.0
    rest = list(pts[1:])
    while rest:
        d, j = min((abs(a[0] - b[0]) + abs(a[1] - b[1]), j)
                   for j, b in enumerate(rest) for a in inn)
        total += d
        inn.append(rest.pop(j))
    return total


def rule_wire_detour(ctx):
    """A net drawn much LONGER than the shortest way to join its pins.

    Ratio of drawn wire length (inside this frame) to the Manhattan MST of the
    net's pins in this block. A ratio near 1 is a direct connection; a net that
    wraps round a column of other parts to reach its pin is 3-5x. Rails and nets
    that leave the block are skipped (their wire runs to a marker by design).
    """
    lens: dict = {}
    for s in _block_segs(ctx):
        lens[s[0]] = lens.get(s[0], 0.0) + abs(s[1] - s[3]) + abs(s[2] - s[4])
    out, worst = [], []
    for net, L in lens.items():
        if net in ctx["flag_nets"] or net in ctx["crossing"]:
            continue
        pts = [tuple(c[:2]) for c in ctx["net_pts"].get(net, [])]
        m = _mst_len(pts)
        if m <= 0:
            continue
        if L / m > DETOUR_RATIO and L - m > DETOUR_MIN:
            worst.append((L / m, net, L, m))
    for r, net, L, m in sorted(worst, reverse=True):
        out.append(_find("warn", "WIRE-DETOUR",
                         f"{net} is drawn {L:.0f} long for pins {m:.0f} apart ({r:.1f}x)",
                         "move the part next to the pin it serves"))
    return out


def rule_long_wire(ctx):
    """A wire run longer than professionals ever draw -- it should be a label.

    CALIBRATED, not guessed (2026-11-28): Raspberry Pi's CM5 IO Board schematic
    (4 KiCad sheets) merged into straight RUNS (KiCad splits a wire at every
    junction, so raw segments understate it): n=560, median 11.4 mm, p95 27.9 mm,
    p99 57.2 mm; longer connections ride its 306 net labels. Our compute sheet had
    p90 43 mm and p99 108 mm. A first guess, "a part far from
    the pin it serves" (SATELLITE-FAR, 250 units), was WRONG: Raspberry Pi's own
    median passive sits 62 mm (245 units) from its IC pin -- distance is fine when
    a label carries the connection; a long drawn wire is what reads as a tangle.
    Threshold LONG_WIRE_MM = 57 (the professional p99 run), rails skipped (a
    collector bar is long by design); 1% of Raspberry Pi's own runs exceed it.
    Two independent tools agree to within 6 mm: Copperhead wires a net only if it
    stays in one group, has <= 4 endpoints and spans <= 50.8 mm (else net-label
    pairs; kicad-research/07 section A), and SKiDL's auto_stub turns nets
    over 2000 mil = 50.8 mm into labels (kicad-research/04).
    """
    segs = [(s[0], abs(s[1] - s[3]) + abs(s[2] - s[4])) for s in _block_segs(ctx)]
    long_ = {}
    for net, L in segs:
        if net in ctx["flag_nets"]:
            continue
        mm = L * MM_PER_UNIT
        if mm > LONG_WIRE_MM:
            long_[net] = max(long_.get(net, 0.0), mm)
    return [_find("warn", "LONG-WIRE",
                  f"{net} has a {mm:.0f} mm wire run (professional p99 is 57 mm)",
                  "join it with a net label instead of a wire")
            for net, mm in sorted(long_.items(), key=lambda kv: -kv[1])]


MM_PER_UNIT = 0.254      # EasyEDA schematic unit = 0.01 inch
LONG_WIRE_MM = 57.0
DETOUR_RATIO = 2.0
DETOUR_MIN = 120.0

RULES = [rule_rail_direction, rule_duplicate_markers, rule_parallel_devices,
         rule_series_path, rule_shape, rule_local_net_unwired,
         rule_caption_node, rule_decoupler_upright, rule_wire_through_body,
         rule_wire_crossings, rule_wire_detour, rule_long_wire]


# ------------------------------------------------------------- analysis ----
def _dir_of(m):
    r = int(m.get("rot", 0)) % 360
    return {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}.get(r, (0, 0))


def analyse(ir: dict, plan: dict, cache: dict):
    schgen.configure(ir)
    parts = ir["parts"]
    placed = schpreview.synth_placed(parts, cache)
    build = (schgen.build_routed_wires if ir.get("auto_route")
             else schgen.build_wires)
    wires, ports, flags, labels = build(
        parts, placed, ir.get("auto_ports") or [], ir.get("auto_flags") or {})
    frames = schgen.fit_frames(ir.get("frames") or [], parts, placed,
                               wires, ports, flags, labels)
    flag_nets = ir.get("auto_flags") or {}
    pin_nets = {p["id"]: (p.get("nets") or {}) for p in parts}
    blk_of = {p["id"]: p.get("block") for p in parts}
    # Same split the solver uses (schgen.RAIL_SPAN_*): a rail touching more
    # than 2 blocks is a distribution network drawn with a symbol per
    # collector rail; anything smaller is a point-to-point link.
    _nb: dict = {}
    _np: dict = {}
    for p in parts:
        for n in (p.get("nets") or {}).values():
            _nb.setdefault(n, set()).add(p.get("block"))
            _np[n] = _np.get(n, 0) + 1
    distributed = {n for n in flag_nets
                   if len(_nb.get(n, ())) > 2 or _np.get(n, 0) > 8}

    # which blocks does each net touch, in plan order?
    order = {b["name"]: i for i, b in enumerate(plan.get("blocks") or [])}
    net_blocks: dict = {}
    for p in parts:
        for net in (p.get("nets") or {}).values():
            net_blocks.setdefault(net, set()).add(blk_of[p["id"]])

    markers = ([{**p, "kind": "port"} for p in ports]
               + [{**f, "kind": "flag"} for f in flags])
    for m in markers:
        m["dir"] = _dir_of(m)
        m["block"] = blk_of.get(m.get("pid")) if m.get("pid") else None

    # a spur marker has no owning part: attribute it by the frame it lands in
    def frame_at(x, y):
        for f in frames:
            b = f["bbox"]
            if b[0] - 20 <= x <= b[2] + 20 and b[1] - 20 <= y <= b[3] + 20:
                return f["name"]
        return None

    for m in markers:
        if not m["block"]:
            m["block"] = frame_at(m["x"], m["y"])
    lab = [{**lb, "block": blk_of.get(lb.get("pid")) or
            frame_at(lb["x"], lb["y"])} for lb in labels]

    report = []
    for f in frames:
        name = f["name"]
        bparts = [p for p in parts if p.get("block") == name]
        if not bparts:
            continue
        bpl = {q["id"]: q for q in placed}
        net_pts: dict = {}
        for p in bparts:
            for pin, net in (p.get("nets") or {}).items():
                c = (bpl.get(p["id"]) or {}).get("pins", {}).get(str(pin))
                if c:
                    net_pts.setdefault(net, []).append(c)
        my_i = order.get(name, 0)
        ins, outs = set(), set()
        for net in net_pts:
            others = {b for b in net_blocks.get(net, ()) if b != name}
            if not others:
                continue
            if any(order.get(o, 0) < my_i for o in others):
                ins.add(net)
            if any(order.get(o, 0) > my_i for o in others):
                outs.add(net)
        bm = [m for m in markers if m["block"] == name]
        by_net: dict = {}
        for m in bm:
            by_net.setdefault(m["net"], []).append(m)
        # nets actually DRAWN as a wire inside this frame
        fb = f["bbox"]
        wired = {w["net"] for w in wires
                 for i in range(0, len(w["line"]), 2)
                 if fb[0] <= w["line"][i] <= fb[2]
                 and fb[1] <= w["line"][i + 1] <= fb[3]}
        ins_s, outs_s = ins - set(flag_nets), outs - set(flag_nets)
        # each marker -> the pin coordinate it names, for the direction rule
        pin_of = {}
        for m in bm:
            pl = bpl.get(m.get("pid") or "")
            if not pl:
                continue
            best = min(((abs(c[0] - m["x"]) + abs(c[1] - m["y"]), c)
                        for c in pl["pins"].values()), default=(None, None))
            if best[1] is not None:
                pin_of[id(m)] = best[1]
        ctx = {"name": name, "title": f["title"], "bbox": f["bbox"],
               "parts": bparts, "placed": bpl, "markers": bm,
               "labels": [x for x in lab if x["block"] == name],
               "by_net": by_net, "pin_nets": pin_nets, "net_pts": net_pts,
               "flag_nets": flag_nets, "in_nets": ins_s, "out_nets": outs_s,
               "wired": wired, "crossing": ins | outs, "pin_of": pin_of,
               "distributed": distributed,
               "orient_partner": {q["id"]: bool(q.get("orient_partner"))
                                  for q in bparts},
               "wires": [w for w in wires
                         if any(fb[0] <= w["line"][i] <= fb[2]
                                and fb[1] <= w["line"][i + 1] <= fb[3]
                                for i in range(0, len(w["line"]), 2))]}
        finds = [x for r in RULES for x in r(ctx)]
        finds.sort(key=lambda d: SEV[d["sev"]])
        report.append({
            "name": name, "title": f["title"], "bbox": f["bbox"],
            "parts": [p["id"] for p in bparts], "n_markers": len(bm),
            "findings": finds,
            "score": sum(3 if d["sev"] == "error" else
                         2 if d["sev"] == "warn" else 1 for d in finds)})
    report.sort(key=lambda b: -b["score"])
    return report, frames


# ---------------------------------------------------------------- render ---
_VB = re.compile(r'viewBox="[^"]*"')


def crop(svg: str, bbox, pad=60) -> str:
    """Re-viewBox the full sheet SVG onto one block. The sheet is emitted
    with y NEGATED (schematic +y is up), so the crop must negate too."""
    x0, y0, x1, y1 = bbox
    vx, vy = x0 - pad, -y1 - pad
    vw, vh = (x1 - x0) + 2 * pad, (y1 - y0) + 2 * pad
    return _VB.sub(f'viewBox="{vx:.0f} {vy:.0f} {vw:.0f} {vh:.0f}"', svg, 1)


def rasterise(svg: str, path: pathlib.Path, dpi=150) -> bool:
    try:
        import fitz
    except ImportError:
        return False
    tmp = path.with_suffix(".svg")
    tmp.write_text(svg, encoding="utf-8")
    try:
        doc = fitz.open(str(tmp))
        doc[0].get_pixmap(dpi=dpi).save(str(path))
        return True
    except Exception as exc:                             # noqa: BLE001
        print(f"  raster failed for {path.name}: {exc}")
        return False


BADGE = {"error": "#b3261e", "warn": "#a8620a", "info": "#5a6b8a"}


def contact_sheet(board: str, report: list, png: bool) -> str:
    rows = []
    for b in report:
        finds = "".join(
            f'<li><b style="color:{BADGE[d["sev"]]}">{d["rule"]}</b> '
            f'{d["msg"]}<i> &rarr; {d["fix"]}</i></li>' for d in b["findings"])
        # absolute + board-qualified: served at /review (no trailing slash),
        # so a relative src would resolve against the site root
        img = (f'<img src="/review/blocks/{slug(b["name"])}.png'
               f'?board={board}" loading="lazy">' if png else "")
        rows.append(
            f'<section class="{"bad" if b["score"] else "ok"}">'
            f'<h2>{b["title"]} <span>score {b["score"]}</span></h2>'
            f'<div class="wrap">{img}<ul>{finds or "<li>clean</li>"}</ul></div>'
            f'</section>')
    total = sum(b["score"] for b in report)
    return f"""<!doctype html><meta charset="utf-8">
<title>schreview {board}</title>
<style>
 body{{font:14px/1.5 system-ui,sans-serif;margin:0;background:#f6f7fb;color:#1a1f2b}}
 header{{position:sticky;top:0;background:#fff;border-bottom:1px solid #d7dbe6;
   padding:12px 20px;display:flex;gap:16px;align-items:baseline;z-index:9}}
 h1{{font-size:16px;margin:0}} header b{{color:#b3261e}}
 section{{background:#fff;margin:14px 20px;border:1px solid #d7dbe6;
   border-radius:10px;overflow:hidden}}
 section.ok{{opacity:.65}}
 h2{{font-size:14px;margin:0;padding:10px 14px;background:#eef1f8;
   border-bottom:1px solid #d7dbe6;display:flex;justify-content:space-between}}
 h2 span{{font-weight:400;color:#5a6b8a}}
 .wrap{{display:flex;gap:14px;padding:12px;align-items:flex-start;
   flex-wrap:wrap}}
 img{{max-width:min(100%,900px);border:1px solid #e3e6ef;border-radius:6px;
   background:#fffdf5}}
 ul{{margin:0;padding-left:18px;flex:1;min-width:280px}}
 li{{margin:4px 0}} i{{color:#5a6b8a}}
 @media (prefers-color-scheme:dark){{
   body{{background:#12151c;color:#e6e9f0}} header,section{{background:#1a1e27;
     border-color:#2a3040}} h2{{background:#222736;border-color:#2a3040}}
   i,h2 span{{color:#9aa6bf}}}}
</style>
<header><h1>schreview &middot; {board}</h1>
<div>{len(report)} blocks &middot; total score <b>{total}</b>
 (lower is better) &middot; auto-reloads</div></header>
{"".join(rows)}
<script>setInterval(()=>fetch(location.href,{{cache:'no-store'}})
 .then(r=>r.text()).then(t=>{{if(t.length!==document.documentElement
 .outerHTML.length)location.reload()}}),2000)</script>"""


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60]


def page_irs(ir: dict) -> list:
    """[(page_key, sub_ir)] -- the page split schpreview renders and schcheck
    gates (parts by part `page`, frames by frame `page`); [(None, ir)] for a
    single-page IR."""
    pages = ir.get("pages")
    if not pages:
        return [(None, ir)]
    first = pages[0]["key"]
    out = []
    for pg in pages:
        sub = dict(ir)
        sub["parts"] = [p for p in ir["parts"]
                        if (p.get("page") or first) == pg["key"]]
        sub["frames"] = [f for f in ir.get("frames") or []
                         if f.get("page") == pg["key"]]
        if sub["parts"]:
            out.append((pg["key"], sub))
    return out


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("board")
    ap.add_argument("--only", default="", help="substring filter on block name")
    ap.add_argument("--no-png", action="store_true")
    ap.add_argument("--dpi", type=int, default=150)
    a = ap.parse_args(argv[1:])

    bdir = REPO / "boards" / a.board
    ir = json.loads((bdir / "ir.json").read_text(encoding="utf-8"))
    plan = json.loads((bdir / "plan.json").read_text(encoding="utf-8"))
    cache = schpreview.load_cache()
    png = not a.no_png
    pm, pin_names = bdir / "pinmap.json", {}
    if png and pm.is_file():
        raw = json.loads(pm.read_text(encoding="utf-8"))
        pin_names = {cid: {p[0]: p[1] for p in v.get("pins", [])}
                     for cid, v in raw.items() if isinstance(v, dict)}
    # PER PAGE: a multi-page IR restarts every page at the sheet origin, so
    # one combined analysis scored each block against the wires of all the
    # other pages (stratos2-compute 2026-11-16: "CAN_RX runs through J10's
    # body" -- CAN_RX is not on J10's page). Same split as schcheck/schpreview.
    report, fulls = [], {}
    for key, sub in page_irs(ir):
        rep, _frames = analyse(sub, plan, cache)
        for b in rep:
            b["page"] = key
        report += rep
        if png:
            fulls[key] = schpreview.render(sub, cache, pin_names)
    report.sort(key=lambda b: -b["score"])
    if a.only:
        report = [b for b in report if a.only.lower() in b["name"].lower()]

    dest = OUT / a.board
    (dest / "blocks").mkdir(parents=True, exist_ok=True)
    if png:
        for b in report:
            rasterise(crop(fulls[b["page"]], b["bbox"]),
                      dest / "blocks" / f"{slug(b['name'])}.png", a.dpi)
    (dest / "report.json").write_text(
        json.dumps(report, indent=1), encoding="utf-8")
    (dest / "index.html").write_text(
        contact_sheet(a.board, report, png), encoding="utf-8")

    worst = 0
    for b in report:
        if not b["findings"]:
            continue
        worst = max(worst, b["score"])
        print(f"[{b['score']:>3}] {b['title']}")
        for d in b["findings"]:
            print(f"       {d['sev']:<5} {d['rule']:<19} {d['msg']}")
    clean = sum(1 for b in report if not b["findings"])
    print(f"\n{clean}/{len(report)} blocks clean; "
          f"total score {sum(b['score'] for b in report)}")
    print(f"  {dest / 'index.html'}")
    print(f"  http://localhost:3737/review"
          f"?board={a.board}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
