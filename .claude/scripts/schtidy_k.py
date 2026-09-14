#!/usr/bin/env python3
"""schtidy_k.py -- does the SHEET read? The schematic's answer to `silkname.py` / `tidyscore.py`.

A generated sheet can be electrically perfect and still unreadable, and nothing in the chain looked
at that: `schgen_k --verify-only` proves the netlist and ERC, and neither can see a net name drawn
straight through another one. The defect that prompted this was exactly that -- `USB_DN_J` at rot
270 runs its text DOWN through `USB_DP_J` sitting 5 mm below it, because a label's rotation is taken
from its wire's outward direction and nothing ever scored the resulting text box against the
artwork around it.

    python schtidy_k.py --board <b>              # audit: what overlaps what
    python schtidy_k.py --board <b> --apply      # relieve what can be relieved, in place

The knob is the STUB. A label's anchor has to sit on its wire, so the label cannot simply move --
but the wire can grow. Sliding the label outward along its own direction and extending the wire to
meet it takes the text out of the pile. Rotation is NOT a knob: it is set by the wire, and turning a
label to dodge a neighbour points it back across its own stub.

**A longer stub is not free, and the first version of this file was wrong about that.** Its comment
claimed a lengthened free end "touches exactly what it touched before"; it does not. Moving
`USB_DN_J` 6.35 mm out put its new endpoint down on the `USB_DP_J` wire, and KiCad connects a wire
endpoint that lands on another wire -- two nets became one, silently, while every text box came out
tidy. So every candidate is cleared against the real obstacle set first (`_clear_run`): no other
wire within `TOUCH_MM` of the swept segment, no foreign endpoint, junction, label anchor or symbol
pin inside it. A tidiness pass that can short a net is not a tidiness pass.

Not every collision can be relieved. A label boxed in on every side stays where it is and is
REPORTED rather than moved -- a sheet that lies about being tidy is worse than one that visibly
is not.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import kicaddoc as kd                                            # noqa: E402
from kicaddoc import Sym                                          # noqa: E402
import kicadboard as kb                                          # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# KiCad's 1.27 mm stroke font: ~0.72 advance per character, a line box a shade over the size.
CH_W, CH_H = 1.27 * 0.72, 1.27 * 1.25
PAD = 0.4                      # the gap that makes two boxes "clear" rather than merely disjoint
BOX_EXTRA = 2.6                # a global_label draws a chevron box round its text; this is it
CHEVRON = 1.4                  # ... and its point sticks out PAST the anchor, over the pin
BOX_H = 1.27 * 2.0             # and the box is TALLER than its text -- measured off the render.
#                                Modelling a port as only its glyph height (1.59 mm) let two
#                                stacked ports sit 2.54 mm apart with their boxes touching, and
#                                the audit call it clear.
PIN_PAD = 0.9                  # a pin NUMBER is drawn on the pin line, outside the body outline
STEP = 1.27                    # one grid unit
MAX_STEPS = 28                 # 35.6 mm of stub. Twice now the limit has been REACH, not
#                                geometry. A shaped label's BOX is ~13 mm long, so a port stacked
#                                on the next stub 2.54 mm away is only cleared by sliding PAST it
#                                -- at 8 steps (10.2 mm) 38 pairs sat with their boxes touching.
#                                And a label inside a FAN of wires (the stack header's eight GND
#                                pins collecting to their rail) has to travel past the whole fan:
#                                at 14 steps five of them could not, and stayed sitting on wires.
#                                28 is where the sheet stops improving -- 36 relieves nothing more
#                                -- and it costs 132 mm on a sheet holding 10433 mm of wire. The
#                                ranking below prefers the SHORTEST slide, so this is a ceiling
#                                for the trapped, not a length anything else grows to.

TEXT_TAGS = ("label", "global_label", "hierarchical_label")
# sheet frame is y-DOWN, so rot 90 runs text upward on screen
DIRS = {0: (1.0, 0.0), 90: (0.0, -1.0), 180: (-1.0, 0.0), 270: (0.0, 1.0)}


_hidden = kd.is_hidden      # THE one reader, in kicaddoc; see its docstring for why not two


def _at(node) -> tuple[float, float, float]:
    a = kd.atoms(kd.first(node, "at"))
    return float(a[0]), float(a[1]), (float(a[2]) if len(a) > 2 else 0.0)


def text_box(txt: str, x: float, y: float, rot: float, centre: bool = False,
             extra: float = 0.0) -> tuple[float, float, float, float]:
    """The rectangle a piece of sheet text actually occupies, in mm."""
    w, h = len(txt) * CH_W + 1.0 + extra, (BOX_H if extra else CH_H)
    # a shaped label's point sticks out past its anchor, which is where the pin is -- ignoring that
    # is why ports read as sitting ON the pin numbers while this file called the sheet clean
    over = CHEVRON if extra else 0.0
    r = int(rot) % 360
    if r in (0, 180):
        x0 = x - w / 2 if centre else (x - over if r == 0 else x - w)
        return (x0, y - h / 2, x0 + w + over, y + h / 2)
    y0 = y - w / 2 if centre else (y - w if r == 90 else y - over)
    return (x - h / 2, y0, x + h / 2, y0 + w + over)


def overlap(a, b, pad: float = PAD) -> bool:
    return not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or a[3] + pad <= b[1] or b[3] + pad <= a[1])


def inflate(b, m):
    return (b[0] - m, b[1] - m, b[2] + m, b[3] + m)


def prop_dir(srot: float, prot: float, node) -> int | None:
    """Which way a symbol PROPERTY's text runs from its anchor, or None when it is centred.

    Same contract as a label (E12.8): `justify` decides the side, the angle only picks horizontal
    or vertical. Two extras a property has and a label does not:
      * its stored rotation is RELATIVE to its symbol, so the angle is `symbol + property`;
      * KiCad never draws text upside down, so at 180 and 270 it renders the text the readable way
        round and FLIPS the justification to compensate -- a `justify left` property on a symbol
        placed at 180 draws to the LEFT of its anchor.
    Measured on the sheet, not assumed: `GND` on a `power:GND` at 180 renders left of its anchor,
    `C_VCCB` on a capacitor at 90 renders above it, and both carry `(justify left)`.

    Every one of this sheet's 1798 properties carries `justify left`, and this file used to model
    them all as CENTRED -- so every property box sat half a text-length away from the text, and
    `GND` printed straight through `C_VCCB` while the audit reported the sheet clean.
    """
    ef = kd.first(node, "effects")
    ju = kd.first(ef, "justify") if ef is not None else None
    toks = [str(v) for v in kd.atoms(ju)] if ju is not None else []
    if "left" in toks:
        side = 1
    elif "right" in toks:
        side = -1
    else:
        return None                                  # no horizontal justify: KiCad centres it
    full = int(srot + prot) % 360
    if full in (180, 270):
        side = -side
    if full % 180 == 0:
        return 0 if side > 0 else 180
    return 90 if side > 0 else 270


def anchor_for(txt: str, bx: float, by: float, eff: int | None) -> tuple[float, float]:
    """The anchor that puts `txt`'s BOX centred on (bx, by), given its run direction."""
    if eff is None:
        return bx, by
    w = len(txt) * CH_W + 1.0
    if eff == 0:
        return bx - w / 2, by
    if eff == 180:
        return bx + w / 2, by
    if eff == 90:
        return bx, by + w / 2
    return bx, by - w / 2


