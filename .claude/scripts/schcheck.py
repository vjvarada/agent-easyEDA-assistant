#!/usr/bin/env python3
"""schcheck.py -- regression test for the schematic wiring solver.

Run after ANY edit to schgen.py / schlayout.py / schpreview.py. Fully
offline (uses the symbol-metrics cache + synth_placed), so it is seconds,
not a live draw.

Asserts, for every board IR it can find:
  1. the geometric CONNECTIVITY invariant -- zero wire merges. A merge is a
     real short: an endpoint landing on another net's wire, or a collinear
     overlap (verified live 2026-08-02, memory easyeda-wire-touch-semantics).
     Perpendicular crossings are legal and NOT counted.
  2. no marker glyph (port/flag/caption) sitting on a foreign net's wire --
     it reads as connected even though it is not.
  3. no marker/label overlapping a part body or another marker.
  4. every power/ground net pin carries a real SYMBOL, never a text caption
     (standing user rule: "ensure that you have ground symbols where needed").
  5. the netlist the drawing implies still equals the IR's nets.
  6. EVERY net carries exactly one visible name (port/flag/caption). EasyEDA
     auto-paints the name on every segment of any net with no marker, so an
     unnamed net is the stacked-text clutter the user kept catching. There is
     no "self-evident net" exemption -- if a net cannot be named, the LAYOUT
     is wrong, not the rule.
  7. any in-block interconnect the solver chose to WIRE is a straight run or
     a proper tee -- never an elbow snaking across the block (user rule:
     "create an internal interconnect only if it can be added without
     cluttering the chart; otherwise keep components separate with net
     ports"). Both 6 and 7 were verified to FIRE by disabling the rule they
     guard; a gate that never fails is decoration.

Usage:
    python .claude/scripts/schcheck.py                 # every boards/*/ir.json
    python .claude/scripts/schcheck.py path/to/ir.json
"""
from __future__ import annotations

import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import schgen                                          # noqa: E402
import schpreview                                      # noqa: E402

REPO = HERE.parent.parent

# Bound at IMPORT so the guard cannot be silently disabled by the very change
# it exists to catch: schcheck looked this up on schgen at call time, so
# relaxing the solver's rule also relaxed the checker and the test passed
# vacuously (caught while verifying the guard actually fires, 2026-08-02).
_CLEAN = schgen._wire_group_ok


def _boxes(ports, flags, labels):
    out = [("port", p["net"], schgen.marker_box(p, "port")) for p in ports]
    out += [("flag", f["net"], schgen.marker_box(f, "flag")) for f in flags]
    out += [("caption", lb["net"], schgen.marker_box(lb, "text"))
            for lb in labels]
    return out


def _mirror_guard(parts, cache) -> list[str]:
    """8. a MIRRORED part's predicted pins must differ from the unmirrored
    ones. `mirror` is an x-negation applied before rotation, and until
    2026-08-05 nothing outside schgen read the flag -- so every mirrored part
    was routed against coordinates the app never used (Q9: 40 units out,
    PGATE drawn through its body). Nothing caught it, because connectivity is
    name-driven and the netlist verified anyway. This asserts the geometry
    layer still SEES the flag, which is the part that silently rotted."""
    fail = []
    for p in parts:
        if not p.get("mirror"):
            continue
        flat = {**p}
        flat.pop("mirror")
        sa = schpreview.synth_placed([p], cache)[0]
        sb = schpreview.synth_placed([flat], cache)[0]
        a, b = sa["pins"], sb["pins"]
        # compare BOTH axes: at rot 90/270 the rotation swaps them, so the
        # mirror shows up in y and an x-only test reports a false positive
        # A part whose pins ALL sit on the mirror axis (local x = 0: a test
        # pad's one pin, TP_RST 2026-11-29) cannot show the flag in its pins;
        # for it, and only it, the BODY must move. Everyone else keeps the
        # pin test -- pins and body are computed on separate paths, so a body
        # that moved says nothing about pins that ignored the flag (Q9).
        on_axis = all(abs(v[0]) < 1e-6
                      for v in (cache[p["lcsc"]].get("pins") or {}).values())
        if on_axis:
            seen = sa.get("body") != sb.get("body")
        else:
            seen = not all(abs(a[k][0] - b[k][0]) < 1e-6
                           and abs(a[k][1] - b[k][1]) < 1e-6 for k in a)
        if not seen:
            fail.append(f"MIRROR-IGNORED: {p['id']} is mirrored but its "
                        f"predicted pins equal the unmirrored ones")
    return fail


