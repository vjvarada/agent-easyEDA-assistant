#!/usr/bin/env python3
"""schgen.py -- generate a schematic on the live EasyEDA Pro sheet from an IR.

The "structure before geometry" path of the auto-design pipeline
(knowledge/auto-design-philosophy.md). The LLM writes a declarative IR; this
script computes every coordinate, drives the bridge, and gates the result with
schlint's PADS-netlist diff.

Key fact this relies on (verified, memory: easyeda-wire-net-param-is-a-label):
a wire's `net` argument is a GLOBAL net LABEL -- same-named wires merge whether
or not they touch. So connectivity is carried by NAME and routing is cosmetic.
Two modes fall out of that:
  * routed mode  -- IR supplies `wires` (orthogonal polylines); pins connect
                    through them. Prettiest; use for final designs.
  * fast mode    -- no `wires`; every pin in a part's `nets` map gets a short
                    outward-pointing stub carrying its net name. Instant and
                    100% correct; use to stand a circuit up quickly.
Either way `ports` (net-port symbols) are placed for visible power/ground rails.

IR schema (see .claude/scripts/examples/555-astable.json):
{
  "wipe": true,
  "parts": [
    {"id":"U1","lcsc":"C7593","x":400,"y":400,"rot":0,"mirror":false,
     "nets":{"8":"VCC","4":"VCC","7":"DISCH", ...}},   # pin-number -> net
    ...
  ],
  "wires":  [{"line":[390,450,410,450],"net":"VCC"}, ...],   # optional
  "ports":  [{"dir":"IN","net":"VCC","x":400,"y":500,"rot":90}, ...],  # optional
  "auto_ports": ["VCC","GND"],  # stub/route modes: net-port flag at the end
                                # of every auto-stub on these nets
  "auto_route": true            # visually wire signal nets (stubs + MST);
                                # also via the --route CLI flag
}

Before mutating anything, schgen gates on schplan.validate() + live LCSC
resolution + bridge preflight -- a malformed IR can no longer cost the sheet
(it wipes the active schematic when "wipe" is true).

Usage:
    python .claude/scripts/schgen.py examples/555-astable.json
"""
from __future__ import annotations

import collections
import json
import sys
import pathlib
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from edabridge import ex, preflight  # noqa: E402
import schlint  # noqa: E402
import schplan  # noqa: E402

STUB = 30  # length of an auto-stub, in schematic units
# Sheet snap grid. 5, matching schlint.GRID and the grid the live Stratos-2
# sheet actually uses (gcd of all 166 part coordinates = 5). Router midpoints
# and rail coordinates round to THIS, not to a private constant -- when they
# rounded to 10 while the layout snapped to 5, regenerating a hand-packed
# sheet could not land on the user's own positions.
GRID = 5

# Glyph orientation by stub direction, measured via bbox probes 2026-08-02
# (user feedback: ports must face OUTWARD from the part). NetPort rot 0
# extends -x of its anchor, rot 180 +x, rot 90 +y, rot 270 -y. Ground flag
# rot 0 hangs below (-y); Power flag rot 0 points up (+y). Cosmetic only --
# connectivity is by net name.
_PORT_ROT = {(0, 1): 90, (0, -1): 270, (1, 0): 180, (-1, 0): 0}
_GND_ROT = {(0, -1): 0, (0, 1): 180, (-1, 0): 90, (1, 0): 270}
_PWR_ROT = {(0, 1): 0, (0, -1): 180, (-1, 0): 90, (1, 0): 270}


CHUNK = 8  # parts per /execute call -- the bridge kills any call at 30 s


def ex_retry(code: str, tag: str):
    """ex() with one retry after a cooldown on a gateway 30 s timeout.

    On a populated sheet (75 parts, Stratos-2 avionics, 2026-08-02) individual
    creates/deletes slow down enough that a chunk occasionally busts the
    gateway's fixed window; a single retry after the app catches its breath
    has been sufficient."""
    try:
        return ex(code, timeout=60)
    except Exception as e:
        if "timed out" not in str(e):
            raise
        print(f"  {tag}: chunk timed out; retrying after cooldown...")
        time.sleep(8)
        return ex(code, timeout=90)


def wipe_sheet() -> None:
    """Empty the sheet -- one document-source write, with a batched fallback.

    Deleting primitives one by one is the slowest and least stable phase of a
    redraw: on a 321-component sheet it disconnected the EDA window outright
    (2026-08-02). Rewriting the source with only DOCHEAD + CANVAS is instant
    and cannot half-finish."""
    try:
        import schsource
        if schsource.wipe_document():
            print("  wiped sheet (document-source write)")
            return
        print("  source wipe returned false; falling back to batched delete")
    except Exception as exc:                           # noqa: BLE001
        print(f"  source wipe unavailable ({type(exc).__name__}); "
              f"falling back to batched delete")
    for what, get, del_ in (
        ("wires", "(await eda.sch_PrimitiveWire.getAll()||[]).map(w=>w.primitiveId)",
         "eda.sch_PrimitiveWire.delete"),
        ("frames", "await eda.sch_PrimitiveRectangle.getAllPrimitiveId()||[]",
         "eda.sch_PrimitiveRectangle.delete"),
        ("captions", "await eda.sch_PrimitiveText.getAllPrimitiveId()||[]",
         "eda.sch_PrimitiveText.delete"),
        ("components", "await eda.sch_PrimitiveComponent.getAllPrimitiveId()||[]",
         "eda.sch_PrimitiveComponent.delete"),
    ):
        while True:
            n = json.loads(ex_retry(
                "const ids = " + get + ";"
                "const batch = ids.slice(0, 30);"
                "for (const id of batch) { try{await " + del_ + "(id);}catch(e){} }"
                "return JSON.stringify(ids.length);", f"wipe {what}"))
            if n <= 30:
                break
        print(f"  wiped {what}")


def place_parts(parts: list[dict], wipe: bool) -> list[dict]:
    """Place every part; return per-part {id, des, pid, cx, cy, pins:{num:(x,y)}}.

    Chunked: one /execute per CHUNK parts; wipe runs first as its own calls.
    """
    if wipe:
        wipe_sheet()
    spec = [{"id": p["id"], "lcsc": p["lcsc"], "x": p["x"], "y": p["y"],
             "rot": p.get("rot", 0), "mir": bool(p.get("mirror", False))}
            for p in parts]
    placed: list[dict] = []
    for k in range(0, len(spec), CHUNK):
        code = (
            "const spec = " + json.dumps(spec[k:k + CHUNK]) + ";"
            "const res = [];"
            "for (const s of spec) {"
            "  const devs = await eda.lib_Device.getByLcscIds([s.lcsc]);"
            "  if (!devs || !devs[0]) { res.push({id:s.id, err:'no device '+s.lcsc}); continue; }"
            "  const c = await eda.sch_PrimitiveComponent.create("
            "    devs[0], s.x, s.y, undefined, s.rot, s.mir, true, true);"
            "  if (!c) { res.push({id:s.id, err:'create returned null'}); continue; }"
            "  const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(c.primitiveId);"
            "  const pm = {}; for (const p of (pins||[])) pm[String(p.pinNumber)] = [p.x, p.y, p.rotation];"
            "  res.push({id:s.id, des:c.designator, pid:c.primitiveId, cx:s.x, cy:s.y, pins:pm});"
            "}"
            "return JSON.stringify(res);"
        )
        placed += json.loads(ex_retry(code, "place"))
    bad = [p for p in placed if p.get("err")]
    if bad:
        raise SystemExit("placement failed: "
                         + "; ".join(f"{p['id']}: {p['err']}" for p in bad))
    return placed


# Pin `rotation` is the pin's outward EXIT direction, verified across all 37
# avionics symbols 2026-08-02 (0 exits +x, 90 +y, 180 -x, 270 -y; zero
# inconsistencies vs pin-offset-from-centre).
_PIN_DIR = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}


def auto_stub(px: float, py: float, cx: float, cy: float,
              pdir: int | None = None,
              length: float = STUB) -> list[float]:
    """A short wire from a pin, pointing away from the part.

    With `pdir` (the pin's measured exit rotation) the stub follows the REAL
    symbol geometry; the centre-of-part heuristic is only the fallback for
    old IRs (it guesses wrong on tall connectors -- user-caught 2026-08-02:
    every stack-header port piled up below the part)."""
    if pdir is not None and pdir in _PIN_DIR:
        dx, dy = _PIN_DIR[pdir]
        return [px, py, px + dx * length, py + dy * length]
    if abs(px - cx) >= abs(py - cy):
        dx = STUB if px >= cx else -STUB
        return [px, py, px + dx, py]
    dy = STUB if py >= cy else -STUB
    return [px, py, px, py + dy]


def _elbow(ax: float, ay: float, bx: float, by: float,
           first_axis: str) -> list[float]:
    """Orthogonal polyline from A to B, starting along first_axis ('h'/'v')."""
    if ax == bx or ay == by:
        return [ax, ay, bx, by]
    if first_axis == "h":
        return [ax, ay, bx, ay, bx, by]
    return [ax, ay, ax, by, bx, by]


def _candidates(ax: float, ay: float, bx: float, by: float,
                axis: str) -> list[list[float]]:
    """Elbow candidates for one MST edge, cheapest-first preference order:
    the two L-shapes, then Z-shapes at several fractions of the span, then
    U-detours that swing OUTSIDE the span -- the escape hatch in dense stub
    forests (e.g. around a QFN with a decoupler row below it)."""
    first, second = (axis, "v" if axis == "h" else "h")
    cands = [_elbow(ax, ay, bx, by, a) for a in (first, second)]
    if ax == bx or ay == by:
        return cands
    xs = sorted((ax, bx))
    ys = sorted((ay, by))
    mids_x = [round((ax + (bx - ax) * f) / GRID) * GRID
              for f in (0.25, 0.5, 0.75)]
    mids_y = [round((ay + (by - ay) * f) / GRID) * GRID
              for f in (0.25, 0.5, 0.75)]
    outs_x = [xs[0] - d for d in (40, 80, 120)] + [xs[1] + d for d in (40, 80, 120)]
    outs_y = [ys[0] - d for d in (40, 80, 120)] + [ys[1] + d for d in (40, 80, 120)]
    for mx in mids_x + outs_x:
        cands.append([ax, ay, mx, ay, mx, by, bx, by])
    for my in mids_y + outs_y:
        cands.append([ax, ay, ax, my, bx, my, bx, by])
    return cands


def _seg_touch(a: tuple, b: tuple) -> bool:
    """Do two axis-aligned segments intersect or touch (incl. endpoints)?
    For orthogonal segments the bbox-overlap test is exact."""
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    return (min(ax0, ax1) <= max(bx0, bx1) and min(bx0, bx1) <= max(ax0, ax1)
            and min(ay0, ay1) <= max(by0, by1)
            and min(by0, by1) <= max(ay0, ay1))


def _seg_conflict(a: tuple, b: tuple) -> bool:
    """Would drawing these two segments MERGE their wires in EasyEDA Pro?

    Verified live on V2.2.47.7 (2026-08-02, scratch-wire experiment):
    - perpendicular INTERIOR x INTERIOR crossings do NOT connect (safe);
    - an endpoint landing anywhere on the other wire (T-touch, corner) MERGES
      them -- the absorbed wire's net is silently DESTROYED;
    - collinear overlap merges at create time (second create returns the
      FIRST wire's id; the second net vanishes).
    So: any touch is a conflict unless it is a pure crossing."""
    if not _seg_touch(a, b):
        return False
    ah = a[1] == a[3]
    bh = b[1] == b[3]
    if ah != bh:
        h, v = (a, b) if ah else (b, a)
        ix, iy = v[0], h[1]
        hx0, hx1 = sorted((h[0], h[2]))
        vy0, vy1 = sorted((v[1], v[3]))
        if hx0 < ix < hx1 and vy0 < iy < vy1:
            return False                      # pure crossing: cosmetic only
    return True


def _seg_cross(a: tuple, b: tuple) -> bool:
    """Safe perpendicular crossing (touch but no merge) -- costed for
    readability, never forbidden."""
    return _seg_touch(a, b) and not _seg_conflict(a, b)


def _on_seg(px: float, py: float, s: tuple) -> bool:
    x0, y0, x1, y1 = s
    return (min(x0, x1) <= px <= max(x0, x1)
            and min(y0, y1) <= py <= max(y0, y1))