def items(root) -> list[dict]:
    """Every piece of VISIBLE text on the sheet, with the node that owns it."""
    out = []
    for n in root:
        if not isinstance(n, list):
            continue
        t = kd.tag(n)
        if t in TEXT_TAGS:
            x, y, r = _at(n)
            txt = str(n[1])
            # the box side comes from JUSTIFY, not the angle (E12.8) -- the angle only says
            # horizontal or vertical, and 0/180 and 90/270 render identically
            ef = kd.first(n, "effects")
            ju = kd.first(ef, "justify") if ef is not None else None
            right = bool(ju is not None and any(str(v) == "right" for v in kd.atoms(ju)))
            eff = (0 if int(r) % 180 == 0 else 90) + (180 if right else 0)
            out.append({"kind": "label", "tag": t, "text": txt, "node": n, "at": (x, y, eff),
                        "box": text_box(txt, x, y, eff, extra=BOX_EXTRA if t != "label" else 0.0)})
        elif t == "text":
            x, y, r = _at(n)
            txt = str(n[1]).split("\n")[0]
            out.append({"kind": "text", "tag": t, "text": txt, "node": n, "at": (x, y, r),
                        "box": text_box(txt, x, y, r)})
        elif t == "symbol":
            # A property's stored rotation is RELATIVE to its symbol: `(at x y 0)` on a symbol
            # placed at 90 renders vertically. 262 of Stratos 2 comms' 310 symbols are rotated, so
            # reading the stored angle alone measured 85% of the sheet's text in the wrong
            # orientation and reported a sheet with visible Reference-over-Value collisions as
            # having none. KiCad also keeps text readable, normalising the result to horizontal or
            # vertical rather than ever drawing it upside down -- hence the % 180.
            _, _, srot = _at(n)
            for pr in kd.all_(n, "property"):
                val = str(pr[2])
                if not val or _hidden(pr):
                    continue
                x, y, r = _at(pr)
                d = prop_dir(srot, r, pr)
                eff = (srot + r) % 180 if d is None else d
                out.append({"kind": "prop", "tag": str(pr[1]), "text": val, "node": pr,
                            "at": (x, y, eff), "dir": d,
                            "box": text_box(val, x, y, eff if d is not None else (srot + r) % 180,
                                            centre=d is None)})
    return out


def symbol_boxes(root) -> list[dict]:
    """Each placed symbol's BODY as a sheet-frame rectangle.

    A port is a box, not bare text, and a box dropped on an IC lands across its pin numbers and pin
    names -- `SIM_RST_C` printed straight through `2 RST`, which is what a human notices first and
    what this file could not see at all, because it only ever looked at text. The geometry is in the
    sheet's own `lib_symbols`, so nothing outside the file is needed; the transform is
    `kicadsch.pin_world`, reused rather than re-derived (library y-UP, sheet y-DOWN, mirror AFTER
    rotation -- getting that wrong by hand is E2 and E3 in kicad-semantics).
    """
    import kicadsch as ks
    lib = {}
    ls = kd.first(root, "lib_symbols")
    for sym in (kd.all_(ls, "symbol") if ls is not None else []):
        lib[str(sym[1])] = sym

    def draws_numbers(sym) -> bool:
        """Does KiCad print this symbol's pin NUMBERS? A passive hides them (`pin_numbers hide`),
        an IC or connector shows them. It is the difference between a Reference sitting harmlessly
        beside two capacitor plates and one printed across `5` on a TVS array -- see
        prop_on_symbol, which would otherwise flag five times more correct drawings than defects."""
        pn = kd.first(sym, "pin_numbers")
        if pn is None:
            return True
        if any(str(a) == "hide" for a in kd.atoms(pn)):       # KiCad 7 spelling
            return False
        h = kd.first(pn, "hide")                              # KiCad 9/10 spelling
        return not (h is not None and str(h[1]) == "yes")

    def local_pts(sym):
        out = []
        for sub in kd.walk(sym, "rectangle"):
            for t in ("start", "end"):
                g = kd.first(sub, t)
                if g is not None:
                    a = kd.atoms(g)
                    out.append((float(a[0]), float(a[1])))
        for sub in kd.walk(sym, "polyline"):
            for xy in kd.all_(kd.first(sub, "pts"), "xy"):
                a = kd.atoms(xy)
                out.append((float(a[0]), float(a[1])))
        for sub in kd.walk(sym, "circle"):
            c, r = kd.first(sub, "center"), kd.first(sub, "radius")
            if c is not None and r is not None:
                a, rr = kd.atoms(c), float(kd.atoms(r)[0])
                out += [(float(a[0]) - rr, float(a[1]) - rr), (float(a[0]) + rr, float(a[1]) + rr)]
        return out

    def pin_segs(sym):
        """Each pin's LINE. KiCad draws the pin NUMBER on it, outside the body outline, so a body
        box alone leaves the numbers unprotected -- which is exactly where the ports were landing."""
        segs = []
        for sub in kd.walk(sym, "pin"):
            g, ln = kd.first(sub, "at"), kd.first(sub, "length")
            if g is None:
                continue
            a = kd.atoms(g)
            x, y, ang = float(a[0]), float(a[1]), (float(a[2]) if len(a) > 2 else 0.0)
            L = float(kd.atoms(ln)[0]) if ln is not None else 2.54
            dx, dy = {0: (L, 0.0), 90: (0.0, L), 180: (-L, 0.0),
                      270: (0.0, -L)}.get(int(ang) % 360, (L, 0.0))
            segs.append(((x, y), (x + dx, y + dy)))
        return segs

    boxes = []
    for n in root:
        if not isinstance(n, list) or kd.tag(n) != "symbol":
            continue
        lid = kd.first(n, "lib_id")
        sym = lib.get(str(kd.atoms(lid)[0])) if lid is not None else None
        if sym is None:
            continue
        X, Y, rot = _at(n)
        mir = kd.first(n, "mirror")
        mirror = str(kd.atoms(mir)[0]) if mir is not None and kd.atoms(mir) else None
        pts = [ks.pin_world(px, py, X, Y, rot, mirror) for px, py in local_pts(sym)]
        if not pts:
            continue
        ref = next((str(p[2]) for p in kd.all_(n, "property") if str(p[1]) == "Reference"), "?")
        if ref.startswith("#"):
            continue                       # a power symbol is a glyph on a stub; not an obstacle
        xs = [q[0] for q in pts]; ys = [q[1] for q in pts]
        nums = draws_numbers(sym)
        boxes.append({"kind": "symbol", "tag": "body", "text": ref, "node": n, "numbers": nums,
                      "at": (X, Y, rot), "box": (min(xs), min(ys), max(xs), max(ys))})
        for a0, b0 in pin_segs(sym):
            wa = ks.pin_world(a0[0], a0[1], X, Y, rot, mirror)
            wb = ks.pin_world(b0[0], b0[1], X, Y, rot, mirror)
            # the TIP is where a port legitimately attaches, so pull the obstacle back off it
            t = 0.45
            ax, ay = wa[0] + (wb[0] - wa[0]) * 0, wa[1] + (wb[1] - wa[1]) * 0
            bx, by = wb[0] + (wa[0] - wb[0]) * t, wb[1] + (wa[1] - wb[1]) * t
            boxes.append({"kind": "symbol", "tag": "pin", "text": ref, "node": n, "at": (X, Y, rot),
                          "numbers": nums,
                          "box": inflate((min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)),
                                         PIN_PAD)})
    return boxes


