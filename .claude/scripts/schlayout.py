#!/usr/bin/env python3
"""schlayout.py -- compile a block-level plan into a schgen IR (no hand x/y).

The archetype/sheet-composer layer of knowledge/auto-design-philosophy.md
(Parts 1.4 + 1.5). The LLM authors a PLAN -- blocks, templates, nets -- and
this script computes every coordinate from MEASURED symbol bounding boxes,
then emits a schgen.py IR. Constraint reduction, not general layout: parts
sit in rows/columns whose pitch comes from real grown bboxes, so overlap is
impossible by construction.

Symbol metrics cache (.claude/scripts/cache/symbol-metrics.json):
  measured once per LCSC id on the live sheet (--measure places the symbol
  at a staging point, reads its bbox + pins, deletes it, caches the result).
  Layout itself is then fully offline and deterministic.

Plan schema (see .claude/scripts/examples/555-astable.plan.json):
{
  "sheet":  {"origin": [300, 300], "max_row_width": 1400,
             "grid": 5},                                     # optional
  # "grid" is the snap the whole compile uses. MEASURE it off the live sheet
  # (gcd of the part coordinates) rather than assuming -- a plan compiled on
  # a coarser grid than the user works on cannot land on their positions.
  #
  # Absorbed layout (schlayout.py <plan> --absorb <live.json>):
  #   block "at":   [x, y] -- the block's top-left grown corner, placed
  #                 verbatim, shelf packer bypassed. A floorplan is a human
  #                 call about grouping; there is no rule to derive it.
  #   part "nudge": [dx, dy] -- a DELIBERATE deviation from the template,
  #                 replayed after the template lays the block out. Safe to
  #                 store as data because the forward model reproduces live
  #                 pin geometry exactly (361/361 pins, 0 deviation).
  # "groups": [{"name","title","blocks":[...]}] -- blocks that are ONE circuit.
  #   Members are laid out adjacently (never split by an unrelated block), get one
  #   outer titled frame on the sheet, and are FUSED INTO A SINGLE RIGID TILE by
  #   pcbcompose, so the PCB cannot scatter what the schematic calls one thing.
  #   Declared once, read by both solvers -- see _apply_groups below.
  "blocks": [
    {"name": "timer_core", "template": "central-ic",
     "parts": [
       {"id": "U1", "lcsc": "C7593"},                  # first part = the IC
       {"id": "R1", "lcsc": "C21190", "side": "left"},
       {"id": "C2", "lcsc": "C14663", "side": "below"} # decoupler row
     ]},
    {"name": "led_out", "template": "power-chain",
     "parts": [{"id": "R3", "lcsc": "C23138"},         # order = left -> right
               {"id": "D1", "lcsc": "C2286", "mirror": true}]}
  ],
  "nets": [{"name": "VCC", "class": "power", "pins": ["U1.8", "U1.4", "R1.1"]},
           {"name": "OUT", "pins": ["U1.3", "R3.1"]}, ...]
}

Templates: series-tap (2+ parts in series plus side:"tap" branches off the
junction between the first two -- the canonical tee: split termination, a
divider with a feedforward cap, an LC with a shunt leg),
central-ic (IC centre, side: left/right/below columns+row),
power-chain / passive-row (L->R row), connector-column / divider (top->down
column). Per-part "rot" overrides the template default; passives in columns
default to 90 (vertical), rows to 0.

Nets carry connectivity by NAME (fast mode: one named stub per pin --
memory: easyeda-wire-net-param-is-a-label), so this layout is cosmetic and
cannot create an open. Power/ground-class nets are emitted as auto_ports:
schgen places a net-port flag at every stub end on those nets.

Usage:
    python .claude/scripts/schlayout.py plan.json -o ir.json   # compile
    python .claude/scripts/schlayout.py plan.json --measure -o ir.json
                                  # first measure any un-cached LCSC ids live
    python .claude/scripts/schlayout.py --measure C7593 C21190 ...
                                  # just extend the cache (needs bridge +
                                  # an OPEN SCRATCH schematic -- it creates
                                  # and deletes staging symbols)
Then:
    python .claude/scripts/schplan.py ir.json [--live]
    python .claude/scripts/schgen.py ir.json
"""
from __future__ import annotations

import collections
import json
import pathlib
import os
import sys

HERE = pathlib.Path(__file__).resolve().parent
CACHE_DIR = pathlib.Path(os.environ.get("AGENT_CACHE_DIR") or (HERE / "cache"))  # KiCad fork: AGENT_CACHE_DIR selects the cache set
sys.path.insert(0, str(HERE))

CACHE = CACHE_DIR / "symbol-metrics.json"
# Sheet snap grid for part origins. 5 matches schlint.GRID and the grid the
# live sheet actually uses -- measured, not assumed: the gcd of all 166 part
# coordinates on Stratos-2 is 5, and 54 of them are ODD multiples of 5, so a
# 10-grid could not represent them. Snapping to 10 while the user worked on 5
# put 47 of 83 parts half a grid step off their own positions on regenerate.
# Override per board with plan["sheet"]["grid"].
SNAP = 5
# Base reserves; the REAL reserve per side is max(base, exit_extras) computed
# from measured pin exit directions + what marker each net carries (flag/
# port/text) -- user-caught 2026-08-02: flat margins let flags of column
# neighbours overlap and ports pile up on tall connectors.
MARGIN = 40        # cross-axis base
GROUP_PAD = 45     # sheet units between a group frame and its member frames
MARGIN_ALONG = 25  # along-axis base inside a row/column
# extra padding around a block's union bbox (user feedback 2026-08-02:
# blocks were bunched together; ports and net-name text need air).
# 150, not 90 (user feedback 2026-08-19: boundary overlaps persisted): the
# block bbox covers BODIES+PINS only, but a stub (30) plus a port pennant
# (~70) reaches ~100 units past a pin, so 90 of air was fully consumed by a
# single port and facing glyphs from two blocks could cross both frames.
BLOCK_PAD = 150
# Minimum air demanded between any two frame rectangles (validated after
# compose; at-pinned blocks bypass the shelf packer, so this is the only
# thing that checks THEM).
MIN_FRAME_GAP = 60
# Every block is enclosed in a titled frame rectangle on the sheet (user
# request 2026-08-02: "enclose the schematic modules ... inside one box ...
# along with the text of the name of that subsection"). The frame sits
# FRAME_PAD outside the block's union bbox and reserves FRAME_TITLE of
# headroom for its caption -- both smaller than BLOCK_PAD, so neighbouring
# frames can never touch.
FRAME_PAD = 20
FRAME_TITLE = 30

STUB = 30            # keep in sync with schgen.STUB
CHAIN_GAP = 2 * STUB  # anchored satellites: the two stubs meet, so the link is one straight run
TAP_GAP = 60         # series column -> tap branch clearance (series-tap)
TAP_PORT = 130       # clear strip opposite the tap for the junction net port
_PIN_DIR = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}
STAGE = (3000, 3000)  # staging point for --measure, far from real content

ROW_TEMPLATES = {"power-chain", "passive-row"}
COL_TEMPLATES = {"connector-column", "divider"}
TEMPLATES = (ROW_TEMPLATES | COL_TEMPLATES
             | {"central-ic", "series-tap", "series-pass"})


# ---------------------------------------------------------------- metrics --

# Plan keys that are meaningless to the layout solver and MUST reach the board anyway.
BOARD_PASSTHROUGH = ("silk", "silk_offset")

def load_cache() -> dict:
    if CACHE.is_file():
        return json.loads(CACHE.read_text(encoding="utf-8"))
    return {}


def save_cache(cache: dict) -> None:
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(cache, indent=1, sort_keys=True),
                     encoding="utf-8")


def measure(lcsc_ids: list[str]) -> dict:
    """Measure symbols live: place at a staging point, read bbox+pins, delete.

    Needs the bridge up and a SCRATCH schematic active -- it creates and
    deletes primitives (never run it on a sheet you care about; the staging
    symbols are deleted again, but BETA APIs deserve caution).
    """
    from edabridge import ex, preflight

    preflight()
    cache = load_cache()
    todo = [i for i in dict.fromkeys(lcsc_ids) if i not in cache]
    if not todo:
        return cache
    res: dict = {}
    for k in range(0, len(todo), 5):   # chunked: bridge kills a call at 30 s
        res.update(_measure_chunk(todo[k:k + 5]))
    bad = {k: v["err"] for k, v in res.items() if v.get("err")}
    if bad:
        raise SystemExit("measure failed: "
                         + "; ".join(f"{k}: {v}" for k, v in bad.items()))
    for k, v in res.items():
        if not v.get("bbox"):
            # bbox API returned nothing -- synthesize one from the pin cloud
            xs = [p[0] for p in v["pins"].values()] or [0]
            ys = [p[1] for p in v["pins"].values()] or [0]
            v["bbox"] = [min(xs) - 10, min(ys) - 10, max(xs) + 10, max(ys) + 10]
        cache[k] = v
    save_cache(cache)
    print(f"measured {len(res)} symbol(s); cache now {len(cache)} entries")
    return cache


def _measure_chunk(todo: list[str]) -> dict:
    from edabridge import ex, UPDATE_PROMPT_WATCH_START, UPDATE_PROMPT_WATCH_STOP

    code = UPDATE_PROMPT_WATCH_START + (
        "const ids = " + json.dumps(todo) + ";"
        "const SX = " + str(STAGE[0]) + ", SY = " + str(STAGE[1]) + ";"
        "const out = {};"
        "for (const id of ids) {"
        "  try {"
        # 'SYS:<deviceUuid>@<libraryUuid>' = system-library device (no LCSC)
        "    let dev;"
        "    if (id.startsWith('SYS:')) {"
        "      const [u, l] = id.slice(4).split('@');"
        "      dev = await eda.lib_Device.get(u, l);"
        "    } else {"
        "      const devs = await eda.lib_Device.getByLcscIds([id]);"
        "      dev = devs && devs[0];"
        "    }"
        "    if (!dev) { out[id] = {err: 'no device'}; continue; }"
        "    const c = await eda.sch_PrimitiveComponent.create("
        "      dev, SX, SY, undefined, 0, false, false, false);"
        "    if (!c) { out[id] = {err: 'create null'}; continue; }"
        "    const bb = await eda.sch_Primitive.getPrimitivesBBox([c.primitiveId]);"
        "    const pins = await eda.sch_PrimitiveComponent"
        "      .getAllPinsByPrimitiveId(c.primitiveId);"
        "    const pm = {}, pd = {}, pn = {};"
        "    for (const p of (pins || [])) {"
        "      pm[String(p.pinNumber)] = [p.x - SX, p.y - SY];"
        "      pd[String(p.pinNumber)] = p.rotation;"
        "      pn[String(p.pinNumber)] = String(p.pinName); }"
        "    await eda.sch_PrimitiveComponent.delete(c.primitiveId);"
        "    out[id] = { name: dev.name || id,"
        "      bbox: bb ? [bb.minX - SX, bb.minY - SY, bb.maxX - SX, bb.maxY - SY]"
        "               : null,"
        "      pins: pm, pindirs: pd, pinnames: pn };"
        "  } catch (e) { out[id] = {err: String(e)}; }"
        "}"
        "__result = JSON.stringify(out);"
    ) + UPDATE_PROMPT_WATCH_STOP
    return json.loads(ex(code, timeout=60))


# ----------------------------------------------------------------- layout --

def mirrored(entry: dict) -> dict:
    """Symbol entry reflected about its vertical axis -- EasyEDA `mirror`.

    VERIFIED against the live N600 sheet (2026-08-05): Q9 carries
    mirror:true at x=1535 and its wires land at gate x=1555, drain/source
    x=1525, i.e. every pin offset x-NEGATED (-20 -> +20, +10 -> -10). The
    offline pipeline computed those same pins at 1515/1545 -- 40 and 20
    units wrong -- because nothing outside schgen ever read the flag.

    Nothing caught it: connectivity is name-driven, so the netlist verified
    while the router was placing wires, markers and obstacle boxes against
    coordinates the app never used. The visible symptom was PGATE drawn
    straight THROUGH the Q9/Q10 bodies.

    Applied in the symbol's LOCAL frame, before rotation.
    """
    x0, y0, x1, y1 = entry["bbox"]
    out = dict(entry)
    out["bbox"] = [-x1, y0, -x0, y1]
    out["pins"] = {k: [-v[0], v[1]] for k, v in entry["pins"].items()}
    out["pindirs"] = {k: (180 - d) % 360
                      for k, d in (entry.get("pindirs") or {}).items()}
    return out


def sym(cache: dict, p: dict) -> dict:
    """Cached symbol for a plan/IR part, mirrored if the part is."""
    e = cache[p["lcsc"]]
    return mirrored(e) if p.get("mirror") else e


def rot_bbox(bb: list[float], rot: int) -> tuple[float, float, float, float]:
    """Axis-aligned bbox (relative to origin) after rotation.

    Exact for 0/180. For 90/270 EasyEDA's rotation sign is not relied on:
    we return the UNION of both possible 90-degree AABBs, which is a safe
    conservative bound -- overlap stays impossible by construction.
    """
    x0, y0, x1, y1 = bb
    if rot % 360 == 0:
        return x0, y0, x1, y1
    if rot % 360 == 180:
        return -x1, -y1, -x0, -y0
    return min(-y1, y0), min(x0, -x1), max(-y0, y1), max(x1, -x0)


