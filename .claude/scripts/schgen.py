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

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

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


def _wait_reconnect(max_s: int = 90) -> bool:
    """Poll bridge /health until the EDA window is connected again.

    The app's websocket drops under sustained bulk-create load (verified
    2026-08-19: three consecutive redraws died at random chunks, each time
    the window auto-reconnected seconds later with a new window id)."""
    import urllib.request
    deadline = time.time() + max_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(
                    "http://localhost:49620/health", timeout=5) as r:
                if b'"edaConnected":true' in r.read():
                    time.sleep(3)   # let the fresh window settle
                    return True
        except OSError:
            pass
        time.sleep(3)
    return False


def ex_retry(code: str, tag: str):
    """ex() with retries: cooldown on a gateway timeout, reconnect-wait on a
    window drop.

    On a populated sheet (75 parts, Stratos-2 avionics, 2026-08-02) individual
    creates/deletes slow down enough that a chunk occasionally busts the
    gateway's fixed window. Window drops mid-run recover on their own --
    retrying is only safe because the place chunks are IDEMPOTENT (they skip
    parts whose designator already exists on the sheet)."""
    for attempt in range(3):
        try:
            return ex(code, timeout=60 if attempt == 0 else 90)
        except Exception as e:
            s = str(e)
            if "disconnected" in s or "not running" in s:
                print(f"  {tag}: window dropped; waiting for reconnect...")
                if not _wait_reconnect():
                    raise
            elif "timed out" in s:
                print(f"  {tag}: chunk timed out; retrying after cooldown...")
                time.sleep(8)
            else:
                raise
    return ex(code, timeout=120)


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
             "rot": p.get("rot", 0), "mir": bool(p.get("mirror", False)),
             "bom": not p.get("dnp", False)}
            for p in parts]
    placed: list[dict] = []
    for k in range(0, len(spec), CHUNK):
        code = (
            "const spec = " + json.dumps(spec[k:k + CHUNK]) + ";"
            "const res = [];"
            # IDEMPOTENCY: identity is stamped at create (designator = IR id),
            # and each chunk first collects the designators already on the
            # sheet -- so a chunk retried after a mid-call window drop skips
            # whatever half of it already applied instead of duplicating it
            # (verified need 2026-08-19: three redraws died at random chunks).
            "const have = {};"
            "for (const id of await eda.sch_PrimitiveComponent.getAllPrimitiveId()) {"
            "  const c = await eda.sch_PrimitiveComponent.get(id);"
            "  if (c && c.designator) have[c.designator] = id;"
            "}"
            # LIBRARY-UPDATE PROMPT (2026-11-28): when a device's library version is
            # newer than the project's copy, create() opens a modal -- "Found this
            # device have been updated ... Update / Place / Cancel" -- and WAITS for a
            # click. Unanswered, every create hangs until the HTTP call times out,
            # which edabridge reports as "bridge not running" (read as a dropped
            # window). Answer it with PLACE: keep the project's own version, the one
            # every other page, the PCB and the measured caches already use. Updating
            # a device is a deliberate decision, never a side effect of a redraw. The
            # user's "Don't show again" preference is left alone.
            "const _D = window.top.document; let _answered = 0;"
            "const _watch = setInterval(() => {"
            "  const m = _D.querySelector('[class*=lc_modal_dialog_box]');"
            "  if (!m || !/device have been updated/i.test(m.innerText || '')) return;"
            "  const b = [...m.querySelectorAll('button, [role=button]')]"
            "    .find(x => (x.innerText || '').trim() === 'Place');"
            "  if (b) { b.click(); _answered++; }"
            "}, 250);"
            "try {"
            "for (const s of spec) {"
            "  if (have[s.id]) {"
            "    const pid = have[s.id];"
            "    const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(pid);"
            "    const pm = {}; for (const p of (pins||[])) pm[String(p.pinNumber)] = [p.x, p.y, p.rotation];"
            "    res.push({id:s.id, des:s.id, pid, cx:s.x, cy:s.y, pins:pm, skipped:true});"
            "    continue;"
            "  }"
            # 'SYS:<deviceUuid>@<libraryUuid>' = system-library device with no
            # LCSC id (e.g. the Place->Test Point part); anything else is LCSC
            "  let dev;"
            "  if (s.lcsc.startsWith('SYS:')) {"
            "    const [u, l] = s.lcsc.slice(4).split('@');"
            # lib_Device.get THROWS for a PERSONAL-library device on V3.2.149 (the
            # fracktal_library solder jumper, 2026-09-17) while search() in that library
            # lists it and create() accepts the search item (verified: SJ? created, pins
            # at +-20, deleted). Same fallback as schplan.check_devices_live.
            "    try { dev = await eda.lib_Device.get(u, l); } catch(e) { dev = null; }"
            "    if (!dev) { try { const sr = await eda.lib_Device.search('', l, undefined, undefined, 500);"
            "      dev = (sr||[]).find(x => x.uuid === u) || null; } catch(e) { dev = null; } }"
            "  } else {"
            "    const devs = await eda.lib_Device.getByLcscIds([s.lcsc]);"
            "    dev = devs && devs[0];"
            "  }"
            "  if (!dev) { res.push({id:s.id, err:'no device '+s.lcsc}); continue; }"
            "  const c = await eda.sch_PrimitiveComponent.create("
            "    dev, s.x, s.y, undefined, s.rot, s.mir, s.bom, true);"
            "  if (!c) { res.push({id:s.id, err:'create returned null'}); continue; }"
            # stamp identity NOW (supplierId passed back or v3 clobbers it);
            # the later settle pass still verifies and re-applies as needed
            "  await eda.sch_PrimitiveComponent.modify(c.primitiveId,"
            "    {designator: s.id, supplierId: c.supplierId});"
            "  const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(c.primitiveId);"
            "  const pm = {}; for (const p of (pins||[])) pm[String(p.pinNumber)] = [p.x, p.y, p.rotation];"
            "  res.push({id:s.id, des:s.id, pid:c.primitiveId, cx:s.x, cy:s.y, pins:pm});"
            "}"
            "} finally { clearInterval(_watch); }"
            "res.push({_answered: _answered});"
            "return JSON.stringify(res);"
        )
        got = json.loads(ex_retry(code, "place"))
        answered = sum(g.get("_answered", 0) for g in got)
        got = [g for g in got if "_answered" not in g]
        if answered:
            print(f"  place: answered 'Place' on {answered} library-update prompt(s) "
                  "(kept the project's device versions)")
        skipped = sum(1 for g in got if g.get("skipped"))
        if skipped:
            print(f"  place: {skipped} part(s) already on sheet, skipped")
        placed += got
    bad = [p for p in placed if p.get("err")]
    if bad:
        raise SystemExit("placement failed: "
                         + "; ".join(f"{p['id']}: {p['err']}" for p in bad))
    # the symbol BODY box, exactly as the offline pass (schpreview.synth_placed)
    # attaches it: every obstacle and label decision that reads `body` must make
    # the same call live as in the preview the user approved (2026-11-29: a test
    # pad's designator slot depends on where its pad sits beside the pin)
    import schpreview
    cache = schpreview.load_cache()
    by_id = {p["id"]: p for p in parts}
    for pl in placed:
        p = by_id.get(pl["id"])
        if p and p.get("lcsc") in cache:
            bc = schpreview.body_corners(p, cache)
            pl["body"] = (min(x for x, _ in bc), min(y for _, y in bc),
                          max(x for x, _ in bc), max(y for _, y in bc))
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
        # COLLINEAR ends used to get the straight segment and nothing else,
        # so anything standing between them had to be pierced -- there was no
        # other candidate to cost. That is the common case for stacked
        # parallel devices whose control pins all exit the same way: the gate
        # bar joining Q7 to Q8 ran straight down through Q7's body.
        # Offer sidestep U-detours as well and let _route_cost pick; a body
        # costs BOX, which outweighs the detour's extra length.
        for d in (40, 60, 80, 120):
            for sgn in (-1, 1):
                if ax == bx:
                    lane = ax + sgn * d
                    cands.append([ax, ay, lane, ay, lane, by, bx, by])
                else:
                    lane = ay + sgn * d
                    cands.append([ax, ay, ax, lane, bx, lane, bx, by])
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
# Crossing a symbol body is a CONSTRAINT, not a cost. It was 300 -- a weight the
# router could always out-vote with enough length saving, which is exactly why 9 wires
# still crossed bodies on stratos2-comms after every other gate passed. A per-candidate
# cost cannot express "never" (the same lesson as a-constraint-cannot-be-expressed-as-a-
# cost). Set at the reject threshold so the router DROPS the edge and leaves it
# label-connected instead of drawing a wire through a part -- which is the standing
# directive: a wire needing contortions becomes net ports, readability outranks wiring.
BOX_COST = MERGE_COST  # crossing a symbol body: forbidden, not merely expensive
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
        # The SAME test schcheck runs (WIRE-THROUGH-BODY inflates the segment by 0.5 via
        # _fat_seg): with strict inequalities on the bare segment a wire running exactly along
        # a body's edge scored 0 here and failed the gate -- LORA_NRESET skimmed the top of U4
        # on stratos2-comms (2026-09-17). A placer and its checker must run the same test.
        for bx0, by0, bx1, by1 in boxes:
            if lo_x - 0.5 < bx1 and hi_x + 0.5 > bx0 and lo_y - 0.5 < by1 and hi_y + 0.5 > by0:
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
# rail_escape "drop" (plan opt-in, 2026-11-29): a rail pin in the MIDDLE of a
# crowded side takes a short stub and drops straight past its side's other
# pins to a glyph beyond the last one -- "lane -1". The default ("lane") walks
# the glyph outward lane by lane until it clears its neighbours' markers, and
# schlayout reserves 170 units of that walk on every such side, which pushes
# every satellite out of wiring range (U10's only resistor landed 366 units
# from its pin). A rail crossing its neighbours' stubs mid-way is a measured
# professional idiom; only an END touching a foreign wire merges nets.
DROP_STUB = 10
RAIL_ESCAPE = "lane"
# plan "hang_chains" (schlayout._lay_hang): a lone rail pin on a side whose
# other pins are WIRED rises half a stub from the part, crossing their wires,
# instead of walking out past captions they will never carry (owner's U5)
WIRED_RISER = False
DEBUG_PINS: set = set()   # "PID.PIN" -> side_plan prints every lane/jog candidate it scores


def _lane_len(lane: int) -> int:
    """Stub length of a lane; lane -1 is the rail drop's short stub."""
    return DROP_STUB if lane < 0 else STUB + lane * LANE_STEP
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


# A power/ground net touching at most this many blocks is a point-to-point
# link, not a distribution network, and is wired like a signal. Measured over
# both boards the two populations are disjoint -- local rails span 1-2 blocks
# / 2-7 pins, distributed rails span 4-22 blocks / 11-106 pins -- so this
# separates them with no annotation and a wide margin either side.
RAIL_SPAN_BLOCKS = 2
RAIL_SPAN_PINS = 8     # safety belt: a 2-block net with a huge fan-out
TRUNK_GAP = 25         # spacing between parallel collector rails
TRUNK_EXT = 20         # rail extension past its last tap, where the marker sits