def wire_segs(root) -> list[tuple]:
    segs = []
    for n in root:
        if isinstance(n, list) and kd.tag(n) == "wire":
            pts = [tuple(float(v) for v in kd.atoms(xy)) for xy in kd.all_(kd.first(n, "pts"), "xy")]
            if len(pts) == 2:
                segs.append((pts[0], pts[1], n))
    return segs


def seg_box(a, b) -> tuple[float, float, float, float]:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))


def clashes(its: list[dict]) -> list[tuple]:
    out = []
    for i in range(len(its)):
        for j in range(i + 1, len(its)):
            if overlap(its[i]["box"], its[j]["box"]):
                out.append((its[i], its[j]))
    return out


def _own_stub(segs, x, y):
    """The one wire segment this label anchors to, and which end of it the label holds."""
    for a, b, node in segs:
        for end in (a, b):
            if abs(end[0] - x) < 1e-6 and abs(end[1] - y) < 1e-6:
                return end, node
    return None, None


TOUCH_MM = 0.05          # closer than this and KiCad treats it as the same point


def _pt_seg_dist(p, a, b) -> float:
    vx, vy = b[0] - a[0], b[1] - a[1]
    wx, wy = p[0] - a[0], p[1] - a[1]
    L = vx * vx + vy * vy
    t = 0.0 if L <= 0 else max(0.0, min(1.0, (wx * vx + wy * vy) / L))
    dx, dy = a[0] + t * vx - p[0], a[1] + t * vy - p[1]
    return (dx * dx + dy * dy) ** 0.5


def _seg_seg_dist(p1, p2, q1, q2) -> float:
    def cr(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    d1, d2, d3, d4 = cr(q1, q2, p1), cr(q1, q2, p2), cr(p1, p2, q1), cr(p1, p2, q2)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)):
        return 0.0                                          # they cross
    return min(_pt_seg_dist(p1, q1, q2), _pt_seg_dist(p2, q1, q2),
               _pt_seg_dist(q1, p1, p2), _pt_seg_dist(q2, p1, p2))


def anchors(root) -> list[tuple[float, float]]:
    """Every point on the sheet that CONNECTS: junctions, label anchors, symbol origins.

    A generated sheet puts a pin at a wire end, so the wire set covers pins; these are the
    points a lengthened stub could otherwise swallow without touching a wire at all.
    """
    out = []
    for n in root:
        if not isinstance(n, list):
            continue
        t = kd.tag(n)
        if t in TEXT_TAGS + ("junction", "no_connect", "symbol"):
            a = kd.atoms(kd.first(n, "at"))
            if len(a) >= 2:
                out.append((float(a[0]), float(a[1])))
    return out


def _crosses(p1, p2, q1, q2) -> bool:
    """Do the two segments cross PROPERLY -- an X, not a touch and not a shared line?"""
    def cr(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    d1, d2, d3, d4 = cr(q1, q2, p1), cr(q1, q2, p2), cr(p1, p2, q1), cr(p1, p2, q2)
    return ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0))


def _clear_run(p_fix, p_new, own_node, segs, pts, skip=()):
    """How many wires would the stub, redrawn from p_fix to p_new, CROSS -- None if it may not be?

    `p_fix` is the end that does NOT move: the stub is being redrawn, not swept, and testing the
    swept region instead made the run start at a point the label is leaving. That matters when the
    label slides PAST the fixed end, which is exactly what a label trapped in a fan has to do.
    `skip` names the points we are allowed to touch -- our own two ends and whatever already
    shares them.

    KiCad connects a wire endpoint that lands on another wire and merges a collinear overlap, so
    those are refused outright, as is any run through a junction, pin or label anchor. A proper
    X crossing is a different thing: KiCad does NOT connect two wires that merely cross (a T needs
    a junction -- kicad-semantics E4), and a signal crossing a ground rail is ordinary schematic
    drawing. This used to refuse crossings too, on the grounds that a crossing is "not tidier".
    It is, though, when the alternative is the thing that made this rule necessary: the only exit
    for `CANL` from the stack header's fan of GND wires is across the rail, and refusing it left
    the label sitting ON three of those wires instead. Crossings are COUNTED, and the caller
    prefers a candidate with none -- a crossing is a cost, not a veto.
    """
    dx, dy = p_new[0] - p_fix[0], p_new[1] - p_fix[1]
    L = (dx * dx + dy * dy) ** 0.5
    if L < TOUCH_MM:
        return None
    e = min(0.2, L / 2)
    F = (p_fix[0] + dx / L * e, p_fix[1] + dy / L * e)   # step off the point we already join at
    crossings = 0
    for a, b, node in segs:
        if node is own_node:
            continue
        # An END on a SPAN is what KiCad bonds -- theirs on our run, or ours on their wire. This
        # has to be tested BEFORE the crossing test and it is the whole reason the crossing test
        # is safe: a run passing exactly through another wire's endpoint passes the sign test for
        # a proper X while being, electrically, a T.
        if (_pt_seg_dist(a, F, p_new) < TOUCH_MM or _pt_seg_dist(b, F, p_new) < TOUCH_MM
                or _pt_seg_dist(p_new, a, b) < TOUCH_MM):
            return None
        if _crosses(F, p_new, a, b):
            crossings += 1
            continue
        if _seg_seg_dist(F, p_new, a, b) < TOUCH_MM:
            return None                                     # collinear overlap MERGES two wires
    for q in pts:
        if any(abs(q[0] - w[0]) < TOUCH_MM and abs(q[1] - w[1]) < TOUCH_MM for w in skip):
            continue                              # our own two ends, and whatever shares them
        if _pt_seg_dist(q, F, p_new) < TOUCH_MM:
            return None
    return crossings


