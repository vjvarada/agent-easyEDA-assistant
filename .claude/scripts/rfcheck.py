#!/usr/bin/env python3
"""rfcheck.py -- is the RF section laid out so its return path, fence and shield can exist?

Three practices, planned as numbers in boards/<b>/rf-plan.json and gated here (owner, 2026-10-03, before the OpenLST
radio was placed): a CONTINUOUS ground plane under every RF line, GND via FENCING along the lines and STITCHING over
the zone, and a SHIELD can. Each has a placement half (is there ROOM for it?) and a copper half (is it THERE?), and
the placement half is the one that matters first: a fence that does not fit between the parts cannot be added at
routing time without re-placing the block.

PLACEMENT (snapshot)
  P1 fence room   -- along every RF link (straight pad-to-pad MST segment of a non-lumped RF net, >= min_link),
                     fence-via sites at `pitch` on both sides, centre = trace hw + gap + via r off the axis, clear
                     of every non-GND pad by 8 mil. Coverage per net; FAIL below min_coverage.
  P2 GND-pad vias -- every GND pad of a zone part has a via spot within reach_mm, clear of foreign pads, of the RF
                     trace keep-out, and of existing other-net copper on EVERY layer. FAIL per starved pad.
  P3 intruders    -- non-RF, non-GND pads inside the fence corridor of an RF link (they are what P1 is losing to).
  P5 stitch room  -- from every open point of the zone, a legal GND stitch-via site (clear of non-GND pads by 8 mil
                     and of the RF fence line) within zone_stitch.max_gap / 2: can the zone be stitched at TI's density?
  P4 shield can   -- if rf-plan declares a can FOOTPRINT (pad ring: centreline, width, corner r): fitted round the
                     zone's inside parts (or pinned by centre_mm/rot), margins to the inner edge per side, nothing on
                     the ring, declared-outside parts (antenna connector) clear of it, foreign parts inside listed.
COPPER (boards/<b>/<b>.copper.json, coppersnap)
  C1 reference    -- no Inner1 track inside the zone; no other-net via within hw + corridor_h x dielectric of a drawn
                     RF trace; RF traces on TOP only. An Inner1 POUR is reported UNMEASURED until one exists.
  C2 fence        -- each drawn RF segment >= min_link has GND vias in the fence band on both sides, no gap > max_gap.
  C3 zone stitch  -- largest distance from any open point of the zone to a GND via <= zone_stitch.max_gap.

Exit code = number of FAIL rows. Every check that has nothing to measure says so (UNMEASURED), never "ok".
  python rfcheck.py --board stratos2-comms-v2
  python rfcheck.py --board stratos2-comms-v2 --snapshot .tmp/x/snap.json    # judge a candidate placement offline
"""
from __future__ import annotations
import argparse, json, math, pathlib, sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def rect(p):
    # placescore snapshot pads are ALREADY axis-aligned (placescore._pad_mm) -- never swap w/h again
    w, h = p["w_mm"], p["h_mm"]; x, y = p["at_mm"]
    return (x - w / 2, y - h / 2, x + w / 2, y + h / 2)


def pt_rect(x, y, r): return math.hypot(max(r[0] - x, 0, x - r[2]), max(r[1] - y, 0, y - r[3]))


def pt_seg(x, y, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]; L = dx * dx + dy * dy
    t = 0 if L == 0 else max(0, min(1, ((x - a[0]) * dx + (y - a[1]) * dy) / L))
    return math.hypot(x - a[0] - t * dx, y - a[1] - t * dy)