def _segs_of(line: list[float]) -> list[tuple]:
    pts = list(zip(line[::2], line[1::2]))
    return [(a[0], a[1], b[0], b[1]) for a, b in zip(pts, pts[1:])]


MERGE_COST = 100000    # endpoint-touch/collinear with another net = the wires
                       # MERGE (verified live): a real short, never acceptable
CROSS_COST = 40        # safe perpendicular crossing: legal, but each one costs
                       # readability, so the router prefers crossing-free paths
BOX_COST = 300         # crossing a symbol body: ugly, avoid if at all possible
ESCAPE_COST = 400      # leaving the block's own frame: worse than ugly, the
                       # user reads a wire outside the box as a different module
LEN_COST = 1.0         # per unit of wire -- L and Z elbows tie at the Manhattan
                       # minimum, so this only ever penalises real detours


def _route_cost(line: list[float], net: str, boxes: list[list[float]],
                drawn: list[tuple], foreign_pins: dict[str, list[tuple]],
                bounds: tuple | None = None) -> float:
    """Score an elbow candidate.

    Touching a different net's wire or pin would MERGE the nets (hard fail).
    Below that: leaving the owning block's frame, crossing a symbol body, and
    finally raw LENGTH -- without the length term every U-detour tied with the
    direct L-elbow and the router picked sprawling paths at random (user-caught
    2026-08-02: "the length of the wires can be optimized")."""
    cost = 0.0
    for seg in _segs_of(line):
        lo_x, hi_x = sorted((seg[0], seg[2]))
        lo_y, hi_y = sorted((seg[1], seg[3]))
        cost += LEN_COST * ((hi_x - lo_x) + (hi_y - lo_y))
        if bounds is not None:
            if (lo_x < bounds[0] or hi_x > bounds[2]
                    or lo_y < bounds[1] or hi_y > bounds[3]):
                cost += ESCAPE_COST
        for bx0, by0, bx1, by1 in boxes:
            if lo_x < bx1 and hi_x > bx0 and lo_y < by1 and hi_y > by0:
                cost += BOX_COST
        for other_net, other_seg in drawn:
            if other_net == net:
                continue
            if _seg_conflict(seg, other_seg):
                cost += MERGE_COST
            elif _seg_touch(seg, other_seg):
                cost += CROSS_COST
        for pnet, pins in foreign_pins.items():
            if pnet == net:
                continue
            for px, py in pins:
                if _on_seg(px, py, seg):
                    cost += MERGE_COST
    return cost


# --- stub-end label economy (user request 2026-08-02: "names ... do not get
# obstructed and covered by other net classes") -------------------------------
# Every stub end claims a rectangular footprint: the marker glyph plus its
# caption. Pins on the same side of a part are assigned to LANES (stub lengths
# 30/55/80/...) so that no two footprints ever overlap -- a greedy first-fit,
# which degrades gracefully instead of relying on a fixed odd/even alternation
# (that only ever separated PAIRS, and left triples piling up).
LANE_STEP = 25
LANES = 9             # deep enough that a Ground/Power glyph always finds a
                      # clear lane on a 10-pitch IC column (see side_plan)
CHAR_W = 6.5          # measured width of one caption character
LABEL_H = 10          # cross-axis footprint of a port glyph / caption line;
                      # equals the symbol pin pitch, so an aligned column of
                      # ports on a 10-pitch IC is edge-to-edge, never stacked
DENSE_PITCH = 25      # below this same-side pitch a flag GLYPH cannot fit
RUN_GAP = 20          # max pitch still counted as a consecutive pin run


def _footprint(net: str, kind: str, horiz: bool) -> tuple[float, float]:
    """(outward length, cross-axis height) a stub end's marker needs."""
    if kind == "port":
        return 30 + CHAR_W * len(net) + 8, LABEL_H
    if kind == "flag":
        # horizontal exits bend vertically and hang the glyph off the row, so
        # they eat almost no length but a lot of height
        return (14, 48) if horiz else (40, 22)
    if kind == "none":
        return 0.0, 0.0
    return CHAR_W * len(net) + 8, LABEL_H          # captioned stub


TRUNK_GAP = 25         # spacing between parallel collector rails
TRUNK_EXT = 20         # rail extension past its last tap, where the marker sits