def prop_on_symbol(root, its=None, bodies=None) -> list[tuple]:
    """A Reference or Value printed over a symbol that DRAWS its pin numbers.

    `U13` across pin 5's number and `USBLC6-2SC6` across pin 5's wire is the first thing a reader
    notices on an IC, and no text-vs-text check can see it: the pin number is drawn by KiCad out
    of the library symbol, never stored as text on the sheet. It was systematic rather than rare
    -- every IC and connector on Stratos 2 comms, 28 of them.

    Two halves, because the two obstacles are not equally forgiving:
      * a symbol's BODY -- the graphic actually drawn -- is never an acceptable place for text,
        whatever the symbol is. `C_SIM_C` and `22pF` both printed straight across their own
        capacitor's plates, and those plates are 4.06 mm long on these JLC symbols, not the
        2.54 mm a stock KiCad capacitor draws;
      * a PIN line only matters when the symbol DRAWS its pin numbers, because that is the text
        the property would cover. A passive hides them, so a Reference sitting against the pin
        stub of an 0402 reads perfectly. Applying the pin half to everything flags 124 items on
        this sheet of which ~120 are correct drawings -- a gate that moved those would make the
        sheet worse, which is why the halves are separate rather than one box per symbol.
    """
    its = items(root) if its is None else its
    bodies = symbol_boxes(root) if bodies is None else bodies
    obst = [b for b in bodies if b["tag"] == "body" or b.get("numbers")]
    out = []
    for q in its:
        if q["kind"] != "prop":
            continue
        for b in obst:
            if overlap(q["box"], b["box"], pad=0.0):
                out.append((q, b))
                break
    return out


def _key(p) -> tuple:
    return (round(p[0], 2), round(p[1], 2))


def net_groups(root, its=None, segs=None):
    """`find(point)` -- which electrical group a sheet point belongs to.

    A label may of course lie along its OWN net: the chevron's point sticks back over the very
    wire it anchors to. So "is this box sitting on a wire?" can only be asked of FOREIGN wires,
    and that needs connectivity, not distance. Union-find over wire endpoints, plus the two joins
    a generated sheet actually uses: an endpoint bonded onto another wire's span (a T), and two
    ends joined only by carrying the same NAME.
    """
    segs = wire_segs(root) if segs is None else segs
    par: dict = {}

    def find(k):
        par.setdefault(k, k)
        while par[k] != k:
            par[k] = par[par[k]] if par[par[k]] in par else par[k]
            k = par[k]
        return k

    def uni(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            par[ra] = rb

    for a, b, _n in segs:
        uni(_key(a), _key(b))
    # a T: one wire's END landing on another wire's SPAN connects in KiCad, and the generator
    # draws exactly that (bond_onsegment). Without this the collector rail reads as one net per
    # spur and every spur becomes a "foreign" wire to its own rail's label.
    for a, b, n in segs:
        for end in (a, b):
            for a2, b2, n2 in segs:
                if n2 is n:
                    continue
                if _pt_seg_dist(end, a2, b2) < TOUCH_MM:
                    uni(_key(end), _key(a2))
    byname: dict = {}
    for q in (items(root) if its is None else its):
        if q["kind"] != "label":
            continue
        byname.setdefault(q["text"], []).append(_key(q["at"][:2]))
        # A label ON a wire's SPAN is connected to it -- that is how a caption mid-run and a name
        # where two collinear wires meet are attached at all. Unioning only wire ENDPOINTS left
        # such a label as its own one-point group, so every wire of its OWN net read as foreign:
        # `BUZZ_GATE` was moved to escape a wire that was its own, and reported for sitting on it.
        for a, b, _n in segs:
            if _pt_seg_dist(q["at"][:2], a, b) < TOUCH_MM:
                uni(_key(q["at"][:2]), _key(a))
    for ks in byname.values():
        for k in ks[1:]:
            uni(ks[0], k)
    return find


def _seg_in_box(a, b, box, pad: float = 0.0) -> bool:
    """Does the segment RUN through the rectangle -- not merely graze its corner? (Liang-Barsky)"""
    x0, y0, x1, y1 = box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad
    dx, dy = b[0] - a[0], b[1] - a[1]
    t0, t1 = 0.0, 1.0
    for pp, qq in ((-dx, a[0] - x0), (dx, x1 - a[0]), (-dy, a[1] - y0), (dy, y1 - a[1])):
        if abs(pp) < 1e-12:
            if qq < 0:
                return False
            continue
        r = qq / pp
        if pp < 0:
            if r > t1:
                return False
            t0 = max(t0, r)
        else:
            if r < t0:
                return False
            t1 = min(t1, r)
    return (t1 - t0) * (dx * dx + dy * dy) ** 0.5 > 0.05


def own_stub_run(segs, x, y, box=None):
    """The part of a label's OWN stub that its box must stay off: the run from just past the
    chevron to the far end. Returns None when there is no stub to speak of.

    A label sits at the END of its wire and its box must run on PAST that end -- pointing it back
    down its own stub prints the net's name across the wire it names. The chevron legitimately
    overhangs the anchor by ~1.4 mm (that is how a port sits on its pin), so the test starts
    beyond it.
    """
    end, node = _own_stub(segs, x, y)
    if node is None:
        return None
    far = None
    for a, b, n in segs:
        if n is node:
            far = b if (abs(a[0] - x) < 1e-6 and abs(a[1] - y) < 1e-6) else a
            break
    if far is None:
        return None
    L = ((far[0] - x) ** 2 + (far[1] - y) ** 2) ** 0.5
    off = CHEVRON + 0.3
    if L <= off + 0.3:
        return None                       # too short to be drawn through
    return ((x + (far[0] - x) / L * off, y + (far[1] - y) / L * off), far)


def label_on_wire(root, its=None, segs=None, find=None) -> list[tuple]:
    """A net name's BOX with somebody else's wire running through it.

    This is the class the audit never had, and it is the one a reader sees first: `CANL` at the
    end of its stub from the stack header sat inside the fan of eight GND wires collecting to
    their rail, with three of them drawn straight through the chevron. Every other check passed --
    the box touches no other text, no symbol body, and the netlist is right, because a wire
    CROSSING a box is not a wire crossing a net.

    The obstacle set is foreign wires only (see net_groups): a label lying along its own net reads
    correctly and is how every stub is drawn.
    """
    its = items(root) if its is None else its
    segs = wire_segs(root) if segs is None else segs
    find = net_groups(root, its, segs) if find is None else find
    named = {}
    for q in its:
        if q["kind"] == "label":
            named.setdefault(find(_key(q["at"][:2])), q["text"])
    out = []
    for q in its:
        if q["kind"] != "label":
            continue
        g = find(_key(q["at"][:2]))
        hit = None
        for a, b, n in segs:
            g2 = find(_key(a))
            if g2 == g:
                continue
            if _seg_in_box(a, b, q["box"]):
                hit = (n, named.get(g2, "wire"), a, b)
                break
        if hit is None:
            # its OWN stub counts too: a name printed along the wire it names reads no better for
            # being the right net, and it is what a flipped box lands on.
            run = own_stub_run(segs, q["at"][0], q["at"][1], q["box"])
            if run is not None and _seg_in_box(run[0], run[1], q["box"]):
                hit = (None, q["text"], run[0], run[1])
        if hit is not None:
            n, nm, a, b = hit
            out.append((q, {"kind": "wire", "tag": "wire", "node": n, "text": nm,
                            "at": ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, 0),
                            "box": seg_box(a, b)}))
    return out