def _plan_flags_survive(ir_path: pathlib.Path, ir: dict) -> list[str]:
    """Every per-part flag the plan declares must reach the IR.

    `plan.json` accepts `dnp` on a part. Nothing in schlayout/schgen reads it, so a
    part the author marked do-not-populate is generated as an ordinary BOM
    component and silently fabricated. Found on stratos2-avionics 2026-08-07: the
    CAN split terminator (R_T1/R_T2/C_T) is `dnp` in the plan and absent from the
    IR, which would put a third 120 Ohm terminator on a mid-stack bus.

    A flag no tool reads is worse than no flag, because it reads as handled. This
    fires until the flag is either implemented end-to-end or removed from the plan.
    """
    plan_path = ir_path.parent / "plan.json"
    if not plan_path.exists():
        return []
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []

    FLAGS = ("dnp",)
    declared: dict[str, list[str]] = {}
    for block in plan.get("blocks", []):
        for part in block.get("parts", []):
            for flag in FLAGS:
                if part.get(flag):
                    declared.setdefault(flag, []).append(part.get("id", "?"))
    if not declared:
        return []

    # an IR compiled with `schlayout --designators` carries the plan id as `plan_id` and the
    # ref as `id`; the plan's flags are keyed by plan id, so index both
    by_id = {p.get("id"): p for p in ir.get("parts", [])}
    by_id.update({p["plan_id"]: p for p in ir.get("parts", []) if p.get("plan_id")})
    out = []
    for flag, ids in declared.items():
        lost = [i for i in ids if not by_id.get(i, {}).get(flag)]
        if lost:
            out.append(f"PLAN FLAG DROPPED: '{flag}' set on {len(lost)} part(s) in "
                       f"plan.json but absent from ir.json: {', '.join(sorted(lost))}"
                       f" - the generator will treat them as ordinary BOM parts")
    return out


