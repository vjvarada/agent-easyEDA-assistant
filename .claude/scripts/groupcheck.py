#!/usr/bin/env python3
"""groupcheck.py -- are the declared matched-set placements still matched?

THE GAP THIS EXISTS FOR. `boards/<b>/netclasses.json` has carried a
`placement_groups` block since 2026-08-23, written after a per-part optimiser
split the two halves of the USB pair's series resistors 7.6 mm apart. It
declares, per group, which parts MUST be placed as one rigid body and why.

Exactly one thing reads it: pcbopt.py, as a SOLVER INPUT -- it holds the
members together while it optimises. Nothing checks the result. So the
constraint binds one tool and is invisible to every gate, which means any
other mover (pcbfloor, pcblayout, decappull, a human dragging a part, a plan
with a typo) can break it silently and every gate still reads green. A
declaration that constrains the solver but is never verified on the finished
board is a comment, not a constraint.

THREE KINDS, AND THE KIND IS LOAD-BEARING. Applying one kind's geometry to
another is how correct work gets reported as broken. The first version of this
tool assumed every group was a differential pair, and on its first run
"found" three defects -- of which only ONE was real. The other two were the
declarations being wrong about what kind of group they described:

  `diffpair_series` -- one element IN EACH LEG of a pair.
    SAME ROTATION   both members at the same angle mod 360
    SEPARATION      centre-to-centre within tolerance of `separation_mm`
    PERPENDICULAR   the member-to-member axis is ACROSS the travel, not
                    along it -- staggering puts the discontinuity in one leg
    PAD SKEW        corresponding pads level, measured ALONG travel, which
                    is the component that makes one leg longer

  `split_terminator` -- two elements IN SERIES ACROSS a pair, mid-node tapped
    (a CAN split termination: CANH-R1-MID-R2-CANL with C on MID).
    COLLINEAR       both on a common line, so the two halves are symmetric
    MID PADS INWARD the shared-net pads are the closest pair between the two
                    parts -- which REQUIRES opposite rotations. Judging this
                    by the diffpair rule called 0-vs-180 a defect when it is
                    precisely the mechanism that makes the chain work.
    TAP CENTRED     the mid-node capacitor equidistant from both mid pads

  `per_pin_pair` -- one element per pin of a host's pin pair (USB-C CC
    pulldowns). Separation is DERIVED from the host's pin separation and must
    never be declared: `usb_cc` declared 1.0 mm where J6's A5/B5 sit 3.000 mm
    apart on opposite sides of the connector, which is what makes USB-C
    reversible. The 5.00 mm "failure" was correct work.
    OWN PIN         each member's live pad near ITS OWN declared host pin
    EQUAL STANDOFF  the two standoffs within `standoff_tol_mm` of each other
    SAME ROTATION   so the pair is symmetric

VERIFIED 2026-08-24 both ways: reads the user's hand-placed R_USBP/R_USBN
(0.92 mm, pads matched in y to 10 um) as ok on all four diffpair claims, and
fires on the machine placement that preceded it, where the same group was
12 mm apart.

This is a GATE, not a ranking: a declared group that has come apart is a
defect by the board's own declaration. But check the DECLARATION first --
two of three here were mis-typed.

Usage:
    python .claude/scripts/groupcheck.py --board <b> [--from snap]
                                         [--sep-tol 0.5] [--pad-tol 0.15]
Exit 0 every declared group intact / 1 a group has come apart.
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import sys

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE / ".claude" / "scripts"))
import placescore as ps                                       # noqa: E402


def travel_axis(comps, members, pairnets):
    """Direction the pair travels, from where its nets live elsewhere.

    Taken as the vector between the centroid of the group and the centroid
    of every OTHER pad on the group's nets -- i.e. where the signals are
    coming from and going to. Falls back to None when the nets appear only
    on the group itself."""
    gx = sum(comps[m]["at_mm"][0] for m in members) / len(members)
    gy = sum(comps[m]["at_mm"][1] for m in members) / len(members)
    pts = []
    for c in comps.values():
        if c["des"] in members:
            continue
        for p in c["pads"]:
            if p.get("net") in pairnets:
                pts.append(p["at_mm"])
    if len(pts) < 2:
        return None, (gx, gy)
    fx = sum(p[0] for p in pts) / len(pts)
    fy = sum(p[1] for p in pts) / len(pts)
    d = math.hypot(fx - gx, fy - gy)
    if d < 1e-6:
        return None, (gx, gy)
    return ((fx - gx) / d, (fy - gy) / d), (gx, gy)


def check_split_terminator(g, comps, m1, m2, a):
    """Two elements in SERIES ACROSS a pair, with a mid-node tap."""
    fails = []
    c1, c2 = comps[m1], comps[m2]
    mid = g.get("mid_net")

    # TWO VALID FORMS, and the first version of this knew only one.
    #
    #   SERIES form: the parts sit end to end, mid pads facing each other.
    #       CANH -[R1]- MID -[R2]- CANL
    #   PARALLEL form: the parts sit side by side, mid pads on the SAME end,
    #   both meeting a common node there.
    #       CANH -[R1]-+       the pair stays together all the way to the
    #       CANL -[R2]-+- MID  terminator instead of being split to opposite
    #                          ends of a chain
    #
    # The parallel form is arguably the better one -- it keeps CANH/CANL as a
    # side-by-side pair -- and the user moved stratos2 to it on 2026-08-24.
    # This gate called it three kinds of broken.
    p1 = [p for p in c1["pads"] if p.get("net") == mid]
    p2 = [p for p in c2["pads"] if p.get("net") == mid]
    if not (p1 and p2):
        print(f"     form          n/a -- no pad on {mid} in both members")
        return fails

    vx = c2["at_mm"][0] - c1["at_mm"][0]
    vy = c2["at_mm"][1] - c1["at_mm"][1]
    # Which way does each part's own body run? If the mid pads are offset
    # from the part centre ALONG the joining axis, the parts face each other
    # (series). If offset ACROSS it, they sit side by side (parallel).
    n = math.hypot(vx, vy) or 1.0
    ux, uy = vx / n, vy / n
    off1 = ((p1[0]["at_mm"][0] - c1["at_mm"][0]) * ux
            + (p1[0]["at_mm"][1] - c1["at_mm"][1]) * uy)
    form = "series" if abs(off1) > 0.05 else "parallel"
    print(f"     form          {form}")

    if form == "series":
        # symmetric about the mid node: no offset across the chain
        off = abs(vy) if abs(vx) >= abs(vy) else abs(vx)
        ok = off <= a.pad_tol
        print(f"     collinear     {off*1000:6.0f} um off the chain axis "
              f"(<= {a.pad_tol*1000:.0f} um)"
              f"{'' if ok else '   <-- HALVES ASYMMETRIC'}")
        if not ok:
            fails.append("collinear")
    else:
        # side by side: the two mid pads must be on the SAME end, i.e. their
        # offset across the joining axis must have the same sign
        def across(p, c):
            return ((p["at_mm"][0] - c["at_mm"][0]) * -uy
                    + (p["at_mm"][1] - c["at_mm"][1]) * ux)
        a1, a2 = across(p1[0], c1), across(p2[0], c2)
        ok = (a1 * a2) > 0 and abs(abs(a1) - abs(a2)) <= a.pad_tol
        print(f"     mid same end  offsets {a1:+.3f} / {a2:+.3f} mm"
              f"{'' if ok else '   <-- MID PADS ON OPPOSITE ENDS'}")
        if not ok:
            fails.append("mid-opposite-ends")

    # MID PADS ADJACENT -- the shared-net pads must be the closest pair (or
    # TIED for closest: in the parallel form CANH<->CANL and MID<->MID are
    # exactly equidistant, and an exact float compare made that tie a
    # failure). Tolerance, not equality.
    d_mid = math.dist(p1[0]["at_mm"], p2[0]["at_mm"])
    d_all = min(math.dist(q1["at_mm"], q2["at_mm"])
                for q1 in c1["pads"] for q2 in c2["pads"])
    ok = d_mid <= d_all + 0.05
    print(f"     mid adjacent  {mid} pads {d_mid:.3f} mm apart; closest pad "
          f"pair {d_all:.3f} mm"
          f"{'' if ok else '   <-- A SIGNAL PAD IS CLOSER THAN THE MID PAIR'}")
    if not ok:
        fails.append("mid-not-adjacent")
    # NOTE: no `mid_gap_mm` check. The gap is DERIVED from the two parts'
    # placement; freezing a measured 1.634 mm into the declaration made the
    # rule fail the moment the layout legitimately changed -- the exact
    # mistake recorded one commit earlier as "a derived quantity must not be
    # declared" (see usb_cc's separation_mm).

    # TAP CENTRED -- the mid-node capacitor equidistant from both mid pads
    tap = g.get("mid_tap")
    if tap and tap in comps and p1 and p2:
        tp = [p for p in comps[tap]["pads"] if p.get("net") == mid]
        if tp:
            d1 = math.dist(tp[0]["at_mm"], p1[0]["at_mm"])
            d2 = math.dist(tp[0]["at_mm"], p2[0]["at_mm"])
            skew = abs(d1 - d2)
            ok = skew <= a.sep_tol * 2
            print(f"     tap centred   {tap} -> {m1} {d1:.3f} / {m2} "
                  f"{d2:.3f} mm, skew {skew:.3f}"
                  f"{'' if ok else '   <-- TAP OFF-CENTRE'}")
            if not ok:
                fails.append("tap-off-centre")
    return fails


def check_per_pin_pair(g, comps, m1, m2, a):
    """One element per pin of a host's pin pair -- each at ITS OWN pin.

    Separation is DERIVED from the host's pin separation and is never
    declared: a declared value smaller than the pins are apart is
    unsatisfiable, and reporting it as a failure blames the board for the
    spec (usb_cc declared 1.0 mm against 3.000 mm pins)."""
    fails = []
    host = g.get("host")
    pins = g.get("pins") or {}
    tol = g.get("standoff_tol_mm", 0.8)
    if host not in comps:
        print(f"     SKIP -- host {host} not on this board")
        return fails

    hp = {str(p.get("n")): p for p in comps[host]["pads"]}
    stand = {}
    for m in (m1, m2):
        pin = str(pins.get(m, ""))
        tgt = hp.get(pin)
        if tgt is None:
            print(f"     own pin       {m} -> {host}.{pin} NOT FOUND")
            fails.append("pin-missing")
            continue
        live = [p["at_mm"] for p in comps[m]["pads"]
                if p.get("net") == tgt.get("net")]
        if not live:
            print(f"     own pin       {m} has no pad on {tgt.get('net')}")
            fails.append("net-missing")
            continue
        stand[m] = min(math.dist(q, tgt["at_mm"]) for q in live)
        print(f"     own pin       {m:8s} -> {host}.{pin:4s} "
              f"({tgt.get('net')})  {stand[m]:.3f} mm")

    if len(stand) == 2:
        sep_pins = math.dist(hp[str(pins[m1])]["at_mm"],
                             hp[str(pins[m2])]["at_mm"])
        sep = math.dist(comps[m1]["at_mm"], comps[m2]["at_mm"])
        print(f"     separation    {sep:.3f} mm, DERIVED floor = host pin "
              f"separation {sep_pins:.3f} mm (never declared)")
        skew = abs(stand[m1] - stand[m2])
        ok = skew <= tol
        print(f"     equal standoff {skew:.3f} mm apart (<= {tol:.2f})"
              f"{'' if ok else '   <-- ONE SITS FURTHER FROM ITS PIN'}")
        if not ok:
            fails.append("standoff-skew")

    r1 = float(comps[m1].get("rot", 0)) % 360
    r2 = float(comps[m2].get("rot", 0)) % 360
    ok = abs(r1 - r2) < 0.5 or abs(abs(r1 - r2) - 360) < 0.5
    print(f"     rotation      {r1:6.1f} / {r2:6.1f} deg"
          f"{'' if ok else '   <-- DIFFER'}")
    if not ok:
        fails.append("rotation")
    return fails


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--board", required=True)
    ap.add_argument("--from", dest="src")
    ap.add_argument("--sep-tol", type=float, default=0.5,
                    help="mm the centre separation may differ from declared")
    ap.add_argument("--pad-tol", type=float, default=0.15,
                    help="mm of skew allowed between corresponding pads")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    snap = (json.loads(pathlib.Path(a.src).read_text(encoding="utf-8"))
            if a.src else ps.read_live())
    nc = json.loads((HERE / "boards" / a.board / "netclasses.json")
                    .read_text(encoding="utf-8"))
    groups = (nc.get("placement_groups") or {}).get("groups") or []
    comps = {c["des"]: c for c in snap["components"]}

    print(f"groupcheck -- board {a.board}, {len(groups)} declared group(s)")
    if not groups:
        print("  nothing declared in netclasses.json placement_groups")
        print("\nVERDICT: ok")
        return 0

    bad, results = 0, []
    for g in groups:
        gid = g.get("id", "?")
        members = [m for m in g.get("members", [])]
        present = [m for m in members if m in comps]
        print(f"\n  GROUP {gid}  [{g.get('kind','?')}]  "
              f"members {', '.join(members)}")
        if len(present) < len(members):
            miss = [m for m in members if m not in comps]
            print(f"     SKIP -- not on this board: {', '.join(miss)}")
            continue
        if len(present) != 2:
            print(f"     SKIP -- {len(present)} member(s); this check "
                  f"handles pairs")
            continue
        m1, m2 = present
        c1, c2 = comps[m1], comps[m2]
        fails = []
        kind = g.get("kind", "diffpair_series")

        if kind == "split_terminator":
            fails = check_split_terminator(g, comps, m1, m2, a)
        elif kind == "per_pin_pair":
            fails = check_per_pin_pair(g, comps, m1, m2, a)
        if kind in ("split_terminator", "per_pin_pair"):
            if fails:
                bad += 1
                print(f"     FAIL: {', '.join(fails)}")
                print(f"     why the group exists: "
                      f"{g.get('why','(not stated)')}")
            else:
                print("     ok -- rigid")
            results.append({"id": gid, "kind": kind, "fails": fails})
            continue

        # 1. same rotation
        r1 = float(c1.get("rot", 0)) % 360
        r2 = float(c2.get("rot", 0)) % 360
        rot_ok = abs(r1 - r2) < 0.5 or abs(abs(r1 - r2) - 360) < 0.5
        print(f"     rotation      {r1:6.1f} / {r2:6.1f} deg"
              f"{'' if rot_ok else '   <-- DIFFER'}")
        if not rot_ok:
            fails.append("rotation")

        # 2. separation
        sep = math.dist(c1["at_mm"], c2["at_mm"])
        want = g.get("separation_mm")
        if want:
            sep_ok = abs(sep - want) <= a.sep_tol
            print(f"     separation    {sep:6.3f} mm  (declared "
                  f"{want:.2f} +-{a.sep_tol:.2f})"
                  f"{'' if sep_ok else '   <-- OUT OF TOLERANCE'}")
            if not sep_ok:
                fails.append("separation")
        else:
            print(f"     separation    {sep:6.3f} mm  (none declared)")

        # 3. perpendicular to travel
        pairnets = set()
        for spec in g.get("pair", []):
            for part in str(spec).split("->"):
                pairnets.add(part.strip())
        axis, _cen = travel_axis(comps, present, pairnets)
        if axis is None:
            print("     perpendicular  n/a -- the pair's nets do not appear "
                  "off the group")
        else:
            vx = c2["at_mm"][0] - c1["at_mm"][0]
            vy = c2["at_mm"][1] - c1["at_mm"][1]
            n = math.hypot(vx, vy) or 1.0
            dot = abs((vx / n) * axis[0] + (vy / n) * axis[1])
            ang = math.degrees(math.acos(min(1.0, dot)))
            perp_ok = ang >= 60.0
            print(f"     perpendicular {ang:6.1f} deg off the travel axis "
                  f"(90 = ideal, >=60 ok)"
                  f"{'' if perp_ok else '   <-- STAGGERED IN LINE'}")
            if not perp_ok:
                fails.append("perpendicular")

        # 4. corresponding pads level across the pair
        skews = []
        for p1 in c1["pads"]:
            best = None
            for p2 in c2["pads"]:
                d = math.dist(p1["at_mm"], p2["at_mm"])
                if best is None or d < best[0]:
                    best = (d, p2)
            if best is None:
                continue
            p2 = best[1]
            # skew = displacement ALONG the member-to-member axis, which is
            # the component that makes one leg longer than the other
            vx = c2["at_mm"][0] - c1["at_mm"][0]
            vy = c2["at_mm"][1] - c1["at_mm"][1]
            n = math.hypot(vx, vy) or 1.0
            ux, uy = -vy / n, vx / n          # across the pair = along travel
            dx = p2["at_mm"][0] - p1["at_mm"][0]
            dy = p2["at_mm"][1] - p1["at_mm"][1]
            skews.append(abs(dx * ux + dy * uy))
        skew = max(skews) if skews else 0.0
        pad_ok = skew <= a.pad_tol
        print(f"     pad skew      {skew*1000:6.0f} um along travel "
              f"(<= {a.pad_tol*1000:.0f} um)"
              f"{'' if pad_ok else '   <-- LEGS UNEQUAL'}")
        if not pad_ok:
            fails.append("pad-skew")

        if fails:
            bad += 1
            print(f"     FAIL: {', '.join(fails)}")
            print(f"     why the group exists: {g.get('why','(not stated)')}")
        else:
            print("     ok -- rigid")
        results.append({"id": gid, "fails": fails,
                        "separation_mm": round(sep, 4),
                        "pad_skew_mm": round(skew, 4)})

    if a.json:
        print(json.dumps({"groups": results, "broken": bad}))
    print(f"\nVERDICT: {'FAIL -- ' + str(bad) + ' declared group(s) have come apart' if bad else 'ok -- every declared group is still a rigid set'}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