def label_on_symbol(root, its=None, bodies=None) -> list[tuple]:
    """Ports sitting on a symbol BODY. Not a text-vs-text clash, so `clashes()` never saw it --
    and it is the one a human notices first: `SIM_RST_C` printed straight through `2 RST`.

    `its`/`bodies` are passed in by the relief pass, and must be: the items here are matched by
    IDENTITY later ("every item that is not this one"). Building a second `items(root)` gives the
    mover a TWIN in that list, so every candidate position it tried collided with its own box and
    the label could never move anywhere -- three ports read as immovably "boxed in" on Stratos 2
    comms when in fact nothing was in their way.
    """
    bodies = symbol_boxes(root) if bodies is None else bodies
    out = []
    for q in (items(root) if its is None else its):
        if q["kind"] != "label":
            continue
        for bdy in bodies:
            if overlap(q["box"], bdy["box"], pad=0.0):
                out.append((q, bdy))
                break
    return out


FRAME_PAD = 1.27      # air between a frame line and the nearest thing it encloses
FRAME_GROW = 12.7     # ... and the most it may be stretched to swallow one
FRAME_TOL = 0.01      # a box touching a frame line exactly is not crossing it


def frame_rects(root) -> list:
    """Every block/group frame: `[node, rect, title node, (dx, dy)]`.

    The title is matched by POSITION -- it is drawn just outside the frame's top-left corner --
    and its offset is remembered so it travels with the frame when the frame is refitted. Nothing
    else on the sheet identifies which text belongs to which rectangle.
    """
    rows = []
    for n in root:
        if not isinstance(n, list) or kd.tag(n) != "rectangle":
            continue
        a, b = kd.atoms(kd.first(n, "start")), kd.atoms(kd.first(n, "end"))
        rows.append([n, [min(float(a[0]), float(b[0])), min(float(a[1]), float(b[1])),
                         max(float(a[0]), float(b[0])), max(float(a[1]), float(b[1]))], None, (0.0, 0.0)])
    texts = [n for n in root if isinstance(n, list) and kd.tag(n) == "text"]
    used: set = set()
    for row in rows:
        f, best = row[1], None
        for t in texts:
            if id(t) in used:
                continue
            at = kd.atoms(kd.first(t, "at"))
            dx, dy = float(at[0]) - f[0], f[1] - float(at[1])
            if -0.5 <= dx <= 8.0 and -0.5 <= dy <= 8.0:
                d = dx * dx + dy * dy
                if best is None or d < best[0]:
                    best = (d, t, dx, dy)
        if best is not None:
            used.add(id(best[1]))
            row[2], row[3] = best[1], (best[2], best[3])
    return rows


def drawn_items(root, its=None, segs=None, bodies=None) -> list[dict]:
    """Everything a reader SEES, as boxes: wires, text, symbol bodies. The frame has to hold all
    of it -- the defect was a frame fitted to the block's PARTS while the stubs, the names and the
    collector rail were drawn afterwards and ran past the edge."""
    its = items(root) if its is None else its
    segs = wire_segs(root) if segs is None else segs
    bodies = symbol_boxes(root) if bodies is None else bodies
    out = [{"kind": "wire", "tag": "wire", "node": n, "text": "wire",
            "at": ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, 0), "box": seg_box(a, b)}
           for a, b, n in segs]
    out += list(its)
    out += [b for b in bodies if b["tag"] == "body"]
    return out


def _inside_frame(f, b) -> bool:
    return (b[0] >= f[0] - FRAME_TOL and b[1] >= f[1] - FRAME_TOL
            and b[2] <= f[2] + FRAME_TOL and b[3] <= f[3] + FRAME_TOL)


def _meets_frame(f, b) -> bool:
    return not (b[2] <= f[0] + FRAME_TOL or b[0] >= f[2] - FRAME_TOL
                or b[3] <= f[1] + FRAME_TOL or b[1] >= f[3] - FRAME_TOL)


def frame_clashes(root, its=None, segs=None, bodies=None) -> list[tuple]:
    """A frame line drawn THROUGH something. The rule a reader applies without thinking: a box
    round a circuit either contains a thing or it does not, and a rule cutting across a wire or a
    net name says the drawing does not mean what it looks like."""
    rows = frame_rects(root)
    if not rows:
        return []
    titles = {id(r[2]) for r in rows if r[2] is not None}
    objs = [q for q in drawn_items(root, its, segs, bodies) if id(q["node"]) not in titles]
    out = []
    for node, f, _t, _o in rows:
        for q in objs:
            if _meets_frame(f, q["box"]) and not _inside_frame(f, q["box"]):
                out.append((q, {"kind": "frame", "tag": "frame", "node": node,
                                "text": "frame", "at": (f[0], f[1], 0), "box": tuple(f)}))
    return out


def fit_frames(root, verbose: bool = False) -> int:
    """Grow every frame to hold what was actually DRAWN inside it.

    **This lives here, not in the generator, because HERE is where things move.** It was written
    as a step of schgen_k and ran last -- last within schgen_k. Then `schannotate_k --apply`
    re-tidied the sheet, slid one `CANL` port a further 6 mm, and saved: the frame no longer held
    its own drawing and nothing looked again. A rule enforced by one writer is not enforced. Every
    caller reaches this through `relieve()`, so anything that can move text refits the frames it
    moved text out of, and `clashes_split` reports any that could not be fitted.
    """
    rows = frame_rects(root)
    if not rows:
        return 0
    titles = {id(r[2]) for r in rows if r[2] is not None}
    boxes = [q["box"] for q in drawn_items(root) if id(q["node"]) not in titles]

    def holds(outer, inner):
        return (outer[0] <= inner[0] and outer[1] <= inner[1]
                and outer[2] >= inner[2] and outer[3] >= inner[3])

    groups = [r for r in rows if any(s is not r and holds(r[1], s[1]) for s in rows)]
    blocks = [r for r in rows if r not in groups]

    def refit(row, extra=()):
        node, f, title, (dx, dy) = row
        g, spill = list(f), 0
        for b in list(boxes) + list(extra):
            if not _meets_frame(f, b) or _inside_frame(f, b):
                continue
            if max(f[0] - b[0], f[1] - b[1], b[2] - f[2], b[3] - f[3]) > FRAME_GROW:
                spill += 1                     # a wire genuinely LEAVING the block; not ours
                continue
            g = [min(g[0], b[0] - FRAME_PAD), min(g[1], b[1] - FRAME_PAD),
                 max(g[2], b[2] + FRAME_PAD), max(g[3], b[3] + FRAME_PAD)]
        g = [min(g[0], f[0]), min(g[1], f[1]), max(g[2], f[2]), max(g[3], f[3])]
        if all(abs(g[i] - f[i]) < 1e-6 for i in range(4)):
            return 0, spill
        kd.first(node, "start")[1:] = [round(g[0], 4), round(g[1], 4)]
        kd.first(node, "end")[1:] = [round(g[2], 4), round(g[3], 4)]
        if title is not None:
            kd.first(title, "at")[1:3] = [round(g[0] + dx, 4), round(g[1] - dy, 4)]
        row[1] = g
        return 1, spill

    grown = spilled = 0
    for row in blocks:
        a, b = refit(row)
        grown += a
        spilled += b
    for row in groups:                          # a group must still hold its now-bigger blocks
        a, b = refit(row, extra=[r[1] for r in blocks if _meets_frame(row[1], r[1])])
        grown += a
        spilled += b
    rs = [r[1] for r in blocks]
    clash = sum(1 for i in range(len(rs)) for j in range(i + 1, len(rs))
                if _meets_frame(rs[i], rs[j]))
    if verbose and (grown or spilled or clash):
        print(f"   frames: grew {grown} to fit their own drawing"
              + (f", {spilled} run(s) leave the block and were left alone" if spilled else "")
              + (f", {clash} FRAME PAIR(S) NOW OVERLAP" if clash else ""))
    return grown