def rot_dir_cw(d: tuple, rot: int) -> tuple:
    """Rotate a unit direction CLOCKWISE by rot degrees (part rotation)."""
    x, y = d
    for _ in range((rot // 90) % 4):
        x, y = y, -x
    return x, y


def net_is_gnd(net: str, flag_nets) -> bool:
    """Ground-kind flags bend DOWN, Power bends UP (matches schgen)."""
    kind = flag_nets.get(net) if hasattr(flag_nets, "get") else None
    if kind is not None:
        return kind == "Ground"
    return "GND" in net.upper()


def exit_extras(entry: dict, rot: int, pin_nets: dict,
                flag_nets, port_nets) -> dict:
    """Per-side reserve (l/r/t/b) a part needs beyond its body: stub + the
    marker its net carries at the stub end. Uses MEASURED pin exit
    directions (entry['pindirs'], pin rotation from the live symbol) so the
    reserve mirrors what schgen will actually draw."""
    ex = {"l": 0.0, "r": 0.0, "t": 0.0, "b": 0.0}
    dirs = entry.get("pindirs") or {}
    # how many wired pins leave on each side: 3+ on one side means a 10-pitch
    # IC column, where schgen turns power/ground flags into net PORTS (no
    # glyph fits) -- so that side must be reserved port-sized, not flag-sized
    crowd: dict = {}
    for num in (pin_nets or {}):
        pr = dirs.get(str(num))
        if pr is not None:
            crowd[pr] = crowd.get(pr, 0) + 1
    for num, net in (pin_nets or {}).items():
        pr = dirs.get(str(num))
        if pr is None:
            continue
        dx, dy = rot_dir_cw(_PIN_DIR.get(pr, (1, 0)), rot)
        side = "r" if dx > 0 else "l" if dx < 0 else "t" if dy > 0 else "b"
        # a lane of slack only where schgen might actually need one: a pin
        # alone on its side has no neighbour to step around
        slack = 25 if crowd.get(pr, 0) >= 2 else 0
        if net in flag_nets and crowd.get(pr, 0) >= 3 and RAIL_ESCAPE != "drop":
            # (rail_escape "drop": the rail drops past its side's pins instead
            # of walking outward past their markers -- schgen._lane_len -- so
            # it takes an ordinary flag reserve below)
            # a Ground/Power glyph on a crowded (10-pitch) IC column has to
            # clear the net PORTS its neighbours carry -- schgen lane-shifts it
            # outward past them, so reserve for the port column PLUS the glyph
            req = STUB + 4 * 25 + 40
        elif net in port_nets:
            req = STUB + slack + 38 + 6.5 * len(net)
        elif net in flag_nets:
            if dx != 0:          # bends clear of the row, then hangs a glyph
                req = STUB + slack + 14
                vert = "b" if net_is_gnd(net, flag_nets) else "t"
                ex[vert] = max(ex[vert], 60.0)
            else:
                req = STUB + slack + 36
        else:
            req = STUB + 16          # routed/bare stub
        ex[side] = max(ex[side], req)
    # narrow part with a wired top pin gets its designator BESIDE the body
    # (schgen.part_label_box) -- reserve the label strip on the right, or the
    # neighbour's markers land on the text (user-caught 2026-08-02)
    pts = [rot_point(p[0], p[1], rot) for p in entry.get("pins", {}).values()]
    if pts and (max(x for x, _ in pts) - min(x for x, _ in pts)) <= 45:
        for num in (pin_nets or {}):
            pr = dirs.get(str(num))
            if pr is not None and rot_dir_cw(
                    _PIN_DIR.get(pr, (1, 0)), rot) == (0, 1):
                ex["r"] = max(ex["r"], 84.0)
                break
    return ex


def grown(entry: dict, rot: int, axis: str = "",
          extras: dict | None = None) -> tuple:
    """Grown bbox of a cached symbol: body bbox UNION pin endpoints, plus
    per-side reserve = max(base margin, exit_extras). getPrimitivesBBox
    returns the BODY only -- pins stick out beyond it (measured: passive
    body +-10.5, pins at +-20). axis "h"/"v" shrinks the along-axis base so
    parts in a row/column stack close when nothing big hangs off them."""
    x0, y0, x1, y1 = entry["bbox"]
    for p in entry.get("pins", {}).values():
        x0, y0 = min(x0, p[0]), min(y0, p[1])
        x1, y1 = max(x1, p[0]), max(y1, p[1])
    x0, y0, x1, y1 = rot_bbox([x0, y0, x1, y1], rot)
    bx = MARGIN_ALONG if axis == "h" else MARGIN
    by = MARGIN_ALONG if axis == "v" else MARGIN
    e = extras or {}
    return (x0 - max(bx, e.get("l", 0)), y0 - max(by, e.get("b", 0)),
            x1 + max(bx, e.get("r", 0)), y1 + max(by, e.get("t", 0)))


RAIL_ESCAPE = "lane"   # mirror of schgen.RAIL_ESCAPE, set per plan by set_grid
MARKER_ROOM = False    # _lay_col: book an in-line port's length beside a facing rail glyph
                       # (plan opt-in "marker_room": true, set by set_grid)
HANG_CHAINS = False    # central-ic: per-pin series chains hang as nested columns (_lay_hang)
                       # (plan opt-in "hang_chains": true, set by set_grid)


def set_grid(plan: dict) -> None:
    """Adopt this plan's snap grid (sheet.grid) for the whole compile, and its
    rail escape style ("rail_escape": "drop" -- see schgen._lane_len)."""
    global SNAP, RAIL_ESCAPE, MARKER_ROOM, HANG_CHAINS   # noqa: PLW0603
    SNAP = (plan.get("sheet") or {}).get("grid", 5)
    RAIL_ESCAPE = plan.get("rail_escape") or "lane"
    MARKER_ROOM = bool(plan.get("marker_room"))
    HANG_CHAINS = bool(plan.get("hang_chains"))


def snap(v: float) -> float:
    return round(v / SNAP) * SNAP


def _rail_orient(parts, cache, netinfo):
    """Stand a rail-to-ground part up the conventional way: supply pin UP,
    ground pin DOWN.

    The single most agreed convention in every drafting guide, and the one a
    reader uses to find the supply without tracing. It has to be computed,
    not authored: rotation is relative to the SYMBOL, so "vertical" is 90 for
    a natively-horizontal passive and 0 for a natively-vertical one, and a
    plan that writes a fixed angle gets one of the two families wrong. The
    N600 bulk-decoupling bank came out with its ground rail on TOP and its
    VBB rail underneath for exactly that reason.
    """
    if not netinfo:
        return parts
    pin_nets, flag_nets = netinfo[0], netinfo[1]
    out = []
    for p in parts:
        mine = pin_nets.get(p["id"], {})
        if len(mine) != 2:
            out.append(p)
            continue
        want = {}
        for pin, net in mine.items():
            if net_is_gnd(net, flag_nets):
                want[pin] = _want((0, -1))
            elif net in flag_nets:
                want[pin] = _want((0, 1))
        # nothing to say when neither pin is a rail, or when BOTH are supplies
        # (a flying cap between VBB and VCP has no "up" the convention knows)
        if not want or len({d for d, _w in want.values()}) != len(want):
            out.append(p)
            continue
        r = _best_rot(p, cache, want)
        if r is None:
            out.append(p)
            continue
        if "rot" in p:
            # The author chose the AXIS ("stand this up"); the convention
            # chooses which end is up. Overriding only by 180 keeps their
            # intent and still puts the supply on top -- flipping the axis
            # here would silently undo a deliberate `rot`.
            if (r - p["rot"]) % 180 == 0 and r != p["rot"]:
                out.append({**p, "rot": r})
            else:
                out.append(p)
        else:
            out.append({**p, "rot": r})
    return out


def _flag_side_orient(parts, cache, netinfo):
    """Vertical FLIP for a part whose horizontal-exit RAIL pin is on the wrong side of a
    sibling: a supply pin with another same-side pin ABOVE it, or a ground pin with one
    BELOW it.

    The flag of such a pin cannot stand where it belongs -- its glyph direction runs into
    the neighbouring pin -- so side_plan escalates it to a 1-tap rail that escapes past the
    outermost row, and that escape has to cross whatever stands beside the part. On
    stratos2-comms (2026-09-17) the buzzer BZ1, turned 180 to face Q1, had +5V UNDER
    BUZZ_DRV: its rail ran straight through Q1's body and parked the flag on Q1's GND stub.

    A vertical flip is rotate-by-180 with mirror toggled (mirror is an x-negation in the
    local frame, `mirrored()`): every pin keeps its EXIT direction, so nothing the partner
    vote decided changes, only the vertical order of the pins. New evidence, its own pass,
    after the partner and rail votes (sop-schematic-style 5b). An author-set `mirror` is
    a deliberate choice and is left alone; only the count of wrongly-ordered rail pins
    decides, and the flip must strictly reduce it."""
    if not netinfo:
        return parts
    pin_nets, flag_nets = netinfo[0], netinfo[1]
    distributed = netinfo[3] if len(netinfo) > 3 else set(flag_nets)

    def wrong(q, mine):
        e = sym(cache, q)
        rot = q.get("rot", 0)
        dirs = e.get("pindirs") or {}
        pos, ex = {}, {}
        for pin, pv in e["pins"].items():
            pos[pin] = rot_point(pv[0], pv[1], rot)
            d = dirs.get(pin)
            ex[pin] = rot_dir_cw(_PIN_DIR[d], rot) if d in _PIN_DIR else None
        n = 0
        for pin, net in mine.items():
            pin = str(pin)
            if net not in distributed or pin not in pos:
                continue
            d = ex.get(pin)
            if not d or d[1] != 0:
                continue                    # only horizontal exits: vertical ones stand up
            y = pos[pin][1]
            sibs = [pos[k][1] for k in pos if k != pin and ex.get(k) == d]
            if not sibs:
                continue
            if net_is_gnd(net, flag_nets):
                n += int(any(oy < y for oy in sibs))
            else:
                n += int(any(oy > y for oy in sibs))
        return n

    out = []
    for p in parts:
        mine = pin_nets.get(p["id"], {})
        if not mine or "mirror" in p:
            out.append(p)
            continue
        cur = wrong(p, mine)
        if not cur:
            out.append(p)
            continue
        flipped = {**p, "rot": (p.get("rot", 0) + 180) % 360, "mirror": True}
        if wrong(flipped, mine) < cur:
            print(f"  note - {p['id']}: vertical flip (rot {p.get('rot', 0)} -> "
                  f"{flipped['rot']} + mirror) so its rail pin escapes past no sibling")
            out.append(flipped)
        else:
            out.append(p)
    return out


def _lay_row(parts, cache, default_rot: int = 0, netinfo=None):
    """L->R row; bbox vertical centres aligned on y=0. Returns local coords."""
    parts = _neighbour_orient(parts, cache, netinfo, axis="h")
    parts = _rail_orient(parts, cache, netinfo)
    parts = _flag_side_orient(parts, cache, netinfo)
    out, cursor = [], 0.0
    top, bot = 0.0, 0.0
    for p in parts:
        rot = p.get("rot", default_rot)
        g = grown(sym(cache, p), rot, axis="h",
                  extras=_extras_for(p, cache, rot, netinfo))
        x = snap(cursor - g[0])
        y = snap(-(g[1] + g[3]) / 2)
        out.append({**p, "rot": rot, "_x": x, "_y": y})
        cursor = x + g[2]
        top = max(top, y + g[3])
        bot = min(bot, y + g[1])
    # PIN-ALIGN consecutive row parts that share a net -- the row analogue of
    # the pass _lay_col has always had. Without it a shared pin pair sits at
    # two different heights, so the connection is not a straight run, fails
    # the tidiness test, and degrades to a pair of facing markers: J1 -> L1
    # in the N600 input filter, a TWO-PIN net drawn as two flags.
    if netinfo:
        shifts = []
        for a, b in zip(out, out[1:]):
            dy = _chain_shift_row(a, b, cache, netinfo[0])
            if dy:
                b["_y"] = snap(b["_y"] + dy)
                shifts.append(dy)
        if shifts:
            bot += min(0.0, min(shifts))
            top += max(0.0, max(shifts))
    return out, (0, bot, cursor, top)


def _chain_shift_row(a: dict, b: dict, cache: dict, pin_nets: dict):
    """y-shift for b so a net shared with a (a's RIGHT pin -> b's LEFT pin)
    runs straight across. None/0 when no such pair or the shift is too big."""
    na = pin_nets.get(a["id"], {})
    nb = pin_nets.get(b["id"], {})
    ea, eb = sym(cache, a), sym(cache, b)
    da = ea.get("pindirs") or {}
    db = eb.get("pindirs") or {}
    for pa, neta in na.items():
        pra = da.get(str(pa))
        if pra is None or pra not in _PIN_DIR:
            continue
        if rot_dir_cw(_PIN_DIR[pra], a.get("rot", 0)) != (1, 0):
            continue
        for pb, netb in nb.items():
            if netb != neta:
                continue
            prb = db.get(str(pb))
            if prb is None or prb not in _PIN_DIR:
                continue
            if rot_dir_cw(_PIN_DIR[prb], b.get("rot", 0)) != (-1, 0):
                continue
            pva, pvb = ea["pins"][str(pa)], eb["pins"][str(pb)]
            ay = a["_y"] + rot_point(pva[0], pva[1], a.get("rot", 0))[1]
            by = b["_y"] + rot_point(pvb[0], pvb[1], b.get("rot", 0))[1]
            if abs(ay - by) <= 60:
                return ay - by
    return None


def _lay_col(parts, cache, default_rot: int = 0, netinfo=None):
    """Top->down column (decreasing y); bbox h-centres aligned on x=0.

    A post-pass then PIN-ALIGNS consecutive parts that share a net (the
    resistor feeding the connector below it, a divider chain): the lower
    part shifts sideways until the shared pins line up, so the connecting
    wire is one straight vertical run instead of a dogleg (user feedback
    2026-08-02: place passives/connectors the way a human would).

    A TEST PAD hanging straight under (or standing straight over) its
    partner is drawn TIGHT (2026-11-29): the pair's facing sides reserve only
    the along-axis margin, not the stub + net-port reserve exit_extras books
    for a pin, because that port tees off the run SIDEWAYS and never stands
    between them. Booked, it put 195 units of bare wire between R_RSTB and
    TP_RST. Scoped to pairs with a 1-pin member: a divider's ported mid-node
    really does need its port room (usb_svc lost its port to a tight column)."""
    parts = _chain_orient(parts, cache, netinfo)
    out = []
    left, right = 0.0, 0.0
    exs = []
    for p in parts:
        rot = p.get("rot", default_rot)
        ex = _extras_for(p, cache, rot, netinfo)
        g = grown(sym(cache, p), rot, axis="v", extras=ex)
        x = snap(-(g[0] + g[2]) / 2)
        out.append({**p, "rot": rot, "_x": x, "_y": 0.0})
        exs.append(ex)
        left = min(left, x + g[0])
        right = max(right, x + g[2])
    # ROOM FOR AN IN-LINE MARKER between column neighbours (owner, 2026-11-29:
    # "move that capacitor towards the top so that all three can fit", "can't
    # the RST_BUF tag go up and be in line with the pin itself?"). A pin that
    # FACES its neighbour but connects to something else must escape between
    # them, and if the router names that net with a port (it does whenever the
    # wire would wrap the part, RST_BUF on R_RSTB) the port stands straight out
    # of the pin. Booked as a plain wire stub, the gap was too short, and the
    # port bent sideways round C_U5's ground glyph. Book the port's length.
    # Only where the neighbour's facing pin carries a RAIL GLYPH: a wired
    # escape (PFAIL_BUF into R_PFB) slips past a pad or a signal pin, and
    # booking a port there opened a 300-unit hole in the column.
    if netinfo and MARKER_ROOM:
        pin_nets_, flag_nets_ = netinfo[0], netinfo[1]

        def facing(p, d, rails):
            """Nets of p's wired pins exiting in direction d -- signals, or
            rails when `rails` (the glyph side)."""
            e = sym(cache, p)
            dirs = e.get("pindirs") or {}
            out = []
            for num, net in (pin_nets_.get(p["id"]) or {}).items():
                pr = dirs.get(str(num))
                if ((net in flag_nets_) == rails and pr in _PIN_DIR
                        and rot_dir_cw(_PIN_DIR[pr], p["rot"]) == d):
                    out.append(net)
            return out
        for i, (a, b) in enumerate(zip(out, out[1:])):
            na = set((pin_nets_.get(a["id"]) or {}).values())
            nb = set((pin_nets_.get(b["id"]) or {}).values())
            if facing(b, (0, 1), True):          # b's rail glyph faces a
                for net in facing(a, (0, -1), False):
                    if net not in nb:
                        exs[i] = dict(exs[i] or {})
                        exs[i]["b"] = max(exs[i].get("b", 0), STUB + 48 + 6.5 * len(net))
            if facing(a, (0, -1), True):         # a's rail glyph faces b
                for net in facing(b, (0, 1), False):
                    if net not in na:
                        exs[i + 1] = dict(exs[i + 1] or {})
                        exs[i + 1]["t"] = max(exs[i + 1].get("t", 0), STUB + 48 + 6.5 * len(net))
    tight = set()                    # i: the pair (i, i+1) hangs pin-to-pin
    if netinfo:
        shifts = []
        for i, (a, b) in enumerate(zip(out, out[1:])):
            dxs = _chain_shift(a, b, cache, netinfo[0])
            if dxs is None:
                continue
            if dxs:
                b["_x"] = snap(b["_x"] + dxs)
                shifts.append(dxs)
            na = len(netinfo[0].get(a["id"], {}))
            nb = len(netinfo[0].get(b["id"], {}))
            if 1 in (na, nb) and max(na, nb) <= 2:   # a pad on a passive
                tight.add(i)
        if shifts:
            left += min(0.0, min(shifts))
            right += max(0.0, max(shifts))
    cursor = 0.0
    for i, p in enumerate(out):
        ex = dict(exs[i] or {})
        if i in tight:
            ex["b"] = 0.0            # facing side: margin only
        if i - 1 in tight:
            ex["t"] = 0.0
        g = grown(sym(cache, p), p["rot"], axis="v", extras=ex)
        p["_y"] = y = snap(cursor - g[3])
        cursor = y + g[1]
    return out, (left, cursor, right, 0)


def _lay_series_tap(parts, cache, netinfo=None):
    """Vertical series chain with a perpendicular branch off the junction.

    The canonical tee: two parts in series (split termination, a divider with
    a feedforward cap, an LC with a shunt leg) plus a branch hanging off the
    node BETWEEN them. Laying those three as a plain column daisy-chains them
    into one tall line where the junction net reads as a pass-through instead
    of a node -- the shape the user cropped (2026-08-02, CAN split
    termination: "could have been handled better ... with proper
    interconnects").

    Two things fall out of drawing a real tee. The junction becomes visually a
    3-way node, and the side OPPOSITE the tap is left clear, which is where
    the junction net's one net port goes -- a daisy-chain has no such gap,
    which is exactly why those nets degraded to EasyEDA's repeated auto
    labels. Parts carry side:"tap" to branch; everything else is series.
    """
    series = [p for p in parts if p.get("side") != "tap"]
    tap = [p for p in parts if p.get("side") == "tap"]
    if len(series) < 2:
        raise SystemExit("series-tap: needs >=2 non-tap parts in series")
    placed, bb = _lay_col(series, cache, default_rot=90, netinfo=netinfo)
    bb = list(bb)
    if not tap:
        return placed, bb

    def _g(p):
        return grown(sym(cache, p), p["rot"], axis="v",
                     extras=_extras_for(p, cache, p["rot"], netinfo))

    # junction = the gap between the first two series parts
    g0, g1 = _g(placed[0]), _g(placed[1])
    jy = snap(((placed[0]["_y"] + g0[1]) + (placed[1]["_y"] + g1[3])) / 2)

    sub, tbb = _lay_row(tap, cache, default_rot=0, netinfo=netinfo)
    tbb = _shift(sub, tbb, (bb[2] + TAP_GAP) - tbb[0],
                 jy - (tbb[1] + tbb[3]) / 2)
    placed += sub
    return placed, [min(bb[0], tbb[0]) - TAP_PORT, min(bb[1], tbb[1]),
                    max(bb[2], tbb[2]), max(bb[3], tbb[3])]


def _best_orient(p: dict, cache: dict, want: dict):
    """(rot, mirror) that satisfies the most entries of want {pin: exit dir}.

    Searches BOTH axes of the placement transform. `_best_rot` searches
    rotation only, which cannot express "same device, terminals swapped
    left-right, control pin still on top" -- the back-to-back pass pair.
    Rotation alone gets there only by turning the part upside down, which
    also flips the gate to the far side and breaks the shared gate rail.
    """
    best = None
    for mir in (False, True):
        e = mirrored(cache[p["lcsc"]]) if mir else cache[p["lcsc"]]
        dirs = e.get("pindirs") or {}
        for rot in (0, 90, 180, 270):
            score = 0
            for pin, wd in want.items():
                pr = dirs.get(str(pin))
                if pr is None or pr not in _PIN_DIR:
                    continue
                if rot_dir_cw(_PIN_DIR[pr], rot) == wd:
                    score += 1
            # prefer unmirrored and unrotated on ties -- a mirrored symbol is
            # harder to read, so only pay for it when it buys a connection
            key = (score, -int(mir), -(rot != 0))
            if best is None or key > best[0]:
                best = (key, rot, mir)
    return (best[1], best[2]) if best and best[0][0] > 0 else (None, False)


def _lay_series_pass(block: dict, cache: dict, netinfo=None):
    """A power path drawn as a path: stages L->R, parallel copies stacked.

    The block declares `flow`: the nets the current passes THROUGH, in
    order (e.g. ["VBAT_F", "VPROT_S", "VBB"]). Every part that bridges a
    consecutive pair is one STAGE; parts bridging the same pair are
    electrically parallel and stack vertically, sharing both terminal rails.

    Why this template exists: laid out as a plain `power-chain`, four
    back-to-back P-FETs came out as a 4:1 horizontal strip in which each
    device carried its own pair of rail symbols (VPROT_S named four times),
    the conduction path was invisible, and the shared gate net had nowhere
    to put its name so it degraded to a text caption. Every existing gate
    passed -- the netlist was correct and nothing overlapped. `flow` is a
    statement about the circuit, not a coordinate, so it belongs in the plan.

    Parts matching no stage (a gate/bias network hanging off the path) fall
    to a row underneath, which keeps the path itself uncluttered.
    """
    flow = block.get("flow") or []
    if len(flow) < 2:
        raise SystemExit(f"series-pass ({block.get('name')}): needs a `flow` "
                         f"list of >=2 nets naming the path through the block")
    pin_nets = (netinfo[0] if netinfo else {}) or {}
    parts = block["parts"]

    stages: list[list] = [[] for _ in range(len(flow) - 1)]
    spare: list = []
    for p in parts:
        nets = pin_nets.get(p["id"], {})
        rev = {}
        for pin, net in nets.items():
            rev.setdefault(net, []).append(pin)
        for i in range(len(flow) - 1):
            if flow[i] in rev and flow[i + 1] in rev:
                stages[i].append((p, rev[flow[i]][0], rev[flow[i + 1]][0]))
                break
        else:
            spare.append(p)
    if not any(stages):
        raise SystemExit(f"series-pass ({block.get('name')}): no part bridges "
                         f"any consecutive pair of {flow}")

    # Every stage's CONTROL pins (the ones not on the path -- a gate, an
    # enable) must escape the same way, or the rail that drives them cannot
    # serve the block. Left to itself the search picks the cheapest
    # orientation per stage and back-to-back FETs come out gates-up then
    # gates-down, which is why the shared gate net had to snake through both
    # bodies. Pick the one direction the most stages can honour, then hold
    # every stage to it.
    def ctrl_pins(p, pin_in, pin_out):
        return [pin for pin in (pin_nets.get(p["id"]) or {})
                if pin not in (pin_in, pin_out)]

    # A power path runs L->R by default, but a HALF-BRIDGE is a totem pole:
    # high side above, phase node in the middle, low side at the bottom. That
    # is the same "positive up, ground down" convention applied to the path
    # itself, and it is the shape a reader recognises without tracing --
    # drawn side by side, two FETs of one leg read as two unrelated parts.
    vert = (block.get("flow_axis") or "h") == "v"
    D_IN, D_OUT = ((0, 1), (0, -1)) if vert else ((-1, 0), (1, 0))
    CTRL_OPTS = ((-1, 0), (1, 0), None) if vert else ((0, 1), (0, -1), None)

    def want_for(p, pin_in, pin_out, ctrl):
        w = {pin_in: D_IN, pin_out: D_OUT}
        if ctrl:
            for pin in ctrl_pins(p, pin_in, pin_out):
                w[pin] = ctrl
        return w

    def feasible(ctrl):
        n = 0
        for st in stages:
            for p, pi, po in st:
                r, m = _best_orient(p, cache, want_for(p, pi, po, ctrl))
                if r is None:
                    continue
                e = mirrored(cache[p["lcsc"]]) if m else cache[p["lcsc"]]
                d = e.get("pindirs") or {}
                ok = all(rot_dir_cw(_PIN_DIR[d[str(x)]], r) == wd
                         for x, wd in want_for(p, pi, po, ctrl).items()
                         if d.get(str(x)) in _PIN_DIR)
                n += bool(ok)
        return n

    ctrl = max(CTRL_OPTS, key=feasible)

    placed: list = []
    cursor = 0.0
    bb = [0.0, 0.0, 0.0, 0.0]
    for st in stages:
        if not st:
            continue
        col, sx0, sx1 = [], 0.0, 0.0
        top = 0.0
        for p, pin_in, pin_out in st:
            rot, mir = _best_orient(p, cache,
                                    want_for(p, pin_in, pin_out, ctrl))
            q = {**p, "rot": p.get("rot", rot if rot is not None else 0)}
            if mir and "mirror" not in p:
                q["mirror"] = True
            g = grown(sym(cache, q), q["rot"], axis="h" if vert else "v",
                      extras=_extras_for(q, cache, q["rot"], netinfo))
            col.append((q, g))
            # span ACROSS the flow is what the stages advance along
            if vert:
                sx0, sx1 = min(sx0, g[1]), max(sx1, g[3])
            else:
                sx0, sx1 = min(sx0, g[0]), max(sx1, g[2])
        # lay the parallel copies out ACROSS the flow, then centre that stack
        t = 0.0
        for q, g in col:
            if vert:                      # copies side by side, stage runs down
                q["_y"] = 0.0
                q["_x"] = snap(t - g[0])
                t = q["_x"] + g[2]
            else:                         # copies stacked, stage runs right
                q["_x"] = 0.0
                q["_y"] = snap(t - g[3])
                t = q["_y"] + g[1]
        for q, _g in col:
            if vert:
                q["_x"] = snap(q["_x"] - t / 2)
            else:
                q["_y"] = snap(q["_y"] - (t + top) / 2)
        # advance the stage: rightwards (h) or DOWNWARDS (v, decreasing y)
        step = (cursor - sx1) if vert else (cursor - sx0)
        for q, _g in col:
            if vert:
                q["_y"] = snap(q["_y"] + step)
            else:
                q["_x"] = snap(q["_x"] + step)
        placed += [q for q, _g in col]
        cursor = step + (sx0 if vert else sx1)
        lo = [(q["_x"] + g[0], q["_y"] + g[1]) for q, g in col]
        hi = [(q["_x"] + g[2], q["_y"] + g[3]) for q, g in col]
        bb[0] = min(bb[0], min(p[0] for p in lo))
        bb[1] = min(bb[1], min(p[1] for p in lo))
        bb[2] = max(bb[2], max(p[0] for p in hi))
        bb[3] = max(bb[3], max(p[1] for p in hi))

    if spare:
        sub, sbb = _lay_row(spare, cache, default_rot=90, netinfo=netinfo)
        sbb = _shift(sub, sbb,
                     (bb[0] + bb[2]) / 2 - (sbb[0] + sbb[2]) / 2,
                     bb[1] - sbb[3])
        placed += sub
        bb = [min(bb[0], sbb[0]), min(bb[1], sbb[1]),
              max(bb[2], sbb[2]), max(bb[3], sbb[3])]
    return placed, bb


def _chain_shift(a: dict, b: dict, cache: dict, pin_nets: dict):
    """x-shift for b so a net shared with a (a's down-pin -> b's up-pin)
    runs straight down. None/0 when no such pair or the shift is too big."""
    na = pin_nets.get(a["id"], {})
    nb = pin_nets.get(b["id"], {})
    ea, eb = sym(cache, a), sym(cache, b)
    da = ea.get("pindirs") or {}
    db = eb.get("pindirs") or {}
    for pa, neta in na.items():
        pra = da.get(str(pa))
        if pra is None or pra not in _PIN_DIR:
            continue
        if rot_dir_cw(_PIN_DIR[pra], a.get("rot", 0)) != (0, -1):
            continue
        for pb, netb in nb.items():
            if netb != neta:
                continue
            prb = db.get(str(pb))
            if prb is None or prb not in _PIN_DIR:
                continue
            if rot_dir_cw(_PIN_DIR[prb], b.get("rot", 0)) != (0, 1):
                continue
            pva = ea["pins"][str(pa)]
            pvb = eb["pins"][str(pb)]
            ax = a["_x"] + rot_point(pva[0], pva[1], a.get("rot", 0))[0]
            bx = b["_x"] + rot_point(pvb[0], pvb[1], b.get("rot", 0))[0]
            if abs(ax - bx) <= 60:
                return ax - bx
    return None


# --- orientation evidence weights -----------------------------------------
# Orientation is a WEIGHTED vote, not a first-match search. The evidence a
# part has about which way to face is of different kinds and they routinely
# disagree; ranking them is the whole job.
#
#   PARTNER  a pin whose net partner lies in a known direction. Pointing at
#            it makes the wire a straight run; pointing AWAY forces the
#            router to wrap around the part -- a detour roughly twice the
#            part's span plus a clear lane, and the longest wires on the
#            sheet are all of this kind.
#   RAIL     supply up, ground down. A reading convention: violating it
#            costs a glance.
#   HOME     prefer rot 0 and unmirrored, so layouts stay stable and a
#            re-compile diffs small.
#
# PARTNER must outrank RAIL. They collided on R6 in the FG tach buffer --
# "face R7 above you" vs "VREG points up" -- and the tie fell to whichever
# rotation the loop happened to try first (90 before 270). It picked the
# convention, and FG then wrapped around the entire block. RAIL still
# decides whenever there is no wiring evidence, which is exactly the case it
# exists for (a decoupler with both pins on rails).
W_PARTNER = 10
W_RAIL = 3
W_HOME = 1


def _want(d, w=W_RAIL):
    """An orientation vote: (direction, weight)."""
    return (d, w)


def _best_rot(p: dict, cache: dict, want: dict) -> int | None:
    """Rotation (CW) maximising the weighted vote in `want`.

    `want` maps pin -> exit direction, or pin -> (direction, weight). An
    unweighted entry counts as W_RAIL so old call sites keep their meaning.
    """
    dirs = (sym(cache, p).get("pindirs") or {})
    best = None
    for rot in (0, 90, 180, 270):
        score = 0.0
        for pin, wd in want.items():
            d, w = wd if isinstance(wd[0], tuple) else (wd, W_RAIL)
            pr = dirs.get(str(pin))
            if pr is None or pr not in _PIN_DIR:
                continue
            if rot_dir_cw(_PIN_DIR[pr], rot) == d:
                score += w
        # HOME is a TIE-BREAK, not a term: it must never outvote real
        # evidence, only settle a draw between equally-wired orientations.
        key = (score, W_HOME if rot == 0 else 0)
        if best is None or key > best[0]:
            best = (key, rot)
    return best[1] if best and best[0][0] > 0 else None


def _neighbour_orient(parts, cache, netinfo, axis: str = "v") -> list[dict]:
    """Face every part at the neighbours it is wired to, along `axis`.

    Generalises `_chain_orient` in the two ways it was too narrow to help:

    * **any axis.** It only ever voted (0,+-1), so it was useless in a ROW.
      A row had no orientation pass at all, which is why J1 and L1 in the
      N600 input filter both presented their pins UPWARD -- two pins facing
      the same way can never form a straight run, so a TWO-PIN net (J1.1 ->
      L1.1) failed the tidiness test and degraded to a pair of facing flags.
    * **any pin count.** It required exactly two wired pins, so the 4-pin
      common-mode choke between them was skipped entirely. Votes are per
      PIN, so a part with any number of pins can be faced at its partners.

    Votes are weighted (PARTNER > RAIL), so this composes with the rail
    convention instead of racing it -- see `_best_rot`.
    """
    if not netinfo:
        return parts
    pin_nets, flag_nets, _port_nets = netinfo[:3]
    # A DISTRIBUTED rail is bussed above/below, never run pin-to-pin, so it
    # must not raise a partner vote. Dropping this condition turned every
    # decoupler in a row onto its side to "face" the neighbour it merely
    # shares ground with. A LOCAL rail (VBAT_RAW: two pins, one block) does
    # get wired, so it votes like a signal.
    distributed = netinfo[3] if len(netinfo) > 3 else set(flag_nets)
    prev_d, next_d = ((0, 1), (0, -1)) if axis == "v" else ((-1, 0), (1, 0))
    out = [dict(p) for p in parts]
    for i, p in enumerate(out):
        mine = pin_nets.get(p["id"], {})
        if not mine:
            continue
        prev_nets = (set((pin_nets.get(out[i - 1]["id"]) or {}).values())
                     if i else set())
        next_nets = (set((pin_nets.get(out[i + 1]["id"]) or {}).values())
                     if i + 1 < len(out) else set())
        want, chained = {}, False
        for pin, net in mine.items():
            wired = net not in distributed
            if wired and net in prev_nets and net not in next_nets:
                want[pin] = _want(prev_d, W_PARTNER)
                chained = True
            elif wired and net in next_nets and net not in prev_nets:
                want[pin] = _want(next_d, W_PARTNER)
                chained = True
            elif net_is_gnd(net, flag_nets):
                want[pin] = _want((0, -1))
            elif net in flag_nets:
                want[pin] = _want((0, 1))
        if not chained:
            continue
        r = _best_rot(p, cache, want)
        if r is None:
            # no orientation scored: leave the part alone. Falling through
            # here used to store rot=None, which crashed rot_point downstream
            # (first hit: 4-pin button SW1, whose pindirs never match a want).
            continue
        if "rot" in p and r != p["rot"]:
            # an author-set rot is only ever corrected by 180 (see
            # _rail_orient): flipping its axis would undo a deliberate choice
            if (r - p["rot"]) % 180:
                continue
        p["rot"] = r
        dirs = (sym(cache, p).get("pindirs") or {})
        for pin, (d, w) in want.items():
            pr = dirs.get(str(pin))
            if (w == W_PARTNER and pr in _PIN_DIR
                    and rot_dir_cw(_PIN_DIR[pr], r) == d):
                p["_orient_partner"] = True
                break
    return out


def _chain_orient(parts: list[dict], cache: dict, netinfo) -> list[dict]:
    """Face a column part's pins at its net partners (user request
    2026-08-02: "it might be easier ... by rotating the resistor").

    Any 2-pin part that shares a SIGNAL net with the part above or below it
    in the column gets the rotation that points the shared pin straight at
    that neighbour (tiebreaks: ground pin down, rail pin up) -- the chain
    then wires as straight vertical runs instead of the wrap-around dogleg
    the user cropped (J4 -> R_FA). Parts with an author-set rot, more than
    two wired pins, or no chained neighbour are left untouched.

    A ONE-pin part (a test pad) is chained too (2026-11-29). Skipped, it kept
    the column's default rot 90 -- its pin facing SIDEWAYS -- so the wire from
    the resistor above ran down, stepped right and came in from the side
    (TP_RST / TP_PFAIL, user: "why can't it be straight down?"), and
    _chain_shift, which only pairs a down-pin with an up-pin, never aligned it."""
    if not netinfo:
        return parts
    pin_nets, flag_nets, _port_nets = netinfo[:3]
    out = [dict(p) for p in parts]
    for i, p in enumerate(out):
        if "rot" in p:
            continue
        mine = pin_nets.get(p["id"], {})
        if len(mine) not in (1, 2):
            continue
        prev_nets = (set((pin_nets.get(out[i - 1]["id"]) or {}).values())
                     if i else set())
        next_nets = (set((pin_nets.get(out[i + 1]["id"]) or {}).values())
                     if i + 1 < len(out) else set())
        want: dict = {}
        chained = False
        for pin, net in mine.items():
            if net not in flag_nets and net in prev_nets:
                want[pin] = _want((0, 1), W_PARTNER)    # neighbour above
                chained = True
            elif net not in flag_nets and net in next_nets:
                want[pin] = _want((0, -1), W_PARTNER)   # neighbour below
                chained = True
            elif net_is_gnd(net, flag_nets):
                want[pin] = _want((0, -1))              # ground points down
            elif net in flag_nets:
                want[pin] = _want((0, 1))               # rails point up
        if not chained:
            continue
        r = _best_rot(p, cache, want)
        if r is not None:
            p["rot"] = r
            # Record when a PARTNER vote is what decided this rotation. It
            # may have overruled the rail convention on purpose (R6: VREG
            # points down so FG can run straight up to R7), and a reviewer
            # needs to see that as a deliberate trade, not a defect --
            # otherwise the convention warning is permanent noise on work
            # that is right.
            dirs = (sym(cache, p).get("pindirs") or {})
            for pin, (d, w) in want.items():
                pr = dirs.get(str(pin))
                if (w == W_PARTNER and pr in _PIN_DIR
                        and rot_dir_cw(_PIN_DIR[pr], r) == d):
                    p["_orient_partner"] = True
                    break
    return out


def _column_rot(p: dict, ic: dict, netinfo, default_rot: int) -> dict:
    """Orientation for one part in a central-ic side column.

    A part that carries a SIGNAL to the IC is laid HORIZONTAL so its pin
    already points at the IC -- drawn vertically, that signal has to leave the
    part downward and wrap around the whole column, which is how the umbilical
    sense resistor's wire ended up outside its own frame (user-caught
    2026-08-02). A part whose only shared nets are rails (a decoupler) stays
    vertical, rail on top and ground below."""
    if "rot" in p or not netinfo:
        return p
    pin_nets, flag_nets, port_nets = netinfo[:3]
    mine = set((pin_nets.get(p["id"]) or {}).values())
    if any(net_is_gnd(n, flag_nets) for n in mine):
        return p          # shunt to ground: stays vertical, rail over ground
    theirs = set((pin_nets.get(ic["id"]) or {}).values())
    signal = (mine & theirs) - set(flag_nets) - set(port_nets)
    return {**p, "rot": 0 if signal else default_rot}


def _face_out(p: dict, cache: dict, netinfo, side: str) -> dict:
    """A test pad chained in an IC's side column turns its PAD away from the IC.

    Pin-up, the system Test-Point's body sits beside the run, not on it (its
    pin is the body's corner), so it lands either in the strip between the
    column and the IC or outside it. The strip is where the IC's wires come
    in and where their names go: with the pad there, PFAIL_BUF's name sat on
    TP_RST (2026-11-29). Mirror is an x-negation in the symbol frame, so the
    pin and its exit direction stay put; only the body changes side. Only a
    part the partner vote oriented, and never an author-set mirror."""
    if ("mirror" in p or not p.get("_orient_partner") or not netinfo
            or len(netinfo[0].get(p["id"], {})) != 1):
        return p
    e = cache[p["lcsc"]]
    bb = e["bbox"]
    cx, _cy = rot_point((bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2,
                        p.get("rot", 0))
    toward_ic = cx < 0 if side == "right" else cx > 0
    return {**p, "mirror": True} if toward_ic and abs(cx) > 1 else p


def _ic_side_pins(ic: dict, ic_rot: int, cache: dict, pin_nets: dict) -> dict:
    """{side: {net: [(y, x, pin)]}} for the IC's wired pins, in local coords."""
    e = sym(cache, ic)
    out: dict = {"left": {}, "right": {}}
    for num, net in (pin_nets.get(ic["id"]) or {}).items():
        pr = (e.get("pindirs") or {}).get(str(num))
        xy = (e.get("pins") or {}).get(str(num))
        if pr is None or xy is None:
            continue
        dx, _ = rot_dir_cw(_PIN_DIR.get(pr, (1, 0)), ic_rot)
        side = "left" if dx < 0 else "right" if dx > 0 else None
        if side:
            x, y = rot_point(xy[0], xy[1], ic_rot)
            out[side].setdefault(net, []).append((y, x, str(num)))
    return out


def _vertical_rot(p: dict, cache: dict, top_pin: str) -> int | None:
    """Rotation that stands a 2-pin part up with `top_pin` uppermost."""
    e = sym(cache, p)
    pins = e.get("pins") or {}
    if len(pins) != 2 or top_pin not in pins:
        return None
    other = next(k for k in pins if k != top_pin)
    for rot in (90, 270, 0, 180):
        tx, ty = rot_point(*pins[top_pin], rot)
        ox, oy = rot_point(*pins[other], rot)
        if abs(tx - ox) < 0.5 and ty > oy:
            return rot
    return None


def _inline_rot(p: dict, cache: dict, anchor: str, side: str) -> int | None:
    """Rotation that lays a 2-pin part along a row with `anchor` facing the IC
    (its pin pointing back toward the IC body)."""
    e = sym(cache, p)
    pins, dirs = e.get("pins") or {}, e.get("pindirs") or {}
    if len(pins) != 2 or anchor not in pins or anchor not in dirs:
        return None
    want = (-1, 0) if side == "right" else (1, 0)
    for rot in (0, 180, 90, 270):
        ys = {round(rot_point(*xy, rot)[1], 1) for xy in pins.values()}
        if len(ys) == 1 and rot_dir_cw(_PIN_DIR.get(dirs[anchor], (1, 0)), rot) == want:
            return rot
    return None


def _anchor_sides(ic: dict, ic_rot: int, parts: list[dict], cache: dict,
                  netinfo) -> dict:
    """{part id: side} from the IC pin each part SERVES, not the plan's
    hand-written side (gen_plan put every test pad side=right). Signal anchors
    first, then rail anchors (a decoupler), then a chain through a sided
    neighbour (a pad on a series part's far net)."""
    pin_nets, flag_nets = netinfo[0], netinfo[1]
    sp = _ic_side_pins(ic, ic_rot, cache, pin_nets)
    out: dict = {}
    for want_sig in (True, False):
        for p in parts:
            if p["id"] in out:
                continue
            # a decoupler anchors on its SUPPLY pin, never on the IC's GND pin
            # (C_U5 followed U5.2 GND to the left while it serves U5.5 VCC)
            for net in sorted((pin_nets.get(p["id"]) or {}).values(),
                              key=lambda n: net_is_gnd(n, flag_nets)):
                if (net not in flag_nets) != want_sig:
                    continue
                hit = [sd for sd in ("left", "right") if net in sp[sd]]
                if hit:
                    out[p["id"]] = hit[0]
                    break
    for _ in range(3):
        for p in parts:
            if p["id"] in out:
                continue
            mine = {n for n in (pin_nets.get(p["id"]) or {}).values() if n not in flag_nets}
            for q in parts:
                if q["id"] in out and mine & set((pin_nets.get(q["id"]) or {}).values()):
                    out[p["id"]] = out[q["id"]]
                    break
    return out


def _lay_axial(ic: dict, ic_rot: int, parts: list[dict], cache: dict,
               netinfo) -> tuple[list[dict], list[float], list[dict]]:
    """Satellites of an IC pin that leaves the body UP or DOWN (a FET's drain
    and source): a pull to the rail in that direction stands ON the pin's own
    axis, rail outward; a test pad on that net branches sideways from the gap
    between them. _ic_side_pins sees only left/right pins, so R_SPU went to the
    right column 5 mm from Q4's drain (user screenshot, 2026-11-29)."""
    pin_nets, flag_nets = netinfo[0], netinfo[1]
    e = sym(cache, ic)
    placed, rest = [], list(parts)
    bb = [float("inf")] * 2 + [float("-inf")] * 2
    for num, net in (pin_nets.get(ic["id"]) or {}).items():
        pr = (e.get("pindirs") or {}).get(str(num))
        xy = (e.get("pins") or {}).get(str(num))
        if pr is None or xy is None or net in flag_nets:
            continue
        dx, dy = rot_dir_cw(_PIN_DIR.get(pr, (1, 0)), ic_rot)
        if dx or not dy:
            continue
        px, py = rot_point(xy[0], xy[1], ic_rot)
        lead = None
        for p in rest:
            nets = pin_nets.get(p["id"]) or {}
            q = sym(cache, p)
            if len(q.get("pins") or {}) != 2 or "rot" in p:
                continue
            on = [k for k, n in nets.items() if n == net]
            if not on:
                continue
            other = next(k for k in q["pins"] if k != on[0])
            onet = nets.get(other, "")
            if onet in flag_nets and net_is_gnd(onet, flag_nets) == (dy < 0):
                lead = (p, on[0], other)
                break
        if not lead:
            continue
        p, pn, other = lead
        rot = _vertical_rot(p, cache, other if dy > 0 else pn)
        if rot is None:
            continue
        q = sym(cache, p)
        ax, ay = rot_point(*q["pins"][pn], rot)
        # pin stub + a junction gap + the part's own stub: the branch point
        # sits in the middle of the run
        y_pin = py + dy * (2 * STUB + 20)
        placed.append({**p, "rot": rot, "_x": snap(px - ax), "_y": snap(y_pin - ay)})
        rest.remove(p)
        ys = [y_pin - ay + rot_point(*v, rot)[1] for v in q["pins"].values()]
        bb = [min(bb[0], px - 30), min(bb[1], min(ys) - STUB),
              max(bb[2], px + 30), max(bb[3], max(ys) + STUB)]
        yb = snap(py + dy * (STUB + 10))
        sx = 1 if px >= 0 else -1
        for t in [t for t in rest if len(sym(cache, t).get("pins") or {}) == 1
                  and net in (pin_nets.get(t["id"]) or {}).values() and "rot" not in t]:
            te = sym(cache, t)
            tn = next(iter(te["pins"]))
            tpr = (te.get("pindirs") or {}).get(tn)
            trot = next((r for r in (0, 90, 180, 270) if tpr is not None and
                         rot_dir_cw(_PIN_DIR.get(tpr, (1, 0)), r) == (-sx, 0)), None)
            if trot is None:
                continue
            tx, ty = rot_point(*te["pins"][tn], trot)
            x_pin = px + sx * 2 * STUB
            placed.append({**t, "rot": trot, "_x": snap(x_pin - tx), "_y": snap(yb - ty)})
            rest.remove(t)
            tb = rot_bbox(te["bbox"], trot)
            bb = [min(bb[0], x_pin - tx + tb[0]), min(bb[1], yb - ty + tb[1] - 10),
                  max(bb[2], x_pin - tx + tb[2] + 10), max(bb[3], yb - ty + tb[3] + 20)]
            break
    return placed, bb, rest


def _lay_anchored(ic: dict, ic_rot: int, ic_g, col: list[dict], side: str,
                  cache: dict, netinfo) -> tuple[list[dict], list[float], list[dict]]:
    """ANCHORED satellites (opt-in `"satellites": "anchored"` on a central-ic
    block, 2026-11-28): every 2-pin part sits AT the IC pin it serves.

    The column layout stacks a side's parts in plan order and centres the stack
    on the IC. With 10 vertical passives (~150 units each) against a 10-unit pin
    pitch, the stack is 6x the IC's height, so each part ends up hundreds of
    units from its pin and the wires cross: 26 crossings on the stratos2-compute
    LM74900 block, which the owner called a mess.

    Here each part is stood up so the pin sharing a net with an IC pin on this
    side (its ANCHOR) lies exactly on that pin's row, giving a straight horizontal
    wire. A part whose other net is a power rail STANDS (rail on top, part above
    the row). Anything else HANGS (anchor on top, ground or partner below).
    Chained partners (C_DVDT under R_DVDT) continue the same vertical line.

    A SERIES part (signal on both ends, far net on no IC pin of this side) lies
    INLINE on the row instead, starting at the IC pin's stub end; what hangs on
    its far net (a test pad, a pull) follows it outward on the same row.

    A wire at row y crosses part P if y lies inside P's vertical span, so every
    part whose anchor row lies inside P's span must sit OUTSIDE it: a
    precedence order (plus follower-outside-leader). An outward SWEEP places
    each part at the nearest position clear of its predecessors and of every
    placed part it would overlap -- a part standing on a row and one hanging
    from the same row share a column (a divider). By construction no wire runs
    through a part. A precedence cycle flips a standing part to hang, else drops
    a part (test pads first, a leader with its followers) to the plain column
    below. Returns (placed, bbox, leftovers).

    2026-11-29, after the owner's "why are you doing it so complicated": the
    first version (tiers as wide as their widest member, inline/axial/followers
    missing) made blocks 2.5x wider and was never adopted; with the sweep it wins
    on 6 of compute's 30 blocks (schcorpus ruler + by eye) and is opted in there."""
    pin_nets, flag_nets = netinfo[0], netinfo[1]
    sp = _ic_side_pins(ic, ic_rot, cache, pin_nets)[side]

    def is_rail(n):
        return n in flag_nets and not net_is_gnd(n, flag_nets)

    port_nets = set(netinfo[2]) if len(netinfo) > 2 else set()
    items, rest = [], []
    for p in col:
        nets = pin_nets.get(p["id"]) or {}
        e = sym(cache, p)
        if len(e.get("pins") or {}) > 2 or "rot" in p:
            rest.append(p)
            continue
        # anchor preference: a SIGNAL net that is drawn as a wire, then a signal
        # net that carries a port anyway (a bridge part's port side needs no wire:
        # C_ISCP anchored on PI_CSN went to the outermost tier), then -- for a
        # decoupler with no signal at all -- the topmost pin of its RAIL.
        def cands_for(ok):
            return [(y, pn, net) for pn, net in nets.items() if ok(net)
                    for (y, _x, _n) in sp.get(net, [])]
        cands = (cands_for(lambda n: n not in flag_nets and n not in port_nets)
                 or cands_for(lambda n: n not in flag_nets)
                 or cands_for(is_rail))
        if not cands:
            rest.append(p)
            continue
        y_a, pn, net = max(cands)                      # topmost anchor row
        stand = False
        if len(e["pins"]) == 2 and net not in flag_nets:
            # INLINE (2026-11-29): a SERIES part -- signal on both ends, its far
            # net on no IC pin of this side -- lies ALONG the pin's row, the way
            # 76 % of professional series parts are drawn (schcorpus). Stood up
            # in a tier it left the row, and R_RSTB/R_PFB reached their buffer
            # pins through a pair of net ports (user screenshot, 2026-11-29).
            other = next(k for k in e["pins"] if k != pn)
            onet = nets.get(other, "")
            if onet and onet not in flag_nets and onet not in sp:
                rot = _inline_rot(p, cache, pn, side)
                if rot is not None:
                    items.append({"p": {**p, "rot": rot}, "pin": pn, "net": net,
                                  "y": y_a, "chain": [], "stand": False,
                                  "inline": True, "far": onet})
                    continue
        if len(e["pins"]) == 1:
            # a test pad HANGS like everything else: pin pointing up, pad
            # below the row. At rot 0 its pin pointed down, the pad stood on
            # the row and covered the row above, which forced a precedence
            # cycle and pushed R_ILIM and C_VS to the fallback column
            pr = (e.get("pindirs") or {}).get(pn)
            rot = next((r for r in (0, 90, 180, 270) if pr is not None
                        and rot_dir_cw(_PIN_DIR.get(pr, (1, 0)), r) == (0, 1)), 0)
        else:
            other = next(k for k in e["pins"] if k != pn)
            stand = is_rail(nets.get(other, "")) and not is_rail(net)
            rot = _vertical_rot(p, cache, other if stand else pn)
            if rot is None:
                rest.append(p)
                continue
        items.append({"p": {**p, "rot": rot}, "pin": pn, "net": net, "y": y_a,
                      "chain": [], "stand": stand})
    # INLINE followers: what hangs on a series part's FAR net (its test pad,
    # a pull) sits on the same row BEYOND it -- a tier outside the leader.
    # Without this a test pad on the far net had no anchor at all and fell to
    # the leftover column, the long TP_PFAIL wire of the user's screenshot.
    for it in list(items):
        if not it.get("inline"):
            continue
        for p in list(rest):
            nets = pin_nets.get(p["id"]) or {}
            e = sym(cache, p)
            on = [k for k, n in nets.items() if n == it["far"]]
            if not on or "rot" in p or len(e.get("pins") or {}) > 2:
                continue
            pn = on[0]
            if len(e["pins"]) == 1:
                pr = (e.get("pindirs") or {}).get(pn)
                rot = next((r for r in (0, 90, 180, 270) if pr is not None
                            and rot_dir_cw(_PIN_DIR.get(pr, (1, 0)), r) == (0, 1)), 0)
                stand = False
            else:
                other = next(k for k in e["pins"] if k != pn)
                if nets.get(other, "") not in flag_nets:
                    continue
                stand = is_rail(nets.get(other, ""))
                rot = _vertical_rot(p, cache, other if stand else pn)
                if rot is None:
                    continue
            items.append({"p": {**p, "rot": rot}, "pin": pn, "net": it["far"],
                          "y": it["y"], "chain": [], "stand": stand,
                          "_leader": it})
            rest.remove(p)

    # followers: an unanchored 2-pin part sharing a SIGNAL net with an anchored
    # part's far pin continues that part's vertical line downward
    for it in items:
        if it.get("inline"):
            continue
        far = [n for k, n in (pin_nets.get(it["p"]["id"]) or {}).items()
               if k != it["pin"] and n not in flag_nets]
        for p in list(rest):
            nets = pin_nets.get(p["id"]) or {}
            shared = [k for k, n in nets.items() if n in far]
            if len(nets) == 2 and shared and "rot" not in p:
                rot = _vertical_rot(p, cache, shared[0])
                if rot is not None:
                    it["chain"].append({**p, "rot": rot, "_top": shared[0]})
                    rest.remove(p)

    def true_span(e, rot, ex, y0):
        """Vertical extent a WIRE must not cross: body + pins + the marker
        hanging off each end (extras), with no layout margin. The grown box
        adds margins, and with those two parts on the SAME pin each 'contained'
        the other's row -- a precedence cycle that sent every part to the
        fallback column (first run, 2026-11-28)."""
        ys = [rot_point(*xy, rot)[1] for xy in e["pins"].values()]
        bb = rot_bbox(e["bbox"], rot)
        lo, hi = min(ys + [bb[1]]), max(ys + [bb[3]])
        ex = ex or {}
        return y0 + lo - ex.get("b", 0.0), y0 + hi + ex.get("t", 0.0)

    def place_y(it):
        """Local placement of an item's parts with the anchor pin at y=it['y'];
        returns [(part, x_off, y)], grown span, true span, width."""
        p = it["p"]
        e = sym(cache, p)
        ax, ay = rot_point(*e["pins"][it["pin"]], p["rot"])
        if it.get("inline"):
            # pins on the row; the designator sits above the body, nothing else
            y0 = it["y"] - ay
            fx = [rot_point(*xy, p["rot"])[0] - ax for xy in e["pins"].values()]
            bb = rot_bbox(e["bbox"], p["rot"])
            tl, th = y0 + bb[1], y0 + bb[3]
            return ([(p, -ax, y0)], (tl - 6, th + 22), (tl, th),
                    (min(fx) - STUB, max(fx) + STUB))
        exs = _extras_for(p, cache, p["rot"], netinfo) or {}
        g = grown(e, p["rot"], axis="v", extras=exs)
        # The router leaves every pin with a STUB in the pin's own direction
        # before it turns. A hanging part's anchor pin points UP, so with the pin
        # end ON the row the wire went up 30, across, and back down: a Z-jog on
        # every connection (second run, 2026-11-28). Offset the part one stub
        # length so the stub END lands on the row and the wire runs straight.
        pr = (e.get("pindirs") or {}).get(it["pin"])
        _, dy = rot_dir_cw(_PIN_DIR.get(pr, (1, 0)), p["rot"]) if pr is not None else (0, 0)
        y0 = it["y"] - ay - STUB * dy
        out = [(p, -ax, y0)]
        lo, hi = y0 + g[1], y0 + g[3]
        # the anchor end is the ROW itself: the stub fills the gap up to it
        # (which end is the anchor end comes from the pin DIRECTION: a 1-pin
        # test pad has ay == 0, and judging by position kept its top allowance
        # and made it cover the row above)
        end = "t" if dy > 0 else "b" if dy < 0 else ("t" if ay > 0 else "b")
        tlo, thi = true_span(e, p["rot"], {**exs, end: 0.0}, y0)
        if dy > 0:
            thi = max(thi, it["y"])
            hi = max(hi, it["y"] + MARGIN_ALONG)
        elif dy < 0:
            tlo = min(tlo, it["y"])
            lo = min(lo, it["y"] - MARGIN_ALONG)
        w0, w1 = g[0] - ax, g[2] - ax
        # chain continues below the part's lowest pin, pins aligned on x
        bottom = min(rot_point(*xy, p["rot"])[1] for xy in e["pins"].values()) + y0
        for q in it["chain"]:
            eq = sym(cache, q)
            tx, ty = rot_point(*eq["pins"][q["_top"]], q["rot"])
            exq = _extras_for(q, cache, q["rot"], netinfo) or {}
            gq = grown(eq, q["rot"], axis="v", extras=exq)
            # a short wire between leader and follower, not pins touching: with
            # the pins coincident the node's name spur and the follower's GND
            # stub collided (schpreview WIRE MERGE, first run 2026-11-28)
            yq = bottom - CHAIN_GAP - ty
            out.append(({k: v for k, v in q.items() if k != "_top"}, -tx, yq))
            lo = min(lo, yq + gq[1])
            tlo = min(tlo, true_span(eq, q["rot"], exq, yq)[0])
            w0, w1 = min(w0, gq[0] - tx), max(w1, gq[2] - tx)
            bottom = min(rot_point(*xy, q["rot"])[1] for xy in eq["pins"].values()) + yq
        return out, (lo, hi), (tlo, thi), (w0, w1)

    for it in items:
        it["parts"], it["span"], it["tspan"], it["w"] = place_y(it)

    # precedence: j's anchor row strictly inside i's TRUE span => tier(i) > tier(j)
    def preds(its):
        ids = [id(t) for t in its]
        out = {}
        for i in range(len(its)):
            # an INLINE part lies on its own row: the items on that row are
            # ordered along it by the leader link, not by spanning (R_PFB
            # "spanned" its own test pad's row -> a cycle that dropped the pad)
            pr = [j for j in range(len(its)) if j != i
                  and its[i]["tspan"][0] + 1 < its[j]["y"] < its[i]["tspan"][1] - 1
                  and not (its[i].get("inline") and abs(its[i]["y"] - its[j]["y"]) < 0.5)]
            ld = its[i].get("_leader")
            if ld is not None and id(ld) in ids and ids.index(id(ld)) not in pr:
                pr.append(ids.index(id(ld)))
            out[i] = pr
        return out

    def topo(pr):
        """Topological order, or (None, a cycle as a list of indices)."""
        state, order, stack = {}, [], []

        def visit(i):
            if state.get(i) == 2:
                return None
            if state.get(i) == 1:
                return stack[stack.index(i):]
            state[i] = 1
            stack.append(i)
            for j in pr[i]:
                c = visit(j)
                if c:
                    return c
            stack.pop()
            state[i] = 2
            order.append(i)
            return None
        for i in pr:
            c = visit(i)
            if c:
                return None, c
        return order, None

    # A cycle = parts that each span the other's row (R_ISCP standing up from
    # pin 18 while R_ILIM hangs down from pin 11): no tiering avoids a crossing.
    # Break it by moving the TALLEST member to the leftover column, one at a time.
    while True:
        pred = preds(items)
        order, cyc = topo(pred)
        if order is not None:
            break
        # first try FLIPPING a standing member to hang (R_ISCP: VS on top
        # spanned pin 5's row; hung from pin 18 it spans nothing) -- a rail
        # glyph pointing down is an info-level convention note, a part sent to
        # the fallback column is a long crossing wire
        standing = [i for i in cyc if items[i]["stand"]]
        if standing:
            i = max(standing, key=lambda i: items[i]["tspan"][1] - items[i]["tspan"][0])
            it = items[i]
            rot = _vertical_rot(it["p"], cache, it["pin"])
            if rot is not None:
                it["p"] = {**it["p"], "rot": rot}
                it["stand"] = False
                it["parts"], it["span"], it["tspan"], it["w"] = place_y(it)
                continue
        drop = max(cyc, key=lambda i: items[i]["tspan"][1] - items[i]["tspan"][0])
        it = items.pop(drop)
        rest += [{k: v for k, v in it["p"].items() if k != "rot"}] + \
                [{k: v for k, v in q.items() if k not in ("rot", "_top")} for q in it["chain"]]
        # a dropped INLINE leader takes its followers with it: they sit on its
        # row only because its far net continues there
        for f in [f for f in items if f.get("_leader") is it]:
            items.remove(f)
            rest.append({k: v for k, v in f["p"].items() if k != "rot"})
    def clash(i, k):
        """Two items in one tier collide unless one STANDS on a row and the
        other HANGS from the same row -- a divider (R_SPG over R_SPD) is one
        vertical line through its tap, not two columns (2026-11-29)."""
        a, b = items[i], items[k]
        if (abs(a["y"] - b["y"]) < 0.5 and not a.get("inline") and not b.get("inline")
                and a["stand"] != b["stand"]):
            return False
        # an INLINE part lies on its own row: against a part standing on or
        # hanging from ANOTHER row only the true extents matter (with margins
        # R_PFB on U5.4 "hit" C_U5 hanging from U5.5 and was pushed 300 units
        # out, past the router's cluster span); two inline parts keep their
        # margins so their designators stagger
        key = "tspan" if (a.get("inline") != b.get("inline")) else "span"
        lo, hi = a[key]
        return not (hi <= b[key][0] or lo >= b[key][1])

    # OUTWARD SWEEP (2026-11-29; replaced fixed-width tiers): each item goes to
    # the nearest outward position that lies outside every item it must clear
    # (pred: the rows it spans, its inline leader) and overlaps no placed item.
    # An INLINE part starts at its IC pin's stub end, not at the IC's widest
    # marker reserve: from the grown edge R_PFB sat 300 units from U5.4, past
    # the router's 225-unit cluster span, so PFAIL_BUF became a port pair.
    sgn = -1 if side == "left" else 1
    edge_u = sgn * (ic_g[0] if side == "left" else ic_g[2])

    def u_ext(it):
        w0, w1 = it["w"]
        return (w0, w1) if sgn > 0 else (-w1, -w0)

    U: dict = {}
    for i in order:
        it = items[i]
        e0, e1 = u_ext(it)
        base = edge_u
        if it.get("inline") and "_leader" not in it:
            icx = next((x for yy, x, _n in sp.get(it["net"], [])
                        if abs(yy - it["y"]) < 0.5), None)
            if icx is not None:
                base = sgn * icx + STUB             # the IC pin's stub end
        u = base - e0
        for j in pred[i]:
            if j in U:
                u = max(u, U[j] + u_ext(items[j])[1] - e0)
        moved = True
        while moved:
            moved = False
            for k in U:
                if not clash(i, k):
                    continue
                k0, k1 = U[k] + u_ext(items[k])[0], U[k] + u_ext(items[k])[1]
                if not (u + e1 <= k0 or u + e0 >= k1):
                    u = k1 - e0
                    moved = True
        U[i] = -(-u // SNAP) * SNAP                 # snap OUTWARD, never back in
    placed, bb = [], [float("inf")] * 2 + [float("-inf")] * 2
    for i, it in enumerate(items):
        x_pin = sgn * U[i]
        w0, w1 = it["w"]
        for q, dx, y in it["parts"]:
            placed.append({**q, "_x": snap(x_pin + dx), "_y": snap(y)})
        bb[0] = min(bb[0], x_pin + w0)
        bb[2] = max(bb[2], x_pin + w1)
        bb[1] = min(bb[1], it["span"][0])
        bb[3] = max(bb[3], it["span"][1])
    return placed, bb, rest


HANG_X0 = STUB + 10   # first hanging column past the pin ends (owner's U5: 40, 2026-11-30);
                      # the side's lone rail rises at STUB/2 (schgen WIRED_RISER), 25 inside it
HANG_GAP = 10         # air between two hanging columns' boxes
HANG_DROP = 60        # least drop from the lowest pin row to a column's head (owner: 70)
CHAR_W = 6.5          # caption character width, as schgen.CHAR_W


def _hang_chains(ic: dict, ic_rot: int, col: list[dict], side: str, cache: dict,
                 netinfo) -> tuple[list[dict], list[dict]]:
    """The per-pin CHAINS of one central-ic side: a 2-pin SERIES head whose top
    net is wired to an IC pin on this side and whose far net is a signal, plus
    the test pads on that far net. [] unless the side has >= 2 such chains and
    every other wired pin on the side is a rail (a small logic IC: buffer,
    level shifter, gate) -- with signal pins between the anchors the columns
    would stand in their wires' way. Returns (chains, leftovers); each chain is
    {"pin_y", "pin_x", "net", "far", "parts": [head, pads...]}."""
    pin_nets, flag_nets = netinfo[0], netinfo[1]
    port_nets = set(netinfo[2]) if len(netinfo) > 2 else set()
    sp = _ic_side_pins(ic, ic_rot, cache, pin_nets)[side]
    chains, used = [], set()
    for p in col:
        nets = pin_nets.get(p["id"]) or {}
        e = sym(cache, p)
        if len(e.get("pins") or {}) != 2 or len(nets) != 2 or "rot" in p:
            continue
        for pn, net in nets.items():
            if net in flag_nets or net in port_nets or net not in sp or len(sp[net]) != 1:
                continue
            other = next(k for k in e["pins"] if k != pn)
            far = nets.get(other, "")
            if not far or far in flag_nets or far in sp:
                continue
            rot = _vertical_rot(p, cache, pn)
            if rot is None:
                continue
            y, x, _num = sp[net][0]
            chains.append({"pin_y": y, "pin_x": x, "net": net, "far": far,
                           "parts": [{**p, "rot": rot}], "_pin": pn})
            used.add(p["id"])
            break
    if len(chains) < 2:
        return [], col
    anchors = {c["net"] for c in chains}
    if any(n not in anchors and n not in flag_nets for n in sp):
        return [], col
    for c in chains:
        for t in col:
            if t["id"] in used or "rot" in t:
                continue
            tn = pin_nets.get(t["id"]) or {}
            te = sym(cache, t)
            if len(te.get("pins") or {}) != 1 or c["far"] not in tn.values():
                continue
            num = next(iter(te["pins"]))
            pr = (te.get("pindirs") or {}).get(num)
            rot = next((r for r in (0, 90, 180, 270) if pr is not None
                        and rot_dir_cw(_PIN_DIR.get(pr, (1, 0)), r) == (0, 1)), None)
            if rot is None:
                continue
            q = {**t, "rot": rot}
            # the pad's body turns AWAY from the IC: the strip between the
            # columns is where the junction ports and the drops' names go
            bb = cache[t["lcsc"]]["bbox"]
            cx, _ = rot_point((bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2, rot)
            if "mirror" not in t and abs(cx) > 1 and ((cx < 0) == (side == "right")):
                q["mirror"] = True
            c["parts"].append(q)
            used.add(t["id"])
    return chains, [p for p in col if p["id"] not in used]


def _lay_hang(ic: dict, ic_rot: int, ic_g, col: list[dict], side: str,
              cache: dict, netinfo) -> tuple[list[dict], list[float], list[dict]]:
    """HANGING CHAINS (plan opt-in `"hang_chains": true`, owner 2026-11-30).

    The owner re-drew U5 (SN74LVC2G34, two outputs each through a 0R to a
    junction carrying a port and a test pad) by hand, and it was plainly
    better. The side column had stacked both chains in ONE line, six parts
    tall against a 20-unit pin span, so the upper chain's resistor stood
    above the IC and its wire looped up and over to reach it.

    Their drawing, which this reproduces: every chain is its OWN column,
    hung below the pin rows; each output leaves its pin horizontally and
    drops straight into its resistor (one L, named on the drop); the
    columns are NESTED -- the lowest pin takes the nearest column -- so no
    two drops cross; the junction port sits on the column's IC side, in line
    with the junction; the test pad hangs straight under it, pad turned out.

    Columns are swept outward from HANG_X0 past the pin ends to the nearest
    spot where none of their boxes (parts, the drop wire, the junction port)
    touches an earlier column or the IC. Returns (placed, bbox, leftovers)."""
    chains, rest = _hang_chains(ic, ic_rot, col, side, cache, netinfo)
    if not chains:
        return [], [0, 0, 0, 0], col
    pin_nets, flag_nets = netinfo[0], netinfo[1]
    port_nets = set(netinfo[2]) if len(netinfo) > 2 else set()
    s = 1 if side == "right" else -1
    sp = _ic_side_pins(ic, ic_rot, cache, pin_nets)[side]
    rows = [y for v in sp.values() for (y, _x, _n) in v]
    pin_end = max(c["pin_x"] * s for c in chains) * s
    e_ic = sym(cache, ic)
    raw = rot_bbox(e_ic["bbox"], ic_rot)
    # the IC keep-out: its grown box, but on THIS side only out to the pin
    # stubs -- the grown box books the crowded-side rail reserve there, and
    # the hanging region is below the rows, out of that glyph's way
    keep = list(ic_g)
    if s > 0:
        keep[2] = max(raw[2], pin_end + STUB)
    else:
        keep[0] = min(raw[0], pin_end - STUB)
    obstacles = [keep]
    # every drop carries its net's name ON the wire (net_names "on-wire"). The
    # caption placer books it from the head's STUB END upward (STUB + the name),
    # and the next output's run crosses only one pin pitch above an inner
    # column's corner, so the whole box must fit below the column's OWN row --
    # and, when the side has more than one rail pin (the rails then walk out
    # past the columns instead of rising at the part), below the LOWEST row.
    # Short of that the placer pushes the name up past the corner, where it
    # names nothing (tried at name + 18 from the own row: PFAIL_BUF floated).
    # Floor-snapped: rounding up lost the last units of the box.
    lone_rail = sum(1 for n in sp if n in flag_nets) <= 1
    need = [(c["pin_y"] if lone_rail else min(rows)) - (STUB + CHAR_W * len(c["net"]) + 8 + 5)
            for c in chains]
    y_top = (min(need + [min(rows) - HANG_DROP]) // SNAP) * SNAP      # floor to the grid

    def overlap(a, b):
        return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]

    placed, bb = [], [float("inf")] * 2 + [float("-inf")] * 2
    x_next = pin_end + s * HANG_X0
    order = sorted(chains, key=lambda c: c["pin_y"])         # lowest pin innermost
    for i, c in enumerate(order):
        sub, _cb = _lay_col(c["parts"], cache, default_rot=90, netinfo=netinfo)
        head = sub[0]
        he = sym(cache, head)
        hx, hy = rot_point(*he["pins"][c["_pin"]], head["rot"])
        hx += head["_x"]
        hy += head["_y"]
        boxes = []
        for q in sub:
            # the body + pins, plus only what really stands beside them (the
            # designator strip exit_extras books): a base margin on BOTH
            # neighbours double-counts the air and spread the owner's 105
            # pitch to 150. Vertical reserves already spaced the column, so
            # the box keeps the body's own height.
            qe = sym(cache, q)
            ex = _extras_for(q, cache, q["rot"], netinfo) or {}
            pts = [rot_point(*v, q["rot"]) for v in qe["pins"].values()]
            rb = rot_bbox(qe["bbox"], q["rot"])
            x0 = min([x for x, _ in pts] + [rb[0]]) - max(5, ex.get("l", 0))
            x1 = max([x for x, _ in pts] + [rb[2]]) + max(5, ex.get("r", 0))
            lo = min([y for _, y in pts] + [rb[1]])
            hi = max([y for _, y in pts] + [rb[3]])
            boxes.append([q["_x"] + x0, q["_y"] + lo - 5, q["_x"] + x1, q["_y"] + hi + 5])
        jy = None
        if c["far"] in port_nets and len(sub) > 1:
            # the junction between the head's far pin and the pad: its port
            # stands in line with the junction, on the column's IC side --
            # except on the OUTERMOST column, where the outer side is free and
            # the port faces out, so the gap between two columns only has to
            # clear the inner one's designator (owner's pitch 105, not 150)
            fy = min(rot_point(*v, head["rot"])[1] for v in he["pins"].values()) + head["_y"]
            te = sym(cache, sub[1])
            ty = max(rot_point(*v, sub[1]["rot"])[1] for v in te["pins"].values()) + sub[1]["_y"]
            jy = (fy + ty) / 2
            w = STUB + 38 + CHAR_W * len(c["far"])
            out = s if (i == len(order) - 1 and len(order) > 1) else -s
            boxes.append([hx, jy - 12, hx + w, jy + 12] if out > 0 else [hx - w, jy - 12, hx, jy + 12])

        def at(X):
            dx, dy = X - hx, y_top - hy
            out = [[b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy] for b in boxes]
            out.append([X - 5, y_top, X + 5, c["pin_y"]])      # the drop itself
            return out

        X = snap(x_next)
        for _ in range(200):
            if not any(overlap(b, o) for b in at(X) for o in obstacles):
                break
            X += s * SNAP
        dx, dy = X - hx, y_top - hy
        for q in sub:
            placed.append({**q, "_x": snap(q["_x"] + dx), "_y": snap(q["_y"] + dy)})
        for b in at(X):
            obstacles.append(b)
            bb = [min(bb[0], b[0]), min(bb[1], b[1]), max(bb[2], b[2]), max(bb[3], b[3])]
        # the next drop must clear this column's whole right (left) side
        x_next = X + s * (HANG_GAP + 2 * SNAP)
    return placed, bb, rest


def _extras_for(p: dict, cache: dict, rot: int, netinfo) -> dict | None:
    if not netinfo:
        return None
    pin_nets, flag_nets, port_nets = netinfo[:3]
    return exit_extras(sym(cache, p), rot,
                       pin_nets.get(p["id"], {}), flag_nets, port_nets)


def _shift(placed: list[dict], bb, dx: float, dy: float):
    for p in placed:
        p["_x"] = snap(p["_x"] + dx)
        p["_y"] = snap(p["_y"] + dy)
    return [bb[0] + dx, bb[1] + dy, bb[2] + dx, bb[3] + dy]


def lay_block(block: dict, cache: dict, netinfo=None):
    """Place one block's parts in LOCAL coords; return (parts, union bbox)."""
    tpl = block.get("template", "passive-row")
    if tpl not in TEMPLATES:
        raise SystemExit(f"block {block.get('name')}: unknown template {tpl!r} "
                         f"(have {sorted(TEMPLATES)})")
    parts = block["parts"]
    if tpl in ROW_TEMPLATES:
        placed, bb = _lay_row(parts, cache, default_rot=0, netinfo=netinfo)
        return placed, list(bb)
    if tpl in COL_TEMPLATES:
        placed, bb = _lay_col(parts, cache, default_rot=0, netinfo=netinfo)
        return placed, list(bb)
    if tpl == "series-tap":
        return _lay_series_tap(parts, cache, netinfo=netinfo)
    if tpl == "series-pass":
        return _lay_series_pass(block, cache, netinfo=netinfo)

    # central-ic: parts[0] (or side:"ic") is the centre; columns left/right,
    # decoupler row below, all relative to the IC's grown bbox.
    # An unknown side must FAIL, not vanish: side:"above" silently dropped
    # two parts from the sheet (caught 2026-08-19 only because a flag
    # collision investigation counted 101 placed of 103).
    _SIDES = {None, "ic", "left", "right", "below"}
    bad_side = [(p.get("id"), p.get("side")) for p in parts
                if p.get("side") not in _SIDES]
    if bad_side:
        raise SystemExit(f"central-ic: unknown side value(s) {bad_side} "
                         "(valid: ic/left/right/below)")
    ic = next((p for p in parts if p.get("side") == "ic"), parts[0])
    rest = [p for p in parts if p is not ic]
    ic_rot = ic.get("rot", 0)
    ic_g = grown(sym(cache, ic), ic_rot,
                 extras=_extras_for(ic, cache, ic_rot, netinfo))
    placed = [{**ic, "rot": ic_rot, "_x": 0.0, "_y": 0.0}]
    union = list(ic_g)

    def eat(bb):
        union[0] = min(union[0], bb[0])
        union[1] = min(union[1], bb[1])
        union[2] = max(union[2], bb[2])
        union[3] = max(union[3], bb[3])

    anchored = block.get("satellites") == "anchored" and netinfo
    if anchored:
        sub, bbx, rest = _lay_axial(ic, ic_rot, rest, cache, netinfo)
        if sub:
            placed += sub
            eat(bbx)
        sides = _anchor_sides(ic, ic_rot, rest, cache, netinfo)
        rest = [{**p, "side": sides[p["id"]]}
                if p.get("side") in (None, "left", "right") and p["id"] in sides else p
                for p in rest]
    for side, default_rot in (("left", 90), ("right", 90)):
        col = [p for p in rest if p.get("side", "left") == side]
        if not col:
            continue
        if anchored:
            sub, bb, col = _lay_anchored(ic, ic_rot, ic_g, col, side, cache, netinfo)
            if sub:
                placed += sub
                eat(bb)
            if not col:
                continue
            # leftovers (no anchor on this side): a plain column UNDER the
            # anchored tiers, hugging the IC side
            col = _chain_orient(col, cache, netinfo)
            col = [_face_out(_column_rot(p, ic, netinfo, default_rot),
                             cache, netinfo, side) for p in col]
            sub2, bb2 = _lay_col(col, cache, default_rot=default_rot, netinfo=netinfo)
            floor = min(union[1], bb[1] if sub else union[1])
            dy = floor - bb2[3]
            dx = (ic_g[0] - bb2[2]) if side == "left" else (ic_g[2] - bb2[0])
            bb2 = _shift(sub2, bb2, dx, dy)
            placed += sub2
            eat(bb2)
            continue
        hung = False
        if HANG_CHAINS and netinfo:
            hsub, hbb, col = _lay_hang(ic, ic_rot, ic_g, col, side, cache, netinfo)
            if hsub:
                placed += hsub
                eat(hbb)
                hung = True
            if not col:
                continue
        col = _chain_orient(col, cache, netinfo)
        col = [_face_out(_column_rot(p, ic, netinfo, default_rot),
                         cache, netinfo, side) for p in col]
        sub, bb = _lay_col(col, cache, default_rot=default_rot,
                           netinfo=netinfo)
        # column vertical centre == IC vertical centre
        dy = (ic_g[1] + ic_g[3]) / 2 - (bb[1] + bb[3]) / 2
        if hung:
            # the hanging chains own the space below the pin rows, and the
            # outputs' horizontal runs cross the side at the rows: what is
            # left (a decoupler) stands ABOVE the top row, clear of both
            rows_top = max(y for v in _ic_side_pins(ic, ic_rot, cache, netinfo[0])[side].values()
                           for (y, _x, _n) in v)
            dy = (rows_top + 2 * SNAP) - bb[1]
        dx = (ic_g[0] - bb[2]) if side == "left" else (ic_g[2] - bb[0])
        bb = _shift(sub, bb, dx, dy)
        placed += sub
        eat(bb)

    below = [p for p in rest if p.get("side") == "below"]
    if below:
        sub, bb = _lay_row(below, cache, default_rot=90, netinfo=netinfo)
        # under the whole union (IC + side columns), not just the IC: a row
        # wider than the IC slid beneath a taller side column and collided
        # with its bottom part (user-caught 2026-08-02)
        dx = (union[0] + union[2]) / 2 - (bb[0] + bb[2]) / 2
        dy = union[1] - bb[3]
        bb = _shift(sub, bb, dx, dy)
        placed += sub
        eat(bb)

    return placed, union


def compose(plan: dict, cache: dict, netinfo=None):
    """Page-aware wrapper: plan["pages"] = [{key,title}] splits the blocks
    into independent canvases (each page packs from the sheet origin), and
    every placed part / frame is tagged with its page key. Without "pages"
    this is the single-canvas compose it always was."""
    # groups first: it REORDERS plan["blocks"], so it must run before either the
    # single-canvas or the per-page split reads that list
    grecs = _apply_groups(plan)
    pages = plan.get("pages")
    if not pages:
        parts, frames = _compose_canvas(plan, cache, netinfo)
        return parts, frames, _group_boxes(grecs, frames)
    keys = [pg["key"] for pg in pages]
    groups: dict[str, list] = {k: [] for k in keys}
    for b in plan["blocks"]:
        k = b.get("page") or keys[0]
        if k not in groups:
            raise SystemExit(f"block {b.get('name')}: unknown page {k!r} "
                             f"(pages: {keys})")
        groups[k].append(b)
    all_parts, all_frames = [], []
    for k in keys:
        if not groups[k]:
            continue
        sub = dict(plan)
        sub["blocks"] = groups[k]
        placed, frames = _compose_canvas(sub, cache, netinfo)
        for p in placed:
            p["_page"] = k
        for f in frames:
            f["page"] = k
        all_parts += placed
        all_frames += frames
    # a group whose members straddle two pages is a plan error, not something to
    # draw half of: _group_boxes unions only the frames it finds, so check first
    for g in grecs:
        pg = {f.get("page") for f in all_frames if f["name"] in g["blocks"]}
        if len(pg) > 1:
            raise SystemExit(f"group '{g['name']}' is split across pages {sorted(pg)} "
                             "-- a group is one circuit and belongs on one page")
    return all_parts, all_frames, _group_boxes(grecs, all_frames)


GROUP_ROW_BASE = 9000        # synthetic shelf ids, far from any hand-written "row"


def _apply_groups(plan: dict) -> list[dict]:
    """Reorder plan["blocks"] so each group's members are CONTIGUOUS and share a
    shelf id, and return the group records.

    Why reorder rather than add a constraint: the shelf packer already keeps
    same-"row" blocks together and breaks the shelf when the value changes. Making
    a group one synthetic row therefore needs no new packing rule -- the members
    pack adjacently, wrap together if they are wider than the sheet, and nothing
    unrelated can land between them. The group's box is then the union of its
    members' frames, measured AFTER layout rather than predicted.
    """
    groups = plan.get("groups") or []
    if not groups:
        return []
    blocks = plan["blocks"]
    name_of = lambda b: b.get("name") or b.get("id")
    index = {name_of(b): b for b in blocks}

    owner: dict[str, str] = {}
    for g in groups:
        if not g.get("name") or not g.get("blocks"):
            raise SystemExit(f"group {g!r}: needs a 'name' and a non-empty 'blocks' list")
        for bn in g["blocks"]:
            if bn not in index:
                raise SystemExit(f"group '{g['name']}' names block '{bn}', which does not exist "
                                 f"(blocks: {', '.join(sorted(index))})")
            if bn in owner:
                raise SystemExit(f"block '{bn}' is in two groups: '{owner[bn]}' and '{g['name']}' "
                                 "-- a block belongs to at most one group")
            owner[bn] = g["name"]

    # rebuild the block order: a group lands, whole and in declared order, at the
    # position of its FIRST member, and every other member is lifted out
    out, done = [], set()
    for b in blocks:
        bn = name_of(b)
        if bn in done:
            continue
        g = next((x for x in groups if bn in x["blocks"]), None)
        if g is None:
            out.append(b)
            done.add(bn)
            continue
        row = GROUP_ROW_BASE + groups.index(g)
        for mn in g["blocks"]:
            mb = index[mn]
            mb["row"] = row          # one shelf for the whole group
            mb["_group"] = g["name"]
            out.append(mb)
            done.add(mn)
    # A group's frame is the BOX ROUND ITS MEMBERS, so nothing else may share its
    # shelf -- an outsider landing in that band is drawn inside the group and reads
    # as a member. The packer only breaks a shelf when the row value CHANGES and
    # both sides are non-None, so every ungrouped run needs an id of its own:
    # measured 2026-09-13, usb_if landed inside the MCU group's frame.
    # ... and since every band costs the height of its tallest block, the ungrouped
    # blocks are collected into ONE band at the end rather than forming a new band
    # after each group. Measured on stratos2-comms: 7 bands -> 4, 1766 -> 1229 mm tall.
    # Reading order becomes structure-first (the subsystems, then the odds and ends),
    # which is also how the board is described.
    run = GROUP_ROW_BASE - 1
    loose = [b for b in out if not b.get("_group")]
    for b in loose:
        b["row"] = run
    plan["blocks"] = [b for b in out if b.get("_group")] + loose
    return [{"name": g["name"],
             "title": g.get("title") or g["name"].replace("_", " ").upper(),
             "blocks": list(g["blocks"]),
             "note": g.get("_note") or g.get("note") or ""} for g in groups]


def _group_boxes(groups: list[dict], frames: list[dict]) -> list[dict]:
    """Union of each group's member frames, plus a margin, as its own frame."""
    by = {f["name"]: f for f in frames}
    out = []
    for g in groups:
        boxes = [by[b]["bbox"] for b in g["blocks"] if b in by]
        if not boxes:
            continue
        pad = GROUP_PAD
        out.append(dict(g, bbox=[min(b[0] for b in boxes) - pad,
                                 min(b[1] for b in boxes) - pad,
                                 max(b[2] for b in boxes) + pad,
                                 max(b[3] for b in boxes) + pad]))
    return out


def _compose_canvas(plan: dict, cache: dict, netinfo=None):
    """Lay out every block, then shelf-pack blocks L->R, wrapping into rows.

    A block may carry an explicit "row": int -- blocks sharing a row value
    pack onto the same shelf (in plan order) and a new value starts a new
    shelf, so logically-related blocks stay visually grouped (user feedback
    2026-08-02). Blocks without "row" keep the width-based auto-wrap.

    A block may instead carry "at": [x, y] -- the sheet coordinate its
    top-left grown corner lands on. That block is placed there verbatim and
    does NOT advance the shelf cursor.

    WHY an explicit coordinate is allowed HERE and nowhere else: the shelf
    packer advances every row by its TALLEST block, so a floorplan it
    computes is inevitably loose (measured on Stratos-2: the user's hand
    repack halved the sheet area, 14.74 -> 7.61 Munits^2). Which block sits
    next to which is a human design call about signal flow and grouping --
    there is no layout RULE that derives "gnss belongs top-left", so there is
    nothing for a solver fix to encode. Part positions INSIDE a block stay
    computed, which is where the coordinate-free discipline actually earns
    its keep: a part moved within its block still means the template is
    wrong. See `--absorb`.

    Returns (parts, frames); a frame is the titled rectangle drawn around one
    block: {name, title, bbox:[x0,y0,x1,y1]} in sheet coordinates.
    """
    sheet = plan.get("sheet") or {}
    ox, oy = sheet.get("origin", [300, 300])
    max_w = sheet.get("max_row_width", 1400)

    all_parts: list[dict] = []
    frames: list[dict] = []
    cx, cy, row_h = ox, oy, 0.0
    prev_row = None
    for block in plan["blocks"]:
        placed, bb = lay_block(block, cache, netinfo)
        bw = (bb[2] - bb[0]) + 2 * BLOCK_PAD
        bh = (bb[3] - bb[1]) + 2 * BLOCK_PAD
        pinned = block.get("at")
        if pinned:
            # placed verbatim; the shelf cursor is left untouched so pinned
            # and packed blocks can coexist while a floorplan is half-absorbed
            px, py = pinned
            dx, dy = px + BLOCK_PAD - bb[0], py - BLOCK_PAD - bb[3]
        else:
            this_row = block.get("row")
            explicit_break = (this_row is not None and prev_row is not None
                              and this_row != prev_row)
            if cx > ox and (explicit_break or cx + bw > ox + max_w):
                cx = ox
                cy -= row_h
                row_h = 0.0
            prev_row = this_row
            # block's top-left grown corner lands at (cx, cy)
            dx, dy = cx + BLOCK_PAD - bb[0], cy - BLOCK_PAD - bb[3]
        # Nudge extremes must grow the FRAME too. `bb` is the template's
        # bbox, computed before any nudge is applied; nudging only the parts
        # left them hanging outside their own box (6 of 23 blocks on
        # Stratos-2, user-caught 2026-08-04) and shifted frames far enough
        # that sdcard/sd_pullups "overlapped" in the plan while the real
        # sheet was clean. Expand by the extreme nudge per side: a part
        # displaced by n carries its whole extent with it, so this bounds
        # every part without needing each one's extent again.
        nxs = [(p.get("nudge") or (0, 0))[0] for p in placed]
        nys = [(p.get("nudge") or (0, 0))[1] for p in placed]
        gx0, gx1 = min(nxs + [0]), max(nxs + [0])
        gy0, gy1 = min(nys + [0]), max(nys + [0])
        for p in placed:
            # per-part "nudge": a DELIBERATE deviation from the template,
            # recorded because the user made it and the template could not
            # derive it. Verified safe to carry as data: the forward model
            # reproduces live pin geometry EXACTLY (361/361 pins, 0 unit
            # deviation, measured 2026-08-03), so a stored offset is not an
            # approximation of the sheet -- it is the sheet.
            nx, ny = (p.get("nudge") or (0, 0))
            p["_x"] = snap(p["_x"] + dx + nx)
            p["_y"] = snap(p["_y"] + dy + ny)
            p["_block"] = block.get("name", "?")
            # opt this block's rails into ONE bus bar + ONE symbol instead of
            # a glyph per pin. Implied by series-pass (parallel pass devices
            # share their terminal rails -- that is what makes them read as
            # one switch); otherwise the plan asks for it explicitly.
            if block.get("rail_bus", block.get("template") == "series-pass"):
                p["_rail_bus"] = True
            # A series-pass block ASSERTS that its flow nets join adjacent
            # stages -- that is what the template means. So those nets are
            # wired whatever their class and whatever shape the pins make:
            # left to the ordinary tidiness test, a half-bridge's phase node
            # failed it (two pin rows, no straight run) and PH_U came out as
            # two facing ports, hiding the one node the leg exists to create.
            if block.get("template") == "series-pass" and block.get("flow"):
                p["_bus_nets"] = list(block["flow"])
        name = block.get("name", "?")
        # An absorbed "frame" is the rectangle actually on the sheet; prefer
        # it over the computed box so the plan mirrors EasyEDA exactly. The
        # computed box stays the fallback for a block never yet drawn.
        absorbed = block.get("frame")
        box = absorbed or [
            snap(bb[0] + dx + gx0 - FRAME_PAD),
            snap(bb[1] + dy + gy0 - FRAME_PAD),
            snap(bb[2] + dx + gx1 + FRAME_PAD),
            snap(bb[3] + dy + gy1 + FRAME_PAD + FRAME_TITLE)]
        frame = {
            "name": name,
            "title": block.get("title") or name.replace("_", " ").upper(),
            "bbox": list(box),
        }
        if block.get("_group"):
            frame["group"] = block["_group"]
        if absorbed:
            # flag it so schgen.fit_frames does not re-derive it from the
            # predicted redraw and lose the real sheet's geometry
            frame["absorbed"] = True
        frames.append(frame)
        all_parts += placed
        if not pinned:
            cx += bw
            row_h = max(row_h, bh)

    # frame-gap validation: names every pair closer than MIN_FRAME_GAP so a
    # too-tight floorplan is a printed finding, not a visual surprise.
    # at-pinned blocks bypass the shelf spacing entirely -- this is the only
    # check that sees them.
    for i in range(len(frames)):
        for j in range(i + 1, len(frames)):
            a, b = frames[i]["bbox"], frames[j]["bbox"]
            gx = max(a[0], b[0]) - min(a[2], b[2])
            gy = max(a[1], b[1]) - min(a[3], b[3])
            gap = max(gx, gy)
            same_group = (frames[i].get("group") and
                          frames[i].get("group") == frames[j].get("group"))
            if gap < MIN_FRAME_GAP and not same_group:
                word = "OVERLAP" if gap < 0 else f"gap {gap:.0f}"
                print(f"  FRAME-GAP: {frames[i]['name']} <-> "
                      f"{frames[j]['name']} {word} (< {MIN_FRAME_GAP})"
                      " -- widen 'at' spacing or let the packer place one")
    return all_parts, frames


# EasyEDA schematic rotation is CLOCKWISE with +y up (measured 2026-08-02:
# a pin at (20,0) lands at (0,-20) under rot 90).
def rot_point(x: float, y: float, rot: int) -> tuple[float, float]:
    r = rot % 360
    if r == 0:
        return x, y
    if r == 90:
        return y, -x
    if r == 180:
        return -x, -y
    return -y, x


# -------------------------------------------------------------- IR output --

def invert_nets(plan: dict, part_ids: set[str]) -> dict[str, dict[str, str]]:
    """nets[{name,pins:[ID.PIN]}] -> per-part {pin: net}."""
    per: dict[str, dict[str, str]] = {}
    errs: list[str] = []
    for net in plan.get("nets", []):
        name = net.get("name", "")
        if not name.strip():
            errs.append("net with empty name")
            continue
        for ref in net.get("pins", []):
            pid, _, pin = ref.partition(".")
            if not pin:
                errs.append(f"net {name}: bad pin ref {ref!r} (want ID.PIN)")
                continue
            if pid not in part_ids:
                errs.append(f"net {name}: unknown part {pid!r}")
                continue
            old = per.setdefault(pid, {}).get(pin)
            if old and old != name:
                errs.append(f"{ref} assigned to both {old} and {name}")
            per[pid][pin] = name
    if errs:
        raise SystemExit("plan net errors:\n  - " + "\n  - ".join(errs))
    return per


def _flag_kind(plan: dict) -> dict:
    """net -> Ground/Power glyph kind, per the label SOP."""
    out = {}
    for n in plan.get("nets", []):
        cls = n.get("class")
        if cls == "ground" or (cls == "power" and "GND" in n["name"].upper()):
            out[n["name"]] = "Ground"
        elif cls == "power":
            out[n["name"]] = "Power"
    return out


def _auto_ports(plan: dict, flag_kind: dict) -> list[str]:
    """Nets that get a port at EVERY stub end: cross-block, or forced."""
    block_of = {p["id"]: b.get("name", "?")
                for b in plan["blocks"] for p in b["parts"]}
    span: dict[str, set] = {}
    for n in plan.get("nets", []):
        for ref in n.get("pins", []):
            pid, _, _pin = ref.partition(".")
            span.setdefault(n["name"], set()).add(block_of.get(pid))
    return [n["name"] for n in plan.get("nets", [])
            if n["name"] not in flag_kind
            and (n.get("port") or len(span.get(n["name"], set())) > 1)]


# Mirror of schgen.RAIL_SPAN_* -- a rail touching at most this many blocks is
# a point-to-point link that WILL be wired, so orientation should face its
# ends at each other. A distributed rail (GND, VBB) is bussed above/below and
# must NOT raise a partner vote, or every decoupler in a row turns on its
# side to "face" the neighbour it shares ground with.
RAIL_SPAN_BLOCKS = 2
RAIL_SPAN_PINS = 8


def _distributed_rails(plan: dict, flag_kind) -> set:
    """Rails that are a DISTRIBUTION network rather than a point-to-point
    link, by block span and pin count. Mirrors schgen's local_rail test."""
    out = set()
    for n in plan.get("nets") or []:
        name = n.get("name")
        if name not in flag_kind:
            continue
        owners = {ref.split(".")[0] for ref in (n.get("pins") or [])}
        blk = {b.get("name") for b in plan["blocks"]
               if any(p.get("id") in owners for p in b["parts"])}
        if (len(blk) > RAIL_SPAN_BLOCKS
                or len(n.get("pins") or []) > RAIL_SPAN_PINS):
            out.add(name)
    return out


def _netinfo(plan: dict):
    """(nets, flag_nets, port_nets, distributed_rails) for the templates."""
    ids = {p.get("id") for b in plan["blocks"] for p in b["parts"]}
    flag_kind = _flag_kind(plan)
    return (invert_nets(plan, ids), set(flag_kind),
            set(_auto_ports(plan, flag_kind)),
            _distributed_rails(plan, flag_kind))


def compile_plan(plan: dict, cache: dict) -> dict:
    set_grid(plan)
    parts_flat = [p for b in plan["blocks"] for p in b["parts"]]
    ids = [p.get("id") for p in parts_flat]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes or None in ids:
        raise SystemExit(f"plan part ids must be unique and present "
                         f"(dupes: {sorted(d for d in dupes if d)})")
    missing = sorted({p["lcsc"] for p in parts_flat} - set(cache))
    if missing:
        raise SystemExit(
            "no symbol metrics for: " + " ".join(missing)
            + "\nrun: python .claude/scripts/schlayout.py --measure "
            + " ".join(missing)
            + "\n(with the bridge up and a scratch schematic active)")

    nets = invert_nets(plan, set(ids))

    # --- label vocabulary (user feedback 2026-08-02) ---
    # THE LABEL SOP (user-caught 2026-08-02: "in some places it only shows the
    # net labels and not the net ports ... is there a particular kind of SOP")
    #   power/ground-class net -> net FLAG (Ground/Power glyph)
    #   net spanning >1 block  -> net PORT at every stub end (auto_ports)
    #   net inside one block   -> REAL routed wires + exactly ONE net port
    #                             (schgen: single_port = all - want_port - flags)
    # There is no fourth case and no unmarked net: EasyEDA paints the net name
    # on EVERY segment of any net carrying no marker, which is what produced
    # the stacked-label mess. Enforced by schgen's marker gate -- do NOT add a
    # silent fallback here. "port": true forces the every-stub-end form.
    flag_kind = _flag_kind(plan)
    auto_ports = _auto_ports(plan, flag_kind)

    # NOTE: schgen names a >=2-pin-per-block net ONCE and wires the rest, so
    # in principle those pins need no port-width reserve. Tried it (2026-08-02)
    # -- blocks got tighter but that reserve is ALSO the breathing room the
    # marker repair pass moves into, and removing it pushed a 3V3_SENS flag and
    # a CANH port onto GND wires with nowhere to go. Keep the reserve; dead
    # space is cheaper than a clash.
    # 4th element = DISTRIBUTED rails (see _netinfo). It must be built here,
    # not left to default: this inline tuple -- not _netinfo() -- is what the
    # real compile passes to the templates, and a 3-tuple makes
    # _neighbour_orient treat EVERY rail as distributed, so a two-pin power
    # link like VBAT_RAW raises no partner vote and its parts never turn to
    # face each other.
    netinfo = (nets, set(flag_kind), set(auto_ports),
               _distributed_rails(plan, flag_kind))
    placed, frames, groups = compose(plan, cache, netinfo)
    unwired = [p["id"] for p in placed if p["id"] not in nets]
    if unwired:
        print(f"  warn - parts with no nets: {', '.join(unwired)}")

    ir_parts = []
    for p in placed:
        entry = {"id": p["id"], "lcsc": p["lcsc"],
                 "x": p["_x"], "y": p["_y"], "rot": p.get("rot", 0),
                 "block": p.get("_block", "?")}
        if p.get("mirror"):
            entry["mirror"] = True
        if p.get("dnp"):
            # carry the do-not-populate flag so schgen can keep the part out
            # of the BOM; dropping it here fabricates DNP parts (schcheck
            # PLAN FLAG DROPPED -- the stratos2 mid-stack CAN terminator)
            entry["dnp"] = True
        # Keys the plan may set that mean nothing to the LAYOUT but everything to the BOARD, and
        # that therefore have to be copied ACROSS this boundary explicitly. The `dnp` comment
        # above is the first instance of this defect; `silk` was the third -- an assembly legend
        # ("BRIDGE=BUS END" on the termination jumpers of the board that must ship bridged) was
        # authored in plan.json, dropped here, and would have reached fabrication as nothing at
        # all. Add to this tuple rather than writing another `if`.
        for _k in BOARD_PASSTHROUGH:
            if p.get(_k) is not None:
                entry[_k] = p[_k]
        if p.get("_rail_bus"):
            entry["rail_bus"] = True
        if p.get("_bus_nets"):
            entry["bus_nets"] = p["_bus_nets"]
        if p.get("_orient_partner"):
            entry["orient_partner"] = True
        if p.get("_page"):
            entry["page"] = p["_page"]
        entry["nets"] = nets.get(p["id"], {})
        ir_parts.append(entry)
    ir = {"_comment": "generated by schlayout.py -- do not hand-edit x/y",
          "wipe": plan.get("wipe", True),
          "parts": ir_parts,
          "frames": frames,
          "groups": groups,
          "auto_ports": auto_ports,
          "auto_flags": flag_kind}
    if plan.get("pages"):
        ir["pages"] = plan["pages"]
    if plan.get("route"):
        ir["auto_route"] = True
    if plan.get("net_names"):
        ir["net_names"] = plan["net_names"]      # schgen.configure(): "spur" | "on-wire"
    if plan.get("rail_escape"):
        ir["rail_escape"] = plan["rail_escape"]  # schgen.configure(): "lane" | "drop"
    if plan.get("hang_chains"):
        ir["hang_chains"] = True                 # schgen.configure(): wired-neighbour rail riser
    return ir


# --------------------------------------------------------------------- cli --

def absorb_floorplan(plan: dict, live: dict, cache: dict) -> list[str]:
    """Read the user's hand floorplan back out of the live sheet into "at".

    Only BLOCK ORIGINS are absorbed. Each block's parts are re-laid by its
    template exactly as before, and the block is then translated so it lands
    where the user put it. If the user had also rearranged parts *within* a
    block, that is NOT captured here -- it is a solver signal and this reports
    it as a residual instead of silently dropping it.
    """
    set_grid(plan)
    netinfo = _netinfo(plan)
    live_xy = {p["des"]: (p["x"], p["y"]) for p in live.get("parts", [])}
    notes: list[str] = []
    for block in plan["blocks"]:
        placed, bb = lay_block(block, cache, netinfo)
        deltas = {}
        for p in placed:
            lx = live_xy.get(p["id"])
            if lx:
                deltas[p["id"]] = (lx[0] - p["_x"], lx[1] - p["_y"])
        if not deltas:
            notes.append(f"{block.get('name')}: no part found live, left as-is")
            continue
        # the block's translation is the delta the majority of its parts share
        common = collections.Counter(
            (round(dx / SNAP) * SNAP, round(dy / SNAP) * SNAP)
            for dx, dy in deltas.values()).most_common(1)[0]
        (mdx, mdy), n = common
        # ANY residual counts, not just one bigger than a grid step. Part
        # coordinates read back as exact integers on a gcd-5 grid -- there is
        # no float noise to filter here (unlike marker coordinates, see
        # schsync._mkey), so a 5-unit residual is a real position the user
        # chose. Tolerating it left 16 of 83 parts a half-step off their own
        # sheet, which is the "no opportunity to go wrong downstream" the
        # exactness request is about.
        stray = [pid for pid, (dx, dy) in deltas.items()
                 if snap(dx - mdx) or snap(dy - mdy)]
        block["at"] = [snap(mdx + bb[0] - BLOCK_PAD),
                       snap(mdy + bb[3] + BLOCK_PAD)]
        # Parts that did NOT share the block's translation moved deliberately
        # within it. Record each as a per-part nudge: the template still lays
        # the block out, and only the recorded deviations are replayed on top.
        by_id = {p["id"]: p for p in block["parts"]}
        for pid in stray:
            dx, dy = deltas[pid]
            nx, ny = snap(dx - mdx), snap(dy - mdy)
            if nx or ny:
                by_id[pid]["nudge"] = [nx, ny]
                notes.append(f"{block.get('name')}.{pid}: nudge "
                             f"({nx:+.0f},{ny:+.0f}) recorded -- deliberate "
                             f"deviation from the template")
        for p in block["parts"]:          # drop stale nudges
            if p["id"] not in stray and "nudge" in p:
                del p["nudge"]
    notes += absorb_frames(plan, live)
    return notes


def absorb_frames(plan: dict, live: dict) -> list[str]:
    """Mirror the block frame RECTANGLES off the live sheet into the plan.

    A frame is a real drawn object, not a derived one, so "the plan is an
    exact representation of the sheet" has to cover it. Deriving it instead
    is what produced a phantom sdcard/sd_pullups overlap in the plan while
    the sheet was clean (user-caught 2026-08-04): the computed box carries
    `grown()` pin reserves plus FRAME_PAD/FRAME_TITLE and is simply larger
    than the rectangle schgen actually drew.

    Frames are matched to blocks by CONTAINMENT of that block's live parts --
    the rectangles carry no name. A frame is only recorded when exactly one
    candidate contains every part of exactly one block, so an ambiguous or
    partial match falls back to the computed box rather than guessing.
    """
    lf = live.get("frames") or []
    if not lf:
        return []
    live_xy = {p["des"]: (p["x"], p["y"]) for p in live.get("parts", [])}
    # live frames are {x, y(top), w, h} -> plan bbox [x0, y0, x1, y1]
    rects = [[f["x"], f["y"] - f["h"], f["x"] + f["w"], f["y"]] for f in lf]
    notes, taken = [], set()
    for block in plan["blocks"]:
        pts = [live_xy[p["id"]] for p in block["parts"] if p["id"] in live_xy]
        if not pts:
            continue
        hits = [i for i, r in enumerate(rects)
                if i not in taken
                and all(r[0] <= x <= r[2] and r[1] <= y <= r[3]
                        for x, y in pts)]
        if len(hits) != 1:
            block.pop("frame", None)
            notes.append(f"{block.get('name')}: {len(hits)} live frame(s) "
                         f"contain its parts -- frame left computed")
            continue
        taken.add(hits[0])
        # verbatim, NOT snap()ed: a drawn frame is not grid-aligned (schgen
        # derives it from padded bboxes, so edges land on 2084/-32/2556/292
        # here). Snapping it to the 5-grid re-introduced a 1-2 unit error on
        # 21 of 23 frames -- the exact thing this absorb exists to remove.
        block["frame"] = [round(float(v), 4) for v in rects[hits[0]]]
    return notes


# EasyEDA serialises a coordinate we wrote as 395 back as 394.9999999999999.
# Comparing those with `!=` makes the absorb permanently unsatisfiable: the
# residual (measured worst case 2.3e-13 on Stratos-2) is 13 orders of
# magnitude below the 5-unit grid, so `snap()` rounds every correction to 0
# and the fixed point can never clear it. 19/93 parts "deviated" for that
# reason alone, which blocked re-baselining. A deviation only means something
# at grid scale; anything below a small fraction of one unit is the same point.
POS_EPS = 1e-6


def _same_xy(a: tuple, b: tuple) -> bool:
    return abs(a[0] - b[0]) <= POS_EPS and abs(a[1] - b[1]) <= POS_EPS


def refine_nudges(plan: dict, live: dict, cache: dict,
                  rounds: int = 12) -> int:
    """Correct the absorbed plan until it compiles to the user's EXACT coords.

    `absorb_floorplan` is a one-shot estimate, not a solution: a per-part
    `nudge` changes its block's bounding box, and `at` is defined as the GROWN
    top-left corner -- so recording a nudge moves the very origin the nudge was
    measured against. One pass therefore lands close but not on (32 of 93 parts
    off, measured 2026-08-03), and re-running `--absorb` does not help because
    it recomputes from scratch each time instead of correcting.

    Fixed-point it instead: compile, measure the residual per part, FOLD it
    into that part's nudge, repeat. Each round's correction is a pure
    translation, so it converges. Keeps whichever round scored best and
    returns the number of parts still deviating -- storing coordinates is only
    honest if the forward model reproduces them, so this must be reported.
    """
    live_xy = {p["des"]: (p["x"], p["y"]) for p in live.get("parts", [])}
    by_id = {p["id"]: p for b in plan["blocks"] for p in b["parts"]}
    best, best_nudges = None, None
    for _ in range(rounds):
        ir = compile_plan(plan, cache)
        off = [(p["id"], live_xy[p["id"]][0] - p["x"],
                live_xy[p["id"]][1] - p["y"])
               for p in ir["parts"]
               if p["id"] in live_xy
               and not _same_xy((p["x"], p["y"]), live_xy[p["id"]])]
        if best is None or len(off) < best:
            best = len(off)
            best_nudges = {pid: list(pt["nudge"]) if pt.get("nudge") else None
                           for pid, pt in by_id.items()}
        if not off:
            return 0
        for pid, dx, dy in off:
            nx, ny = by_id[pid].get("nudge") or (0, 0)
            by_id[pid]["nudge"] = [snap(nx + dx), snap(ny + dy)]
    for pid, nud in (best_nudges or {}).items():          # restore best round
        if nud is None:
            by_id[pid].pop("nudge", None)
        else:
            by_id[pid]["nudge"] = nud
    return best or 0


def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if not a.startswith("-")]
    do_measure = "--measure" in argv

    if do_measure and args and all((a.startswith("C") and a[1:].isdigit())
                                   or a.startswith("SYS:") for a in args):
        measure(args)
        return 0

    if not args:
        print(__doc__)
        return 2
    plan = json.loads(pathlib.Path(args[0]).read_text(encoding="utf-8"))

    cache = load_cache()
    if do_measure:
        lcsc = sorted({p["lcsc"] for b in plan["blocks"] for p in b["parts"]})
        cache = measure(lcsc)

    if "--absorb" in argv:
        live_path = pathlib.Path(argv[argv.index("--absorb") + 1])
        live = json.loads(live_path.read_text(encoding="utf-8"))
        notes = absorb_floorplan(plan, live, cache)
        # Refine against the plan that ACTUALLY gets compiled. On boards whose
        # plan carries pin NAMES, a sibling resolve_pins.py rewrites nets into
        # pin NUMBERS (expanding multi-pin names: U5.CSB -> 4,5), and
        # `_netinfo` feeds layout -- so refining on the unresolved plan
        # converges to a DIFFERENT geometry than the one that ships. Measured
        # 2026-08-03: reported "exact" while the shipped IR was 32/93 off.
        # `geom` shares the same block/part dicts, so nudges land in `plan`.
        resolved = pathlib.Path(args[0]).with_name("plan.resolved.json")
        geom = plan
        if resolved.exists() and resolved != pathlib.Path(args[0]):
            geom = dict(plan)
            geom["nets"] = json.loads(
                resolved.read_text(encoding="utf-8"))["nets"]
            notes.append(f"geometry refined against {resolved.name} "
                         "(resolved pin numbers), not the name-ref plan")
        left = refine_nudges(geom, live, cache)
        dest = pathlib.Path(argv[argv.index("--absorb-out") + 1]
                            if "--absorb-out" in argv else args[0])
        dest.write_text(json.dumps(plan, indent=1), encoding="utf-8")
        pinned = sum(1 for b in plan["blocks"] if b.get("at"))
        total = sum(len(b["parts"]) for b in plan["blocks"])
        print(f"absorbed floorplan into {dest} -- {pinned} block(s) pinned")
        for n in notes:
            print("  note -", n)
        if left:
            print(f"  WARN - {left}/{total} part(s) still deviate from the "
                  "live sheet; regenerating would MOVE them. Do not treat "
                  "this plan as an exact mirror.")
        else:
            print(f"  exact: {total}/{total} parts reproduce the live sheet")
        return 1 if left else 0

    ir = compile_plan(plan, cache)

    # --designators boards/<b>/annotation.json: the EasyEDA writer stamps designator = IR id at
    # create (schgen has no later annotation pass; on KiCad schannotate_k does it AFTER the draw),
    # so a plan written with semantic ids (C_RSTP, R_LRS) would put those on the silkscreen and
    # in the BOM. The annotation file is the PERMANENT id -> ref record of the KiCad build
    # (R_LRS -> R39); renaming the IR here keeps every downstream consumer -- schgen, schlint's
    # expected.json, pcbplan.json, the placement export -- speaking the same designators the
    # fabricated-side files already use. Opt-in: the KiCad chain must keep plan ids in its IR.
    if "--designators" in argv:
        ann_p = pathlib.Path(argv[argv.index("--designators") + 1])
        ann = json.loads(ann_p.read_text(encoding="utf-8"))
        refmap = {pid: rec["ref"] for pid, rec in (ann.get("parts") or {}).items() if rec.get("ref")}
        missing = [p["id"] for p in ir["parts"] if p["id"] not in refmap]
        if missing:
            print(f"SELF-CHECK FAIL: --designators has no ref for {len(missing)} part(s): "
                  f"{', '.join(missing[:12])}")
            return 1
        dup = collections.Counter(refmap[p["id"]] for p in ir["parts"])
        dup = [r for r, n in dup.items() if n > 1]
        if dup:
            print(f"SELF-CHECK FAIL: --designators maps two parts to one ref: {', '.join(dup)}")
            return 1
        for p in ir["parts"]:
            p["plan_id"] = p["id"]
            p["id"] = refmap[p["id"]]
        ir["designators_from"] = str(ann_p)
        print(f"  designators: {len(ir['parts'])} IR id(s) renamed from {ann_p.name} "
              f"(plan id kept as plan_id)")

    out_path = None
    if "-o" in argv:
        out_path = pathlib.Path(argv[argv.index("-o") + 1])
    if out_path:
        out_path.write_text(json.dumps(ir, indent=1), encoding="utf-8")
        print(f"wrote {out_path} -- {len(ir['parts'])} parts, "
              f"auto_ports={ir['auto_ports']}")
        import schplan
        errs, warns = schplan.validate(ir)
        for w in warns:
            print("  warn -", w)
        if errs:
            print(f"SELF-CHECK FAIL ({len(errs)}):")
            for e in errs:
                print("  -", e)
            return 1
        print("self-check PASS (schplan)")
    else:
        print(json.dumps(ir, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