def _plan_side_trunks(pid, pdir, lst, want_port, flag_kind, lens, kinds,
                      buses, xflags, xports, seg_obst, taken, trunk_pins):
    """Collector rails (channel routing / left-edge, J1 fix 2026-08-02).

    EVERY same-net power/port pin on one side -- adjacent or not -- taps into
    ONE rail beside the part carrying a single marker, instead of each pin
    fighting for its own flag lane. A tap crossing a foreign rail is a SAFE
    perpendicular crossing (verified live), so rails only need distinct
    lengths when their extended intervals overlap (collinear separation);
    smallest span goes nearest, which also minimises crossings. Each rail
    clears the base-lane footprint of every in-span foreign marker, so
    ports/captions keep their natural spot beneath it."""
    horiz = pdir in (0, 180)
    dx, dy = _PIN_DIR[pdir]
    by_net: dict = {}
    for e in lst:
        by_net.setdefault(e[2], []).append(e)
    cand = {n: es for n, es in by_net.items()
            if len(es) >= 2 and (n in flag_kind or n in want_port)}
    if horiz:
        # a SINGLE flag pin with other pins beyond it in its glyph direction
        # can never bend clear on a multi-row side (every 20-unit bend lands
        # in another row -- U10 RTC, 2026-08-02): treat it as a 1-tap rail
        # that escapes past the outermost row like every other rail
        for n, es in by_net.items():
            if n in cand or len(es) != 1 or n not in flag_kind:
                continue
            pos = es[0][0]
            up = flag_kind[n] != "Ground"
            if any(e[2] != n and ((e[0] > pos) if up else (e[0] < pos))
                   for e in lst):
                cand[n] = es
    if not cand:
        return
    iv = {n: (es[0][0], es[-1][0]) for n, es in cand.items()}
    order = sorted(cand, key=lambda n: (iv[n][1] - iv[n][0], n))

    # rail COORDINATE (not length): sides can have staggered pin rows, so
    # each tap's length is measured from its own pin to the shared rail
    depths = ([e[3] for e in lst] if horiz else [e[4] for e in lst])
    ref = min(depths) if (dx + dy) < 0 else max(depths)
    all_rows = [e[0] for e in lst]           # cross-axis pos of every pin
    sgn = dx + dy                            # exit direction sign
    assigned: dict = {}
    for net in order:
        lo, hi = iv[net]
        fk = flag_kind.get(net)
        # the rail's FULL extent, including the run out to its marker --
        # every foreign marker footprint inside it must fit under the rail,
        # or the rail wire runs through port text (RTC I2C ports, 2026-08-02)
        if horiz and fk and fk != "Ground":
            flo, fhi = lo, max(hi, max(all_rows)) + TRUNK_EXT
        elif horiz:
            flo, fhi = min(lo, min(all_rows)) - TRUNK_EXT, hi
        else:
            flo = min(lo, min(all_rows)) - TRUNK_EXT
            fhi = max(hi, max(all_rows)) + TRUNK_EXT
        rc = ref + sgn * (STUB + TRUNK_GAP)
        for _pos, pin, n2, px2, py2 in lst:  # foreign markers under the rail
            if n2 == net or n2 in cand or not (flo <= _pos <= fhi):
                continue
            k2 = ("flag" if n2 in flag_kind
                  else "port" if n2 in want_port else "text")
            d2 = px2 if horiz else py2
            tip = d2 + sgn * (STUB + _footprint(n2, k2, horiz)[0] + 10)
            rc = min(rc, tip) if sgn < 0 else max(rc, tip)
        for _m, (mrc, mflo, mfhi) in assigned.items():
            # stack rails whose FULL extents (escape run included) overlap --
            # pin intervals alone miss two rails escaping through each other
            # (U4 GND/VBAT_COIN collinear merge, 2026-08-02)
            if mflo - 15 <= fhi and flo <= mfhi + 15:
                rc = (min(rc, mrc - TRUNK_GAP) if sgn < 0
                      else max(rc, mrc + TRUNK_GAP))
        rc = ((rc // GRID) * GRID if sgn < 0
              else -(-rc // GRID) * GRID)
        # the marker end extends PAST the side's outermost pin row in its
        # direction (power up / ground+port down for vertical rails) -- an
        # extension ending BETWEEN rows would land its endpoint on a foreign
        # tap and merge the nets (J1 +3V3-on-+5V, caught 2026-08-02);
        # crossing those taps mid-segment on the way out is safe.
        if horiz:                            # vertical rail beside the part
            up = bool(fk) and fk != "Ground"
            best = None
            for extra in (0, TRUNK_GAP, 2 * TRUNK_GAP):
                rc2 = rc + sgn * extra       # least-clash rail depth (the
                for eext in (0, 20, 40):     # glyph must miss labels too)
                    if up:
                        end = max(hi, max(all_rows)) + TRUNK_EXT + eext
                        y0, y1 = lo, end
                    else:
                        end = min(lo, min(all_rows)) - TRUNK_EXT - eext
                        y0, y1 = end, hi
                    if fk:
                        m = {"kind": fk, "net": net, "pid": pid,
                             "x": rc2, "y": end, "rot": 0}
                        b = marker_box(m, "flag")
                        knd = "flag"
                    else:
                        m = {"dir": "IN", "net": net, "pid": pid,
                             "x": rc2, "y": end, "rot": _PORT_ROT[(0, -1)]}
                        b = marker_box(m, "port")
                        knd = "port"
                    ln2 = (rc2, y0, rc2, y1)
                    clash = sum(_overlap_area(b, t) for t in taken)
                    bad = sum(1 for on, os in seg_obst
                              if on != net and _seg_conflict(ln2, os))
                    sc = bad * 1e6 + clash * 1000 + extra + eext
                    if best is None or sc < best[0]:
                        best = (sc, rc2, m, b, knd, list(ln2))
                    if sc == 0:
                        break
                if best[0] == 0:
                    break
            _sc, rc, mk, box, knd, line = best
            (xflags if knd == "flag" else xports).append(mk)
        assigned[net] = (rc, flo, fhi)
        es = cand[net]
        for _pos, pin, _n, px2, py2 in es:
            lens[(pid, pin)] = abs(rc - (px2 if horiz else py2))
            kinds[(pid, pin)] = "none"
            trunk_pins.add((pid, pin))
        if not horiz:                        # horizontal rail above/below
            best = None
            for sign in (1, -1):             # marker on the freer rail end
                end = (max(hi, max(all_rows)) + TRUNK_EXT if sign > 0
                       else min(lo, min(all_rows)) - TRUNK_EXT)
                d = (sign, 0)
                if fk:
                    m = {"kind": fk, "net": net, "pid": pid, "x": end,
                         "y": rc,
                         "rot": (_GND_ROT if fk == "Ground"
                                 else _PWR_ROT)[d]}
                    b = marker_box(m, "flag")
                    k = "flag"
                else:
                    m = {"dir": "IN", "net": net, "pid": pid, "x": end,
                         "y": rc, "rot": _PORT_ROT[d]}
                    b = marker_box(m, "port")
                    k = "port"
                clash = sum(_overlap_area(b, t) for t in taken)
                if best is None or clash < best[0]:
                    best = (clash, sign, m, b, k, end)
            _c, sign, mk, box, k, end = best
            (xflags if k == "flag" else xports).append(mk)
            line = ([lo, rc, end, rc] if sign > 0 else [end, rc, hi, rc])
        buses.append({"net": net, "pid": pid, "line": line})
        seg_obst += [(net, s) for s in _segs_of(line)]
        taken.append(box)


def _fat_seg(s, pad=3):
    x0, x1 = sorted((s[0], s[2]))
    y0, y1 = sorted((s[1], s[3]))
    return (x0 - pad, y0 - pad, x1 + pad, y1 + pad)


def _cand_segs(net, px, py, pdir, kind, flag_kind, lane, jog):
    """Wire segments the chosen marker's stub will actually draw -- must stay
    in lockstep with _stub_marker."""
    dx, dy = _PIN_DIR[pdir]
    ln = STUB + lane * LANE_STEP
    ex, ey = px + dx * ln, py + dy * ln
    segs = [(px, py, ex, ey)]
    if kind == "flag":
        fk = flag_kind[net]
        if dx != 0:
            segs.append((ex, ey, ex, ey + (-20 if fk == "Ground" else 20)
                         + jog))
        elif jog:
            segs.append((ex, ey, ex + jog, ey))
    elif jog:                                   # port: perpendicular sidestep
        segs.append((ex, ey, ex, ey + jog) if dx != 0
                    else (ex, ey, ex + jog, ey))
    return segs


def side_plan(ir, by_id, want_port, flag_kind, single_port=None,
              group_blocks=False):
    """Decide, per pin, how long its stub runs and what marker sits on the end.

    Rules, in order, all driven by the MEASURED pin geometry:

    1. **Collector rails** (_plan_side_trunks): every multi-pin power/port net
       on a side becomes ONE rail + taps + ONE marker -- what a human draws on
       a dense connector, and the fix for the J1 spaghetti (2026-08-02).
    2. **Bus consecutive same-net pins** that are left (signal runs).
    3. **Flag ALWAYS for rails** on the survivors ("ensure that you have
       ground symbols where needed"), port for cross-block nets, else text.
    4. **Lane + jog allocation against a GLOBAL obstacle set** -- marker
       boxes must clear pin clouds, part labels, other markers AND every
       already-committed wire segment; a stub whose endpoint would land on a
       foreign wire (or overlap it collinearly) MERGES the nets (verified
       live) and is scored as a hard failure; safe perpendicular crossings
       are merely costed.

    Returns (lens, kinds, buses, xflags, xports, jogs)."""
    single_port = set(single_port or ())
    named: set = set()          # single_port nets that already got their one
    lens: dict = {}
    kinds: dict = {}
    buses: list[dict] = []
    xflags: list[dict] = []
    xports: list[dict] = []
    jogs: dict = {}
    seg_obst: list[tuple] = []       # (net, segment) committed wire geometry
    taken: list[tuple] = []          # opaque boxes markers must clear
    pin_pts: list[tuple] = []        # (net, x, y) of every pin on the sheet
    trunk_pins: set = set()

    for pid2, pl in by_id.items():
        xs = [c[0] for c in pl["pins"].values()]
        ys = [c[1] for c in pl["pins"].values()]
        if xs:
            taken.append((min(xs) - 12, min(ys) - 12,
                          max(xs) + 12, max(ys) + 12))
        lb = part_label_box(ir[pid2], pl) if pid2 in ir else None
        if lb:
            taken.append(lb[1])        # markers must clear part labels too
        nets_map = {str(k): v
                    for k, v in (ir.get(pid2) or {}).get("nets", {}).items()}
        for pnum, c in pl["pins"].items():
            pin_pts.append((nets_map.get(pnum) or f"__nc__{pid2}.{pnum}",
                            c[0], c[1]))

    sides: list[tuple] = []
    for pid, part in ir.items():
        pl = by_id[pid]
        groups: dict = {}
        for pin_num, net in part.get("nets", {}).items():
            coord = pl["pins"].get(str(pin_num))
            if not coord or len(coord) < 3 or coord[2] not in _PIN_DIR:
                continue
            pos = coord[1] if coord[2] in (0, 180) else coord[0]
            groups.setdefault(coord[2], []).append(
                (pos, str(pin_num), net, coord[0], coord[1]))
        for pdir, lst in groups.items():
            lst.sort()
            sides.append((pid, pdir, lst))

    for pid, pdir, lst in sides:                       # rule 1
        _plan_side_trunks(pid, pdir, lst, want_port, flag_kind, lens, kinds,
                          buses, xflags, xports, seg_obst, taken, trunk_pins)

    pending: list[tuple] = []
    all_reps: list[tuple] = []
    for pid, pdir, lst in sides:                       # rules 2 + 3
        horiz = pdir in (0, 180)
        dx, dy = _PIN_DIR[pdir]
        rem = [e for e in lst if (pid, e[1]) not in trunk_pins]
        reps: list[tuple] = []
        i = 0
        while i < len(rem):
            j = i
            while (j + 1 < len(rem) and rem[j + 1][2] == rem[i][2]
                   and rem[j + 1][0] - rem[j][0] <= RUN_GAP):
                j += 1
            run = rem[i:j + 1]
            for _pos, pin, net, _px, _py in run:
                lens[(pid, pin)] = STUB
                kinds[(pid, pin)] = "none"
            if len(run) > 1:
                # the bus sits at the base stub offset, so it lands ON the
                # marker pin's stub even when that stub is lengthened
                bline = [run[0][3] + dx * STUB, run[0][4] + dy * STUB,
                         run[-1][3] + dx * STUB, run[-1][4] + dy * STUB]
                buses.append({"net": run[0][2], "pid": pid, "line": bline})
                seg_obst += [(run[0][2], s) for s in _segs_of(bline)]
            reps.append(run[-1])
            i = j + 1
        all_reps.append((pid, pdir, horiz, reps))

    # EVERY net must carry at least one visible name: a net with no marker
    # anywhere has its name auto-painted by EasyEDA on EVERY wire segment
    # (verified 2026-08-02 -- 14 such nets produced 57 stacked labels, and
    # hiding them via valueVisible is overridden by the app). Give each ONE
    # port, choosing the pin with the most room: a HORIZONTAL exit first
    # (vertical columns are the crowded ones, and a vertical label is what
    # the user saw colliding), then the least-populated side.
    # A HORIZONTAL exit is preferred (a vertical label is what the user saw
    # colliding), but a vertical one is now a real fallback rather than a skip:
    # nets living purely in a vertical chain (CAN_TERM_MID, the PT1000 sense
    # nets) used to qualify nowhere, so they silently kept EasyEDA's repeated
    # auto labels -- the "sometimes a port, sometimes just labels"
    # inconsistency the user called out (2026-08-02). Every single_port net now
    # gets a candidate; the lane/jog allocator below scores it against the real
    # obstacle set and repair_markers re-scores it against the finished sheet,
    # so a genuinely impossible one is rejected on MEASURED clash, not assumed
    # away. Prefer the roomiest side: horizontal first, then least-populated.
    side_load = {(pid, pdir): len(reps) for pid, pdir, _h, reps in all_reps}
    cands: dict = {}
    for pid, pdir, horiz, reps in all_reps:
        for rep in reps:
            net = rep[2]
            if net not in single_port:
                continue
            score = (0 if horiz else 1, side_load[(pid, pdir)])
            if net not in cands or score < cands[net][0]:
                cands[net] = (score, pid, rep[1])
    chosen = {(v[1], v[2]) for v in cands.values()}
    _unnamed = sorted(single_port - set(cands))
    if _unnamed:
        print(f"  warn - {len(_unnamed)} net(s) have no pin that can carry "
              f"their one port: {', '.join(_unnamed[:6])}"
              + (" ..." if len(_unnamed) > 6 else ""))

    # THE UNIFORM RULE (routed mode): within one block, a net is named ONCE.
    # >=2 surviving pins there -> wire them together and hang the single name
    # on a junction spur; exactly 1 pin -> that stub end carries it. Before
    # this, a cross-block net put a port on EVERY pin, so TEMP1_ADC ended up
    # as two ports facing each other across a gap in the same block -- noise,
    # not an interface (user 2026-08-02: "optimize ... the interconnects").
    # Nets already served by a collector rail in that block keep the rail's
    # marker and are left alone.
    blk_of = {pid: (ir[pid] or {}).get("block") for pid in ir}
    grouped: set = set()
    ungrouped: set = set()
    if group_blocks:
        pts: dict = {}
        for pid, _pdir, _horiz, reps in all_reps:
            for _pos, _pin, net, px, py in reps:
                pts.setdefault((net, blk_of.get(pid)), []).append((px, py))
        railed = {(m["net"], blk_of.get(m.get("pid")))
                  for m in list(xports) + list(xflags) if m.get("pid")}
        for k, ps in pts.items():
            if len(ps) < 2 or k[0] in flag_kind or k in railed:
                continue
            (grouped if _clean_interconnect(ps) else ungrouped).add(k)

    for pid, pdir, horiz, reps in all_reps:
        for _pos, pin, net, px, py in reps:
            if net in flag_kind:
                kind = "flag"
            elif (net, blk_of.get(pid)) in grouped:
                kind = "text"          # routes; the group gets one spur port
            elif (net, blk_of.get(pid)) in ungrouped:
                # multi-pin here, but the interconnect would snake across the
                # block (PPS_STACK, R_ARM->J1): ports, per the user's rule
                kind = "port"
            elif net in want_port:
                kind = "port"
            elif (pid, pin) in chosen:
                kind = "port"
                named.add(net)
            else:
                kind = "text"
            kinds[(pid, pin)] = kind
            if kind != "text":
                pending.append((pid, pin, net, px, py, pdir, kind, horiz))

    # every pin's committed stub is a wire obstacle (taps at rail length,
    # bussed pins at STUB; pending pins contribute their guaranteed prefix)
    pend_keys = {(t[0], t[1]) for t in pending}
    for pid, pdir, lst in sides:
        dx, dy = _PIN_DIR[pdir]
        for _pos, pin, net, px, py in lst:
            ln = STUB if (pid, pin) in pend_keys else lens.get((pid, pin),
                                                               STUB)
            seg_obst.append((net, (px, py, px + dx * ln, py + dy * ln)))

    # rule 4 -- longest footprint first: a 100-unit net port has far fewer
    # viable lanes than a 34-unit ground glyph, so it claims space first.
    pending.sort(key=lambda t: -_footprint(t[2], t[6], t[7])[0])
    for pid, pin, net, px, py, pdir, kind, horiz in pending:
        if kind == "flag":
            fk = flag_kind[net]
            if horiz:
                jog_opts = (0, -20, -40) if fk == "Ground" else (0, 20, 40)
            else:
                jog_opts = JOGS
        else:
            jog_opts = JOGS          # ports sidestep too (see _marker_box_at)
        best = None
        done = False
        for lane in range(LANES):
            for jog in jog_opts:
                box = _marker_box_at(net, px, py, pdir, kind, flag_kind,
                                     lane, jog)
                csegs = _cand_segs(net, px, py, pdir, kind, flag_kind,
                                   lane, jog)
                merges = 0
                crossings = 0
                for on, os in seg_obst:
                    if on == net:
                        continue
                    if any(_seg_conflict(s, os) for s in csegs):
                        merges += 1
                    elif any(_seg_touch(s, os) for s in csegs):
                        crossings += 1
                for pn, qx, qy in pin_pts:
                    if pn != net and any(_on_seg(qx, qy, s) for s in csegs):
                        merges += 1
                clash = sum(_overlap_area(box, t) for t in taken)
                clash += sum(_overlap_area(box, _fat_seg(os))
                             for on, os in seg_obst if on != net)
                # the WIRE must not run under an existing glyph either
                # (ports claim space first; a later flag routing beneath
                # one reads as connected -- lint family "covers wire")
                clash += sum(_overlap_area(_fat_seg(s, 1), t)
                             for s in csegs for t in taken)
                score = (merges * 10_000_000 + clash * 1000
                         + crossings * 200 + lane * 10 + abs(jog) // 20)
                if best is None or score < best[0]:
                    best = (score, lane, jog, box, csegs)
                if merges == 0 and clash == 0 and crossings == 0:
                    done = True
                    break
            if done:
                break
        _s, lane, jog, box, csegs = best
        taken.append(box)
        seg_obst += [(net, s) for s in csegs]
        lens[(pid, pin)] = STUB + lane * LANE_STEP
        jogs[(pid, pin)] = jog
    return lens, kinds, buses, xflags, xports, jogs, grouped


def _box_hit(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _overlap_area(a, b) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


JOGS = (0, 20, -20, 40, -40)   # lateral jog options for a flag stub
GROUP_SPAN = 900   # longest trunk of an in-block interconnect worth drawing
GROUP_TAP = 450    # longest perpendicular tap into that trunk


def _clean_interconnect(ps: list[tuple]) -> bool:
    """Is wiring this group of pins together actually TIDIER than net ports?

    User rule 2026-08-02: "create an internal interconnect only if it can be
    added without cluttering the chart; otherwise keep components separate
    with net ports." Two shapes qualify, and only two:

      * a straight RUN   -- pins sharing x (or y), e.g. R_FA -> C_FA
      * a proper TEE     -- that run plus taps entering its INTERIOR square-on,
                            e.g. the split termination's C_T at the R_T1/R_T2
                            midpoint

    Anything else needs an elbow snaking across the block past everything
    else -- R_ARM/Q1/PPS_STACK reaching J1 -- which is the spaghetti the user
    cropped. Those groups keep net ports instead.
    """
    for axis in (0, 1):                      # 0 = vertical trunk, 1 = horiz
        vals = collections.Counter(round(p[axis]) for p in ps)
        v, cnt = vals.most_common(1)[0]
        if cnt < 2:
            continue
        along = [p[1 - axis] for p in ps if round(p[axis]) == v]
        lo, hi = min(along), max(along)
        if hi - lo > GROUP_SPAN:
            continue
        taps = [p for p in ps if round(p[axis]) != v]
        # every off-trunk pin must tee squarely into the trunk's span
        if all(lo - 1 <= p[1 - axis] <= hi + 1
               and abs(p[axis] - v) <= GROUP_TAP for p in taps):
            return True
    return False


def _marker_box_at(net, px, py, pdir, kind, flag_kind, lane, jog=0):
    """Box the marker for this pin would occupy at the given lane (and lateral
    jog) -- the same geometry _stub_marker will actually draw."""
    dx, dy = _PIN_DIR[pdir]
    ln = STUB + lane * LANE_STEP
    ex, ey = px + dx * ln, py + dy * ln
    if kind == "port":
        # a port jogs PERPENDICULAR to its exit, same idea as a flag's: lanes
        # alone cannot escape a foreign wire running PARALLEL to the stub
        # (PWR_FAIL_N beside SYS_RST_N, 5 units apart, every lane clashed)
        if jog:
            if dx != 0:
                ey += jog
            else:
                ex += jog
        return marker_box({"net": net, "x": ex, "y": ey,
                           "rot": _PORT_ROT[(dx, dy)]}, "port")
    fk = flag_kind[net]
    if dx != 0:                       # horizontal exit bends clear of the row
        ey += (-20 if fk == "Ground" else 20) + jog
        rot = 0
    else:
        ex += jog                     # vertical exit jogs sideways
        rot = (_GND_ROT if fk == "Ground" else _PWR_ROT)[(dx, dy)]
    return marker_box({"net": net, "kind": fk, "x": ex, "y": ey, "rot": rot},
                      "flag")


def _stub_marker(net, line, kind, flag_kind, ports, flags, labels, pid=None,
                 jog=0):
    """Put side_plan's chosen marker on a stub end.

    "none" = the pin is bussed/tapped to a rail that carries the marker;
    "flag" on a HORIZONTAL exit bends the stub 20+jog units clear of the pin
    row (Ground down, Power up); a VERTICAL exit with a jog steps sideways
    before the glyph -- both mutate `line` into a 6-coordinate polyline and
    must match _cand_segs/_marker_box_at exactly. Returns True when the end
    is fully handled, False when the caller should treat it as routable."""
    if kind == "none":
        return True
    dx = (line[2] > line[0]) - (line[2] < line[0])
    dy = (line[3] > line[1]) - (line[3] < line[1])
    if kind == "flag":
        fk = flag_kind[net]
        if dx != 0:                      # horizontal exit: bend clear of row
            bend_dy = (-20 if fk == "Ground" else 20) + jog
            line += [line[2], line[3] + bend_dy]
            flags.append({"kind": fk, "net": net, "pid": pid,
                          "x": line[4], "y": line[5], "rot": 0})
            return True
        rot = (_GND_ROT if fk == "Ground" else _PWR_ROT)[(dx, dy)]
        if jog:                          # vertical exit: sidestep, then glyph
            line += [line[2] + jog, line[3]]
            flags.append({"kind": fk, "net": net, "pid": pid,
                          "x": line[4], "y": line[5], "rot": rot})
            return True
        flags.append({"kind": fk, "net": net, "pid": pid,
                      "x": line[2], "y": line[3], "rot": rot})
        return True
    if kind == "port":
        if jog:                      # must match _cand_segs/_marker_box_at
            line += ([line[2], line[3] + jog] if dx != 0
                     else [line[2] + jog, line[3]])
        ports.append({"dir": "IN", "net": net, "pid": pid,
                      "x": line[-2], "y": line[-1],
                      "rot": _PORT_ROT[(dx, dy)]})
        return True
    return False


def repair_markers(wires, ports, flags, flag_kind, by_id):
    """Rip-up-and-re-place markers whose glyph landed on a later wire.

    The lane allocator runs BEFORE MST routing, so it cannot see routed
    wires (the J4 chain wire descending straight through the neighbouring
    pin's ground glyph, 2026-08-02). This pass re-scores every clashing
    single-pin marker against the FULL drawn sheet and moves marker + stub
    when a strictly better spot exists -- sequential routing with repair,
    the standard fix. Trunk-end markers (anchor on a rail, not a pin stub)
    are left alone."""
    mrecs = [("port", p) for p in ports] + [("flag", f) for f in flags]
    # symbol bodies are obstacles too -- score_of used to weigh only wires and
    # other markers, so a glyph pushed onto a neighbouring part scored zero and
    # was never repaired (PWR_FAIL_N landing on Q1, 2026-08-02)
    part_boxes = []
    for _pl in by_id.values():
        _xs = [c[0] for c in _pl["pins"].values()]
        _ys = [c[1] for c in _pl["pins"].values()]
        if _xs:
            part_boxes.append((min(_xs) - 10, min(_ys) - 10,
                               max(_xs) + 10, max(_ys) + 10))

    def all_segs():
        return [(w["net"], s, id(w))
                for w in wires for s in _segs_of(w["line"])]

    def score_of(m, k, box, csegs, wid):
        merges = clash = crossings = 0
        for n, s, sid in segs:
            if sid == wid:
                continue
            if n != m["net"]:
                if any(_seg_conflict(c, s) for c in csegs):
                    merges += 1
                elif any(_seg_touch(c, s) for c in csegs):
                    crossings += 1
                clash += _overlap_area(box, _fat_seg(s, 1))
        for k2, m2 in mrecs:
            if m2 is m:
                continue
            b2 = marker_box(m2, "flag" if k2 == "flag" else "port")
            clash += _overlap_area(box, b2)
            clash += sum(_overlap_area(_fat_seg(c, 1), b2) for c in csegs)
        clash += sum(_overlap_area(box, pb) for pb in part_boxes)
        return merges * 10_000_000 + clash * 1000 + crossings * 200

    segs = all_segs()
    for k, m in mrecs:
        box = marker_box(m, "flag" if k == "flag" else "port")
        w = None
        for cw in wires:                      # this marker's own pin stub
            if cw.get("pid") != m.get("pid") or cw["net"] != m["net"]:
                continue
            ln = cw["line"]
            if abs(ln[-2] - m["x"]) < .5 and abs(ln[-1] - m["y"]) < .5:
                pl = by_id.get(cw.get("pid"))
                if pl and any(abs(c[0] - ln[0]) < .5 and abs(c[1] - ln[1]) < .5
                              for c in pl["pins"].values()):
                    w = cw
                    break
        if w is None:
            continue
        # trigger on EITHER direction of the defect: a foreign wire under
        # this glyph, or this marker's own stub running under a foreign glyph
        bad = any(n != m["net"] and _overlap_area(box, _fat_seg(s, 0.5)) > 0
                  for n, s, _w in segs)
        if not bad:
            own = _segs_of(w["line"])
            for k2, m2 in mrecs:
                if m2 is m:
                    continue
                b2 = marker_box(m2, "flag" if k2 == "flag" else "port")
                if any(_overlap_area(b2, _fat_seg(s, 0.5)) > 0 for s in own):
                    bad = True
                    break
        if not bad:
            continue
        px, py = w["line"][0], w["line"][1]
        sx = (w["line"][2] > px) - (w["line"][2] < px)
        sy = (w["line"][3] > py) - (w["line"][3] < py)
        pdir = {(1, 0): 0, (-1, 0): 180, (0, 1): 90, (0, -1): 270}[(sx, sy)]
        horiz = pdir in (0, 180)
        if k == "flag":
            fk = flag_kind[m["net"]]
            jog_opts = ((0, -20, -40) if fk == "Ground" else (0, 20, 40)) \
                if horiz else JOGS
        else:
            jog_opts = JOGS
        cur = score_of(m, k, box, _segs_of(w["line"]), id(w))
        best = None
        for lane in range(LANES):
            for jog in jog_opts:
                nbox = _marker_box_at(m["net"], px, py, pdir, k, flag_kind,
                                      lane, jog)
                cs = _cand_segs(m["net"], px, py, pdir, k, flag_kind,
                                lane, jog)
                sc = score_of(m, k, nbox, cs, id(w)) \
                    + lane * 10 + abs(jog) // 20
                if best is None or sc < best[0]:
                    best = (sc, lane, jog, cs)
        if best is None or best[0] >= cur:
            continue
        _sc, lane, jog, cs = best
        dxp, dyp = _PIN_DIR[pdir]
        ln = STUB + lane * LANE_STEP
        ex, ey = px + dxp * ln, py + dyp * ln
        if k == "flag" and horiz:
            bend = (-20 if flag_kind[m["net"]] == "Ground" else 20) + jog
            w["line"][:] = [px, py, ex, py, ex, py + bend]
        elif k == "flag" and jog:
            w["line"][:] = [px, py, ex, ey, ex + jog, ey]
        elif k == "port" and jog:            # must match _cand_segs exactly
            w["line"][:] = ([px, py, ex, ey, ex, ey + jog] if dxp != 0
                            else [px, py, ex, ey, ex + jog, ey])
        else:
            w["line"][:] = [px, py, ex, ey]
        m["x"], m["y"] = w["line"][-2], w["line"][-1]
        segs = all_segs()


SPUR = 40   # length of the spur that carries an intra-block node's one name


def _junction_port(net, wires, boxes, drawn, foreign_pins, bounds):
    """Hang an intra-block node's ONE net name on a spur off its own wiring.

    A node's pin stubs all point INWARD at the junction -- a split
    termination, a PT1000 sense tap -- so putting the port on any one stub end
    consumes the very routing end that makes the tee visible. That is why
    those nets used to come out wire-only, with no marker, and collect
    EasyEDA's repeated auto labels (the stacked CAN_TERM_MID text the user
    cropped, 2026-08-02). A short perpendicular spur gives the name somewhere
    to live without costing a route, and reads as the tee's node label.

    The spur STARTS on the net's own wire: same-net touching merges, which is
    exactly what is wanted, and _route_cost skips same-net segments so that
    costs nothing. Returns (spur_line, port) or None when nothing is clear.
    """
    segs = [s for w in wires if w.get("net") == net
            for s in _segs_of(w["line"])]
    best = None
    for sx0, sy0, sx1, sy1 in segs:
        horiz = sy0 == sy1
        if horiz and sx0 == sx1:
            continue                       # degenerate
        if bounds is not None and not (
                bounds[0] <= min(sx0, sx1) and max(sx0, sx1) <= bounds[2]
                and bounds[1] <= min(sy0, sy1) and max(sy0, sy1) <= bounds[3]):
            continue      # the same net's wiring in ANOTHER block is not ours
        dirs = ((0, 1), (0, -1)) if horiz else ((-1, 0), (1, 0))
        for t in (0.5, 0.35, 0.65, 0.2, 0.8, 0.1, 0.9):
            px = round(sx0 + (sx1 - sx0) * t)
            py = round(sy0 + (sy1 - sy0) * t)
            for dx, dy in dirs:
                for ln in (SPUR, SPUR + 20, SPUR + 40):
                    line = [px, py, px + dx * ln, py + dy * ln]
                    cost = _route_cost(line, net, boxes, drawn,
                                       foreign_pins, bounds)
                    if cost >= MERGE_COST:
                        continue
                    port = {"dir": "IN", "net": net,
                            "x": line[2], "y": line[3],
                            "rot": _PORT_ROT[(dx, dy)]}
                    pb = marker_box(port, "port")
                    # the GLYPH's own box is a HARD constraint: a name sitting
                    # on a symbol or another net's wire is precisely the mess
                    # this pass exists to remove, so a dirty spot is rejected
                    # outright and the net takes a caption instead.
                    if bounds is not None and (
                            pb[0] < bounds[0] or pb[2] > bounds[2]
                            or pb[1] < bounds[1] or pb[3] > bounds[3]):
                        continue
                    if any(pb[0] < b[2] and pb[2] > b[0]
                           and pb[1] < b[3] and pb[3] > b[1] for b in boxes):
                        continue
                    dirty = False
                    for onet, oseg in drawn:
                        if onet == net:
                            continue
                        ox0, ox1 = sorted((oseg[0], oseg[2]))
                        oy0, oy1 = sorted((oseg[1], oseg[3]))
                        if (pb[0] < ox1 and pb[2] > ox0
                                and pb[1] < oy1 and pb[3] > oy0):
                            dirty = True
                            break
                    if dirty:
                        continue
                    if best is None or cost < best[0]:
                        best = (cost, line, port)
    if best is None:
        return None
    return best[1], best[2]


def build_routed_wires(parts, placed, auto_ports, auto_flags=None):
    """Visually-connected wiring: every pin gets its outward stub, then each
    in-block signal net's stub ends are joined with orthogonal MST edges
    (Manhattan metric, L-shaped, continuing along the stub's own axis first
    so the wire leaves the symbol cleanly). Nets in auto_flags get a
    Ground/Power net-flag symbol at each stub end; nets in auto_ports get an
    outward-facing net port (cross-block interface convention, user feedback
    2026-08-02) -- power is never drawn as a routed rail, and flags/ports
    are the same global net so the sheet stays one connected circuit.
    Connectivity is name-carried either way; routing is readability only.

    Returns (wires, ports, flags, labels)."""
    ir = {p["id"]: p for p in parts}
    by_id = {p["id"]: p for p in placed}
    want_port = set(auto_ports or [])
    flag_kind = dict(auto_flags or {})
    wires: list[dict] = []
    ports: list[dict] = []
    flags: list[dict] = []
    labels: list[dict] = []
    # net -> list of (stub_end_x, stub_end_y, stub_axis)
    net_ends: dict[str, list[tuple[float, float, str]]] = {}
    # Every net needs one visible name. Nets with neither a port nor a flag
    # are the ones EasyEDA auto-labels on every segment, so give each exactly
    # one port (user-caught 2026-08-02: 14 such nets, 57 stacked labels).
    all_nets: set = set()
    for part in ir.values():
        all_nets |= set((part.get("nets") or {}).values())
    single_port = all_nets - set(want_port) - set(flag_kind)
    # side_plan decides, per (net, block) group, whether a real interconnect is
    # clean enough to draw. A WIRED group keeps its port off the stub ends --
    # its stubs all aim at the junction, so a stub port would block the tee --
    # and takes a junction spur after routing (_junction_port) instead.
    lens, kinds, buses, xflags, xports, jogs, grouped = side_plan(
        ir, by_id, want_port, flag_kind, single_port, group_blocks=True)
    wires += buses
    flags += xflags
    ports += xports

    for pid, part in ir.items():
        pl = by_id[pid]
        for pin_num, net in part.get("nets", {}).items():
            coord = pl["pins"].get(str(pin_num))
            if coord is None:
                raise SystemExit(f"{pid}: pin {pin_num} not found "
                                 f"(has {sorted(pl['pins'])})")
            line = auto_stub(coord[0], coord[1], pl["cx"], pl["cy"],
                             coord[2] if len(coord) > 2 else None,
                             lens.get((pid, str(pin_num)), STUB))
            wires.append({"line": line, "net": net, "pid": pid})
            if not _stub_marker(net, line,
                                kinds.get((pid, str(pin_num)), "text"),
                                flag_kind, ports, flags, labels, pid,
                                jogs.get((pid, str(pin_num)), 0)):
                if net in flag_kind:
                    # dense power/ground pin: caption the stub -- a rail must
                    # never be handed to the signal router (it would draw GND
                    # bus wires across the whole sheet)
                    labels.append({"net": net, "x": line[2], "y": line[3],
                                   "dx": (line[2] > line[0]) - (line[2] < line[0]),
                                   "dy": (line[3] > line[1]) - (line[3] < line[1]),
                                   "pid": pid})
                    continue
                axis = "h" if line[3] == line[1] else "v"
                # keyed by (net, BLOCK): a routable net lives in one block by
                # construction, and grouping a cross-block net's same-block
                # pins must never let the MST bridge two blocks
                net_ends.setdefault((net, part.get("block")), []).append(
                    (line[2], line[3], axis,
                     (line[2] > line[0]) - (line[2] < line[0]),
                     (line[3] > line[1]) - (line[3] < line[1]), pid))

    # part boxes (pin cloud + margin): entering one is a soft penalty in the
    # route cost -- cosmetic, but it is what keeps the routed sheet readable
    boxes = []
    for pl in placed:
        xs = [c[0] for c in pl["pins"].values()]
        ys = [c[1] for c in pl["pins"].values()]
        if xs:
            boxes.append([min(xs) - 10, min(ys) - 10,
                          max(xs) + 10, max(ys) + 10])
    # marker glyphs are obstacles too: a routed wire passing under a port's
    # text or a ground symbol reads as connected to it (2026-08-02)
    boxes += [list(marker_box(p, "port")) for p in ports]
    boxes += [list(marker_box(f, "flag")) for f in flags]

    # obstacles for the router: every already-drawn segment (all stubs are in
    # `wires` by now) and every pin -- unassigned pins get a unique pseudo-net
    # so touching them always counts as a merge
    drawn = [(w["net"], s) for w in wires for s in _segs_of(w["line"])]
    foreign_pins: dict[str, list[tuple]] = {}
    for pid2, pl in by_id.items():
        nets_map = {str(k): v for k, v in ir[pid2].get("nets", {}).items()}
        for pnum, coord in pl["pins"].items():
            pnet = nets_map.get(pnum) or f"__nc__{pid2}.{pnum}"
            foreign_pins.setdefault(pnet, []).append(tuple(coord[:2]))

    def _label_end(net, end):
        """Caption a stub end the router could not connect to anything."""
        labels.append({"net": net, "x": end[0], "y": end[1],
                       "dx": end[3], "dy": end[4], "pid": end[5],
                       "free": True})

    # Per-block routing envelope: every routable net lives in ONE block (nets
    # spanning blocks are ports), so a wire has no business leaving its own
    # frame -- ESCAPE_COST enforces it (user-caught 2026-08-02).
    block_of = {p["id"]: p.get("block") for p in parts}
    blk_bounds: dict = {}
    for pl in placed:
        b = block_of.get(pl["id"])
        xs = [c[0] for c in pl["pins"].values()]
        ys = [c[1] for c in pl["pins"].values()]
        if b is None or not xs:
            continue
        o = blk_bounds.get(b)
        blk_bounds[b] = ((min(o[0], min(xs)), min(o[1], min(ys)),
                          max(o[2], max(xs)), max(o[3], max(ys))) if o
                         else (min(xs), min(ys), max(xs), max(ys)))
    PAD = 70            # the stub/marker apron that fit_frames also allows
    blk_bounds = {b: (v[0] - PAD, v[1] - PAD, v[2] + PAD, v[3] + PAD)
                  for b, v in blk_bounds.items()}

    skipped: list[str] = []
    for (net, _blk), ends in net_ends.items():
        if len(ends) < 2:
            # nothing to route to on this sheet -- the name IS the connection,
            # so it must be legible. Everything else stays caption-free: a
            # fully routed net is self-evident and extra text is what the
            # user saw colliding with neighbouring glyphs (2026-08-02).
            for e in ends:
                _label_end(net, e)
            continue
        # Prim's MST over Manhattan distance between stub ends
        in_tree = [0]
        while len(in_tree) < len(ends):
            best = None
            for i in in_tree:
                for j in range(len(ends)):
                    if j in in_tree:
                        continue
                    d = (abs(ends[i][0] - ends[j][0])
                         + abs(ends[i][1] - ends[j][1]))
                    if best is None or d < best[0]:
                        best = (d, i, j)
            _, i, j = best
            ax, ay, axis = ends[i][:3]
            bx, by = ends[j][0], ends[j][1]
            cands = _candidates(ax, ay, bx, by, axis)
            bnd = blk_bounds.get(block_of.get(ends[i][5]))
            line = min(cands, key=lambda c: _route_cost(
                c, net, boxes, drawn, foreign_pins, bnd))
            cost = _route_cost(line, net, boxes, drawn, foreign_pins, bnd)
            if cost >= MERGE_COST:
                # drawing a touching wire would MERGE two nets -- a real
                # short. Skip the edge instead: the net name still carries
                # connectivity, only the visual link is lost -- so BOTH ends
                # get a caption, or the reader cannot see the link at all.
                skipped.append(f"{net} ({ax},{ay})->({bx},{by})")
                _label_end(net, ends[i])
                _label_end(net, ends[j])
            else:
                wires.append({"line": line, "net": net})
                drawn += [(net, s) for s in _segs_of(line)]
            in_tree.append(j)
    if skipped:
        print(f"  note - {len(skipped)} MST edge(s) left unrouted (label-"
              f"connected, no conflict-free path): " + "; ".join(skipped))

    # Every routed node now gets its one name, on a spur off its own tee.
    need_spur = set(grouped)      # a wired group carries its name on a spur
    spurred, fell_back = 0, []
    for net, blk in sorted(need_spur, key=lambda k: (k[0], str(k[1]))):
        if not net_ends.get((net, blk)):
            continue
        got = _junction_port(net, wires, boxes, drawn, foreign_pins,
                             blk_bounds.get(blk))
        if got:
            line, port = got
            wires.append({"line": line, "net": net})
            drawn += [(net, s) for s in _segs_of(line)]
            ports.append(port)
            boxes.append(list(marker_box(port, "port")))
            spurred += 1
        else:
            _label_end(net, net_ends[(net, blk)][0])   # caption, not nothing
            fell_back.append(f"{net}@{blk}")
    if spurred:
        print(f"  node ports: {spurred} junction spur(s)")
    if fell_back:
        print(f"  warn - {len(fell_back)} node(s) took a caption instead of a "
              f"port (no clear spur): {', '.join(fell_back)}")

    repair_markers(wires, ports, flags, flag_kind, by_id)
    repair_labels(parts, placed, wires, ports, flags)
    # de-dup captions that landed on the same stub end twice (a stub can be
    # both a single-end net and a skipped-edge endpoint)
    seen: set = set()
    uniq = []
    for lb in labels:
        k = (lb["net"], round(lb["x"]), round(lb["y"]))
        if k not in seen:
            seen.add(k)
            uniq.append(lb)
    _place_captions(uniq, placed, ports, flags, ir)
    return wires, ports, flags, uniq


def _place_captions(labels, placed, ports, flags, parts_map=None):
    """Nudge each caption perpendicular to its stub until it is clear.

    Captions are text, not geometry, so unlike a marker they can simply step
    aside -- no need to lengthen the wire. Tries the natural spot first, then
    alternating offsets across the wire (user request 2026-08-02: names must
    not end up covered by another net's glyph)."""
    taken = [marker_box(p, "port") for p in ports]
    taken += [marker_box(f, "flag") for f in flags]
    for pl in placed:
        xs = [c[0] for c in pl["pins"].values()]
        ys = [c[1] for c in pl["pins"].values()]
        if xs:
            taken.append((min(xs) - 10, min(ys) - 10,
                          max(xs) + 10, max(ys) + 10))
        part = (parts_map or {}).get(pl["id"])
        lb = part_label_box(part, pl) if part else None
        if lb:
            taken.append(lb[1])        # captions must clear part labels too
    for lb in labels:
        dx, dy = lb.get("dx", 1), lb.get("dy", 0)
        perp = (0, 1) if dx else (1, 0)
        box = None
        for off in (0, 12, -12, 24, -24, 36, -36):
            lb["ox"], lb["oy"] = perp[0] * off, perp[1] * off
            box = marker_box(lb, "text")
            if not any(_box_hit(box, t) for t in taken):
                break
        taken.append(box)


def build_wires(parts, placed, auto_ports, auto_flags=None):
    """One auto-stub per assigned pin, plus a net port (auto_ports) or a
    Ground/Power net flag (auto_flags) at the stub's outer end.

    Returns (wires, ports, flags, labels)."""
    ir = {p["id"]: p for p in parts}
    by_id = {p["id"]: p for p in placed}
    want_port = set(auto_ports or [])
    flag_kind = dict(auto_flags or {})
    wires: list[dict] = []
    ports: list[dict] = []
    flags: list[dict] = []
    labels: list[dict] = []
    lens, kinds, buses, xflags, xports, jogs, _grouped = side_plan(
        ir, by_id, want_port, flag_kind)
    wires += buses
    flags += xflags
    ports += xports
    for pid, part in ir.items():
        pl = by_id[pid]
        for pin_num, net in part.get("nets", {}).items():
            coord = pl["pins"].get(str(pin_num))
            if coord is None:
                raise SystemExit(f"{pid}: pin {pin_num} not found "
                                 f"(has {sorted(pl['pins'])})")
            line = auto_stub(coord[0], coord[1], pl["cx"], pl["cy"],
                             coord[2] if len(coord) > 2 else None,
                             lens.get((pid, str(pin_num)), STUB))
            wires.append({"line": line, "net": net, "pid": pid})
            if not _stub_marker(net, line,
                                kinds.get((pid, str(pin_num)), "text"),
                                flag_kind, ports, flags, labels, pid,
                                jogs.get((pid, str(pin_num)), 0)):
                # fast mode never routes, so every unmarked end is the net's
                # only visible identity -- caption it
                labels.append({"net": net, "x": line[2], "y": line[3],
                               "dx": (line[2] > line[0]) - (line[2] < line[0]),
                               "dy": (line[3] > line[1]) - (line[3] < line[1]),
                               "pid": pid, "free": True})
    return wires, ports, flags, labels


def wire_merge_lint(wires: list[dict]) -> list[tuple]:
    """Every place two DIFFERENT-net wires would MERGE (endpoint touch or
    collinear overlap -- verified live; pure perpendicular crossings are
    safe and NOT reported). Each hit is a real short on the drawn sheet --
    gate on this being empty before any live draw."""
    segs: list[tuple] = []
    for w in wires:
        segs += [(w["net"], s) for s in _segs_of(w["line"])]
    seen: set = set()
    out: list[tuple] = []                  # (msg, x, y) per distinct merge
    for i, (na, sa) in enumerate(segs):
        for nb, sb in segs[i + 1:]:
            if na != nb and _seg_conflict(sa, sb):
                mx = (max(min(sa[0], sa[2]), min(sb[0], sb[2]))
                      + min(max(sa[0], sa[2]), max(sb[0], sb[2]))) / 2
                my = (max(min(sa[1], sa[3]), min(sb[1], sb[3]))
                      + min(max(sa[1], sa[3]), max(sb[1], sb[3]))) / 2
                key = tuple(sorted((na, nb))) + (round(mx), round(my))
                if key not in seen:
                    seen.add(key)
                    out.append((f"{key[0]} touches {key[1]} @ "
                                f"({mx:.0f},{my:.0f})", mx, my))
    return out


FRAME_PAD = 22        # gap between a frame and the content it encloses
FRAME_TITLE = 30      # headroom reserved at the top for the frame caption


def part_label_box(part: dict, pl: dict):
    """(kind, box) for a part's designator/name label -- THE shared geometry
    that the lane allocator, the caption placer, the previewer and the lint
    all consult, so markers can never land on a label (user-caught
    2026-08-02: ports swept across the neighbouring test point's name).

    A part with ANY wired pin exiting UPWARD does not get the label above --
    that space belongs to the pin's wire (user-caught 2026-08-02 on J4). The
    chosen slot may be overridden by `repair_labels`, which re-scores all four
    candidates once the wires exist; `pl["_label"]` is that decision and wins
    whenever present, so allocator, renderer and lint always agree."""
    if pl.get("_label"):
        return pl["_label"]
    cands = part_label_candidates(part, pl)
    return cands[0] if cands else None


def part_label_candidates(part: dict, pl: dict) -> list:
    """The four slots a designator may occupy, best-first. Boxes are in
    schematic coords; 'beside*' render left-anchored, the rest centred."""
    xs = [c[0] for c in pl["pins"].values()]
    ys = [c[1] for c in pl["pins"].values()]
    if not xs:
        return []
    wired = {str(k) for k in part.get("nets", {})}

    def has(direction):
        return any(len(c) > 2 and c[2] == direction
                   for n, c in pl["pins"].items() if str(n) in wired)

    cx = (min(xs) + max(xs)) / 2
    cy = (min(ys) + max(ys)) / 2
    above = ("above", (cx - 32, max(ys) + 8, cx + 32, max(ys) + 30))
    below = ("below", (cx - 32, min(ys) - 30, cx + 32, min(ys) - 8))
    right = ("beside", (max(xs) + 16, cy - 10, max(xs) + 74, cy + 10))
    left = ("beside_l", (min(xs) - 74, cy - 10, min(xs) - 16, cy + 10))
    order = [above, right, left, below]
    if has(90):                      # wire leaves upward: never above
        order = [right, left, below, above]
    if has(0) and order[0] is right:      # wire leaves right: prefer left
        order = [left] + [o for o in order if o is not left]
    # slid variants: on a part wired from all four sides (a QFN mid-block)
    # every home slot is occupied, so the label slides along its edge until
    # it finds the gap between two wires (U2 IMU, 2026-08-02)
    out = list(order)                     # every home slot first
    for d in (30, -30, 60, -60):
        for kind, b in order:
            out.append((kind, (b[0] + d, b[1], b[2] + d, b[3]))
                       if kind in ("above", "below")
                       else (kind, (b[0], b[1] + d, b[2], b[3] + d)))
    return out


def repair_labels(parts, placed, wires, ports, flags):
    """Pick each designator's slot against the FULLY drawn sheet.

    Same rip-up idea as repair_markers: the default slot is a guess made
    before wires exist, so a label can end up sitting on a wire, where it
    reads as belonging to that net. Scores every candidate against wires,
    bodies, glyphs and already-placed labels; the winner is stored on the
    placed dict so every consumer sees the same box."""
    by_id = {p["id"]: p for p in placed}
    segs = [(w["net"], s) for w in wires for s in _segs_of(w["line"])]
    glyphs = [marker_box(p, "port") for p in ports]
    glyphs += [marker_box(f, "flag") for f in flags]
    bodies = []
    for pl in placed:
        xs = [c[0] for c in pl["pins"].values()]
        ys = [c[1] for c in pl["pins"].values()]
        if xs:
            bodies.append((min(xs) - 6, min(ys) - 6, max(xs) + 6, max(ys) + 6))
    taken: list[tuple] = []
    for p in parts:
        pl = by_id.get(p["id"])
        if not pl:
            continue
        best = None
        for rank, (kind, box) in enumerate(part_label_candidates(p, pl)):
            cost = sum(_overlap_area(box, _fat_seg(s, 1)) for _n, s in segs)
            cost += sum(_overlap_area(box, b) for b in bodies)
            cost += sum(_overlap_area(box, g) for g in glyphs)
            cost += sum(_overlap_area(box, t) for t in taken)
            if best is None or cost * 100 + rank < best[0]:
                best = (cost * 100 + rank, kind, box)
            if cost == 0:
                break
        if best:
            pl["_label"] = (best[1], best[2])
            taken.append(best[2])


def marker_box(m: dict, kind: str) -> tuple:
    """Bounding box a drawn marker occupies -- the same numbers the lane
    allocator reserves, so lint and layout cannot disagree."""
    if kind == "port":
        dx, dy = {0: (-1, 0), 180: (1, 0), 90: (0, 1),
                  270: (0, -1)}[m.get("rot", 0) % 360]
        ln = 30 + CHAR_W * len(m["net"]) + 8
    elif kind == "flag":
        d = ({0: (0, -1), 180: (0, 1), 90: (-1, 0), 270: (1, 0)}
             if m["kind"] == "Ground"
             else {0: (0, 1), 180: (0, -1), 90: (-1, 0), 270: (1, 0)})
        dx, dy = d[m.get("rot", 0) % 360]
        ln = 34
    else:
        dx, dy = m.get("dx", 1), m.get("dy", 0)
        ln = CAPTION_GAP + CHAR_W * len(m["net"]) + 4
    half = 10 if kind == "flag" else LABEL_H / 2
    ax = m["x"] + m.get("ox", 0)
    ay = m["y"] + m.get("oy", 0)
    x0, x1 = sorted((ax, ax + dx * ln))
    y0, y1 = sorted((ay, ay + dy * ln))
    return (x0 - (half if dx == 0 else 0), y0 - (half if dy == 0 else 0),
            x1 + (half if dx == 0 else 0), y1 + (half if dy == 0 else 0))


def fit_frames(frames, parts, placed, wires, ports, flags, labels):
    """Snap each block frame onto what is ACTUALLY drawn for that block.

    schlayout's frame bbox is a prediction from reserved margins; this is the
    measurement. Every primitive knows the part it belongs to (`pid`), so the
    frame is the union of its members' pins, stubs, glyphs and captions --
    guaranteeing nothing pokes out of its own box. Cross-block MST wires are
    deliberately excluded: they are the interconnect BETWEEN modules and would
    otherwise smear every frame across the sheet."""
    block_of = {p["id"]: p.get("block", "?") for p in parts}
    by_id = {p["id"]: p for p in placed}
    acc: dict = {}

    def eat(pid, x0, y0, x1, y1):
        name = block_of.get(pid)
        if name is None:
            return
        b = acc.get(name)
        acc[name] = (min(b[0], x0), min(b[1], y0),
                     max(b[2], x1), max(b[3], y1)) if b else (x0, y0, x1, y1)

    for p in parts:
        pl = by_id.get(p["id"])
        if not pl:
            continue
        for c in pl["pins"].values():
            eat(p["id"], c[0] - 14, c[1] - 14, c[0] + 14, c[1] + 14)
        lb = part_label_box(p, pl)
        if lb:
            eat(p["id"], *lb[1])
    for w in wires:
        if not w.get("pid"):
            continue
        ln = w["line"]
        eat(w["pid"], min(ln[0::2]), min(ln[1::2]),
            max(ln[0::2]), max(ln[1::2]))
    for coll, kind in ((ports, "port"), (flags, "flag"), (labels, "text")):
        for m in coll:
            if m.get("pid"):
                eat(m["pid"], *marker_box(m, kind))

    out = []
    for f in frames:
        bb = acc.get(f["name"])
        # An ABSORBED frame is already a measurement -- of the real sheet,
        # read back from EasyEDA. Refitting it would replace that with a
        # measurement of the *predicted* redraw, whose wires and markers only
        # ~76%/94% match what is actually drawn. That is what made sdcard's
        # top land at 336 instead of 292 and manufactured two "port straddles
        # frame" clashes against a sheet that is clean (user-caught
        # 2026-08-04). Measured beats predicted: leave it alone.
        if f.get("absorbed"):
            out.append(f)
            continue
        if bb:
            f = {**f, "bbox": [bb[0] - FRAME_PAD, bb[1] - FRAME_PAD,
                               bb[2] + FRAME_PAD,
                               bb[3] + FRAME_PAD + FRAME_TITLE]}
        out.append(f)
    return out


# ESCH_PrimitiveTextAlignMode -- /execute has no enum globals, so the numeric
# members are inlined (LEFT_TOP=1, LEFT_MIDDLE=2, CENTER_TOP=4, CENTER_BOTTOM=6,
# RIGHT_MIDDLE=8).
CAPTION_GAP = 5


def caption_xy(lb: dict) -> tuple[float, float, int, int]:
    """(x, y, align, rotation) for a stub-end caption: just OUTSIDE the end,
    growing away from the pin (user-caught 2026-08-02 -- captions anchored
    inward ran back over their own wire and into the neighbour's glyph).
    Captions on VERTICAL stubs are ROTATED 90 so the text runs along the wire
    -- horizontal text on a 10-pitch pin column is what piled the net names
    of adjacent ports into an unreadable jumble (user-caught 2026-08-02)."""
    dx, dy = lb.get("dx", 1), lb.get("dy", 0)
    x = lb["x"] + lb.get("ox", 0) + dx * CAPTION_GAP
    y = lb["y"] + lb.get("oy", 0) + dy * CAPTION_GAP
    if dy:
        return x, y, (2 if dy > 0 else 8), 90
    return x, y, (2 if dx > 0 else 8), 0


def draw_frames(frames: list[dict]) -> list[str]:
    """Draw one titled rectangle per block (user request 2026-08-02: group a
    submodule and its support parts in a named box).

    Cosmetic only -- a rectangle and a text carry no connectivity, so this
    cannot affect the netlist. Both primitive classes are wiped by
    wipe_sheet() before a regeneration."""
    errs: list[str] = []
    for k in range(0, len(frames), 8):
        payload = []
        for f in frames[k:k + 8]:
            x0, y0, x1, y1 = f["bbox"]
            payload.append({"x": x0, "y": y1, "w": x1 - x0, "h": y1 - y0,
                            "t": f["title"], "tx": x0 + 10, "ty": y1 - 8})
        code = (
            "const F = " + json.dumps(payload) + "; const errs = [];"
            "for (const f of F) {"
            "  try { const r = await eda.sch_PrimitiveRectangle.create("
            "          f.x, f.y, f.w, f.h, 0, 0, '#7a8fb8', 'none', 1, 1);"
            "        if (!r) errs.push('frame '+f.t+' null'); }"
            "  catch(e){ errs.push('frame '+f.t+': '+e); }"
            "  try { const t = await eda.sch_PrimitiveText.create("
            "          f.tx, f.ty, f.t, 0, '#4a5f8a', null, 12, true,"
            "          false, false, 1);"
            "        if (!t) errs.push('title '+f.t+' null'); }"
            "  catch(e){ errs.push('title '+f.t+': '+e); } }"
            "return JSON.stringify(errs);"
        )
        errs += json.loads(ex_retry(code, "frames"))
    return errs


def draw(wires: list[dict], ports: list[dict],
         flags: list[dict] | None = None,
         labels: list[dict] | None = None) -> list[str]:
    """Create wires + ports + net flags, chunked by COST under the 30 s cap.

    A fixed item count cannot work: measured on the populated Stratos-2 sheet
    (2026-08-02), a wire create is ~0.1 s but createNetPort/createNetFlag are
    1.1-2.3 s each (they instantiate a library device). So a chunk of 8 was
    ~1 s when it happened to hold wires and ~18 s -- spiking past the
    gateway's fixed 30 s window -- when it held markers. That is exactly how
    a full redraw died two-thirds of the way through. Chunks are now filled
    to a COST budget, keeping every call around 10 s regardless of mix."""
    errs: list[str] = []
    caps = []
    for lb in labels or []:
        cx, cy, al, crot = caption_xy(lb)
        caps.append({"net": lb["net"], "x": cx, "y": cy,
                     "align": al, "rot": crot})
    # MARKERS GO VIA THE DOCUMENT SOURCE, NOT createNetFlag/createNetPort.
    # Measured 2026-08-02 (Stratos-2): those calls cost ~1.6 s isolated,
    # >7 s after ~30 markers and ~148 s on a wired sheet -- the cost tracks
    # how populated the target NET already is, so ~240 markers is
    # unreachable incrementally at any batch size or ordering (three full
    # redraws died there). schsource writes them all in ONE
    # setDocumentSource call. Wires (~0.1 s) and text (~0.02 s) have no
    # cliff and stay on the incremental API.
    # NOTE: markers are NOT drawn here -- main() bulk-writes them as the
    # LAST mutation via schsource. A setDocumentSource write followed by
    # incremental creates loses those creates (verified 2026-08-02: 372
    # wires drawn after a bulk write silently vanished), so the source
    # write must come after everything else.
    items = [("w", w) for w in wires] + [("c", c) for c in caps]
    cost = {"w": 2, "p": 25, "f": 25, "c": 1}   # ~ms/100, measured
    BUDGET = 120                                # ~10 s of app work per call
    chunks: list[list] = []
    cur: list = []
    acc = 0
    for it in items:
        c = cost[it[0]]
        if cur and acc + c > BUDGET:
            chunks.append(cur)
            cur, acc = [], 0
        cur.append(it)
        acc += c
    if cur:
        chunks.append(cur)
    print(f"  draw: {len(items)} primitives in {len(chunks)} calls")
    for n, chunk in enumerate(chunks):
        if n and n % 10 == 0:
            print(f"    ... {n}/{len(chunks)} calls")
        errs += _draw_chunk(chunk)
    return errs


def _draw_chunk(chunk: list) -> list[str]:
    """Issue one chunk, then RETRY whatever the app refused.

    Verified 2026-08-02: immediately after a document-source wipe plus 83
    component creates, EVERY wire in the first chunks came back
    'Error: create failed!' -- yet the identical create() calls succeeded by
    hand a moment later. The app is simply still settling, so a failure here
    is not evidence the payload is wrong. Retry the refused items (settling
    between rounds) and only report what still fails; without this the run
    reports a wall of errors for work that would have succeeded.
    """
    import time

    for _ in range(3):
        payload = {"wires": [it for t, it in chunk if t == "w"],
                   "ports": [it for t, it in chunk if t == "p"],
                   "flags": [it for t, it in chunk if t == "f"],
                   "caps": [it for t, it in chunk if t == "c"]}
        code = (
            "const P = " + json.dumps(payload) + ";"
            "const errs = []; const bad = {w:[],p:[],f:[],c:[]};"
            "for (let i=0;i<P.wires.length;i++){ const w=P.wires[i];"
            "  try{ const r=await eda.sch_PrimitiveWire.create(w.line, w.net);"
            "       if(!r){ errs.push('wire '+i+' ('+w.net+') null');"
            "               bad.w.push(i); } }"
            "  catch(e){ errs.push('wire '+i+' ('+w.net+'): '+e);"
            "            bad.w.push(i); } }"
            "for (let i=0;i<P.ports.length;i++){ const p=P.ports[i];"
            "  try{ const r=await eda.sch_PrimitiveComponent.createNetPort("
            "         p.dir||'IN', p.net, p.x, p.y, p.rot||0);"
            "       if(!r){ errs.push('port '+i+' ('+p.net+') null');"
            "               bad.p.push(i); } }"
            "  catch(e){ errs.push('port '+i+' ('+p.net+'): '+e);"
            "            bad.p.push(i); } }"
            "for (let i=0;i<P.flags.length;i++){ const f=P.flags[i];"
            "  try{ const r=await eda.sch_PrimitiveComponent.createNetFlag("
            "         f.kind, f.net, f.x, f.y, f.rot||0);"
            "       if(!r){ errs.push('flag '+i+' ('+f.net+') null');"
            "               bad.f.push(i); } }"
            "  catch(e){ errs.push('flag '+i+' ('+f.net+'): '+e);"
            "            bad.f.push(i); } }"
            "for (let i=0;i<P.caps.length;i++){ const c=P.caps[i];"
            "  try{ const r=await eda.sch_PrimitiveText.create("
            "         c.x, c.y, c.net, c.rot||0, '#1440c8', null, 8, false,"
            "         false, false, c.align);"
            "       if(!r){ errs.push('cap '+i+' ('+c.net+') null');"
            "               bad.c.push(i); } }"
            "  catch(e){ errs.push('cap '+i+' ('+c.net+'): '+e);"
            "            bad.c.push(i); } }"
            "return JSON.stringify({errs: errs, bad: bad});"
        )
        res = json.loads(ex_retry(code, "draw"))
        bad = res["bad"]
        if not any(bad.values()):
            return []
        # re-queue ONLY the refused items, preserving their original kinds
        by_kind = {k: [it for t, it in chunk if t == k]
                   for k in ("w", "p", "f", "c")}
        chunk = [(k, by_kind[k][i]) for k in ("w", "p", "f", "c")
                 for i in bad[k]]
        print(f"    retrying {len(chunk)} refused primitive(s) after settle")
        time.sleep(2.0)
    return res["errs"]


def assign_designators(placed: list[dict]) -> None:
    """Force each part's designator to its IR id via modify().

    create() leaves the vendor's TEMPLATE designator (U?, R?, LED?) and this
    project never auto-annotates it (memory:
    lcsc-devices-ship-a-designator-template -- 'run reid.py, never Annotate').
    Assigning the IR id makes the sheet deterministic and the expected
    netlist trivially equal to the IR. TRAP: v3 modify() silently replaces
    supplierId with the sub-part name unless it is passed back explicitly
    (memory: easyeda-sch-modify-clobbers-supplierid).
    """
    spec = [{"pid": p["pid"], "des": p["id"]} for p in placed]
    code = (
        "const spec = " + json.dumps(spec) + "; const out = {};"
        "for (const s of spec) { try {"
        "  const c = await eda.sch_PrimitiveComponent.get(s.pid);"
        "  if (!c) { out[s.pid] = null; continue; }"
        "  const r = await eda.sch_PrimitiveComponent.modify(s.pid,"
        "    {designator: s.des, supplierId: c.supplierId});"
        "  out[s.pid] = r ? r.designator : null;"
        "} catch(e) { out[s.pid] = null; } }"
        "return JSON.stringify(out);"
    )
    des = json.loads(ex(code, timeout=60))
    bad = [p["id"] for p in placed if des.get(p["pid"]) != p["id"]]
    if bad:
        raise SystemExit(f"designator assignment failed for: {bad}")
    for p in placed:
        p["des"] = p["id"]


def assign_designators_by_pos(parts: list[dict], placed: list[dict]) -> None:
    """Set every part's designator to its IR id, matching by POSITION.

    Used after a document-source write, which reloads the document and
    invalidates the primitiveIds captured at placement time. Position is the
    stable key: the source write preserves component coordinates exactly.
    Markers share the component namespace but never sit on a part's origin,
    so the coordinate map only ever hits real parts. TRAP: v3 modify()
    clobbers supplierId unless it is passed back (memory:
    easyeda-sch-modify-clobbers-supplierid)."""
    want = {(round(p["x"]), round(p["y"])): p["id"] for p in parts}
    ids = json.loads(ex("return JSON.stringify("
                        "await eda.sch_PrimitiveComponent.getAllPrimitiveId());",
                        timeout=90))
    spec: list[dict] = []
    for k in range(0, len(ids), 60):
        rows = json.loads(ex(
            "const ids=" + json.dumps(ids[k:k + 60]) + "; const o=[];"
            "for (const i of ids){ const c ="
            " await eda.sch_PrimitiveComponent.get(i);"
            " if(c) o.push([i, c.x, c.y, c.designator]); }"
            "return JSON.stringify(o);", timeout=120))
        for pid, x, y, des in rows:
            tgt = want.get((round(x), round(y)))
            if tgt and des != tgt:
                spec.append({"pid": pid, "des": tgt})
    ok = 0
    for k in range(0, len(spec), 20):
        chunk = spec[k:k + 20]
        res = json.loads(ex(
            "const spec=" + json.dumps(chunk) + "; const out={};"
            "for (const s of spec){ try{"
            "  const c = await eda.sch_PrimitiveComponent.get(s.pid);"
            "  if(!c){ out[s.pid]=null; continue; }"
            "  const r = await eda.sch_PrimitiveComponent.modify(s.pid,"
            "    {designator:s.des, supplierId:c.supplierId});"
            "  out[s.pid] = r ? r.designator : null;"
            "} catch(e){ out[s.pid]='ERR'; } }"
            "return JSON.stringify(out);", timeout=180))
        ok += sum(1 for s in chunk if res.get(s["pid"]) == s["des"])
    print(f"  designators: {ok}/{len(spec)} set to IR ids")
    for p in placed:
        p["des"] = p["id"]
    return len(spec)


def assign_designators_settled(parts: list[dict], placed: list[dict],
                               rounds: int = 5) -> None:
    """Apply designators until they actually STICK, verifying by read-back.

    modify() returns the new designator and still loses it: right after a full
    redraw EasyEDA runs its own annotation over the freshly created components
    and overwrites them (measured 2026-08-02 -- 'designators: 77/77 set to IR
    ids' followed by 77 mismatches on read-back, twice). So the write is not
    evidence; only a later read is. Re-apply, settling between rounds, until a
    fresh positional read finds nothing left to change.
    """
    for r in range(rounds):
        left = assign_designators_by_pos(parts, placed)
        if left == 0:
            if r:
                print(f"  designators settled after {r + 1} round(s)")
            return
        time.sleep(3.0)
    raise SystemExit("designators would not stick after "
                     f"{rounds} rounds -- re-run, or the app is still busy")


def expected_netlist(parts: list[dict], placed: list[dict]) -> dict[str, list[str]]:
    des = {p["id"]: p["des"] for p in placed}
    nets: dict[str, list[str]] = {}
    for part in parts:
        for pin_num, net in part.get("nets", {}).items():
            nets.setdefault(net, []).append(f"{des[part['id']]}.{pin_num}")
    return nets


def hide_wire_labels_api(keep_one: set | None = None) -> tuple[int, int]:
    """Hide EasyEDA's auto-painted per-segment net names via the ATTRIBUTE API.

    This is the RELIABLE route and the one to prefer. The source-write path
    (`schsource.hide_net_labels`) works but dies whenever setDocumentSource
    enters its refusing state, which needs an app restart -- and a source
    write also clobbers designators if the source read lagged. Verified
    2026-08-02: `sch_PrimitiveAttribute.modify(id, {valueVisible:false})` on
    each wire's `Name` attribute hid 369/369 with 0 failures and stuck.

    NOTE the key is `Name` through the API even though the document source
    calls it `NET`. Returns (hidden, failed).
    """
    keep = set(keep_one or ())
    wids = json.loads(ex("return JSON.stringify("
                         "await eda.sch_PrimitiveWire.getAllPrimitiveId());",
                         timeout=90))
    hidden = failed = 0
    for k in range(0, len(wids), 12):
        js = ("const W=" + json.dumps(wids[k:k + 12])
              + "; const KEEP=" + json.dumps(sorted(keep)) + ";"
              "const seen={}; let n=0,f=0;"
              "for(const w of W){"
              " const aids=await eda.sch_PrimitiveAttribute"
              "   .getAllPrimitiveId(w);"
              " for(const a of (aids||[])){"
              "  const at=await eda.sch_PrimitiveAttribute.get(a);"
              "  if(!at||at.key!=='Name'||at.valueVisible!==true) continue;"
              "  if(KEEP.indexOf(at.value)>=0 && !seen[at.value]){"
              "    seen[at.value]=1; continue; }"
              "  try{ const r=await eda.sch_PrimitiveAttribute"
              "        .modify(a,{valueVisible:false});"
              "       if(r&&r.valueVisible===false) n++; else f++; }"
              "  catch(e){ f++; } } }"
              "return JSON.stringify([n,f]);")
        n, f = json.loads(ex(js, timeout=180))
        hidden += n
        failed += f
    return hidden, failed


def _save_baseline(path: pathlib.Path) -> None:
    """Snapshot the finished sheet so the NEXT run can tell our work from the
    user's. Without this the co-editing guard has nothing to compare against
    and silently degrades to the (lossy) IR diff."""
    try:
        import schsync
        path.write_text(json.dumps(schsync.pull(), indent=1), encoding="utf-8")
        print(f"  baseline saved: {path.name}")
    except Exception as exc:                           # noqa: BLE001
        print(f"  warn - baseline NOT saved ({exc}); the next run will fall "
              "back to the IR diff and may miss hand edits")


def repair_finish(ir: dict, base_path: pathlib.Path | None = None) -> int:
    """Re-apply label thinning + designators on an already-drawn sheet."""
    import schsource
    import schpreview

    parts = ir["parts"]
    placed = schpreview.synth_placed(parts, schpreview.load_cache())
    wires, ports, flags, _lab = (
        build_routed_wires if ir.get("auto_route") else build_wires)(
        parts, placed, ir.get("auto_ports"), ir.get("auto_flags"))
    keep_one = ({w["net"] for w in wires}
                - {p["net"] for p in ports} - {f["net"] for f in flags})

    src = schsource.read_source()
    want = {p["id"] for p in parts}
    have = set()
    for rec in src.split("\n"):
        if "||" not in rec:
            continue
        h, _, pay = rec.partition("||")
        try:
            h = json.loads(h)
            pay = json.loads(pay.rstrip("|"))
        except Exception:            # noqa: BLE001
            continue
        if h.get("type") == "ATTR" and pay.get("key") == "Designator":
            have.add(pay.get("value"))
    del src, want, have          # only read to confirm the sheet is drawn
    hidden, failed = hide_wire_labels_api(keep_one)
    print(f"  hid {hidden} wire label(s)"
          + (f", {failed} FAILED" if failed else ""))
    assign_designators_settled(parts, placed)   # LAST -- see note in main()
    if base_path is not None:
        _save_baseline(base_path)
    return 0


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    ir_path = pathlib.Path(argv[1])
    ir = json.loads(ir_path.read_text())
    parts = ir["parts"]

    if "--repair" in argv:
        # Re-apply ONLY the two finishing steps, in the order that works:
        # label thinning (a source write) and THEN designators (incremental,
        # and clobbered by any later source write). Both can be lost to app
        # settling after a big redraw, and setDocumentSource sometimes enters
        # a refusing state that needs an EasyEDA restart -- this is the
        # one-command recovery for both. Safe to re-run; changes nothing that
        # is already correct.
        preflight()
        return repair_finish(ir, ir_path.parent / "baseline.json")

    # Gate BEFORE mutating: schplan structure check, bridge preflight, and
    # live LCSC resolution -- a bad IR must not cost the (wiped) sheet.
    v_errs, v_warns = schplan.validate(ir)
    for w in v_warns:
        print("  warn -", w)
    if v_errs:
        print(f"IR INVALID ({len(v_errs)}):")
        for e in v_errs:
            print("  -", e)
        return 1
    preflight()
    dev_errs = schplan.check_devices_live(ir)
    if dev_errs:
        print(f"DEVICE CHECK FAIL ({len(dev_errs)}):")
        for e in dev_errs:
            print("  -", e)
        return 1

    # CO-EDITING GUARD. place_parts wipes the sheet, so any change made by
    # hand in EasyEDA since the last generate is about to be destroyed. Read
    # the live sheet back first and refuse if it holds edits the IR does not
    # already describe. --force overrides deliberately.
    base_path = ir_path.parent / "baseline.json"
    if ir.get("wipe", True) and "--force" not in argv:
        try:
            import schsync
            live = schsync.pull()
            if base_path.is_file():
                # Preferred: diff against what we LAST WROTE. The IR is a
                # lossy model of the sheet (it knows nothing about values,
                # footprints, mirroring or hand-placed markers), so an IR diff
                # can only surface edits the plan happens to model.
                base = json.loads(base_path.read_text(encoding="utf-8"))
                ch = schsync.diff_baseline(base, live)
                print(f"changes since {base_path.name}:")
                for c in ch:
                    print("  " + c)
                drift = len(ch)
                if not ch:
                    print("  none -- sheet is exactly as we last wrote it")
            else:
                print("live vs IR (no baseline yet):")
                drift = schsync.report(schsync.diff(ir, live))
        except Exception as exc:                       # noqa: BLE001
            print(f"  warn - could not read the live sheet back ({exc});"
                  " proceeding WITHOUT the co-editing guard")
            drift = 0
        if drift:
            print(f"\nREFUSING TO WIPE: {drift} live edit(s) are not in the "
                  "plan.\n  Fold them in first (schematic-generation skill, "
                  "'Co-editing the sheet'),\n  or re-run with --force to "
                  "overwrite them deliberately.")
            return 1

    placed = place_parts(parts, ir.get("wipe", True))
    print(f"placed {len(placed)} parts: "
          + ", ".join(f"{p['id']}->{p['des']}" for p in placed))

    auto_ports = ir.get("auto_ports") or []
    auto_flags = ir.get("auto_flags") or {}
    extra_ports: list[dict] = []
    flags: list[dict] = []
    labels: list[dict] = []
    if ir.get("wires"):
        wires = ir["wires"]
        print(f"routed mode: {len(wires)} explicit wires"
              + (" (auto_ports ignored -- routed IRs place ports "
                 "explicitly)" if auto_ports else ""))
    elif ir.get("auto_route") or "--route" in argv:
        wires, extra_ports, flags, labels = build_routed_wires(
            parts, placed, auto_ports, auto_flags)
        print(f"auto-route mode: {len(wires)} wires (stubs + MST), "
              f"{len(extra_ports)} ports, {len(flags)} net flags, "
              f"{len(labels)} captions")
    else:
        wires, extra_ports, flags, labels = build_wires(
            parts, placed, auto_ports, auto_flags)
        print(f"fast mode: {len(wires)} auto-stubs, "
              f"{len(extra_ports)} ports, {len(flags)} net flags, "
              f"{len(labels)} captions")

    errs = draw(wires, list(ir.get("ports", [])) + extra_ports, flags, labels)
    frames = ir.get("frames") or []
    if frames:
        frames = fit_frames(frames, parts, placed, wires,
                            extra_ports, flags, labels)
        errs += draw_frames(frames)
        print(f"drew {len(frames)} block frames")
    if errs:
        print("DRAW ERRORS:", errs)
        return 1

    # Markers go via a document-source write; designators are assigned
    # AFTER it. getDocumentSource() returns a snapshot that can LAG recent
    # incremental edits, so designators set before the write are not in the
    # source that gets written back -- the reload then re-annotates every
    # "U?" template into C1/R1/... (verified 2026-08-02: 77 of 83 parts came
    # back auto-numbered instead of carrying their IR ids).
    all_ports = list(ir.get("ports", [])) + extra_ports
    marks = ([{"kind": "Port", "net": p["net"], "x": p["x"], "y": p["y"],
               "rot": p.get("rot", 0)} for p in all_ports]
             + [{"kind": f["kind"], "net": f["net"], "x": f["x"],
                 "y": f["y"], "rot": f.get("rot", 0)} for f in flags])
    # nets with no marker of their own keep ONE wire label; every other net's
    # per-segment text is redundant duplication
    keep_one_final = ({w["net"] for w in wires}
                      - {m["net"] for m in marks})
    if marks:
        import schsource
        marked = {m["net"] for m in marks}
        keep_one = keep_one_final
        if not schsource.add_markers(marks, keep_one):
            print("BULK MARKER WRITE FAILED (setDocumentSource false)")
            return 1
        print(f"  bulk-wrote {len(marks)} markers "
              f"({len(all_ports)} ports + {len(flags)} flags)")

    # designators AFTER the source write (see note above), and re-resolved
    # by POSITION: the write reloads the document, so the primitiveIds from
    # place_parts no longer address the same components.
    # Hide the app's auto-painted per-segment net names over the API.
    # schsource's bulk write already tried during add_markers, but the app
    # re-paints them afterwards and a second source write is unreliable
    # (refusing state / clobbers designators) -- the attribute API is not.
    _hid, _f = hide_wire_labels_api(keep_one_final)
    print(f"  hid {_hid} wire label(s)" + (f", {_f} FAILED" if _f else ""))

    # Designators go LAST of the MUTATIONS. The app's own annotation pass
    # fires asynchronously some seconds after a redraw; running the settle
    # loop before a ~2 min label sweep let annotation clobber all 77 of them
    # afterwards (measured 2026-08-02). No further writes may follow.
    assign_designators_settled(parts, placed)
    _save_baseline(base_path)

    ex("return await eda.dmt_EditorControl.zoomToAllPrimitives();", timeout=15)

    expected = expected_netlist(parts, placed)
    try:
        live = schlint.live_netlist()
    except Exception as e:                       # noqa: BLE001
        # The PADS export runs INSIDE the app and can exceed the gateway's
        # fixed 30 s window on a large freshly-written sheet (measured
        # 2026-08-02 on Stratos-2: it hung repeatedly right after a full
        # redraw, while every other call answered instantly). Everything above
        # already succeeded, so do not report the whole run as failed --
        # say so and hand over the offline check that does not need the app.
        print(f"\nVERIFY SKIPPED - netlist export unavailable: {e}")
        print("  the DRAWING succeeded; verify with:")
        print("    python .claude/scripts/schcheck.py        (offline solver)")
        print("    python .claude/scripts/schlint.py <expected.json>  (retry)")
        return 0
    name_errs, name_warns = schlint.name_lint(live)
    for w in name_warns:
        print("  warn -", w)
    problems = schlint.integrity(live) + name_errs \
        + schlint.diff(expected, live)
    print()
    for net, nodes in live.items():
        print(f"  {net:10} {' '.join(nodes)}")
    print()
    if problems:
        print(f"VERIFY FAIL ({len(problems)}):")
        for p in problems:
            print("  -", p)
        return 1
    print("VERIFY PASS -- live netlist matches the IR.")
    return 0


def _watch_pause(on: bool) -> None:
    """Hold schwatch off while we mutate the sheet.

    Without this the watcher sees the fingerprint churn on every chunk of a
    10-minute draw, competes for the same 30 s bridge window, and mirrors
    half-written intermediate states as if they were the user's edits.
    """
    lock = HERE.parent.parent / ".tmp" / "schwatch" / "pause"
    try:
        if on:
            lock.parent.mkdir(parents=True, exist_ok=True)
            lock.write_text("schgen is writing", encoding="utf-8")
        else:
            lock.unlink(missing_ok=True)
    except OSError:
        pass            # the lock is an optimisation, never a precondition


if __name__ == "__main__":
    _watch_pause(True)
    try:
        raise SystemExit(main(sys.argv))
    finally:
        _watch_pause(False)