def check(ir_path: pathlib.Path) -> list[str]:
    ir = json.loads(ir_path.read_text(encoding="utf-8"))
    schgen.configure(ir)
    cache = schpreview.load_cache()
    parts = ir["parts"]
    placed = schpreview.synth_placed(parts, cache)
    build = (schgen.build_routed_wires if ir.get("auto_route")
             else schgen.build_wires)
    fail: list[str] = _mirror_guard(parts, cache)
    fail += _plan_flags_survive(ir_path, ir)

    # Multi-page IRs restart every page at the sheet origin, so wires and
    # markers are built and geometry-checked PER PAGE (identical coordinates
    # on different pages are different places); netlist-level checks below
    # run on the whole-schematic aggregates.
    page_keys = [pg["key"] for pg in ir.get("pages") or []] or [None]
    wires, ports, flags, labels = [], [], [], []
    for key in page_keys:
        gparts = [p for p in parts
                  if (p.get("page") or page_keys[0]) == key]
        if not gparts:
            continue
        gids = {p["id"] for p in gparts}
        gplaced = [q for q in placed if q["id"] in gids]
        w, po, fl, lb = build(gparts, gplaced,
                              ir.get("auto_ports"), ir.get("auto_flags"))
        tag = f"[{key}] " if key else ""

        # 1. shorts
        for msg, _x, _y in schgen.wire_merge_lint(w):
            fail.append(f"SHORT: {tag}{msg}")

        # 2/3. markers vs wires, bodies, each other
        boxes = _boxes(po, fl, lb)
        segs = [(x["net"], s) for x in w for s in schgen._segs_of(x["line"])]
        bodies = {p["id"]: schpreview.body_corners(p, cache) for p in gparts}
        bodies = {k: (min(x for x, _ in v), min(y for _, y in v),
                      max(x for x, _ in v), max(y for _, y in v))
                  for k, v in bodies.items()}
        for kind, net, box in boxes:
            for wnet, s in segs:
                if wnet != net and schgen._box_hit(box, schgen._fat_seg(s, 0.5)):
                    fail.append(f"MARKER-ON-WIRE: {tag}{kind} {net} covers {wnet}")
                    break
            for pid, bb in bodies.items():
                if schgen._box_hit(box, bb):
                    fail.append(f"MARKER-ON-BODY: {tag}{kind} {net} overlaps {pid}")
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                if not schgen._box_hit(boxes[i][2], boxes[j][2]):
                    continue
                # SAME-net overlaps count too. This used to skip them, so two
                # VBAT_F flags drawn on top of each other -- unreadable, and
                # the exact defect a reader sees first -- passed every gate.
                same = boxes[i][1] == boxes[j][1]
                fail.append(
                    f"MARKER-{'DOUBLE-NAMED' if same else 'CLASH'}: {tag}"
                    f"{boxes[i][0]} {boxes[i][1]} / {boxes[j][0]} {boxes[j][1]}")

        # 3b. NO wire through ANY body -- same-net parts included: the only
        # excused contact is a segment that terminates ON that part's own
        # pin (it is arriving, not crossing). User-caught 2026-08-19: the
        # SD_DAT2 run wrapped through J2's whole body while the old
        # foreign-net-only check called the page clean.
        pinpts = {q["id"]: {tuple(c[:2]) for c in q["pins"].values()}
                  for q in gplaced}
        for x in w:
            for s in schgen._segs_of(x["line"]):
                ends = {(s[0], s[1]), (s[2], s[3])}
                for pid, bb in bodies.items():
                    if not schgen._box_hit(bb, schgen._fat_seg(s, 0.5)):
                        continue
                    if ends & pinpts.get(pid, set()):
                        continue
                    fail.append(f"WIRE-THROUGH-BODY: {tag}{x['net']} "
                                f"crosses {pid}")
                    break
        wires += w
        ports += po
        flags += fl
        labels += lb

    # 4. rails must be symbols
    flag_nets = set(ir.get("auto_flags") or {})
    for lb in labels:
        if lb["net"] in flag_nets:
            fail.append(f"RAIL-AS-TEXT: {lb['net']} captioned, not a symbol")

    # 5. netlist preserved
    want: dict = {}
    for p in parts:
        for pin, net in (p.get("nets") or {}).items():
            want.setdefault(net, set()).add(f"{p['id']}.{pin}")
    got: dict = {}
    for w in wires:
        got.setdefault(w["net"], set())
    for m in list(ports) + list(flags) + list(labels):
        got.setdefault(m["net"], set())
    for net in want:
        if net not in got:
            fail.append(f"NET-LOST: {net} has no drawn primitive")

    # 6. EVERY net carries exactly one visible name (user-caught twice:
    # EasyEDA auto-paints the name on every segment of any net with no
    # marker, which is the stacked-text clutter). No fallback case is
    # allowed -- if a net cannot be named, the LAYOUT is wrong, not the rule.
    named = ({p["net"] for p in ports} | {f["net"] for f in flags}
             | {lb["net"] for lb in labels})
    for net in sorted(set(want) - named):
        fail.append(f"UNNAMED-NET: {net} has no port/flag/caption -- EasyEDA "
                    f"will paint its name on every segment")

    # 7. an in-block interconnect must be one the wiring rule allows: a group
    # containing a two-pin part may be wired freely (best effort); a group of
    # only multi-pin devices must still be a straight run or a proper tee.
    # Mirrors schgen._wire_group_ok exactly -- bound at import above.
    blk = {p["id"]: p.get("block") for p in parts}
    npins = {q["id"]: len(q.get("pins") or {}) for q in placed}
    pins_by = {}
    for p in parts:
        pl = next((q for q in placed if q["id"] == p["id"]), None)
        if not pl:
            continue
        for pin, net in (p.get("nets") or {}).items():
            c = pl["pins"].get(str(pin))
            if c:
                pins_by.setdefault((net, blk[p["id"]]), []).append(
                    (c[0], c[1], p["id"]))
    # a GROUPED (wired-together) net is exactly one that carries a junction
    # SPUR port -- spur ports have no "pid"; stub-end ports always do
    wired = {p["net"] for p in ports if not p.get("pid")}
    spurs: dict = {}
    for p in ports:
        if not p.get("pid"):
            spurs.setdefault(p["net"], []).append((p["x"], p["y"]))
    for key, ps in pins_by.items():
        if len(ps) < 2 or key[0] not in wired or key[0] in flag_nets:
            continue
        # The solver wires per CLUSTER (schgen._span_clusters, 2026-11-29): a net
        # whose pins in a block sit farther apart than GROUP_SPAN_SMALL is wired
        # cluster by cluster, one name each. Judge each cluster that actually
        # carries a spur (= was wired), not the whole net, or every split net
        # reads as "wired but neither a run nor a tee".
        clusters = ([ps] if len(ps) < 3 else
                    schgen._span_clusters(ps, schgen.GROUP_SPAN_SMALL))
        for c in clusters:
            if len(c) < 2:
                continue
            if len(clusters) > 1:
                x0 = min(p[0] for p in c) - 120
                x1 = max(p[0] for p in c) + 120
                y0 = min(p[1] for p in c) - 120
                y1 = max(p[1] for p in c) + 120
                if not any(x0 <= sx <= x1 and y0 <= sy <= y1
                           for sx, sy in spurs.get(key[0], [])):
                    continue                     # this cluster took ports
            # the fallback (schgen.build_routed_wires) may WIRE a link the 57 mm rule
            # labelled when its label has no clean spot -- but never beyond the old
            # rule's limit, which is therefore this check's hard boundary
            if not (_CLEAN(c, npins) or schgen._wire_group_ok_legacy(c, npins)):
                fail.append(f"MESSY-INTERCONNECT: {key[0]} in {key[1]} is "
                            f"wired but no two-pin part joins it and it is "
                            f"neither a straight run nor a tee")
                break
    return fail


