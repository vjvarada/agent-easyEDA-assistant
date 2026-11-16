#!/usr/bin/env python3
"""schlint.py -- schematic netlist verifier for the live EasyEDA Pro sheet.

Tier-1 netlist integrity + IR diff, the correctness gate of the auto-design
pipeline (knowledge/auto-design-philosophy.md Part 3, step 1).

Why a dedicated tool: `eda.sch_Netlist.getNetlist()` HANGS the bridge's 30 s
/execute cap, and the "EasyEDA" netlist format carries no nets array. The fast,
authoritative connectivity oracle is `getNetlistFile(undefined, "PADS")` -- it
returns in <1 s as a greppable `*SIGNAL* <net> / DES.PIN ...` list.
(memory: easyeda-getnetlist-hangs-use-padsfile.)

Usage:
    python .claude/scripts/schlint.py                 # print live netlist
    python .claude/scripts/schlint.py expected.json    # diff live vs expected
    python .claude/scripts/schlint.py --raw            # dump raw PADS text
    python .claude/scripts/schlint.py --geom           # + tier-2 geometry lint
    python .claude/scripts/schlint.py --geom --strict  # geometry warns fail too
    python .claude/scripts/schlint.py --geom --generated  # generated-sheet
                       # gate: 4-way junctions become ERRORS (SOP rule)

expected.json is {"<NET>": ["U1.8", "R1.1", ...], ...} using REAL designators
and pin numbers (schgen.py resolves and emits this automatically).

Exit code is non-zero on any diff mismatch or integrity error, so this is safe
to gate a generation run.
"""
from __future__ import annotations

import collections
import json
import sys
import pathlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from edabridge import ex, out  # noqa: E402

# Pull the PADS netlist bytes and hand back the text. PADS (or Protel2) is the
# only fast format that explicitly encodes nets; keep this the one code path.
_PADS_JS = (
    "const f = await eda.sch_ManufactureData.getNetlistFile(undefined, 'PADS');"
    "if (!f) return null;"
    "return await f.text();"
)


def raw_pads(timeout: int = 90) -> str:
    txt = ex(_PADS_JS, timeout=timeout)
    if not txt:
        raise SystemExit("getNetlistFile('PADS') returned null -- is a "
                         "schematic the active document?")
    return txt


def parse_pads(txt: str) -> dict[str, list[str]]:
    """PADS ASCII -> {net_name: [DES.PIN, ...]} in file order."""
    nets: dict[str, list[str]] = {}
    cur: str | None = None
    in_nets = False
    for line in txt.splitlines():
        s = line.strip()
        if s == "*NET*":
            in_nets = True
            continue
        if not in_nets:
            continue
        if s.startswith("*SIGNAL*"):
            cur = s.split(None, 1)[1].strip() if len(s.split()) > 1 else ""
            nets.setdefault(cur, [])
            continue
        if s.startswith("*END*") or s.startswith("*"):
            cur = None
            continue
        if cur is not None and s:
            nets[cur].extend(s.split())
    return nets


def live_netlist(timeout: int = 90) -> dict[str, list[str]]:
    return parse_pads(raw_pads(timeout=timeout))


def integrity(nets: dict[str, list[str]]) -> list[str]:
    """Tier-1 hard-fail checks that need no IR."""
    errs: list[str] = []
    seen: dict[str, str] = {}
    for net, nodes in nets.items():
        if len(nodes) < 2:
            errs.append(f"net {net!r} has <2 nodes: {nodes}")
        for n in nodes:
            if n in seen and seen[n] != net:
                errs.append(f"node {n} on two nets: {seen[n]} and {net}")
            seen[n] = net
    return errs


def name_lint(nets: dict[str, list[str]]) -> tuple[list[str], list[str]]:
    """Net-name checks per sop-schematic-style.md §3/§8: near-duplicate names
    are the silent-net-split class that reaches fab. Errors are collisions no
    intentional design produces; warnings need a human eye (CAN_P/CAN_N-style
    legitimate pairs are NOT flagged -- no generic edit-distance check)."""
    errs: list[str] = []
    warns: list[str] = []
    names = list(nets)
    by_fold: dict[str, list[str]] = {}
    for n in names:
        by_fold.setdefault(n.strip().upper(), []).append(n)
    for fold, group in by_fold.items():
        if len(group) > 1:
            errs.append(f"net names differ only by case/whitespace: {group}"
                        f" -- these are SEPARATE nets (silent split)")
    # '+3V3' vs '3V3': same rail spelled two ways
    by_rail: dict[str, list[str]] = {}
    for n in names:
        by_rail.setdefault(n.strip().upper().lstrip("+"), []).append(n)
    for rail, group in by_rail.items():
        if len(group) > 1 and rail not in ("",):
            warns.append(f"probable same-rail split spellings: {group}")
    for n in names:
        if " " in n:
            warns.append(f"net {n!r} contains a space")
        if n != n.upper() and not n.startswith("$"):
            warns.append(f"net {n!r} is not UPPER_SNAKE (repo convention)")
    return errs, warns