def mst(pts):
    if len(pts) < 2: return []
    inn, out, edges = [pts[0]], list(pts[1:]), []
    while out:
        a, b = min(((a, b) for a in inn for b in out), key=lambda e: math.dist(e[0], e[1]))
        edges.append((a, b)); inn.append(b); out.remove(b)
    return edges


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--board", required=True)
    ap.add_argument("--snapshot", help="placescore snapshot (default boards/<b>/<b>.snapshot.json)")
    ap.add_argument("--copper", help="coppersnap json (default boards/<b>/<b>.copper.json)")
    ap.add_argument("--refresh", action="store_true",
                    help="re-read the live board first (placescore --save + coppersnap) -- what the stage gates use")
    a = ap.parse_args(argv)
    B = pathlib.Path("boards") / a.board
    if not (B / "rf-plan.json").exists():
        print(f"rfcheck -- board {a.board}: no rf-plan.json, nothing planned. A board with a radio and no plan is a GAP, "
              f"not a pass: write boards/{a.board}/rf-plan.json (schema: boards/stratos2-comms-v2/rf-plan.json).")
        return 0
    if a.refresh:
        import subprocess
        snap_p = a.snapshot or str(B / f"{a.board}.snapshot.json")
        for cmd in ([sys.executable, str(HERE / "placescore.py"), "--board", a.board, "--save", snap_p],
                    [sys.executable, str(HERE / "coppersnap.py"), "--board", a.board]):
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode not in (0, 1):
                print(f"refresh failed: {' '.join(cmd[1:3])}: {(r.stderr or r.stdout)[-300:]}")
                return 1
    plan = json.loads((B / "rf-plan.json").read_text(encoding="utf-8"))
    snap = json.loads(pathlib.Path(a.snapshot or B / f"{a.board}.snapshot.json").read_text(encoding="utf-8"))
    cpath = pathlib.Path(a.copper or B / f"{a.board}.copper.json")
    cu = json.loads(cpath.read_text(encoding="utf-8")) if cpath.exists() else None
    pp = json.loads((B / "pcbplan.json").read_text(encoding="utf-8"))
    comp = {c["des"]: c for c in snap["components"]}

    zone_grp = plan["zone"]["group"]
    zone = {m for b in pp["blocks"] if b.get("group") == zone_grp for m in [b["anchor"]] + [q["id"] for q in b["parts"]]}
    zone &= set(comp)
    RF = list(plan["rf_nets"]); LUMP = set(plan.get("lumped_nets", []))
    tr, fz, gp = plan["trace"], plan["fence"], plan["gnd_pad_vias"]
    HW, GAP = tr["width_mm"] / 2, tr["gap_mm"]
    VR = fz["via_d_mm"] / 2
    OFF = HW + GAP + VR                                   # fence via centre off the trace axis
    CL8 = 0.2032
    CORR = OFF + VR + CL8                                 # a foreign pad nearer than this kills a fence site
    fails, rows = 0, []

    def out(tag, verdict, text):
        nonlocal fails
        fails += verdict == "FAIL"
        rows.append((tag, verdict, text))

    zpads = [(d, p) for d in zone for p in comp[d]["pads"]]
    # existing copper of other nets, ALL layers (a via goes through every one): tracks + vias, grown by 8 mil
    from shapely.geometry import LineString as _LS, Point as _P0
    from shapely.ops import unary_union as _uu
    from shapely.prepared import prep as _prep
    _cu_obs = []
    if cu is not None:
        _cu_obs = [_LS([g["a"], g["b"]]).buffer(g["hw"] + CL8, 6) for g in cu["segs"] if g["net"] != "GND"]
        _cu_obs += [_P0(v["x"], v["y"]).buffer(v["r"] + CL8, 12) for v in cu["vias"] if v["net"] != "GND"]
    CU_OBS = _prep(_uu(_cu_obs)) if _cu_obs else None
    def cu_clear(x, y, r):
        return CU_OBS is None or not CU_OBS.intersects(_P0(x, y).buffer(r, 8))
    allpads = [(c["des"], p) for c in snap["components"] for p in c["pads"]]
    nongnd = [(d, p, rect(p)) for d, p in allpads if p["net"] != "GND"]
    axes = {n: mst([tuple(p["at_mm"]) for d, p in zpads if p["net"] == n]) for n in RF}

    # ---- P1 fence room ------------------------------------------------------------------------------------------
    tot_l = tot_ok = 0.0
    for net in RF:
        if net in LUMP: continue
        L = ok = 0.0
        blockers = {}
        for s0, s1 in axes[net]:
            seg = math.dist(s0, s1)
            if seg < fz["min_link_mm"]: continue
            ux, uy = (s1[0] - s0[0]) / seg, (s1[1] - s0[1]) / seg; nx, ny = -uy, ux
            ec = fz.get("end_clear_mm", 1.0)
            n = max(1, int((seg - 2 * ec) / fz["pitch_mm"]))
            good = 0.0
            for k in range(n + 1):
                t = ec + (seg - 2 * ec) * k / n
                cx, cy = s0[0] + ux * t, s0[1] + uy * t
                for sg in (1, -1):
                    vx, vy = cx + sg * nx * OFF, cy + sg * ny * OFF
                    hit = [(pt_rect(vx, vy, r), d, p["net"]) for d, p, r in nongnd
                           if math.dist((vx, vy), p["at_mm"]) < 4 and pt_rect(vx, vy, r) < CL8 + VR]
                    if not hit and not cu_clear(vx, vy, VR):
                        hit = [(0.0, "copper", "existing track/via")]
                    if not hit:
                        good += 0.5
                    else:
                        _, bd, bn = min(hit); blockers[(bd, bn)] = blockers.get((bd, bn), 0) + 1
            L += seg; ok += seg * good / (n + 1)
        if L:
            cov = ok / L; tot_l += L; tot_ok += ok
            by = ", ".join(f"{d} ({n2}) x{k}" for (d, n2), k in sorted(blockers.items(), key=lambda kv: -kv[1])[:3])
            out("P1", "ok" if cov >= fz["min_coverage"] else "FAIL",
                f"{net:10s} fence room {100 * cov:5.1f} % of {L:4.1f} mm of link (want >= {100 * fz['min_coverage']:.0f} %)"
                + (f"; blocked by {by}" if by and cov < fz["min_coverage"] else ""))
    if tot_l:
        out("P1", "info", f"all 50-ohm links: {100 * tot_ok / tot_l:.1f} % of {tot_l:.1f} mm fenceable "
                          f"(via centre {OFF:.2f} mm off axis, pitch {fz['pitch_mm']} mm)")
    else:
        out("P1", "UNMEASURED", "no RF link >= min_link among the zone's pads")

    # ---- P2 GND-pad via room --------------------------------------------------------------------------------------
    gvr, reach, gcl = gp["via_d_mm"] / 2, gp["reach_mm"], gp["clearance_mm"]
    rf_ax = HW + GAP + gvr
    allsegs = [s for v in axes.values() for s in v]
    starved, ng = [], 0
    for d, p in zpads:
        if p["net"] != "GND": continue
        ng += 1; r = rect(p); found = False
        for k in range(48):
            ang = 2 * math.pi * k / 48; ux, uy = math.cos(ang), math.sin(ang)
            tx = (r[2] - r[0]) / 2 / abs(ux) if abs(ux) > 1e-9 else 1e9
            ty = (r[3] - r[1]) / 2 / abs(uy) if abs(uy) > 1e-9 else 1e9
            for off in (0.0, 0.1, 0.2, 0.3, 0.4, reach):
                t = min(tx, ty) + gvr + off - 0.1                     # may overlap its own pad edge by 0.1 mm
                x, y = p["at_mm"][0] + ux * t, p["at_mm"][1] + uy * t
                if any(pt_rect(x, y, rr) < gvr + gcl for _, q, rr in nongnd if math.dist((x, y), q["at_mm"]) < 2): continue
                if any(pt_seg(x, y, *s) < rf_ax for s in allsegs): continue
                if not cu_clear(x, y, gvr): continue
                found = True; break
            if found: break
        if not found: starved.append(f"{d}.{p['n']}")
    out("P2", "ok" if not starved else "FAIL",
        f"{ng - len(starved)}/{ng} GND pads of the zone have a {gp['via_d_mm']} mm via spot within {reach} mm"
        + (f"; starved: {', '.join(starved)}" if starved else ""))

    # ---- P3 intruders in the fence corridor -----------------------------------------------------------------------
    seen = {}
    for d, p, r in nongnd:
        if p["net"] in RF: continue
        for net in RF:
            if net in LUMP: continue
            for s0, s1 in axes[net]:
                if math.dist(s0, s1) < fz["min_link_mm"]: continue
                cx, cy = (r[0] + r[2]) / 2, (r[1] + r[3]) / 2
                dd = pt_seg(cx, cy, s0, s1) - max(r[2] - r[0], r[3] - r[1]) / 2
                if dd < CORR and (d, net) not in seen:
                    seen[(d, net)] = (dd, p["net"])
    for (d, net), (dd, pn) in sorted(seen.items(), key=lambda kv: kv[1][0])[:20]:
        out("P3", "warn", f"{d} ({pn}) {max(dd, 0):.2f} mm from the {net} link -- inside the {CORR:.2f} mm fence corridor")
    if not seen:
        out("P3", "ok", f"no foreign pad inside the {CORR:.2f} mm fence corridor of any RF link")

    # ---- P5 stitch room: can the zone be stitched at TI's density with the parts where they are? -------------------
    from shapely.geometry import MultiPoint as _MP, Point as _Pt
    import placescore as _ps
    _cy = _ps.courtyards({"components": [comp[d] for d in zone]}, 0.25)[0]
    _hull = _MP([(x, y) for r, _ in _cy.values() for x, y in ((r[0], r[1]), (r[2], r[3]), (r[0], r[3]), (r[2], r[1]))]).convex_hull
    zs = plan["zone_stitch"]["max_gap_mm"]
    x0, y0, x1, y1 = _hull.bounds
    near = [(r, p) for d, p, r in nongnd if _hull.buffer(1.5).contains(_Pt(p["at_mm"]))]
    rfax = [s for v in axes.values() for s in v]
    sites, opens = [], []
    for i in range(int((x1 - x0) / 0.3) + 1):
        for j in range(int((y1 - y0) / 0.3) + 1):
            q = (x0 + 0.3 * i, y0 + 0.3 * j)
            if not _hull.contains(_Pt(q)): continue
            dpad = min((pt_rect(*q, r) for r, _ in near), default=9)
            if dpad >= CL8 + VR and all(pt_seg(*q, *s_) >= OFF - 0.05 for s_ in rfax) and cu_clear(q[0], q[1], VR):
                sites.append(q)
            if dpad > 0.3: opens.append(q)
    worst = (0.0, None)
    for q in opens[::2]:
        dmin = min((math.dist(q, v) for v in sites), default=99)
        if dmin > worst[0]: worst = (dmin, q)
    out("P5", "ok" if 2 * worst[0] <= zs else "warn",
        f"{len(sites)} legal stitch-via sites in the zone; farthest open spot is {worst[0]:.2f} mm from one "
        f"(gap {2 * worst[0]:.2f} mm, TI's board {zs})" + (f" at ({worst[1][0]:.1f}, {worst[1][1]:.1f})" if worst[1] and 2 * worst[0] > zs else ""))

    # ---- P4 shield can --------------------------------------------------------------------------------------------
    # A declared can is a FOOTPRINT (pad ring), fitted round the zone's inside parts wherever they are -- staged or on
    # the board -- unless rf-plan pins it with centre_mm/rot. Inside parts must clear the ring's INNER edge, parts
    # declared outside (the antenna connector) its OUTER edge, nothing may sit on the ring, and inside parts must be
    # lower than the can's internal height.
    sc = plan.get("shield_can") or {}
    ring = sc.get("ring")
    if not ring:
        out("P4", "UNMEASURED", f"shield can: {sc.get('status', 'not planned')} -- no ring footprint in rf-plan.json")
    else:
        from shapely.geometry import box as _box
        import placescore as _ps2
        L, W = ring["centreline_mm"]; rw = ring["width_mm"]; cr = ring.get("corner_r_mm", 0.0)
        clr = ring.get("clearance_mm", 0.2)
        outside = set(sc.get("outside_parts", []))
        inside = [d for d in zone if d not in outside]
        cys4 = _ps2.courtyards(snap, 0.25)[0]
        ib = [cys4[d][0] for d in inside if d in cys4]
        bx0, by0 = min(r[0] for r in ib), min(r[1] for r in ib); bx1, by1 = max(r[2] for r in ib), max(r[3] for r in ib)
        if sc.get("centre_mm"):
            cx, cy0 = sc["centre_mm"]; rot = sc.get("rot", 0)
        else:
            cx, cy0 = (bx0 + bx1) / 2, (by0 + by1) / 2; rot = 0 if (bx1 - bx0) >= (by1 - by0) else 90
        RL, RW = (L, W) if rot % 180 == 0 else (W, L)
        core = _box(cx - RL / 2 + cr, cy0 - RW / 2 + cr, cx + RL / 2 - cr, cy0 + RW / 2 - cr).buffer(cr, 16)
        outer, inner = core.buffer(rw / 2, 16), core.buffer(-rw / 2, 16)
        band = outer.difference(inner)
        room = inner.buffer(-clr)
        ix0, iy0, ix1, iy1 = room.bounds
        mx = (bx0 - ix0, ix1 - bx1, by0 - iy0, iy1 - by1)
        fit = all(room.contains(_box(*cys4[d][0])) for d in inside if d in cys4)
        out("P4", "ok" if fit else "FAIL",
            f"{sc.get('part', 'can')} ring {RL} x {RW} mm (centreline, {rw} mm wide) round {len(inside)} inside parts: "
            f"margin to the inner edge (less {clr} mm) W {mx[0]:.2f} / E {mx[1]:.2f} / S {mx[2]:.2f} / N {mx[3]:.2f} mm"
            + ("" if fit else " -- an inside courtyard crosses the inner edge"))
        on_ring = [d for d, (r, _) in cys4.items() if _box(*r).intersects(band)]
        out("P4", "FAIL" if on_ring else "ok", "nothing on the pad ring" if not on_ring else f"courtyards on the pad ring: {sorted(on_ring)}")
        bad_out = [d for d in outside if d in cys4 and outer.buffer(clr).intersects(_box(*cys4[d][0]))]
        out("P4", "FAIL" if bad_out else "ok",
            f"declared-outside parts clear of the ring: {sorted(outside)}" if not bad_out else f"declared-outside parts touching the ring: {bad_out}")
        foreign = [d for d, (r, _) in cys4.items() if d not in zone and inner.intersects(_box(*r))]
        if foreign: out("P4", "warn", f"foreign parts inside the can: {sorted(foreign)}")
        h = sc.get("internal_height_mm")
        if h: out("P4", "info", f"internal height {h} mm (pick-up bridge) -- every inside part must be lower; tallest "
                                f"package class inside: QFN/TCXO/0603 ~1.0 mm (heights are not in the snapshot)")

    # ---- COPPER ---------------------------------------------------------------------------------------------------
    from shapely.geometry import MultiPoint, Point
    import placescore as ps
    cys = ps.courtyards({"components": [comp[d] for d in zone]}, 0.25)[0]
    hull = MultiPoint([(x, y) for r, _ in cys.values() for x, y in ((r[0], r[1]), (r[2], r[3]), (r[0], r[3]), (r[2], r[1]))]).convex_hull
    if cu is None:
        out("C*", "UNMEASURED", f"no copper snapshot at {cpath} (run coppersnap)")
    else:
        rp = plan["reference_plane"]; ref = rp["layer"]; corr_ref = HW + rp["corridor_h"] * rp["dielectric_mm"]
        in_zone = lambda q: hull.buffer(1.0).contains(Point(q))
        rfsegs = [s for s in cu["segs"] if s["net"] in RF and (in_zone(s["a"]) or in_zone(s["b"]))]
        l1 = [s for s in cu["segs"] if s["layer"] == ref and (in_zone(s["a"]) or in_zone(s["b"]))]
        out("C1", "FAIL" if l1 else "ok", f"{len(l1)} Inner1 track(s) inside the RF zone"
            + (f" (nets {sorted({s['net'] for s in l1})})" if l1 else " -- Inner1 is not used for routing here"))
        off_top = [s for s in rfsegs if s["layer"] != 1]
        if off_top: out("C1", "FAIL", f"{len(off_top)} RF segment(s) off the top layer: {sorted({s['net'] for s in off_top})}")
        if not rfsegs:
            out("C1", "UNMEASURED", "no RF copper drawn yet -- vias under RF traces cannot be judged")
        else:
            bad = [(v["net"], round(v["x"], 2), round(v["y"], 2)) for v in cu["vias"] if v["net"] not in RF and v["net"] != "GND"
                   and any(pt_seg(v["x"], v["y"], s["a"], s["b"]) < corr_ref + v["r"] for s in rfsegs if s["layer"] == 1)]
            out("C1", "FAIL" if bad else "ok", f"{len(bad)} other-net via(s) opening Inner1 within {corr_ref:.2f} mm of an RF trace"
                + (f": {bad[:6]}" if bad else ""))
        pours = [q for q in (cu.get("pours") or []) if q.get("layer") == ref and q.get("net") == "GND"]
        if not pours:
            out("C1", "UNMEASURED", "no GND pour on Inner1 yet -- the plane's own continuity under the RF lines cannot be judged")
        gvias = [(v["x"], v["y"]) for v in cu["vias"] if v["net"] == "GND"]
        if not rfsegs:
            out("C2", "UNMEASURED", "no RF copper drawn yet -- fence not judged")
        else:
            lo, hi = OFF - 0.25, OFF + 0.6
            for s in rfsegs:
                if s["layer"] != 1 or s["net"] in LUMP: continue
                L = math.dist(s["a"], s["b"])
                if L < fz["min_link_mm"]: continue
                ux, uy = (s["b"][0] - s["a"][0]) / L, (s["b"][1] - s["a"][1]) / L
                worst = 0.0
                for sg in (1, -1):
                    ts = sorted(((vx - s["a"][0]) * ux + (vy - s["a"][1]) * uy) for vx, vy in gvias
                                if lo <= sg * (-(vx - s["a"][0]) * uy + (vy - s["a"][1]) * ux) <= hi)
                    ts = [t for t in ts if -0.5 <= t <= L + 0.5]
                    edges = [-0.5] + ts + [L + 0.5]
                    worst = max(worst, max(b - a for a, b in zip(edges, edges[1:])))
                out("C2", "ok" if worst <= fz["max_gap_mm"] else "FAIL",
                    f"{s['net']:10s} segment {L:4.1f} mm: largest fence gap {worst:.2f} mm (want <= {fz['max_gap_mm']})")
        zs = plan["zone_stitch"]["max_gap_mm"]
        zv = [q for q in gvias if hull.contains(Point(q))]
        if not zv:
            out("C3", "UNMEASURED", "no GND via inside the RF zone yet -- stitching not judged")
        else:
            x0, y0, x1, y1 = hull.bounds; worst = (0, None)
            padr = [rect(p) for _, p in zpads]
            for i in range(int((x1 - x0) / 0.5) + 1):
                for j in range(int((y1 - y0) / 0.5) + 1):
                    q = (x0 + 0.5 * i, y0 + 0.5 * j)
                    if not hull.contains(Point(q)) or any(pt_rect(*q, r) < 0.3 for r in padr): continue
                    dmin = min(math.dist(q, v) for v in zv)
                    if dmin > worst[0]: worst = (dmin, q)
            out("C3", "ok" if 2 * worst[0] <= zs else "FAIL",
                f"largest open spot in the zone is {worst[0]:.2f} mm from a GND via (gap {2 * worst[0]:.2f} mm, want <= {zs})"
                + (f" at ({worst[1][0]:.1f}, {worst[1][1]:.1f})" if worst[1] else ""))

    print(f"rfcheck -- board {a.board}: zone '{zone_grp}' ({len(zone)} parts), {len(RF)} RF nets "
          f"({len(LUMP)} lumped), plane = layer {plan['reference_plane']['layer']}")
    for tag in ("P1", "P2", "P3", "P5", "P4", "C*", "C1", "C2", "C3"):
        for t, v, txt in rows:
            if t == tag: print(f"  {t:3s} {v:10s} {txt}")
    print(f"\n{fails} FAIL row(s)")
    return fails


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