def main(argv: list[str]) -> int:
    import os
    # The symbol cache is chosen by AGENT_CACHE_DIR at import time, and a KiCad board's IR
    # was compiled against the KiCad metrics (different pin geometry from EasyEDA's). So one
    # run checks one family: plain `schcheck.py` = EasyEDA boards, `kicadrun ... schcheck.py`
    # (cache-kicad) = KiCad boards. Mixing them raised a false KeyError/short on 2026-09-10.
    kicad_mode = "cache-kicad" in os.environ.get("AGENT_CACHE_DIR", "")
    if len(argv) > 1:
        irs = [pathlib.Path(a) for a in argv[1:]]
    else:
        irs = sorted((REPO / "boards").glob("*/ir.json"))

        def is_kicad(ir: pathlib.Path) -> bool:
            b = ir.parent
            return (b / f"{b.name}.kicad_sch").exists() or (b / f"{b.name}.sheetmeta.json").exists()

        irs = [p for p in irs if is_kicad(p) == kicad_mode]
        print(f"checking {'KiCad' if kicad_mode else 'EasyEDA'} boards ({len(irs)})")
    if not irs:
        print("no ir.json found")
        return 2
    bad = 0
    for ir_path in irs:
        try:
            fails = check(ir_path)
            if kicad_mode:
                # In KiCad a local label per stub IS the representation (connectivity by name,
                # contract E1); EasyEDA's one-visible-name rule exists because the app paints
                # an unnamed net's name on every segment. Not a defect on a KiCad sheet.
                fails = [f for f in fails if not f.startswith("MARKER-DOUBLE-NAMED")]
        except Exception as exc:                       # noqa: BLE001
            print(f"FAIL {ir_path.parent.name}: {type(exc).__name__}: {exc}")
            bad += 1
            continue
        name = ir_path.parent.name
        if fails:
            bad += 1
            print(f"FAIL {name}: {len(fails)} issue(s)")
            for f in fails[:25]:
                print("   -", f)
        else:
            print(f"ok   {name}")
    print("SOLVER REGRESSION:", "PASS" if not bad else f"FAIL ({bad})")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