def relieve(root, verbose: bool = False, rounds: int = 4) -> tuple[int, int, list]:
    """Relieve repeatedly: moving one label frees the neighbour that was blocking the next, so a
    single pass leaves work on the table (78 -> 7 -> 1 on Stratos 2 comms). Stops as soon as a
    round achieves nothing, so a sheet that is already clean costs one scan."""
    total = 0
    for _ in range(max(1, rounds)):
        moved, _left, _pairs = _relieve_once(root, verbose)
        total += moved
        if not moved:
            break
    # LAST, and last for the whole chain: every writer reaches the tidy pass through here, so the
    # frames are refitted after whatever just moved -- see fit_frames for the run where they were
    # not. The verdict is then taken once, over every class.
    total += fit_frames(root, verbose)
    left, pairs = clashes_split(root)
    return total, left, pairs


def clashes_split(root):
    """THE verdict on whether this sheet reads. One definition, every class of object that is
    drawn: text against text, text on a symbol, a name on a wire (someone else's or its own
    stub), and a frame line through any of them. A class this function does not know about is a
    class the whole toolchain is blind to -- which is how a port came to sit on three GND wires
    and a frame to cut across eight more while every gate reported the sheet clean."""
    its, bodies, segs = items(root), symbol_boxes(root), wire_segs(root)
    bad = (clashes(its) + label_on_symbol(root, its, bodies) + prop_on_symbol(root, its, bodies)
           + label_on_wire(root, its, segs) + frame_clashes(root, its, segs, bodies))
    return len(bad), bad


def _flip_side(node) -> bool:
    """Swap a label's box to the other side of its own anchor, in place.

    `justify` sets which side of the anchor the box is drawn on; the `at` angle only chooses
    horizontal or vertical, and 0/180 render identically (E12.8). So flipping the justify token
    moves the BOX without moving the anchor a micron: no wire is grown, no endpoint moves, and
    there is nothing here that could bond one net to another. That makes it the cheapest relief
    move available, and usually the right one -- the generator picks a label's side from its
    wire's own direction, and it keeps ONE direction per point, so wherever several wires meet a
    point the last one processed decides, and the box can end up laid back over the wire it came
    from and into whatever symbol is on that side.
    """
    ef = kd.first(node, "effects")
    if ef is None:
        return False
    ju = kd.first(ef, "justify")
    if ju is None:
        ef.append(kd.S("justify", Sym("right")))
        return True
    toks = [str(v) for v in kd.atoms(ju)]
    if "right" in toks:
        toks = ["left" if t == "right" else t for t in toks]
    elif "left" in toks:
        toks = ["right" if t == "left" else t for t in toks]
    else:
        toks.append("right")
    ju[1:] = [Sym(t) for t in toks]
    return True


def _try_flip(m, others, bodies, wire_free=None) -> bool:
    """Relieve a label by flipping its box side, if that side is clear. See _flip_side."""
    x, y, r = m["at"]
    flipped = (int(r) + 180) % 360
    nb = text_box(m["text"], x, y, flipped, extra=BOX_EXTRA if m["tag"] != "label" else 0.0)
    if any(overlap(nb, q["box"]) for q in others):
        return False
    if any(overlap(nb, bdy["box"], pad=0.0) for bdy in bodies):
        return False
    if wire_free is not None and not wire_free(nb):
        return False
    if not _flip_side(m["node"]):
        return False
    m["at"], m["box"] = (x, y, flipped), nb
    return True