# ------------------------------------------------------ tier 2: geometry --

GRID = 5           # sheet snap grid; off-grid endpoints cause phantom opens
MIN_STUB = 10      # 100 mil: minimum straight run out of a pin before a bend

# One round-trip: all wires (getAllPrimitiveId + batched get -- getAll is
# flaky on sch_*, memory: easyeda-schematic-api-focus) and per-component
# bbox + pin coords for wire-through-symbol checks.
_GEOM_JS = (
    "const wids = await eda.sch_PrimitiveWire.getAllPrimitiveId() || [];"
    "const wires = [];"
    "for (let i = 0; i < wids.length; i += 200) {"
    "  const chunk = await eda.sch_PrimitiveWire.get(wids.slice(i, i + 200));"
    "  for (const w of (chunk || [])) if (w) wires.push({net: w.net || '', line: w.line});"
    "}"
    "const cids = await eda.sch_PrimitiveComponent.getAllPrimitiveId() || [];"
    "const comps = [];"
    "for (const id of cids) {"
    "  try {"
    "    const c = await eda.sch_PrimitiveComponent.get(id);"
    "    const bb = await eda.sch_Primitive.getPrimitivesBBox([id]);"
    "    const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id);"
    "    comps.push({des: (c && c.designator) || id,"
    "                bb: bb ? [bb.minX, bb.minY, bb.maxX, bb.maxY] : null,"
    "                pins: (pins || []).map(p => [p.x, p.y])});"
    "  } catch (e) {}"
    "}"
    "return JSON.stringify({wires: wires, comps: comps});"
)


def _segments(line) -> list[tuple[float, float, float, float]]:
    """Stored wire `line` -> segment list.

    The STORED format is NOT a polyline: the editor merges all same-net
    wires into one primitive whose flat `line` is a list of independent
    2-point segments (groups of 4 numbers) -- verified live on a wire that
    came back as 6 merged segments / 24 numbers. Parsing it as a connected
    polyline invents phantom diagonal segments between unrelated wires.
    Nested [[x,y],...] point lists (if ever returned) stay polylines.
    """
    if not line:
        return []
    if isinstance(line[0], (list, tuple)):
        if all(len(p) == 2 for p in line):
            pts = [tuple(p) for p in line]
            return [(a[0], a[1], b[0], b[1]) for a, b in zip(pts, pts[1:])]
        segs: list[tuple[float, float, float, float]] = []
        for sub in line:
            segs += _segments(list(sub))
        return segs
    return [(line[i], line[i + 1], line[i + 2], line[i + 3])
            for i in range(0, len(line) - 3, 4)]


def geometry(doc: dict, generated: bool = False) -> tuple[list[str], list[str]]:
    """Tier-2 lint over {wires, comps}. Returns (errors, warnings)."""
    errs: list[str] = []
    warns: list[str] = []
    ends: dict[tuple[float, float], int] = {}
    pin_pts = {(round(x, 1), round(y, 1))
               for c in doc["comps"] for x, y in c["pins"]}

    # (net, endpoint, axis) -> how many segments touch, to recognize when a
    # short fragment merely continues a straight run (the editor splits
    # merged wires at junction points -- such fragments are not bends)
    touch: dict[tuple, int] = {}
    for w in doc["wires"]:
        for x1, y1, x2, y2 in _segments(w["line"]):
            axis = "h" if y1 == y2 else "v" if x1 == x2 else "d"
            for x, y in ((x1, y1), (x2, y2)):
                k = (w["net"], (round(x, 1), round(y, 1)), axis)
                touch[k] = touch.get(k, 0) + 1

    for w in doc["wires"]:
        segs = _segments(w["line"])
        tag = f"wire ({w['net'] or 'unnamed'})"
        for x1, y1, x2, y2 in segs:
            if (x1, y1) == (x2, y2):
                errs.append(f"{tag}: zero-length segment at ({x1},{y1})")
            elif x1 != x2 and y1 != y2:
                errs.append(f"{tag}: diagonal segment ({x1},{y1})->({x2},{y2})")
            length = abs(x2 - x1) + abs(y2 - y1)
            axis = "h" if y1 == y2 else "v" if x1 == x2 else "d"
            for x, y in ((x1, y1), (x2, y2)):
                if x % GRID or y % GRID:
                    warns.append(f"{tag}: off-grid endpoint ({x},{y})")
                key = (round(x, 1), round(y, 1))
                ends[key] = ends.get(key, 0) + 1
                # a short run that BENDS right at a pin invites the
                # drag-short hazard; a collinear continuation does not
                if key in pin_pts and 0 < length < MIN_STUB:
                    other = (round(x2, 1), round(y2, 1)) if (x, y) == (x1, y1) \
                        else (round(x1, 1), round(y1, 1))
                    straight_on = touch.get((w["net"], other, axis), 0) >= 2
                    if not straight_on:
                        warns.append(f"{tag}: segment at pin {key} only "
                                     f"{length} units (< {MIN_STUB})")

    for pt, n in sorted(ends.items()):
        if n >= 4:
            # sop-schematic-style.md §6: on GENERATED sheets this is an
            # error (the generator controls geometry); hand-drawn sheets warn
            msg = (f"{n} wire ends meet at {pt} -- split the 4-way "
                   f"junction into two offset T-junctions")
            (errs if generated else warns).append(msg)

    for c in doc["comps"]:
        if not c["bb"]:
            continue
        x0, y0, x1, y1 = c["bb"]
        own = {(round(x, 1), round(y, 1)) for x, y in c["pins"]}
        for w in doc["wires"]:
            for sx1, sy1, sx2, sy2 in _segments(w["line"]):
                a = (round(sx1, 1), round(sy1, 1))
                b = (round(sx2, 1), round(sy2, 1))
                if a in own or b in own:
                    continue  # this component's own pin stub
                # strict interior crossing (touching the edge is fine)
                lo_x, hi_x = sorted((sx1, sx2))
                lo_y, hi_y = sorted((sy1, sy2))
                if lo_x < x1 and hi_x > x0 and lo_y < y1 and hi_y > y0:
                    warns.append(f"wire ({w['net'] or 'unnamed'}) crosses "
                                 f"symbol bbox of {c['des']}")
    return errs, warns