def _plan_side_trunks(pid, pdir, lst, want_port, flag_kind, lens, kinds,
                      buses, xflags, xports, seg_obst, taken, trunk_pins,
                      local_rail=frozenset(), bodies=(), wired=frozenset()):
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
            # A LOCAL rail (a two-pin power link) must stay a plain
            # stub so block-level grouping can WIRE it. Turning it
            # into a 1-tap rail here consumes the pin (kind 'none')
            # and emits a marker, so VBAT_RAW reached the grouping
            # stage already spoken for and took a flag on both ends.
            if n in local_rail:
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
        # rail_escape "drop": a SINGLE rail pin escalated past its side's
        # rows rises DROP_STUB from the part, crossing its neighbours' stubs
        # mid-way, instead of standing beyond their markers -- which put
        # U5's VCC rail at +110, through the RST_BUF label that wanted to sit
        # in line with pin 6 (owner, 2026-11-29). Clash checks below still
        # judge it; a drop that hits anything falls back to the walk.
        drop = (RAIL_ESCAPE == "drop" and horiz and len(cand[net]) == 1
                and fk is not None)
        rc_drop = cand[net][0][3] + sgn * DROP_STUB if drop else None
        # WIRED neighbours (WIRED_RISER, plan "hang_chains"): a pin whose net
        # will be routed to a satellite ends in a plain wire, not a caption,
        # so a lone rail rises close to the part and crosses those wires
        # (a safe perpendicular crossing) -- the owner's U5 (2026-11-30). The
        # caption footprint below put that riser at +110, past both hanging
        # columns, where it crossed the first column's drop instead.
        if (WIRED_RISER and horiz and len(cand[net]) == 1 and fk is not None
                and all((pid, e[1]) in wired for e in lst
                        if e[2] != net and flo <= e[0] <= fhi)):
            # HALF a stub: the neighbours' stubs end at ref + STUB, and a
            # riser there touches their endpoints and merges the nets; half
            # way out it crosses them (owner drew it at +15)
            rc = ref + sgn * (STUB // 2)
        for _pos, pin, n2, px2, py2 in lst:  # foreign markers under the rail
            if n2 == net or n2 in cand or not (flo <= _pos <= fhi):
                continue
            if (pid, pin) in wired:
                continue                     # a wire, no marker at its stub end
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
            # the drop first, at exactly DROP_STUB (never nudged outward into
            # the neighbours' labels); only if it clashes, the outward walk
            depths_try = ([(rc_drop, 0)] if drop else []) + \
                [(rc, e) for e in (0, TRUNK_GAP, 2 * TRUNK_GAP)]
            for base_rc, extra in depths_try:
                if best is not None and best[0] == 0:
                    break
                rc2 = base_rc + sgn * extra  # least-clash rail depth (the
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
                    # the rail through another part's BODY, or its glyph on a
                    # body or a foreign wire, is what schcheck rejects
                    # (WIRE-THROUGH-BODY / MARKER-ON-BODY / MARKER-ON-WIRE):
                    # the +5V rail of BZ1 ran straight through Q1 and parked its
                    # flag on Q1's GND stub (stratos2-comms, 2026-09-17)
                    bad += sum(1 for bb in bodies
                               if _seg_hits_box(ln2, bb) or _box_hit(b, bb))
                    bad += sum(1 for on, os in seg_obst
                               if on != net and _box_hit(b, _fat_seg(os, 1)))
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
                line0 = ([lo, rc, end, rc] if sign > 0 else [end, rc, hi, rc])
                # same body / foreign-wire test as the vertical branch
                clash += 1e6 * (sum(1 for bb in bodies
                                    if _seg_hits_box(line0, bb) or _box_hit(b, bb))
                                + sum(1 for on, os in seg_obst
                                      if on != net and _box_hit(b, _fat_seg(os, 1))))
                if best is None or clash < best[0]:
                    best = (clash, sign, m, b, k, end)
            _c, sign, mk, box, k, end = best
            (xflags if k == "flag" else xports).append(mk)
            line = ([lo, rc, end, rc] if sign > 0 else [end, rc, hi, rc])
        buses.append({"net": net, "pid": pid, "line": line})
        seg_obst += [(net, s) for s in _segs_of(line)]
        taken.append(box)


def _part_box(pl: dict) -> tuple:
    """A placed part as ONE obstacle box: its pin cloud + 10 UNIONED with its symbol body.

    The pin cloud alone is what every placer stage used to see, and schcheck judges
    against the body (schpreview.body_corners): a SOT-23 body runs 24.5 units past its
    drain/source pins, so a collector rail and a junction-spur port both landed in that
    gap on stratos2-comms (2026-09-17) -- placer clean, gate red, both right about their
    own test. `body` is attached by schpreview.synth_placed; live-read pins without it
    degrade to the pin cloud, as before."""
    xs = [c[0] for c in pl["pins"].values()]
    ys = [c[1] for c in pl["pins"].values()]
    x0, y0, x1, y1 = min(xs) - 10, min(ys) - 10, max(xs) + 10, max(ys) + 10
    b = pl.get("body")
    if b:
        x0, y0, x1, y1 = min(x0, b[0]), min(y0, b[1]), max(x1, b[2]), max(y1, b[3])
    return (x0, y0, x1, y1)


def _seg_hits_box(seg, box, pad=0.5) -> bool:
    """Does a wire segment (inflated by `pad`, the checker's WIRE-THROUGH-BODY test) enter a box?"""
    lo_x, hi_x = sorted((seg[0], seg[2]))
    lo_y, hi_y = sorted((seg[1], seg[3]))
    return (lo_x - pad < box[2] and hi_x + pad > box[0]
            and lo_y - pad < box[3] and hi_y + pad > box[1])


def _fat_seg(s, pad=3):
    x0, x1 = sorted((s[0], s[2]))
    y0, y1 = sorted((s[1], s[3]))
    return (x0 - pad, y0 - pad, x1 + pad, y1 + pad)


def _cand_segs(net, px, py, pdir, kind, flag_kind, lane, jog):
    """Wire segments the chosen marker's stub will actually draw -- must stay
    in lockstep with _stub_marker."""
    dx, dy = _PIN_DIR[pdir]
    ln = _lane_len(lane)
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
              group_blocks=False, force_wire=frozenset(), force_port=frozenset()):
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
    blk_of = {pid: (ir[pid] or {}).get("block") for pid in ir}
    bus_blocks = {blk_of[pid] for pid in ir if (ir[pid] or {}).get("rail_bus")}
    # A "rail" is two different things wearing one net class, and only one of
    # them wants a symbol at every pin:
    #   DISTRIBUTION network -- GND, VBB, +3V3: 4-22 blocks, 11-106 pins.
    #     Wiring these would drag bus wires across the whole sheet.
    #   POINT-TO-POINT power link -- VBAT_RAW (J1.1 -> L1.1, TWO pins),
    #     GND_RAW, VCP, VBAT_F: 1-2 blocks, 2-7 pins. Drawing a 2-pin net as
    #     a pair of facing flags is absurd; it is a wire.
    # Measured on both boards the two classes do not overlap at all -- max
    # local is 2 blocks, min distributed is 4 -- so block span separates them
    # cleanly and needs no annotation. The pin cap is a safety belt for a
    # future 2-block net with a huge fan-out.
    nb: dict = {}
    npn: dict = {}
    for pid, part in ir.items():
        for n in ((part or {}).get("nets") or {}).values():
            nb.setdefault(n, set()).add(blk_of[pid])
            npn[n] = npn.get(n, 0) + 1
    local_rail = {n for n in flag_kind
                  if len(nb.get(n, ())) <= RAIL_SPAN_BLOCKS
                  and npn.get(n, 0) <= RAIL_SPAN_PINS}
    # (net, block) pairs the TEMPLATE guarantees are a real interconnect
    bus_nets = {(n, blk_of[pid]) for pid in ir
                for n in ((ir[pid] or {}).get("bus_nets") or ())}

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

    # every OTHER part's obstacle box (pin cloud + symbol body) for the rail planner
    pboxes = {q: _part_box(pl) for q, pl in by_id.items() if pl.get("pins")}
    # pins whose block-local signal net the grouping below will WIRE (the same
    # _wire_group_ok test, one cluster within GROUP_SPAN_SMALL): no marker
    # will stand at their stub ends, so a rail beside them need not clear one
    wired: set = set()
    if group_blocks and WIRED_RISER:
        npins0 = _pin_counts(by_id)
        gp: dict = {}
        for pid0, part0 in ir.items():
            for pn0, n0 in ((part0 or {}).get("nets") or {}).items():
                c0 = by_id[pid0]["pins"].get(str(pn0))
                if c0 and n0 not in flag_kind and n0 not in want_port:
                    gp.setdefault((n0, blk_of.get(pid0)), []).append(
                        (c0[0], c0[1], pid0, str(pn0)))
        for k0, ps0 in gp.items():
            if (len(ps0) >= 2 and len(_span_clusters(ps0, GROUP_SPAN_SMALL)) == 1
                    and _wire_group_ok(ps0, npins0)):
                wired |= {(p0[2], p0[3]) for p0 in ps0}
    for pid, pdir, lst in sides:                       # rule 1
        _plan_side_trunks(pid, pdir, lst, want_port, flag_kind, lens, kinds,
                          buses, xflags, xports, seg_obst, taken,
                          trunk_pins, local_rail,
                          bodies=[b for q, b in pboxes.items() if q != pid],
                          wired=wired)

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
    # blocks that opted into rail bussing (schlayout sets rail_bus on parts of
    # a series-pass block, or any block whose plan says "rail_bus": true)
    grouped: set = set()
    ungrouped: set = set()
    # pin -> its group key. Usually (net, block); a signal net whose pins in one
    # block fall into CLUSTERS farther apart than GROUP_SPAN_SMALL is split into
    # (net, "block~i") per cluster: wire each cluster, one name each, and let the
    # names carry the link between clusters -- Raspberry Pi's CM5 IO Board pattern
    # (owner 2026-11-29). Without the split, one far pin turned the WHOLE net into
    # ports and two adjacent parts on it each sprouted their own label (LM74900
    # block: 7 nets "wired here but carries 2-4 names").
    pin_key: dict = {}
    span_split: set = set()      # (net, block) groups the 57 mm rule labelled
    if group_blocks:
        pts: dict = {}
        for pid, _pdir, _horiz, reps in all_reps:
            for _pos, pin, net, px, py in reps:
                # carry the pid: the wire-vs-ports decision now depends on how
                # many pins the CONTRIBUTING PARTS have, not only on geometry
                pts.setdefault((net, blk_of.get(pid)), []).append((px, py, pid, pin))
        for k in list(pts):
            if k[0] in flag_kind or len(pts[k]) < 3 or k in force_wire:
                continue
            clusters = _span_clusters(pts[k], GROUP_SPAN_SMALL)
            if len(clusters) < 2:
                continue
            span_split.add(k)
            del pts[k]
            for i, c in enumerate(clusters):
                ck = (k[0], f"{k[1]}~{i}")
                pts[ck] = c
                for p in c:
                    pin_key[(p[2], p[3])] = ck
        # "Already served by a collector rail" must mean a REAL multi-tap
        # rail -- a part with two or more pins of this net gathered onto one
        # bar. _plan_side_trunks also emits a marker for a lone pin (it calls
        # that a 1-tap rail), so deriving `railed` from the marker list alone
        # marked EVERY rail in a block as railed and skipped block-level
        # grouping entirely: VBAT_RAW, a two-pin net with one pin on each of
        # two parts, could never be wired and took a flag on both ends.
        railed = set()
        for pid2, part2 in ir.items():
            seen2: dict = {}
            for _pin2, net2 in ((part2 or {}).get("nets") or {}).items():
                seen2[net2] = seen2.get(net2, 0) + 1
            for net2, cnt in seen2.items():
                if cnt >= 2:
                    railed.add((net2, blk_of.get(pid2)))
        npins = _pin_counts(by_id)
        for k, ps in pts.items():
            # Rails are NO LONGER excluded here. They used to be -- "power is
            # never drawn as a routed rail" -- which meant every pin of a
            # block-local supply got its own glyph: VPROT_S four times across
            # four parallel FETs, VBB and GND six times each across a
            # decoupling bank. That is not how a supply is drawn; a bank hangs
            # off ONE bus bar with ONE symbol. The tidiness test still gates
            # it, and `railed` still yields to a per-side collector rail, so
            # the crowded-IC-column case is untouched.
            if len(ps) < 2:
                if "~" in str(k[1]):
                    ungrouped.add(k)    # a lone far pin of a split net: it takes a port
                continue
            if (k[0], _base_blk(k[1])) in railed:
                continue
            if k in bus_nets:
                grouped.add(k)          # asserted by the template, not judged
                continue
            if k[0] in flag_kind:
                # Rails bus up ONLY in a block that asks for it (plan
                # `rail_bus`, implied by template series-pass), and only when
                # their pins genuinely form a BAR -- the straight-run/tee
                # test, not the relaxed two-pin rule signals get.
                #
                # Both limits are load-bearing. Bussing rails everywhere is
                # what the blanket "power is never routed" exclusion existed
                # to prevent: turned on globally it cost the verified
                # Stratos-2 sheet six routed edges and put four glyphs on
                # foreign wires. Parallel pass devices genuinely do share a
                # terminal bar, so that block opts in; a general block does
                # not, and pays one glyph per pin as before.
                if k[0] in local_rail:
                    # A LOCAL rail is a link, not a bar, so it gets the same
                    # test a signal link gets -- elbows allowed when a
                    # two-pin part joins it. Testing it with the BAR rule
                    # (_clean_interconnect) was wrong: J1's 10-unit pin pitch
                    # and L1's 40-unit winding pitch share TWO nets, so
                    # aligning one necessarily misaligns the other and no
                    # rotation makes both straight. Both then fell back to a
                    # flag per pin -- VBAT_F twice, labels overlapping.
                    ok = _wire_group_ok(ps, npins)
                elif k[1] in bus_blocks:
                    # A BAR really does need collinear pins: it is one
                    # straight wire with taps, not a route.
                    ok = _clean_interconnect(ps)
                else:
                    continue
            else:
                ok = _wire_group_ok(ps, npins)
                base = (k[0], _base_blk(k[1]))
                if ok and base in force_port:
                    ok = False          # its wire contorted round a part (see build_routed_wires)
                elif not ok and base in force_wire:
                    ok = True           # labelling it found no clean spot (see build_routed_wires)
                elif not ok and _wire_group_ok_legacy(ps, npins):
                    span_split.add(base)   # labelled only because of the 57 mm span
            (grouped if ok else ungrouped).add(k)

    for pid, pdir, horiz, reps in all_reps:
        for _pos, pin, net, px, py in reps:
            gk = pin_key.get((pid, pin), (net, blk_of.get(pid)))
            if gk in grouped:
                # checked BEFORE flag_kind: a grouped rail is wired and named
                # once on its spur, so its pins must route, not each sprout a
                # glyph. Testing flag first silently kept the old behaviour.
                kind = "text"          # routes; the group gets one spur marker
            elif net in flag_kind:
                kind = "flag"
            elif gk in ungrouped:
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
    stub_owner: dict = {}            # committed pin stub -> its part (rail drop)
    side_ys: dict = {}               # (pid, pdir) -> pin ys on that side
    for pid, pdir, lst in sides:
        dx, dy = _PIN_DIR[pdir]
        side_ys.setdefault((pid, pdir), []).extend(t[4] for t in lst)
        for _pos, pin, net, px, py in lst:
            ln = STUB if (pid, pin) in pend_keys else lens.get((pid, pin),
                                                               STUB)
            seg = (px, py, px + dx * ln, py + dy * ln)
            seg_obst.append((net, seg))
            stub_owner[seg] = pid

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
        cands = [(lane, jog) for lane in range(LANES) for jog in jog_opts]
        # rail_escape "drop": a rail pin with same-side pins beyond it in its
        # glyph's direction drops past the last of them (lane -1). Tried
        # FIRST: when its glyph lands clear it is the drawing a human makes.
        own_box = None
        if kind == "flag" and horiz and RAIL_ESCAPE == "drop":
            ys = side_ys.get((pid, pdir)) or [py]
            gnd = flag_kind[net] == "Ground"
            if (min(ys) < py) if gnd else (max(ys) > py):
                # bend = -/+20 + jog lands the glyph 20 past the extreme pin
                cands.insert(0, (-1, (min(ys) - py) if gnd else (max(ys) - py)))
                oxs = [c[0] for c in by_id[pid]["pins"].values()]
                oys = [c[1] for c in by_id[pid]["pins"].values()]
                own_box = (min(oxs) - 12, min(oys) - 12, max(oxs) + 12, max(oys) + 12)
        best = None
        for lane, jog in cands:
            drop = lane < 0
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
                    # a drop crossing its OWN part's pin stubs is the idiom
                    if not (drop and stub_owner.get(os) == pid):
                        crossings += 1
            for pn, qx, qy in pin_pts:
                if pn != net and any(_on_seg(qx, qy, s) for s in csegs):
                    merges += 1
            # a stub lengthened to find room for its marker must not run
            # THROUGH another part (2026-11-29: once long links became labels,
            # TP_PGC's stub grew down through R_CEN's body to seat its port;
            # wires and markers were scored here, bodies never were)
            merges += sum(1 for q, bb in pboxes.items() if q != pid
                          for s in csegs if _seg_hits_box(s, bb))
            tk = [t for t in taken if not (drop and tuple(t) == own_box)]
            clash = sum(_overlap_area(box, t) for t in tk)
            clash += sum(_overlap_area(box, _fat_seg(os))
                         for on, os in seg_obst if on != net)
            # the WIRE must not run under an existing glyph either
            # (ports claim space first; a later flag routing beneath
            # one reads as connected -- lint family "covers wire")
            clash += sum(_overlap_area(_fat_seg(s, 1), t)
                         for s in csegs for t in tk)
            score = (merges * 10_000_000 + clash * 1000
                     + crossings * 200 + lane * 10 + abs(jog) // 20)
            if drop:
                score -= abs(jog) // 20     # its length is the point, not a cost
            if f"{pid}.{pin}" in DEBUG_PINS:
                hits = [t for t in tk if _overlap_area(box, t) or any(
                    _overlap_area(_fat_seg(s, 1), t) for s in csegs)]
                shits = [(on, [round(v) for v in os]) for on, os in seg_obst if on != net
                         and _overlap_area(box, _fat_seg(os))]
                print(f"  dbg {pid}.{pin} {net} lane {lane} jog {jog}: merges {merges} "
                      f"clash {clash:.0f} cross {crossings} score {score:.0f} box "
                      f"{[round(v) for v in box]} hits {[[round(v) for v in t] for t in hits][:4]} "
                      f"wire-hits {shits[:4]}")
            if best is None or score < best[0]:
                best = (score, lane, jog, box, csegs)
            if merges == 0 and clash == 0 and crossings == 0:
                break
        _s, lane, jog, box, csegs = best
        taken.append(box)
        seg_obst += [(net, s) for s in csegs]
        lens[(pid, pin)] = _lane_len(lane)
        jogs[(pid, pin)] = jog
    return lens, kinds, buses, xflags, xports, jogs, grouped, {"pin_key": pin_key, "span_split": span_split}


def _box_hit(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _overlap_area(a, b) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


JOGS = (0, 20, -20, 40, -40)   # lateral jog options for a flag stub
# WIRE-vs-LABEL SPANS, CALIBRATED on a professional sheet (owner 2026-11-29: "change whatever
# wiring rules you think will make the process better"). Raspberry Pi's CM5 IO Board (4 KiCad
# sheets, 560 straight runs merged across junctions): median 11.4 mm, p99 57.2 mm, longest
# 129.5 mm; everything farther rides one of its 306 net labels. Copperhead (wire only if
# span <= 50.8 mm) and SKiDL (auto_stub beyond 2000 mil = 50.8 mm) agree. Before this, a
# small-part group could be wired across 2200 units (559 mm -- a whole page), which is what
# drew the snaking LM74900 block (26 crossings). Units are EasyEDA's 0.01 in = 0.254 mm.
MM_PER_UNIT = 0.254
# Straight IC-to-IC runs / tees keep their old limits: they are straight by definition (a
# series-pass bar), and tightening them to 510 broke the power path's deliberate PI_CSN bus.
GROUP_SPAN = 900   # longest trunk of an in-block interconnect worth drawing
GROUP_TAP = 450    # longest perpendicular tap into that trunk


SMALL_PART_PINS = 2   # "a two-pin component" -- passive, connector, diode
# a routed link longer than this x its direct (Manhattan) distance + slack is a contortion
DETOUR_FACTOR = 1.5

# How a short WIRED signal net shows its one visible name (standing rule 9: exactly one).
# "spur": a port on a stub off the wire (the default since 2026-08). "on-wire": a caption ON
# the wire at the satellite's end, for groups of <= ON_WIRE_MAX_PINS pins. Measured 2026-11-29
# (schcorpus.net_naming, 14 professional KiCad projects, 1203 nets wired end to end with 2-3
# pins): 46 % unnamed, 36 % named on the wire, 18 % on a stub. The spur is the least common
# professional form, and on stratos2-compute every link the pose search wired gained a spur
# that crossed its neighbours. Opt-in per board: plan/IR key "net_names": "on-wire".
NAME_STYLE = "spur"
ON_WIRE_MAX_PINS = 3


def configure(ir: dict) -> None:
    """Per-IR solver options. Every entry point that routes an IR calls this first."""
    global NAME_STYLE, RAIL_ESCAPE, WIRED_RISER
    NAME_STYLE = ir.get("net_names") or "spur"
    RAIL_ESCAPE = ir.get("rail_escape") or "lane"
    WIRED_RISER = bool(ir.get("hang_chains"))
DETOUR_SLACK = 60     # two stub lengths: a clean L-route never comes near it
# a pin whose partner lies more than this BEHIND its exit direction faces away from it:
# the wire must wrap the part's own body (C_TMR on stratos2-compute, owner-caught 2026-11-29)
BACKTRACK_MAX = 50
# a small-part group is WIRED while it spans <= the professional p99 run; beyond it, its
# pins carry net ports (labels) -- "wire within a cluster, label beyond ~57 mm"
GROUP_SPAN_SMALL = round(57.2 / MM_PER_UNIT)   # 225


def _pin_counts(by_id: dict) -> dict:
    """pid -> number of pins on its symbol, for the small-part rule."""
    return {pid: len(pl.get("pins") or {}) for pid, pl in by_id.items()}


def _wire_group_ok(ps: list[tuple], npins: dict) -> bool:
    """Should this in-block net be WIRED together rather than split into ports?

    `ps` is [(x, y, pid), ...] for one (net, block); `npins` maps pid -> pin
    count.

    User rule 2026-08-05, which SUPERSEDES the run/tee-only rule for groups
    containing a small part: "all two-pin connectors within a particular
    logical block can be interconnected directly or to other multi-pin
    connectors with best effort... Components with more than three pins can be
    separated with net classes, unless the other two-pin connectors can be
    directly connected."

    So the test is now about WHAT is in the group, not only its shape:

      * any contributing part with <= SMALL_PART_PINS pins  -> WIRE it.
        Two-pin parts are the ones a reader expects to see physically joined;
        isolating an R from the C it feeds behind a pair of net ports is the
        clutter, not the cure. Elbows are allowed here -- "best effort".
      * otherwise (every contributor is a multi-pin device) -> fall back to
        `_clean_interconnect`, i.e. only a straight run or a proper tee.
        Big devices keep their ports, which is what stops IC-to-IC spaghetti.

    "Best effort" is real, not aspirational: the MST router already drops any
    edge it cannot route conflict-free and lets the net stay label-connected,
    so marking a group wirable can never force a snaking wire -- it only lets
    the router try. The span bound is the one remaining guard against joining
    two parts at opposite ends of a very wide block.
    """
    pids = {p[2] for p in ps if len(p) > 2}
    has_small = any(npins.get(pid, 99) <= SMALL_PART_PINS for pid in pids)
    if has_small:
        # every LINK within the span, not the group's overall width: a chain of
        # close parts (n600 PGATE: four 2-pin parts, each link short, 300+ wide)
        # is one cluster and is wired; only a gap > GROUP_SPAN_SMALL splits it
        return len(_span_clusters(list(ps), GROUP_SPAN_SMALL)) == 1
    return _clean_interconnect(ps)


def _wire_group_ok_legacy(ps, npins) -> bool:
    """The pre-2026-11-29 decision (small-part groups wired up to 2200 units): used
    only to know which groups the new 57 mm span turned from wires into labels."""
    pids = {p[2] for p in ps if len(p) > 2}
    if any(npins.get(pid, 99) <= SMALL_PART_PINS for pid in pids):
        xs = [p[0] for p in ps]
        ys = [p[1] for p in ps]
        return max(max(xs) - min(xs), max(ys) - min(ys)) <= 2200
    return False


def _span_clusters(ps: list[tuple], thr: float) -> list[list[tuple]]:
    """Single-linkage clusters of pins: two pins join when both their x and y
    differ by <= thr (the same max-axis measure _wire_group_ok's span uses), so
    every cluster is a group the small-part rule could wire on its own."""
    left = list(ps)
    out = []
    while left:
        comp = [left.pop(0)]
        grew = True
        while grew:
            grew = False
            for p in list(left):
                if any(abs(p[0] - q[0]) <= thr and abs(p[1] - q[1]) <= thr for q in comp):
                    comp.append(p)
                    left.remove(p)
                    grew = True
        out.append(comp)
    return out


def _base_blk(blk):
    """'block~2' (a cluster of a net within a block) -> 'block'."""
    return blk.split("~")[0] if isinstance(blk, str) else blk


def _clean_interconnect(ps: list[tuple]) -> bool:
    """Is wiring this group of pins together actually TIDIER than net ports?

    The conservative shape test, still used for groups made ENTIRELY of
    multi-pin devices (see `_wire_group_ok`, which is the entry point now).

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
    ln = _lane_len(lane)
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
    box_of: dict = {}
    for _pid, _pl in by_id.items():
        _xs = [c[0] for c in _pl["pins"].values()]
        _ys = [c[1] for c in _pl["pins"].values()]
        if _xs:
            part_boxes.append(_part_box(_pl))
            box_of[_pid] = part_boxes[-1]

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
        # the STUB must not run through another part either (2026-11-29: the
        # glyph-vs-body clash above slid TP_PGC's port down its own stub,
        # through R_CEN, until the glyph cleared -- the stub was never scored)
        merges += sum(1 for q, pb in box_of.items() if q != m.get("pid")
                      for c in csegs if _seg_hits_box(c, pb))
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
        ln = _lane_len(lane)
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
SPUR_SLACK = 100   # how far a spur's port may stand past its block's pin envelope (see _junction_port)


def _snap_in(a, b, t):
    """The point t of the way from a to b, snapped to the drawing GRID and kept strictly inside.

    A spur end is a CONNECTION POINT. Anything that later has to meet it -- another wire, or a
    human dragging one in eeschema, which snaps -- can only land on it if it is on the grid.
    Rounding to the nearest IR unit instead put one Stratos 2 comms spur at 0.6 of a grid unit:
    one `endpoint_off_grid` ERC warning, and a junction no hand-drawn wire can actually hit.
    Falls back to the old rounding when the segment is too short to hold an interior grid point,
    which is the best available rather than a silent wrong answer.
    """
    if a == b:
        return a
    lo, hi = (a, b) if a < b else (b, a)
    p = a + (b - a) * t
    inside = [c for c in range(int(lo // GRID) * GRID, int(hi // GRID) * GRID + GRID + 1, GRID)
              if lo < c < hi]
    return min(inside, key=lambda c: abs(c - p)) if inside else round(p)


def _junction_port(net, wires, boxes, drawn, foreign_pins, bounds,
                   flag_kind=None):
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
        # A RAIL's spur is not free to point anywhere: standing convention is
        # supplies up, grounds down, and a bus bar named from the wrong side
        # reads as the other kind at a glance. Signals keep both options.
        fk = (flag_kind or {}).get(net)
        if fk:
            # A rail glyph must stand UP (supply) or hang DOWN (ground), so
            # its spur has to be VERTICAL -- which means spurring off a
            # HORIZONTAL bar. Off a vertical bar the spur goes sideways and
            # the glyph is drawn on its own name (VPROT_S, caught in the
            # crop). Skip such segments rather than falling back to them:
            # a sideways supply symbol is worse than a plain stub glyph.
            dirs = tuple(d for d in dirs
                         if (d[1] < 0 if fk == "Ground" else d[1] > 0))
            if not dirs:
                continue
        for t in (0.5, 0.35, 0.65, 0.2, 0.8, 0.1, 0.9):
            px = _snap_in(sx0, sx1, t)
            py = _snap_in(sy0, sy1, t)
            for dx, dy in dirs:
                for ln in (SPUR, SPUR + 20, SPUR + 40):
                    line = [px, py, px + dx * ln, py + dy * ln]
                    cost = _route_cost(line, net, boxes, drawn,
                                       foreign_pins, bounds)
                    if cost >= MERGE_COST:
                        continue
                    if fk:
                        port = {"kind": fk, "net": net,
                                "x": line[2], "y": line[3],
                                "rot": (_GND_ROT if fk == "Ground"
                                        else _PWR_ROT)[(dx, dy)]}
                        pb = marker_box(port, "flag")
                    else:
                        port = {"dir": "IN", "net": net,
                                "x": line[2], "y": line[3],
                                "rot": _PORT_ROT[(dx, dy)]}
                        pb = marker_box(port, "port")
                    # the GLYPH's own box is a HARD constraint: a name sitting
                    # on a symbol or another net's wire is precisely the mess
                    # this pass exists to remove, so a dirty spot is rejected
                    # outright and the net takes a caption instead.
                    # the glyph may stand up to SPUR_SLACK past the pin envelope:
                    # fit_frames grows the frame round what is drawn, and a
                    # 12-character name on a spur needs ~156 units -- held to
                    # pins+70, SYS_RST_N_IN found no side once its column sat
                    # close to U5 and dropped to a caption on TP_RST (2026-11-29)
                    if bounds is not None and (
                            pb[0] < bounds[0] - SPUR_SLACK
                            or pb[2] > bounds[2] + SPUR_SLACK
                            or pb[1] < bounds[1] - SPUR_SLACK
                            or pb[3] > bounds[3] + SPUR_SLACK):
                        continue
                    if any(pb[0] < b[2] and pb[2] > b[0]
                           and pb[1] < b[3] and pb[3] > b[1] for b in boxes):
                        continue
                    dirty = False
                    for onet, oseg in drawn:
                        if onet == net:
                            continue
                        # inflate the segment exactly as schcheck's
                        # MARKER-ON-WIRE does. Testing the raw bounds with
                        # strict inequality let a glyph sit with its edge
                        # exactly ON a wire: the placer said clean, the gate
                        # said MARKER-ON-WIRE, and they were both right about
                        # their own test. The placer must test what the
                        # checker tests.
                        ox0, oy0, ox1, oy1 = _fat_seg(oseg, 1)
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
    """Route the sheet, then settle two fallbacks (2026-11-29), at most 3 passes:

    * a link the 57 mm rule LABELLED whose label found no clean spot (it would sit on
      a foreign wire) is wired after all -- labelling a long link is a preference;
    * a link whose WIRE contorts (route > 1.5x direct + 60, or a pin facing away from
      its partner by > 50 units -- the wire wraps its own part) is LABELLED instead:
      "ports over convoluted wires", the standing rule nothing used to enforce.
    A link that is dirty both ways keeps its wire."""
    blk = {p["id"]: p.get("block") for p in parts}
    pboxes = {q["id"]: _part_box(q) for q in placed if q.get("pins")}
    force_wire: set = set()
    force_port: set = set()
    out = None
    for _pass in range(3):
        out = _build_routed_wires_once(parts, placed, auto_ports, auto_flags,
                                       frozenset(force_wire), frozenset(force_port))
        wires, ports = out[0], out[1]
        labelled = set(_LAST_SPAN_SPLIT.get("keys", set())) | force_port
        detours = set(_LAST_SPAN_SPLIT.get("detours", set()))
        segs = [(w["net"], s) for w in wires for s in _segs_of(w["line"])]
        dirty = set()
        for m in ports:
            key = (m["net"], blk.get(m.get("pid")))
            if not m.get("pid") or key not in labelled:
                continue
            box = marker_box(m, "port")
            if (any(n != m["net"] and _box_hit(box, _fat_seg(s, 0.5)) for n, s in segs)
                    or any(q != m["pid"] and _box_hit(box, bb) for q, bb in pboxes.items())):
                dirty.add(key)          # on a foreign wire OR on another part's body
        new_wire = force_wire | dirty
        new_port = (force_port | detours) - new_wire
        if new_wire == force_wire and new_port == force_port:
            break
        force_wire, force_port = new_wire, new_port
    if force_wire:
        print(f"  wire fallback: {len(force_wire)} link(s) kept as wires (no clean label spot): "
              + ", ".join(sorted(f"{n}@{b}" for n, b in force_wire)))
    if force_port:
        print(f"  label fallback: {len(force_port)} contorted link(s) drawn as labels: "
              + ", ".join(sorted(f"{n}@{b}" for n, b in force_port)))
    return out


_LAST_SPAN_SPLIT: dict = {}


def _build_routed_wires_once(parts, placed, auto_ports, auto_flags=None, force_wire=frozenset(),
                             force_port=frozenset()):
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
    lens, kinds, buses, xflags, xports, jogs, grouped, meta = side_plan(
        ir, by_id, want_port, flag_kind, single_port, group_blocks=True,
        force_wire=force_wire, force_port=force_port)
    pin_key = meta["pin_key"]
    _LAST_SPAN_SPLIT["keys"] = meta["span_split"]
    _LAST_SPAN_SPLIT["detours"] = set()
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
                dx = (line[2] > line[0]) - (line[2] < line[0])
                dy = (line[3] > line[1]) - (line[3] < line[1])
                if net in flag_kind and (net, part.get("block")) not in grouped:
                    # An UNGROUPED rail is still never handed to the signal
                    # router -- it would draw GND bus wires across the sheet.
                    # It gets its glyph here instead of a caption: this used
                    # to caption, which only passed because no rail ever
                    # reached this branch until rails became groupable.
                    fk = flag_kind[net]
                    m = {"kind": fk, "net": net, "pid": pid,
                         "x": line[2], "y": line[3],
                         "rot": (_GND_ROT if fk == "Ground"
                                 else _PWR_ROT).get((dx, dy), 0)}
                    flags.append(m)
                    continue
                axis = "h" if line[3] == line[1] else "v"
                # keyed by (net, BLOCK): a routable net lives in one block by
                # construction, and grouping a cross-block net's same-block
                # pins must never let the MST bridge two blocks
                net_ends.setdefault(pin_key.get((pid, str(pin_num)), (net, part.get("block"))), []).append(
                    (line[2], line[3], axis, dx, dy, pid))

    # part boxes (pin cloud + margin): entering one is a soft penalty in the
    # route cost -- cosmetic, but it is what keeps the routed sheet readable
    boxes = []
    for pl in placed:
        xs = [c[0] for c in pl["pins"].values()]
        if xs:
            boxes.append(list(_part_box(pl)))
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
        """Name a stub end the router could not connect to anything.

        A RAIL gets a glyph, never a caption. "Power and ground are always
        symbols" is an invariant, not a per-site concern, so it is enforced
        at the one choke point every caption flows through -- there are three
        such sites (lone end, skipped MST edge, failed spur) and patching
        them individually is how two of them stayed broken.
        """
        if net in flag_kind:
            fk = flag_kind[net]
            dx, dy = end[3], end[4]
            mx, my, rot = end[0], end[1], 0
            if dx != 0:
                # HORIZONTAL exit: bend clear of the pin row and stand the
                # glyph upright, exactly as _stub_marker does. Dropping it at
                # the raw stub end instead left a sideways supply symbol
                # lying in the pin row, which then collided with the PGATE
                # bar the moment the router started detouring around bodies.
                my = end[1] + (-20 if fk == "Ground" else 20)
                for w in wires:
                    if (w.get("pid") == end[5] and w["net"] == net
                            and abs(w["line"][-2] - end[0]) < .5
                            and abs(w["line"][-1] - end[1]) < .5):
                        w["line"] += [end[0], my]
                        break
            else:
                rot = (_GND_ROT if fk == "Ground" else _PWR_ROT).get(
                    (dx, dy), 0)
            m = {"kind": fk, "net": net, "pid": end[5],
                 "x": mx, "y": my, "rot": rot}
            flags.append(m)
            boxes.append(list(marker_box(m, "flag")))
            return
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
                # A route much longer than the direct distance is a CONTORTION -- the
                # wire wraps round its own part (C_TMR, 2026-11-29: up past the cap and
                # back down into its upward-facing pin). Recorded here; the wrapper
                # re-plans that group as labels ("ports over convoluted wires").
                rlen = sum(abs(s[0] - s[2]) + abs(s[1] - s[3]) for s in _segs_of(line))

                def _behind(a, b):
                    # how far b lies BEHIND a's exit direction (a pin facing away
                    # from its partner: the wire has to turn back past the part)
                    return -((b[0] - a[0]) * a[3] + (b[1] - a[1]) * a[4])
                back = max(_behind(ends[i], ends[j]), _behind(ends[j], ends[i]))
                if (rlen > DETOUR_FACTOR * (abs(ax - bx) + abs(ay - by)) + DETOUR_SLACK
                        or back > BACKTRACK_MAX):
                    _LAST_SPAN_SPLIT.setdefault("detours", set()).add(
                        (net, _base_blk(_blk)))
                wires.append({"line": line, "net": net})
                drawn += [(net, s) for s in _segs_of(line)]
            in_tree.append(j)
    if skipped:
        print(f"  note - {len(skipped)} MST edge(s) left unrouted (label-"
              f"connected, no conflict-free path): " + "; ".join(skipped))

    # Every routed node now gets its one name, on a spur off its own tee.
    need_spur = set(grouped)      # a wired group carries its name on a spur
    spurred, fell_back, on_wire = 0, [], 0
    for net, blk in sorted(need_spur, key=lambda k: (k[0], str(k[1]))):
        if not net_ends.get((net, blk)):
            continue
        ends_nb = net_ends[(net, blk)]
        # a net that LEAVES the block keeps its port: the pennant tells the reader to
        # look for the other end; a name on the wire says the connection is all here
        # (STACK_PRES_N, SYS_RST_N_IN lost their ports in the first on-wire run)
        if (NAME_STYLE == "on-wire" and net not in flag_kind and net not in want_port
                and len(ends_nb) <= ON_WIRE_MAX_PINS):
            # the name sits ON the wire, at the end on the smallest part (the satellite),
            # so the IC's pin row stays clear
            e = min(ends_nb, key=lambda e: len((by_id.get(e[5]) or {}).get("pins") or {}))
            _label_end(net, e)
            if labels and labels[-1].get("net") == net:
                labels[-1]["on_wire"] = True     # deliberate, not a fallback caption
            on_wire += 1
            continue
        got = _junction_port(net, wires, boxes, drawn, foreign_pins,
                             blk_bounds.get(_base_blk(blk)), flag_kind)
        if got:
            line, port = got
            # attribute the spur and its port to a part of THIS block, or
            # fit_frames (which grows each frame round what its parts own)
            # leaves the port straddling the frame edge (SYS_RST_N_IN, PI_CSN)
            owner = ends_nb[0][5]
            port.setdefault("pid", owner)
            wires.append({"line": line, "net": net, "pid": owner})
            drawn += [(net, s) for s in _segs_of(line)]
            # a rail's one name is a Power/Ground GLYPH, a signal's is a port
            # (standing rule 1 / memory power-nets-take-flags-signals-take-
            # ports) -- the two are indistinguishable in the netlist, so this
            # has to be got right here or nothing downstream will catch it
            if net in flag_kind:
                flags.append(port)
                boxes.append(list(marker_box(port, "flag")))
            else:
                ports.append(port)
                boxes.append(list(marker_box(port, "port")))
            spurred += 1
        else:
            # _label_end gives a rail a glyph and a signal a caption -- either
            # way the net keeps exactly one visible name. Grouping is only an
            # optimisation, so failing to spur must fall back to the
            # pre-grouping drawing, never to nothing.
            _label_end(net, net_ends[(net, blk)][0])
            fell_back.append(f"{net}@{blk}")
    if spurred:
        print(f"  node ports: {spurred} junction spur(s)")
    if on_wire:
        print(f"  node names: {on_wire} on the wire (net_names=on-wire)")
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
    _place_captions(uniq, placed, ports, flags, ir, wires)
    return _drop_degenerate(wires), ports, flags, uniq


def _drop_degenerate(wires: list[dict]) -> list[dict]:
    """Collapse repeated consecutive points; drop a wire with no length.

    EasyEDA REFUSES a zero-length wire ("create failed!", every retry), and
    the refusal aborts the page before its markers are written. Two stub ends
    that land on the same point (an anchored divider's facing pins,
    STACK_PRES_G 2026-11-29) are joined by their touching ends already -- the
    MST edge between them is a line from a point to itself and carries
    nothing. No offline gate saw it: a zero-length segment overlaps nothing."""
    out = []
    for w in wires:
        L = w["line"]
        pts = []
        for x, y in zip(L[0::2], L[1::2]):
            if not pts or abs(pts[-1][0] - x) > 1e-6 or abs(pts[-1][1] - y) > 1e-6:
                pts.append((x, y))
        if len(pts) < 2:
            continue
        out.append({**w, "line": [c for p in pts for c in p]})
    return out


def _place_captions(labels, placed, ports, flags, parts_map=None, wires=None):
    """Nudge each caption perpendicular to its stub until it is clear.

    Captions are text, not geometry, so unlike a marker they can simply step
    aside -- no need to lengthen the wire. Tries the natural spot first, then
    alternating offsets across the wire (user request 2026-08-02: names must
    not end up covered by another net's glyph)."""
    taken = [marker_box(p, "port") for p in ports]
    taken += [marker_box(f, "flag") for f in flags]
    for pl in placed:
        if pl["pins"]:
            # pins + BODY (_part_box), not the pin cloud alone: a test pad's
            # body sits beside its single pin, and PFAIL_BUF's name was parked
            # on TP_RST's pad by a box that did not contain it (2026-11-29)
            taken.append(_part_box(pl))
        part = (parts_map or {}).get(pl["id"])
        lb = part_label_box(part, pl) if part else None
        if lb:
            taken.append(lb[1])        # captions must clear part labels too
    for lb in labels:
        dx = lb.get("dx", 1)
        perp = (0, 1) if dx else (1, 0)
        # FOREIGN WIRES ARE OBSTACLES TOO. They were missing from `taken`, so
        # a caption could step aside from every glyph and land squarely on
        # another net's wire -- where it reads as that wire's name. Harmless
        # while captions were rare; the moment the interconnect rule let more
        # groups route, GNSS_RF's caption sat on GNSS_ANT (2026-08-05).
        # Its OWN net's wires are not obstacles: that is what it labels.
        own_wires = [_fat_seg(s, 1)
                     for w in (wires or []) if w["net"] != lb["net"]
                     for s in _segs_of(w["line"])]
        # 2D search: perpendicular ACROSS the stub, plus a push OUTWARD along
        # it. Perpendicular alone has no clean slot when a glyph and a wire
        # bracket the stub (GNSS_RF between the GNSS_ANT port and its wire),
        # and stepping outward is free -- the caption just sits further from
        # the pin, still unambiguously on its own stub.
        dy = lb.get("dy", 0)
        away = (dx, dy)
        box = None
        best = None
        done = False
        # outward range must be able to clear a WHOLE glyph, not just graze it:
        # a net port is ~10 wide but a flag/port stem is up to 90 long, so a
        # caption pinned between a port and a wire needs ~60+ to escape
        # (GNSS_RF needed 56; a 42 cap left it clashing)
        for out in (0, 14, 28, 42, 56, 70, 84):
            for off in (0, 12, -12, 24, -24, 36, -36, 48, -48):
                lb["ox"] = perp[0] * off + away[0] * out
                lb["oy"] = perp[1] * off + away[1] * out
                box = marker_box(lb, "text")
                on_wire = any(_box_hit(box, s) for s in own_wires)
                on_glyph = any(_box_hit(box, t) for t in taken)
                if not on_wire and not on_glyph:
                    done = True
                    break
                # least-bad: never prefer a wire hit over a glyph hit
                rank = ((2 if on_wire else 0) + (1 if on_glyph else 0),
                        abs(off) + out)
                if best is None or rank < best[0]:
                    best = (rank, lb["ox"], lb["oy"], box)
            if done:
                break
        if not done and best:              # no clean slot -- take least-bad
            _r, lb["ox"], lb["oy"], box = best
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
    lens, kinds, buses, xflags, xports, jogs, _grouped, _meta = side_plan(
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
    # Rule 7 (a designator must never sit on a wire) is not conditional on
    # routing. build_routed_wires has always repaired labels; this path did
    # not, so an unrouted board kept whatever slot was guessed before the
    # stubs existed -- and the previewer's lint, which reads the same
    # pl["_label"], reported the resulting clash as unfixable.
    repair_labels(parts, placed, wires, ports, flags)
    return _drop_degenerate(wires), ports, flags, labels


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
    # a ONE-pin part (a test pad) has its body BESIDE its pin, not between
    # pins, so a side slot measured off the pin alone put the designator on
    # its own pad (TP_RST once it hung pin-up with its pad outward,
    # 2026-11-29). Widen by the body SIDEWAYS only: taking its height too
    # lifted every upright pad's label 20 units into the ground glyph beside
    # it, and three glyphs jogged out of their straight drop (R_LIM1, R_LIM2,
    # C_VIN6).
    b = pl.get("body")
    if b and len(xs) == 1:
        xs = xs + [b[0], b[2]]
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
    # it finds the gap between two wires (U2 IMU, 2026-08-02).
    #
    # The slide range must SCALE WITH THE PART, not be a fixed +-60: on the
    # A89307 (28 pins, ~190 units of pin field on the y axis) every home slot
    # and every +-60 slide still lands on a stub, so the label had nowhere to
    # go and settled on the DIR wire. Step out to just past the half-span of
    # the edge being slid along. Small parts are unaffected -- a 2-pin passive
    # still yields exactly the old +-30/+-60 set.
    span_x = max(xs) - min(xs)
    span_y = max(ys) - min(ys)
    out = list(order)                     # every home slot first
    steps = max(2, int(max(span_x, span_y) / 60) + 1)
    for i in range(1, steps + 1):         # nearest slides first
        for sign in (1, -1):
            d = i * 30 * sign
            for kind, b in order:
                span = span_x if kind in ("above", "below") else span_y
                if abs(d) > span / 2 + 60:   # never slide clear of the part
                    continue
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


GROUP_PAD = 45        # sheet units between a MASTER (group) frame and its member block frames
GROUP_TITLE = 40      # headroom for the group's larger caption


def group_frames(groups: list[dict], frames: list[dict]) -> list[dict]:
    """The MASTER frames: one box round each schematic group's FITTED member frames.

    A plan `groups` entry says which blocks are ONE circuit (the RP2350 and its four support
    blocks; the SIM800C and its power, SIM, RF and level-shift blocks). schlayout draws the
    same union off its PREDICTED frames; this one is computed off the fitted frames so it
    encloses what was actually drawn, the way the block frames do. Ported from the KiCad
    writer (schgen_k) on 2026-09-17: the user judged the two-level frames on the KiCad
    sheet -- block boxes inside a titled master box -- better than the flat boxes the
    EasyEDA sheet had, and asked for them here."""
    by = {f["name"]: f for f in frames}
    out = []
    for g in groups or []:
        boxes = [by[b]["bbox"] for b in g.get("blocks", []) if b in by]
        if not boxes:
            continue
        out.append({"name": g["name"], "title": g.get("title") or g["name"], "group": True,
                    "bbox": [min(b[0] for b in boxes) - GROUP_PAD,
                             min(b[1] for b in boxes) - GROUP_PAD,
                             max(b[2] for b in boxes) + GROUP_PAD,
                             max(b[3] for b in boxes) + GROUP_PAD + GROUP_TITLE]})
    return out


def draw_frames(frames: list[dict], group: bool = False) -> list[str]:
    """Draw one titled rectangle per block (user request 2026-08-02: group a
    submodule and its support parts in a named box).

    `group=True` draws the MASTER frames (group_frames): a heavier, darker box with a
    larger caption, drawn BEFORE the block frames so the blocks sit on top.

    Cosmetic only -- a rectangle and a text carry no connectivity, so this
    cannot affect the netlist. Both primitive classes are wiped by
    wipe_sheet() before a regeneration."""
    errs: list[str] = []
    stroke, fill_col, width, font = (("#3b4d75", "#2f3f63", 2, 18) if group
                                     else ("#7a8fb8", "#4a5f8a", 1, 12))
    for k in range(0, len(frames), 8):
        payload = []
        for f in frames[k:k + 8]:
            x0, y0, x1, y1 = f["bbox"]
            payload.append({"x": x0, "y": y1, "w": x1 - x0, "h": y1 - y0,
                            "t": f["title"], "tx": x0 + 10,
                            "ty": y1 - (12 if group else 8)})
        code = (
            "const F = " + json.dumps(payload) + "; const errs = [];"
            f"const S = '{stroke}', C = '{fill_col}', W = {width}, FS = {font};"
            # one retry after a pause: late in a long redraw (stratos2-comms-v2,
            # 2026-09-30, 209 parts) Text.create returned null for the last 12
            # of 32 titles while every wire had drawn -- a settling refusal,
            # the same class _draw_chunk retries for wires
            "const once = async (fn) => { let v = null;"
            "  try { v = await fn(); } catch(e) {}"
            "  if (!v) { await new Promise(r => setTimeout(r, 600));"
            "    try { v = await fn(); } catch(e) { return 'err ' + e; } }"
            "  return v ? '' : 'null'; };"
            "for (const f of F) {"
            "  const a = await once(() => eda.sch_PrimitiveRectangle.create("
            "          f.x, f.y, f.w, f.h, 0, 0, S, 'none', W, 1));"
            "  if (a) errs.push('frame '+f.t+' '+a);"
            "  const b = await once(() => eda.sch_PrimitiveText.create("
            "          f.tx, f.ty, f.t, 0, C, null, FS, true,"
            "          false, false, 1));"
            "  if (b) errs.push('title '+f.t+' '+b); }"
            "return JSON.stringify(errs);"
        )
        errs += json.loads(ex_retry(code, "group frames" if group else "frames"))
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


def create_markers_api(marks: list, chunk: int = 6) -> bool:
    """Create net ports / flags one by one over the API, chunked by cost.

    The fallback for a document-source write that will not persist. Chunked at
    ~6 per call because each marker costs ~2 s and the gateway kills any call
    at 30 s. Verified end to end: 120/120, 0 failures, 221 s.
    """
    items = [{"t": "f" if m.get("kind") in ("Ground", "Power",
                                            "AnalogGround", "ProtectGround")
              else "p",
              "kind": m.get("kind"), "net": m["net"],
              "x": m["x"], "y": m["y"], "rot": m.get("rot", 0)}
             for m in marks]
    made = 0
    t0 = time.time()
    for i in range(0, len(items), chunk):
        batch = items[i:i + chunk]
        js = (f"const B={json.dumps(batch)};const errs=[];let n=0;"
              "for(let i=0;i<B.length;i++){const m=B[i];try{"
              "  const r = m.t==='p'"
              "    ? await eda.sch_PrimitiveComponent.createNetPort("
              "        'IN', m.net, m.x, m.y, m.rot)"
              "    : await eda.sch_PrimitiveComponent.createNetFlag("
              "        m.kind, m.net, m.x, m.y, m.rot);"
              "  if(r) n++; else errs.push(m.net);"
              "}catch(e){errs.push(m.net+': '+e);}}"
              "return JSON.stringify({n:n,errs:errs});")
        try:
            res = json.loads(ex(js, timeout=120))
        except Exception as exc:                          # noqa: BLE001
            print(f"  marker chunk {i // chunk} bridge error: {exc}")
            continue
        made += res["n"]
        if res["errs"]:
            print(f"  marker chunk {i // chunk}: {res['errs'][:2]}")
    print(f"  API-created {made}/{len(items)} markers "
          f"in {time.time() - t0:.0f}s")
    return made == len(items)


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


def count_hideable_wire_labels(keep_one: set | None = None) -> int:
    """How many wire net-names are STILL visible that the hide pass wants gone.

    Mirrors hide_wire_labels_api's predicate exactly (including keep_one's
    "first one per net stays"), so it is a true convergence metric rather
    than a rough count. Walks WIRES only, so component `={Value}` /
    `={Manufacturer Part}` attributes -- which must stay visible -- are never
    counted.
    """
    keep = sorted(set(keep_one or ()))
    wids = json.loads(ex("return JSON.stringify("
                         "await eda.sch_PrimitiveWire.getAllPrimitiveId());",
                         timeout=90))
    left = 0
    seen: set[str] = set()
    for k in range(0, len(wids), 40):
        js = ("const W=" + json.dumps(wids[k:k + 40])
              + "; const KEEP=" + json.dumps(keep) + ";"
              "const out=[];"
              "for(const w of W){"
              " const aids=await eda.sch_PrimitiveAttribute"
              "   .getAllPrimitiveId(w);"
              " for(const a of (aids||[])){"
              "  const at=await eda.sch_PrimitiveAttribute.get(a);"
              "  if(!at||at.key!=='Name'||at.valueVisible!==true) continue;"
              "  out.push(String(at.value==null?'':at.value)); } }"
              "return JSON.stringify(out);")
        for val in json.loads(ex(js, timeout=180)):
            if val in keep and val not in seen:
                seen.add(val)          # this one is deliberately kept
                continue
            left += 1
    return left


def hide_wire_labels_settled(keep_one: set | None = None,
                             rounds: int = 5) -> tuple[int, int]:
    """Hide the auto-painted net names, then RE-READ and repeat until settled.

    One pass is not enough and never was: the app re-paints per-segment names
    after our writes, so a single sweep of a 101-part sheet left 152 net
    labels visible (661 -> 253 measured 2026-08-04, user-caught -- "the
    labels are showing again"). modify() reporting valueVisible:false is not
    evidence the label stayed hidden (memory
    easyeda-writes-need-readback-not-return-value); only a later read is.

    Loops while it makes progress, so a sheet that converges in one round
    costs one extra read. Returns (total_hidden, still_visible).
    """
    total = 0
    prev: int | None = None
    left = 0
    for _ in range(rounds):
        hidden, _failed = hide_wire_labels_api(keep_one)
        total += hidden
        left = count_hideable_wire_labels(keep_one)
        if left == 0:
            break
        if prev is not None and left >= prev:
            break                      # stalled -- report honestly
        prev = left
    return total, left


def enforce_dnp(dnp_ids: set[str], rounds: int = 3) -> int:
    """Make every IR part flagged `dnp` read back addIntoBom == false.

    The DNP contract (knowledge/circuit-support-rules.md): footprint stays on
    the PCB (addIntoPcb true -- fitted-but-DNP, e.g. the mid-stack CAN
    terminator), but the part must NOT reach the BOM, or assembly populates
    it. create() already passes addIntoBom=false; this settles it against the
    app's own post-redraw passes the same way designators need settling --
    the write is not evidence, only a later read is
    (memory: easyeda-writes-need-readback-not-return-value). TRAP: modify()
    clobbers supplierId unless passed back. Returns the number of parts still
    reading addIntoBom=true after settling (0 = good).
    """
    if not dnp_ids:
        return 0
    ids_js = json.dumps(sorted(dnp_ids))
    read = (
        "const want = new Set(" + ids_js + "); const out = [];"
        "const ids = await eda.sch_PrimitiveComponent.getAllPrimitiveId();"
        "for (const i of ids) {"
        "  const c = await eda.sch_PrimitiveComponent.get(i);"
        "  if (c && want.has(c.designator) && c.addIntoBom !== false)"
        "    out.push([i, c.designator]);"
        "}"
        "return JSON.stringify(out);")
    wrong: list = []
    for r in range(rounds):
        wrong = json.loads(ex(read, timeout=120))
        if not wrong:
            break
        fix = (
            "const bad = " + json.dumps([w[0] for w in wrong]) + ";"
            "for (const i of bad) {"
            "  const c = await eda.sch_PrimitiveComponent.get(i);"
            "  if (c) await eda.sch_PrimitiveComponent.modify(i,"
            "    {addIntoBom: false, supplierId: c.supplierId});"
            "}"
            "return true;")
        ex(fix, timeout=120)
        time.sleep(1.5)
    left = json.loads(ex(read, timeout=120))
    if left:
        print(f"  warn - DNP NOT holding on: "
              f"{', '.join(d for _, d in left)} -- BOM will include them")
    else:
        print(f"  dnp: {len(dnp_ids)} part(s) verified out of the BOM "
              f"({', '.join(sorted(dnp_ids))})")
    return len(left)


def finish_sheet(parts, placed, keep_one, rounds: int = 3) -> tuple[int, int]:
    """Settle the two finishing steps AGAINST EACH OTHER, not just each alone.

    They interfere in both directions, which is why settling them
    individually is not enough (measured 2026-08-04: a full run whose label
    sweep converged still ended with 412 net names painted):
      * assigning designators makes the app re-paint per-segment net names,
        undoing the label sweep that ran before it;
      * the app's annotation pass overwrites designators for some seconds
        after a redraw, which is why designators cannot simply run first.
    So alternate hide -> designators and re-READ the labels afterwards,
    repeating until a whole pass leaves nothing to do. Returns
    (total_hidden, still_visible).
    """
    total = 0
    for r in range(rounds):
        hid, _left = hide_wire_labels_settled(keep_one)
        total += hid
        assign_designators_settled(parts, placed)
        left = count_hideable_wire_labels(keep_one)   # AFTER the designators
        if left == 0:
            if r:
                print(f"  finish settled after {r + 1} pass(es)")
            return total, 0
        print(f"  finish pass {r + 1}: {left} label(s) re-painted, retrying")
    return total, count_hideable_wire_labels(keep_one)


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
    """Re-apply label thinning + designators on an already-drawn sheet.

    Multi-page IRs repair every page in manifest order (each page is its
    own canvas; finish_sheet/enforce_dnp act on the ACTIVE page only)."""
    pages = ir.get("pages")
    if pages:
        page_map = ensure_pages(pages)
        rc = 0
        for pg in pages:
            pparts = [p for p in ir["parts"]
                      if (p.get("page") or pages[0]["key"]) == pg["key"]]
            if not pparts:
                continue
            print(f"=== repair page {pg['title']} ({len(pparts)} parts) ===")
            activate_page(page_map[pg["key"]])
            sub = dict(ir)
            sub["parts"] = pparts
            sub.pop("pages", None)
            rc |= repair_finish(sub, None)
        activate_page(page_map[pages[0]["key"]])
        if base_path is not None:
            print("  note - baseline covers page 1 only (multi-page)")
        return rc

    import schsource
    import schpreview

    parts = ir["parts"]
    placed = schpreview.synth_placed(parts, schpreview.load_cache())
    wires, ports, flags, _lab = (
        build_routed_wires if ir.get("auto_route") else build_wires)(
        parts, placed, ir.get("auto_ports"), ir.get("auto_flags"))
    keep_one = ({w["net"] for w in wires}
                - {p["net"] for p in ports} - {f["net"] for f in flags}
                - {lb["net"] for lb in _lab})      # NAMED_BY_CAPTION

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
    hidden, left = finish_sheet(parts, placed, keep_one)
    print(f"  hid {hidden} wire label(s)"
          + (f", {left} STILL VISIBLE" if left else " (settled: 0 left)"))
    enforce_dnp({p["id"] for p in parts if p.get("dnp")})
    if base_path is not None:
        _save_baseline(base_path)
    return 0


def ensure_pages(pages: list[dict]) -> dict[str, str]:
    """Map plan page keys -> live schematic-page uuids, creating and renaming
    pages so the schematic matches the manifest order. Page 1 reuses the
    schematic's existing first page (the board binding points at its uuid).
    Extra live pages beyond the manifest are left alone, loudly."""
    import json as _json
    sch = ex("return JSON.stringify(await "
             "eda.dmt_Schematic.getCurrentSchematicInfo());", timeout=30)
    sch = _json.loads(sch)
    existing = sch.get("page") or []
    page_map: dict[str, str] = {}

    # MATCH BY NAME, never by position (2026-11-28, stratos2-compute). The live
    # page ORDER is not stable: after a gateway reconnect the app listed the cm5
    # page first, the positional map sent "cm5" to the POWER page's uuid, and a
    # `--pages cm5,io` run wiped the power page (the guard read had failed on the
    # same reconnect). The app also lower-cases page names, so compare folded.
    def _fold(s: str) -> str:
        return " ".join((s or "").lower().split())
    by_name: dict[str, list[str]] = {}
    for e in existing:
        by_name.setdefault(_fold(e.get("name", "")), []).append(e["uuid"])
    used: set[str] = set()
    for pg in pages:
        hits = [u for u in dict.fromkeys(by_name.get(_fold(pg["title"]), [])
                                         + by_name.get(_fold(pg["key"]), []))
                if u not in used]
        if len(hits) > 1:
            raise SystemExit(f"page '{pg['key']}': {len(hits)} live pages share its "
                             f"name -- rename one in EasyEDA and re-run")
        if hits:
            page_map[pg["key"]] = hits[0]
            used.add(hits[0])
    free = [e for e in existing if e["uuid"] not in used]
    unmatched = [pg for pg in pages if pg["key"] not in page_map]
    if page_map and unmatched and free:
        raise SystemExit(
            "pages " + ", ".join(pg["key"] for pg in unmatched) + " match no live page "
            "by name while live page(s) " + ", ".join(f"{e['uuid'][:8]} '{e.get('name')}'"
                                                     for e in free)
            + " are unclaimed. Refusing to guess by position: rename the live page(s) "
            "to the plan titles and re-run.")
    for pg in unmatched:
        if free:                 # nothing matched at all: a fresh/legacy sheet -> order
            uuid = free.pop(0)["uuid"]
        else:
            uuid = ex("return await eda.dmt_Schematic.createSchematicPage("
                      f"'{sch['uuid']}');", timeout=60)
            if not uuid:
                raise SystemExit("createSchematicPage returned nothing")
            time.sleep(1)
        page_map[pg["key"]] = uuid
    names = {e["uuid"]: e.get("name", "") for e in existing}
    for pg in pages:
        uuid = page_map[pg["key"]]
        if _fold(names.get(uuid, "")) != _fold(pg["title"]):
            ex("return await eda.dmt_Schematic.modifySchematicPageName("
               f"'{uuid}', {_json.dumps(pg['title'])});", timeout=30)
    print("  pages: " + ", ".join(f"{k}->{u[:8]}" for k, u in page_map.items()))
    if len(existing) > len(pages):
        print(f"  note - schematic has {len(existing) - len(pages)} page(s) "
              "beyond the manifest; left untouched")
    return page_map


def _page_is_ours(pg: dict, pparts: list[dict], page_map: dict[str, str],
                  ir_path, argv: list[str]) -> bool:
    """Per-page wipe guard, run on the ACTIVE page right before its wipe.

    1. CONTENT: the page about to be wiped must hold this page's parts (or
       nothing). A page whose designators mostly belong to ANOTHER plan page is
       the wrong page, whatever the uuid map says -- this alone would have
       stopped the 2026-11-28 power-page wipe (64 power parts, 0 cm5 parts).
    2. EDITS: diff the live page against ITS OWN baseline (baseline.json for the
       bound page 1, baseline-<uuid8>.json for siblings); refuse on any change.
    --force skips (2) only. A wrong page is never wiped."""
    import json as _json
    import schsync
    uuid = page_map[pg["key"]]
    live_ids = set(_json.loads(ex(
        "const c = await eda.sch_PrimitiveComponent.getAll(); const o = [];"
        " for (const x of c) { const d = x.getState_Designator && x.getState_Designator();"
        " if (d && x.getState_ComponentType && x.getState_ComponentType() === 'part') o.push(d); }"
        " return JSON.stringify(o);", timeout=60)))
    mine = {p["id"] for p in pparts}
    if live_ids:
        ours = len(live_ids & mine)
        print(f"  page check: {len(live_ids)} live part(s), {ours} belong to page '{pg['key']}'")
        if ours * 2 < len(live_ids):
            foreign = sorted(live_ids - mine)[:8]
            print(f"  REFUSING TO WIPE page {uuid[:8]}: it holds another page's parts "
                  f"({', '.join(foreign)}...). The page map is wrong; nothing was changed.")
            return False
    if "--force" in argv:
        return True
    bound = None
    try:
        bound = _json.loads((ir_path.parent / "board.json").read_text(encoding="utf-8")).get("schUuid")
    except Exception:                                  # noqa: BLE001
        pass
    base = ir_path.parent / ("baseline.json" if uuid == bound else f"baseline-{uuid[:8]}.json")
    if not base.is_file():
        if live_ids:
            print(f"  REFUSING TO WIPE page {uuid[:8]}: it has parts and no {base.name} to "
                  "diff against. Re-run with --force deliberately.")
            return False
        return True
    try:
        # PAGE content only: the PADS netlist in both snapshots is WHOLE-SHEET, so
        # once an earlier page of the same run is redrawn, every later page "changed"
        # (2026-11-29: the cm5 page refused over nets the power page had just dropped)
        b0 = {k: v for k, v in _json.loads(base.read_text(encoding="utf-8")).items() if k != "netlist"}
        l0 = {k: v for k, v in schsync.pull().items() if k != "netlist"}
        ch = schsync.diff_baseline(b0, l0)
    except Exception as exc:                           # noqa: BLE001
        print(f"  REFUSING TO WIPE page {uuid[:8]}: live read failed ({exc}).")
        return False
    if ch:
        print(f"  REFUSING TO WIPE page {uuid[:8]}: {len(ch)} change(s) since {base.name}:")
        for c in ch[:12]:
            print("    " + c)
        return False
    print(f"  page check: no edits since {base.name}")
    return True


def activate_page(uuid: str) -> None:
    """Open + settle a schematic page; verify by read-back (openDocument
    returns truthy while focus can lag -- the tab-race lesson)."""
    for _ in range(3):
        ex(f"return await eda.dmt_EditorControl.openDocument('{uuid}');",
           timeout=45)
        time.sleep(3)
        cur = ex("const i = await eda.dmt_SelectControl"
                 ".getCurrentDocumentInfo(); return i && i.uuid;", timeout=30)
        if cur == uuid:
            return
    raise SystemExit(f"could not activate page {uuid}")


def _draw_pass(ir: dict, parts: list[dict], frames: list[dict],
               argv: list[str]) -> list[dict]:
    """Place + wire + draw + markers + finish for ONE canvas (the active
    page). Exactly the classic single-sheet flow, scoped to `parts`."""
    placed = place_parts(parts, ir.get("wipe", True))
    print(f"placed {len(placed)} parts: "
          + ", ".join(f"{p['id']}->{p['des']}" for p in placed[:12])
          + ("..." if len(placed) > 12 else ""))
    auto_ports = ir.get("auto_ports") or []
    auto_flags = ir.get("auto_flags") or {}
    wires, extra_ports, flags, labels = build_routed_wires(
        parts, placed, auto_ports, auto_flags)
    print(f"auto-route mode: {len(wires)} wires (stubs + MST), "
          f"{len(extra_ports)} ports, {len(flags)} net flags, "
          f"{len(labels)} captions")
    errs = draw(wires, extra_ports, flags, labels)
    if frames:
        fr = fit_frames(frames, parts, placed, wires,
                        extra_ports, flags, labels)
        gf = group_frames(ir.get("groups") or [], fr)
        errs += draw_frames(gf, group=True)
        errs += draw_frames(fr)
        print(f"drew {len(fr)} block frames" + (f" in {len(gf)} master frames" if gf else ""))
    if errs:
        raise SystemExit(f"DRAW ERRORS: {errs}")
    marks = ([{"kind": "Port", "net": p["net"], "x": p["x"], "y": p["y"],
               "rot": p.get("rot", 0)} for p in extra_ports]
             + [{"kind": f["kind"], "net": f["net"], "x": f["x"],
                 "y": f["y"], "rot": f.get("rot", 0)} for f in flags])
    # a net already named by a caption (an on-wire name) keeps NO auto label:
    # kept, EasyEDA printed PFAIL_BUF three times (owner's screenshot,
    # 2026-11-29) -- NAMED_BY_CAPTION
    keep_one_final = ({w["net"] for w in wires} - {m["net"] for m in marks}
                      - {lb["net"] for lb in labels})
    still_missing: list = []
    if marks:
        import schsource
        if schsource.add_markers(marks, keep_one_final):
            print(f"  bulk-wrote {len(marks)} markers")
        elif not create_markers_api(marks):
            still_missing = retry_missing_markers(marks)
    _hid, _left = finish_sheet(parts, placed, keep_one_final)
    print(f"  hid {_hid} wire label(s)"
          + (f", {_left} STILL VISIBLE" if _left else " (settled: 0 left)"))
    enforce_dnp({p["id"] for p in parts if p.get("dnp")})
    if still_missing:
        # raised AFTER the page is finished: labels hidden and DNP applied,
        # so a rerun of retry_missing_markers is all that is left to do
        raise SystemExit(
            f"MARKER CREATION FAILED: {len(still_missing)} marker(s) still "
            "missing after a per-marker retry (page otherwise finished): "
            + ", ".join(f"{m['net']}@({m['x']},{m['y']})"
                        for m in still_missing[:10]))
    return placed


def _marker_key(net, x, y) -> tuple:
    return (net, round(float(x)), round(float(y)))


def _wait_bridge_idle(timeout: float = 300.0, poll: float = 5.0) -> None:
    """Block until the bridge reports no request in flight (pendingRequests
    == 0), or raise after `timeout`: a read-back taken while the app is
    still executing a timed-out call is not evidence of the final sheet."""
    import urllib.request
    t0 = time.time()
    while True:
        try:
            with urllib.request.urlopen("http://localhost:49620/health",
                                        timeout=10) as r:
                h = json.loads(r.read())
            if h.get("edaConnected") and not h.get("pendingRequests"):
                return
        except Exception:                                  # noqa: BLE001
            pass
        if time.time() - t0 > timeout:
            raise SystemExit("bridge still busy after "
                             f"{timeout:.0f}s -- not reading back markers")
        time.sleep(poll)


def retry_missing_markers(marks: list) -> list:
    """Diff the expected markers against the ACTIVE page and create only the
    missing ones, one per call. Returns those that are still missing.

    Why (stratos2-compute 2026-11-16, page 4): the batched API fallback
    reported 150/157 -- one chunk hit a bridge timeout, one GND flag was
    refused ("数据不符合规范") -- and the old code then raised SystemExit
    before labels/DNP ran. A read-back showed only 4 truly missing (the
    "timed-out" chunk had partly landed), and creating those 4 singly,
    the refused GND flag included, succeeded. A chunk's return value is
    not evidence of what is on the sheet; the sheet is.
    """
    import collections
    import schsync
    # A timed-out chunk may STILL be executing in the app (the bridge gave up,
    # the app did not -- pendingRequests stayed 1 for ~3 min on 2026-11-16).
    # Reading back before it lands would "find" missing markers that are
    # about to appear, and re-creating them duplicates them.
    _wait_bridge_idle()
    live = schsync.live_markers()
    have = {_marker_key(m["net"], m["x"], m["y"]) for m in live}
    dup = [k for k, n in collections.Counter(
        _marker_key(m["net"], m["x"], m["y"]) for m in live).items() if n > 1]
    if dup:
        print(f"  warn - {len(dup)} marker position(s) DUPLICATED on the "
              f"sheet already: {dup[:5]}")
    missing = [m for m in marks
               if _marker_key(m["net"], m["x"], m["y"]) not in have]
    print(f"  marker read-back: {len(marks) - len(missing)}/{len(marks)} "
          f"on the sheet; retrying {len(missing)} singly")
    if not missing:
        return []
    create_markers_api(missing, chunk=1)
    have = {_marker_key(m["net"], m["x"], m["y"])
            for m in schsync.live_markers()}
    return [m for m in missing
            if _marker_key(m["net"], m["x"], m["y"]) not in have]


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    ir_path = pathlib.Path(argv[1])
    ir = json.loads(ir_path.read_text())
    configure(ir)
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
    # Multi-page IRs are guarded PER PAGE inside the page loop (_page_is_ours): this
    # sheet-level guard diffs whatever page happens to be ACTIVE against page 1's
    # baseline, which is the wrong comparison on every other page.
    if ir.get("wipe", True) and "--force" not in argv and not ir.get("pages"):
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
            elif not (live.get("parts") or live.get("wires")):
                # A sheet with NOTHING on it and no baseline is a fresh document, not 135
                # deleted parts: the IR diff read the empty stratos2-comms sheet as "135 live
                # edits not in the plan" and refused the very first draw (2026-09-17). There
                # is nothing to fold in and nothing to lose.
                print("live sheet is EMPTY and there is no baseline -- first draw, nothing to guard")
                drift = 0
            else:
                print("live vs IR (no baseline yet):")
                drift = schsync.report(schsync.diff(ir, live))
        except Exception as exc:                       # noqa: BLE001
            # A read failure here is almost always the WRONG TAB (sch_* on a
            # PCB doc returns []/nulls) or a dead gateway -- both mean the run
            # would wipe blind. Fail fast; --force is the deliberate override.
            try:
                info = json.loads(ex(
                    "const i = await eda.dmt_SelectControl"
                    ".getCurrentDocumentInfo();"
                    " return JSON.stringify({t:i&&i.documentType});"))
                if info.get("t") != 1:
                    print(f"  ERROR: active document is type {info.get('t')}"
                          " (not a schematic) -- activate the sheet and"
                          " re-run. Refusing to draw without the"
                          " co-editing guard.")
                    return 1
            except Exception:                          # noqa: BLE001
                pass
            # REFUSE, never proceed blind (2026-11-28): this used to print a warning
            # and wipe anyway. The read failed because the EDA window had just
            # reconnected -- the same event that scrambled the page order -- and
            # the run went on to wipe the wrong page. --force is the override.
            print(f"  ERROR: could not read the live sheet back ({exc}).\n"
                  "  Refusing to wipe without the co-editing guard: check the bridge "
                  "(edacheck.py) and re-run, or pass --force deliberately.")
            return 1
        if drift:
            print(f"\nREFUSING TO WIPE: {drift} live edit(s) are not in the "
                  "plan.\n  Fold them in first (schematic-generation skill, "
                  "'Co-editing the sheet'),\n  or re-run with --force to "
                  "overwrite them deliberately.")
            return 1

    pages = ir.get("pages")
    if pages:
        # MULTI-PAGE: each page is an independent canvas drawn by the same
        # single-sheet flow, scoped to its parts/frames. Requires auto_route
        # (routed/fast modes carry explicit coordinates that assume one
        # canvas). Baseline/watcher stay bound to page 1 -- printed below.
        if not ir.get("auto_route"):
            print("multi-page IRs require auto_route mode")
            return 1
        page_map = ensure_pages(pages)
        placed = []
        # --pages a,b: redraw ONLY those pages (the wipe is page-scoped: it clears
        # the ACTIVE document). The other pages are left exactly as they are, so a
        # change confined to one page (stratos2-compute 2026-11-17: the J10/J11
        # pad remap, 91 nets, all on the cm5 page) costs one page, not four.
        only = None
        if "--pages" in argv:
            only = set(argv[argv.index("--pages") + 1].split(","))
            unknown = only - {pg["key"] for pg in pages}
            if unknown:
                print(f"--pages: unknown page key(s) {sorted(unknown)}")
                return 1
        for pg in pages:
            if only is not None and pg["key"] not in only:
                continue
            pparts = [p for p in parts
                      if (p.get("page") or pages[0]["key"]) == pg["key"]]
            if not pparts:
                continue
            print(f"\n=== page {pg['title']} ({len(pparts)} parts) ===")
            activate_page(page_map[pg["key"]])
            if ir.get("wipe", True) and not _page_is_ours(pg, pparts, page_map, ir_path, argv):
                return 1
            pframes = [f for f in (ir.get("frames") or [])
                       if f.get("page") == pg["key"]]
            placed += _draw_pass(ir, pparts, pframes, argv)
        activate_page(page_map[pages[0]["key"]])
        print("\n  note - baseline.json/schwatch remain bound to page 1; "
              "the co-editing guard does not yet see hand edits on other "
              "pages")
        if only is not None:
            # expected_netlist() maps ids through THIS run's placements only, so
            # it cannot describe the pages we did not draw. Verify the whole sheet
            # against the board's full expected.json instead (designator = id).
            exp_path = ir_path.parent / "expected.json"
            print(f"\n--pages run: verifying the WHOLE sheet against {exp_path.name}")
            try:
                live = schlint.live_netlist()
            except Exception as e:                   # noqa: BLE001
                print(f"VERIFY SKIPPED - netlist export unavailable: {e}")
                print(f"    python .claude/scripts/schlint.py {exp_path}  (retry)")
                return 0
            problems = schlint.integrity(live) + schlint.diff(
                json.loads(exp_path.read_text(encoding="utf-8")), live)
            if problems:
                print(f"VERIFY FAIL ({len(problems)}):")
                for p in problems[:60]:
                    print("  -", p)
                return 1
            print("VERIFY PASS -- whole live netlist matches expected.json.")
            print("  re-baseline EVERY redrawn page AND page 1 (baseline.json was "
                  "overwritten by the last page drawn)")
            return 0
        return _verify_netlist(ir, parts, placed, ir_path)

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
        gf = group_frames(ir.get("groups") or [], frames)
        # frames/titles are COSMETIC (no connectivity): a refused one is reported,
        # never allowed to abort the run before markers and designators -- which
        # left a 209-part sheet wired but with no net symbols (2026-09-30)
        ferrs = draw_frames(gf, group=True) + draw_frames(frames)
        print(f"drew {len(frames)} block frames" + (f" in {len(gf)} master frames" if gf else ""))
        if ferrs:
            print(f"  warn - {len(ferrs)} frame/title primitive(s) refused (cosmetic, "
                  f"continuing): {ferrs}")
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
                      - {m["net"] for m in marks}
                      - {lb["net"] for lb in labels})   # NAMED_BY_CAPTION
    if marks:
        import schsource
        keep_one = keep_one_final
        if schsource.add_markers(marks, keep_one):
            print(f"  bulk-wrote {len(marks)} markers "
                  f"({len(all_ports)} ports + {len(flags)} flags)")
        else:
            # The document-source route can enter a refusing state that still
            # returns True while dropping every appended record (N600,
            # 2026-08-05 -- add_markers now catches that by read-back). The
            # incremental API is unaffected, so fall back to it rather than
            # abort a draw that is otherwise complete. Cost is MEASURED, not
            # assumed: 120 markers took 221 s (~1.9 s each, flat) on a fully
            # wired 47-part sheet, where the old note predicted ~148 s EACH.
            print("  bulk marker write did not persist -- "
                  "falling back to the incremental API")
            if not create_markers_api(marks):
                print("MARKER CREATION FAILED (both source write and API)")
                return 1

    # designators AFTER the source write (see note above), and re-resolved
    # by POSITION: the write reloads the document, so the primitiveIds from
    # place_parts no longer address the same components.
    # Hide the app's auto-painted per-segment net names over the API.
    # schsource's bulk write already tried during add_markers, but the app
    # re-paints them afterwards and a second source write is unreliable
    # (refusing state / clobbers designators) -- the attribute API is not.
    # NOTE: finish_sheet does the designators too -- they must alternate.

    # Designators and label-hiding UNDO EACH OTHER, so they are settled
    # against each other rather than merely ordered (see finish_sheet).
    _hid, _left = finish_sheet(parts, placed, keep_one_final)
    print(f"  hid {_hid} wire label(s)"
          + (f", {_left} STILL VISIBLE" if _left else " (settled: 0 left)"))
    enforce_dnp({p["id"] for p in parts if p.get("dnp")})
    _save_baseline(base_path)

    ex("return await eda.dmt_EditorControl.zoomToAllPrimitives();", timeout=15)

    return _verify_netlist(ir, parts, placed, ir_path)


def _verify_netlist(ir, parts, placed, ir_path) -> int:
    """Whole-schematic netlist verification (PADS export covers every page)."""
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