def _relieve_once(root, verbose: bool = False) -> tuple[int, int, list]:
    """Slide colliding labels outward along their own stub, growing the wire to follow.

    Returns (moved, still_overlapping, remaining_pairs).
    """
    its = items(root)
    bodies = symbol_boxes(root)
    segs = wire_segs(root)
    find = net_groups(root, its, segs)
    bad = (clashes(its) + label_on_symbol(root, its, bodies) + prop_on_symbol(root, its, bodies)
           + label_on_wire(root, its, segs, find))
    if not bad:
        return 0, 0, []
    pts = anchors(root)

    # only a LABEL moves here; a symbol's Reference/Value belongs to the symbol's own placement
    movers = []
    for a, b in bad:
        for q in (a, b):
            if q["kind"] == "label" and not any(q is m for m in movers):
                movers.append(q)

    moved = 0
    for m in movers:
        x, y, r = m["at"]
        d = DIRS.get(int(r) % 360)
        if d is None:
            continue
        others = [q for q in its if q is not m]
        g = find(_key((x, y)))
        foreign = [(a, b) for a, b, _n in segs if find(_key(a)) != g]
        own = own_stub_run(segs, x, y)

        def wire_free(box, at=None, _f=foreign, _own=own) -> bool:
            """No wire drawn through this box: nobody else's, and not its own stub either.

            A label's own NET running under it is how every stub is drawn -- the chevron overhangs
            the pin on purpose -- but the stub it hangs from must run the other way, or the name is
            printed along the wire it names. `at` gives the candidate anchor, so the own-stub run
            is measured from where the label would be, not from where it is.
            """
            if any(_seg_in_box(a, b, box) for a, b in _f):
                return False
            if _own is not None:
                a0, b0 = _own
                if at is not None:                # the stub is being redrawn to the new anchor
                    L = ((b0[0] - at[0]) ** 2 + (b0[1] - at[1]) ** 2) ** 0.5
                    if L <= CHEVRON + 0.6:
                        return True
                    off = CHEVRON + 0.3
                    a0 = (at[0] + (b0[0] - at[0]) / L * off, at[1] + (b0[1] - at[1]) / L * off)
                if _seg_in_box(a0, b0, box):
                    return False
            return True

        stuck = (any(overlap(m["box"], q["box"]) for q in others)
                 or any(overlap(m["box"], bdy["box"], pad=0.0) for bdy in bodies)
                 or not wire_free(m["box"], (x, y)))
        if not stuck:
            continue                                    # its partner moved and cleared them both
        if _try_flip(m, others, bodies, lambda bx: wire_free(bx, (x, y))):
            if verbose:
                print(f"   flipped {m['text']:<20} to the other side of its anchor")
            moved += 1
            continue
        def slide_along() -> bool:
            """Move the name ALONG a wire it already sits on, editing no wire at all.

            The anchor never leaves the wire, so connectivity cannot change -- this is the only
            move in this file that touches nothing but the label's own `at`. It is also the only
            move available to a name that is not at a free end: the router's captions sit mid-run,
            and `BUZZ_GATE` sits where two collinear wires meet, so growing its stub would have
            overlapped the wire continuing past it (an overlap MERGES them) and the pass gave up
            with another net's wire drawn through the box.
            """
            hosts = [(a, b) for a, b, _n in segs if _pt_seg_dist((x, y), a, b) < TOUCH_MM]
            for (ax, ay), (bx2, by2) in hosts:
                L = ((bx2 - ax) ** 2 + (by2 - ay) ** 2) ** 0.5
                if L < 2 * STEP:
                    continue
                ux, uy = (bx2 - ax) / L, (by2 - ay) / L
                for k in sorted(range(-int(L // STEP), int(L // STEP) + 1), key=abs):
                    if k == 0:
                        continue
                    nx, ny = x + ux * STEP * k, y + uy * STEP * k
                    t = (nx - ax) * ux + (ny - ay) * uy
                    if not (STEP * 0.5 <= t <= L - STEP * 0.5):
                        continue                        # stay on the span, clear of both ends
                    nb = text_box(m["text"], nx, ny, r,
                                  extra=BOX_EXTRA if m["tag"] != "label" else 0.0)
                    if any(overlap(nb, q["box"]) for q in others):
                        continue
                    if any(overlap(nb, bdy["box"], pad=0.0) for bdy in bodies):
                        continue
                    if not wire_free(nb, None):
                        continue
                    # the ANCHOR decides what this name is attached to; keep it off everyone else's
                    if any(_pt_seg_dist((nx, ny), a2, b2) < TOUCH_MM for a2, b2 in foreign):
                        continue
                    at = kd.first(m["node"], "at")
                    at[1:] = [round(nx, 4), round(ny, 4), r]
                    m["at"], m["box"] = (nx, ny, r), nb
                    if verbose:
                        print(f"   slid   {m['text']:<20} {abs(STEP * k):>5.2f} mm along its wire")
                    return True
            return False

        end, node = _own_stub(segs, x, y)
        if node is None:
            if slide_along():
                moved += 1
            elif verbose:
                print(f"   BOXED IN  {m['text']:<20} -- mid-wire, nowhere along it to go")
            continue
        ends = [tuple(float(v) for v in kd.atoms(xy))
                for xy in kd.all_(kd.first(node, "pts"), "xy")]
        fixed = next((q for q in ends
                      if abs(q[0] - end[0]) > 1e-6 or abs(q[1] - end[1]) > 1e-6), None)
        if fixed is None:
            continue                                    # a degenerate stub; not ours to fix
        # Every legal slide, then the BEST of them -- not the first. Nearest-first stops at a
        # position that clears the text pile while still lying across a rail; the cost that has
        # to rank ahead of distance is how many wires the stub crosses on its way out.
        cands = []
        for k in range(1, MAX_STEPS + 1):
            nx, ny = x + d[0] * STEP * k, y + d[1] * STEP * k
            nb = text_box(m["text"], nx, ny, r, extra=BOX_EXTRA if m["tag"] != "label" else 0.0)
            if any(overlap(nb, q["box"]) for q in others):
                continue
            if any(overlap(nb, bdy["box"], pad=0.0) for bdy in bodies):
                continue                                # would sit across a symbol's pins
            if not wire_free(nb, (nx, ny)):
                continue                                # would sit across a wire, theirs or its own
            # the lengthened stub must not be driven through somebody's text ...
            run = inflate(seg_box((x, y), (nx, ny)), 0.2)
            if any(overlap(run, q["box"], pad=0.0) for q in others if q["kind"] == "prop"):
                continue
            # ... nor, far more importantly, into another net. See the module docstring: this is
            # the check whose absence merged USB_DN_J and USB_DP_J while reporting a tidy sheet.
            cost = _clear_run(fixed, (nx, ny), node, segs, pts, skip=(fixed, (x, y)))
            if cost is None:
                continue
            cands.append((cost, k, nx, ny, nb))
        if cands:
            cost, k, nx, ny, nb = min(cands)
            at = kd.first(m["node"], "at")
            at[1:] = [round(nx, 4), round(ny, 4), r]
            for xy in kd.all_(kd.first(node, "pts"), "xy"):
                a0 = kd.atoms(xy)
                if abs(float(a0[0]) - end[0]) < 1e-6 and abs(float(a0[1]) - end[1]) < 1e-6:
                    xy[1:] = [round(nx, 4), round(ny, 4)]
                    break
            m["at"], m["box"] = (nx, ny, r), nb
            moved += 1
            if verbose:
                print(f"   moved  {m['text']:<20} {STEP * k:>5.2f} mm out"
                      + (f", crossing {cost} wire(s)" if cost else ""))
        elif slide_along():
            moved += 1                     # no stub will reach; move the name along its own wire
        else:
            if verbose:
                print(f"   BOXED IN  {m['text']:<20} at {x:.2f},{y:.2f} -- left where it is")

    moved += _relieve_props(root, segs, bodies, verbose)
    # BOTH halves, the way `bad` was built at the top of this function. Counting only `clashes`
    # here dropped the label-on-symbol half from the verdict, so a pass that had just failed to
    # move three ports off three resistor bodies returned "0 left" -- and schgen_k printed it as
    # the sheet's tidiness result. A gate must tally what it measured, not a subset of it.
    return (moved, *clashes_split(root))


# offsets tried for a crowded Reference/Value, nearest first; a property carries no connectivity
# at all, so unlike a label it may go anywhere that reads as belonging to its symbol
PROP_RING = [(dx * STEP, dy * STEP)
             for r in (2, 3, 4, 5)
             for dx, dy in ((r, 0), (-r, 0), (0, -r), (0, r),
                            (r, -r), (-r, -r), (r, r), (-r, r))]


def _prop_slots(owner, m, bodies):
    """Where a symbol's Reference/Value may go, best first.

    The old ring was measured from the symbol's ORIGIN at 2.5-6.3 mm, which never leaves a big
    IC -- every candidate for `U1`/`RP2350A` was still inside the RP2350's own body. So the
    convention comes first instead: Reference above the body box, Value below it, which is where
    a person would put them and where KiCad's own libraries do. Then the far side, then beside,
    then the original ring as a last resort.
    """
    box = next((b["box"] for b in bodies
                if b["tag"] == "body" and b["node"] is owner), None)
    out = []
    if box is not None:
        x0, y0, x1, y1 = box
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        half = max((m["box"][2] - m["box"][0]) / 2, 0.5)
        hh = max((m["box"][3] - m["box"][1]) / 2, 0.5)
        up = m["tag"] != "Value"                       # Reference above, Value below
        # centred on the edge first, then slid along it: the top-centre of an IC is exactly where
        # its supply pins and their numbers are, so an 8-candidate column there finds nothing.
        fx = (0.5, 0.25, 0.75, 0.0, 1.0)
        near = [(x0 + (x1 - x0) * f, y0 - 1.7 - k * STEP) for k in range(8) for f in fx]
        far = [(x0 + (x1 - x0) * f, y1 + 1.7 + k * STEP) for k in range(8) for f in fx]
        out += (near + far) if up else (far + near)
        fy = (0.5, 0.25, 0.75, 0.0, 1.0)
        for k in range(1, 9):
            for f in fy:
                out.append((x0 - k * STEP - half, y0 + (y1 - y0) * f))
                out.append((x1 + k * STEP + half, y0 + (y1 - y0) * f))
        for k in range(2, 8):                          # the corners, last resort before the ring
            for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
                out.append((cx + sx * ((x1 - x0) / 2 + half + k * STEP),
                            cy + sy * ((y1 - y0) / 2 + hh + k * STEP)))
    ox, oy, _ = _at(owner) if owner is not None else (0.0, 0.0, 0.0)
    out += [(ox + dx, oy + dy) for dx, dy in PROP_RING]
    return out


def _relieve_props(root, segs, bodies=None, verbose: bool = False) -> int:
    """Move a colliding Reference/Value off the pile. Cosmetic by construction: a property's
    position is not read by the netlister, so the only constraints are that it must not land on
    another piece of text, must not sit on a symbol that draws its pin numbers, and must not lie
    across a wire where it would be unreadable."""
    its = items(root)
    bodies = symbol_boxes(root) if bodies is None else bodies
    obst = [b for b in bodies if b["tag"] == "body" or b.get("numbers")]
    bad = clashes(its) + prop_on_symbol(root, its, bodies)
    movers = []
    for a, b in bad:
        for q in (a, b):
            if q["kind"] == "prop" and not any(q is m for m in movers):
                movers.append(q)
    owner_of = {}
    for n in root:
        if isinstance(n, list) and kd.tag(n) == "symbol":
            for pr in kd.all_(n, "property"):
                owner_of[id(pr)] = n
    moved = 0
    for m in movers:
        others = [q for q in its if q is not m]
        if not (any(overlap(m["box"], q["box"]) for q in others)
                or any(overlap(m["box"], b["box"], pad=0.0) for b in obst)):
            continue
        _x, _y, r = m["at"]
        owner = owner_of.get(id(m["node"]))
        # `r` here is the EFFECTIVE rotation (symbol + property, per items()). The property node
        # stores its rotation RELATIVE to its symbol, so writing `r` back would re-orient the text
        # on every rotated symbol -- and 262 of this sheet's 310 symbols are rotated. Keep what
        # the node already holds; this pass moves text, it does not turn it.
        at = kd.first(m["node"], "at")
        a0 = kd.atoms(at)
        stored_r = float(a0[2]) if len(a0) > 2 else 0.0
        d = m.get("dir")
        for bx, by in _prop_slots(owner, m, bodies):
            nx, ny = anchor_for(m["text"], bx, by, d)
            nb = text_box(m["text"], nx, ny, r, centre=d is None)
            if any(overlap(nb, q["box"]) for q in others):
                continue
            if any(overlap(nb, b["box"], pad=0.0) for b in obst):
                continue
            # the text's own LONG axis, not always the horizontal one. Built horizontally for a
            # vertical string this tested a 1.6 mm stub across the box instead of the 6 mm run
            # along it, so `C_IO2` was free to land straight down its own capacitor's wire.
            mx, my = (nb[0] + nb[2]) / 2, (nb[1] + nb[3]) / 2
            spine = (((mx, nb[1]), (mx, nb[3])) if int(r) % 180 else ((nb[0], my), (nb[2], my)))
            if any(_seg_seg_dist(spine[0], spine[1], a, b) < 0.3 for a, b, _n in segs):
                continue                                     # would sit across a wire
            at[1:] = [round(nx, 4), round(ny, 4), stored_r]
            m["at"], m["box"] = (nx, ny, r), nb
            moved += 1
            if verbose:
                print(f"   moved  {m['tag']}={m['text'][:16]:<16} to {nx:.2f},{ny:.2f}")
            break
        else:
            if verbose:
                print(f"   BOXED IN  {m['tag']}={m['text'][:16]:<16} -- left where it is")
    return moved


def report(sch: Path, show: int = 10) -> int:
    doc = kd.Sch(sch)
    its = items(doc.root)
    # ONE definition of "what counts as an overlap" -- clashes_split. This used to keep its own
    # copy, so the CLI audit reported 0 on a sheet the generator had just reported 1 on: the copy
    # predated prop_on_symbol and nobody updated it. A verdict stated in two places drifts.
    _n, bad = clashes_split(doc.root)
    kinds = {}
    for a, b in bad:
        k = tuple(sorted((a["kind"], b["kind"])))
        kinds[k] = kinds.get(k, 0) + 1
    print(f"{sch.name}: {len(its)} visible text item(s), {len(bad)} overlap(s)")
    for k, v in sorted(kinds.items(), key=lambda q: -q[1]):
        print(f"   {' x '.join(k):<18} {v}")
    for a, b in bad[:show]:
        print(f"   {a['text'][:24]:<24} <-> {b['text'][:24]:<24} @ {a['at'][0]:.1f},{a['at'][1]:.1f}")
    return len(bad)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--sch", help="a specific sheet (default: the board's own)")
    ap.add_argument("--apply", action="store_true", help="relieve what can be relieved, in place")
    ap.add_argument("--no-verify", action="store_true",
                    help="skip the kicad-cli netlist before/after check (schgen_k passes this: its "
                         "own netlist-vs-IR verify already covers the same ground)")
    a = ap.parse_args()
    sch = Path(a.sch) if a.sch else kb.paths(a.board)["sch"]
    if not sch.exists():
        sys.exit(f"no sheet at {sch}")
    before = report(sch)
    if not a.apply:
        return 1 if before else 0

    # PROVE IT, do not assert it. Inside schgen_k this pass sits upstream of the netlist-vs-IR
    # check, which is what caught it shorting USB_DN_J to USB_DP_J. Run standalone it had no such
    # backstop, and "the geometry guard is careful" is not evidence -- a shorted net is a perfectly
    # legal schematic and ERC reports nothing. So take the netlist before and after from kicad-cli,
    # which shares no code with this file, and put the sheet back if they differ.
    from kicadcli import KicadCli
    cli = KicadCli()
    net_before = {k: sorted(v) for k, v in cli.netlist(str(sch)).items()} if not a.no_verify else None
    original = sch.read_text(encoding="utf-8")

    doc = kd.Sch(sch)
    moved, left, _ = relieve(doc.root, verbose=True)
    if moved:
        doc.save(sch)
    if moved and net_before is not None:
        net_after = {k: sorted(v) for k, v in cli.netlist(str(sch)).items()}
        if net_after != net_before:
            sch.write_text(original, encoding="utf-8")
            bad = sorted(set(net_before) ^ set(net_after))
            print(f"  REVERTED: the tidy pass changed connectivity ({len(bad)} net(s) differ, "
                  f"e.g. {bad[:4]}). Nothing was saved; this is a bug in the clearance guard.")
            return 2
        print(f"  netlist unchanged across {len(net_before)} nets (kicad-cli)")
    if moved and sch == kb.paths(a.board)["sch"]:
        import schsync_k
        schsync_k.rebaseline(a.board)      # our own write, not a human edit
    print(f"relieved {moved}, {left} overlap(s) remain -> {sch.name}")
    return 1 if left else 0


if __name__ == "__main__":
    raise SystemExit(main())