def live_geometry(timeout: int = 90) -> dict:
    return json.loads(ex(_GEOM_JS, timeout=timeout))


def diff(expected: dict[str, list[str]],
         actual: dict[str, list[str]]) -> list[str]:
    """Report per-net mismatches between expected and live netlists."""
    errs: list[str] = []
    exp = {k: set(v) for k, v in expected.items()}
    act = {k: set(v) for k, v in actual.items()}
    # The live side comes from the PADS export, and PADS UPPERCASES net names:
    # CM5 names like nRPIBOOT / LED_nACT came back as NRPIBOOT / LED_NACT and
    # failed 8 of 172 nets with identical pins (stratos2-compute 2026-11-16).
    # Fold case only where it is unambiguous -- never when two expected nets
    # differ only by case (that would be a real merge) -- and still compare
    # membership exactly.
    upper = collections.Counter(k.upper() for k in exp)
    for net in list(exp):
        if net not in act and upper[net.upper()] == 1:
            alias = [k for k in act if k.upper() == net.upper() and k not in exp]
            if len(alias) == 1:
                act[net] = act.pop(alias[0])
    for net, want in exp.items():
        got = act.get(net)
        if got is None:
            errs.append(f"MISSING net {net!r} (expected {sorted(want)})")
            continue
        miss = want - got
        extra = got - want
        if miss:
            errs.append(f"net {net!r} missing nodes: {sorted(miss)}")
        if extra:
            errs.append(f"net {net!r} unexpected nodes: {sorted(extra)}")
    for net in act:
        if net not in exp:
            errs.append(f"unexpected net {net!r}: {sorted(act[net])}")
    return errs


def main(argv: list[str]) -> int:
    if "--raw" in argv:
        print(raw_pads())
        return 0
    nets = live_netlist()
    expected_path = next((a for a in argv[1:] if not a.startswith("-")), None)

    print(f"live netlist: {len(nets)} nets, "
          f"{sum(len(v) for v in nets.values())} nodes")
    for net, nodes in nets.items():
        print(f"  {net:10} {' '.join(nodes)}")

    errs = integrity(nets)
    n_errs, warns = name_lint(nets)
    errs += n_errs
    if expected_path:
        expected = json.loads(pathlib.Path(expected_path).read_text())
        errs += diff(expected, nets)

    if "--geom" in argv:
        g_errs, g_warns = geometry(live_geometry(),
                                   generated="--generated" in argv)
        errs += g_errs
        warns += g_warns
        if "--strict" in argv:
            errs += warns
            warns = []

    print()
    for w in warns:
        print("  warn -", w)
    if errs:
        print(f"FAIL ({len(errs)} issue(s)):")
        for e in errs:
            print("  -", e)
        return 1
    print("PASS" + (" (vs expected)" if expected_path else " (integrity)")
          + (" + geometry" if "--geom" in argv else "")
          + (f", {len(warns)} warning(s)" if warns else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
