#!/usr/bin/env python3
"""autolayout_k.py -- the whole layout, automatically: after the user's fixed (locked) parts are
down, place everything else for routability, pour the power/thermal copper, route the
critical nets first and the rest after, finish the leftovers, stitch, and score -- then feed
what the router struggled with back into the next placement. Files-first on KiCad; the human
comes in only where this stops.

    python autolayout_k.py --board <b>                 # full run on a LAB copy (boards/_lab-<b>)
    python autolayout_k.py --board <b> --apply         # run on the board itself (git is the checkpoint)
    python autolayout_k.py --board <b> --candidates 3  # 3 placements, each routed; best one kept
    python autolayout_k.py --board <b> --route-only    # keep the placement, redo copper + routing
    python autolayout_k.py --board <b> --place-only    # stop after the placement gates

The sequence, each step a tool that can be run alone:
  1  ripup_k --zones          strip unlocked copper (never place over copper)
  2  pcblayout -> pcbplace_k  satellites at the pins they serve (datasheet template order)
  3  pcbfloor  -> pcbplace_k  blocks as rigid bodies, connectors edge-pinned, locked blocks fixed
  4  pcbopt --rotate          local search on wirelength + crossings + decap + serves + ring +
                              NET-SEPARATION margin + last run's ROUTING FEEDBACK, with rotation
  5  gates                    placescore (hard gates), routability (cut lines / escape)
  6  powerpoly_k              power/thermal polygon plan (poured after routing, step 7b)
  6b fanout_k                 locked escape stubs on every fine-pitch part (the QFN escape order
                              is what Freerouting gets wrong; a hand layout fans the side out first)
  7  routing, in ORDER        per net class, widest first (hand_route_first nets and the widest
                              class imported LOCKED so later passes route around them); polygon
                              and plane nets are obstacles, never traces; then polygon nets whose
                              fill did not reach every pad; then gridroute for trapped pins
  8  refill + stitch + DRC    zones filled headlessly, GND stitching, the final verdict
  9  score + feedback         boards/<b>/route-score.json (hard errors, unconnected, vias, length,
                              per-net leftovers) and route-feedback.json (pcbopt reads it next run)
With --candidates N the placement+routing runs N times (pcbopt seeds) on scratch copies and the
best routed result wins: fewest hard errors, then unconnected, then vias, then track length.
Nothing here places an order, touches a locked part, or deletes locked copper.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import kicaddoc as kd  # noqa: E402
import kicadboard as kb  # noqa: E402
from kicadcli import KicadCli  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ENV = {**os.environ, "AGENT_CACHE_DIR": str(HERE / "cache-kicad")}


def sh(args: list[str], must: str | None = None, ok=(0,), timeout: int = 1800, quiet: bool = False) -> str:
    """Run a toolchain script; on failure print its tail and raise."""
    r = subprocess.run([sys.executable, *args], cwd=str(ROOT), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=ENV, timeout=timeout)
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode not in ok or (must and must not in out):
        print(out[-2500:])
        raise RuntimeError(f"{Path(args[0]).name} {' '.join(args[1:4])}: exit {r.returncode}"
                           + (f", expected {must!r}" if must else ""))
    if not quiet:
        tail = [l for l in out.splitlines() if l.strip()][-3:]
        for l in tail:
            print("      " + l[:150])
    return out


def copy_board(src: str, dst: str) -> None:
    s, d = kb.paths(src)["dir"], kb.paths(dst)["dir"]
    if d.exists():
        shutil.rmtree(d)
    shutil.copytree(s, d, ignore=shutil.ignore_patterns(".history", "~*.lck", "*.snapshot.json", "*.kicad_prl"))
    for f in d.iterdir():
        if f.name.startswith(src + "."):
            f.rename(d / (dst + f.name[len(src):]))
    # the project file names its own sheet/board by stem; rename inside too
    for f in d.glob(f"{dst}.kicad_pro"):
        f.write_text(f.read_text(encoding="utf-8").replace(src, dst), encoding="utf-8")
    for f in d.glob("*.kicad_sch"):
        f.write_text(f.read_text(encoding="utf-8").replace(f"{src}.kicad_sch", f"{dst}.kicad_sch"), encoding="utf-8")
    for name in ("route-score.json", "route-feedback.json"):
        if (s / name).exists():
            shutil.copy(s / name, d / name)


def board_stats(pcb_p: Path) -> dict:
    pcb = kd.Pcb(pcb_p)
    length = 0.0
    for s in pcb.segments():
        a, b = kd.first(s, "start"), kd.first(s, "end")
        length += ((float(a[1]) - float(b[1])) ** 2 + (float(a[2]) - float(b[2])) ** 2) ** 0.5
    vias_per_net: dict[str, int] = {}
    for v in pcb.vias():
        n = kd._net_ref(kd.first(v, "net"))
        n = n[1] if n else ""
        vias_per_net[n] = vias_per_net.get(n, 0) + 1
    return {"segments": len(pcb.segments()), "vias": len(pcb.vias()), "track_mm": round(length, 1),
            "vias_per_net": vias_per_net}


def unconnected_nets(rep) -> dict[str, int]:
    """{net: count} from DRC unconnected_items (item text: 'Pad 3 [NET] of U1').

    kicad-cli 10.0.6 pairs can name two items on DIFFERENT nets (n600: 56 of 115 on a copper-free
    board; the stripped 555 too), so both nets are credited and the result is a SUPERSET of the
    truly open nets -- a spare re-route of a closed net costs seconds; the COUNT is the gate."""
    out: dict[str, int] = {}
    for v in rep.unconnected:
        nets = set()
        for it in v.items:
            m = re.search(r"\[([^\]]+)\]", it.description or "")
            if m:
                nets.add(m.group(1))
        for n in nets:
            out[n] = out.get(n, 0) + 1
    return out


def routing_groups(nc: dict, board_nets: set[str], polygon_nets: set[str]) -> list[dict]:
    """Ordered routing passes: [{name, nets(KiCad names), lock}] widest class first; equal
    widths route together; hand_route_first nets form the first pass and are locked."""
    planes = set((nc.get("plane") or {}).get("nets") or [])
    hand = list(((nc.get("hand_route_first") or {}).get("nets") or {}).keys())
    groups: list[dict] = []
    if hand:
        groups.append({"name": "critical", "nets": [kb.match_net(n, board_nets) or n for n in hand], "lock": True})
    by_w: dict[float, list[tuple[str, str]]] = {}
    for c in nc.get("classes") or []:
        w = float(c.get("width_mm") or 0)
        for n in c.get("nets") or []:
            if n in planes or n in polygon_nets or n in hand:
                continue
            k = kb.match_net(n, board_nets)
            if k:
                by_w.setdefault(w, []).append((c["name"], k))
    first = True
    for w in sorted(by_w, reverse=True):
        names = sorted({c for c, _n in by_w[w]})
        groups.append({"name": "+".join(names), "nets": sorted({n for _c, n in by_w[w]}), "lock": first and not hand})
        first = False
    return groups


def leftover_plan(board: str, net_names: set[str]) -> Path:
    """Existing copper on the outer layers as a tracegen-shaped plan (gridroute's obstacle field)."""
    geom = json.loads((ROOT / ".tmp" / "live-geom.json").read_text(encoding="utf-8"))
    lay = {1: "TOP", 2: "BOTTOM"}
    traces = [{"net": s["net"], "layer": lay[s["layer"]], "width": round(2 * s["hw"], 4), "points": [s["a"], s["b"]]}
              for s in geom["segs"] if s["layer"] in lay]
    vias = [{"net": v["net"], "at": [v["x"], v["y"]], "diameter": round(2 * v["r"], 3), "drill": round(v["r"], 3)} for v in geom["vias"]]
    out = ROOT / ".tmp" / f"{board}-existing.plan.json"
    out.write_text(json.dumps({"name": "existing", "traces": traces, "vias": vias}), encoding="utf-8")
    return out


def say(board: str, msg: str) -> None:
    """A pipeline stage line: printed, and put on the live panel's activity strip (:3838) so
    the run is watched as it happens, not read back from a log afterwards."""
    print(f"[{board}] {msg}")
    try:
        import livehub
        livehub.note(board, msg, stage="autolayout", refresh=False)
    except Exception:
        pass


def ping_panel(board: str) -> None:
    """Tell the live panel (:3838) a board changed, so the user sees the run as it happens.

    Best effort and silent: the panel is a convenience, and a pipeline that failed because
    nobody was watching it would be a worse tool than one that draws nothing.
    """
    try:
        import urllib.request
        url = f"http://127.0.0.1:{os.environ.get('AGENT_KICAD_PREVIEW_PORT', '3838')}" \
              f"/api/refresh?board={board}"
        urllib.request.urlopen(url, timeout=2).read(1)
    except Exception:
        pass


def run_pipeline(board: str, a, seed: int) -> dict:
    S = str(HERE)
    p = kb.paths(board)
    nc = json.loads(p["netclasses"].read_text(encoding="utf-8"))
    t0 = time.time()
    ping_panel(board)         # the lab copy exists now: let the panel show it being worked on
    say(board, f"1  rip-up (pipeline locks removed, human locks kept)")
    sh([f"{S}/ripup_k.py", "--board", board, "--zones", "--auto-locked", "--apply"], quiet=True)
    if not a.route_only:
        say(board, f"2  pcblayout (satellites at their served pins)")
        if not a.legacy_floor:
            sh([f"{S}/kicadrun.py", "--board", board, "kicadboard.py", "--board", board], ok=(0, 1, 2), quiet=True)   # fresh snapshot
            snap_r = json.loads(p["pcb"].with_suffix(".snapshot.json").read_text(encoding="utf-8"))
            # CANONICAL SEED: the composition must depend on the plan, not on the previous placement.
            # pcblayout's crossing term sees every other part where it currently is, so its tiles
            # differ run to run unless the context is the same every run: block i's anchor at
            # (60 i, 0) rot 0, its members stacked under it, strays in a row after the blocks.
            plan_r = json.loads((p["dir"] / "pcbplan.json").read_text(encoding="utf-8"))
            locked = {c["des"] for c in snap_r["components"] if c.get("lock")}
            seed, seen = [], set()
            for i, blk in enumerate(plan_r["blocks"]):
                for j, des in enumerate([blk["anchor"]] + [q["id"] for q in blk["parts"]]):
                    if des in locked or des in seen:
                        continue
                    seen.add(des)
                    seed.append({"designator": des, "at": [60.0 * i, 8.0 * j], "rotation": 0})
            for k, c in enumerate(sorted(x["des"] for x in snap_r["components"] if x["des"] not in seen and x["des"] not in locked)):
                seed.append({"designator": c, "at": [60.0 * len(plan_r["blocks"]) + 6.0 * k, 0.0], "rotation": 0})
            reset = {"name": "canonical-seed", "_doc": "autolayout_k: the composition depends on the plan, not on the previous placement",
                     "placements": seed}
            if reset["placements"]:
                (ROOT / ".tmp" / f"{board}-reset.place.json").write_text(json.dumps(reset, indent=1), encoding="utf-8")
                sh([f"{S}/pcbplace_k.py", "--board", board, f".tmp/{board}-reset.place.json", "--apply"], "re-read OK", quiet=True)
        sh([f"{S}/kicadrun.py", "--board", board, "pcblayout.py", f"boards/{board}/pcbplan.json", "--from", "@snap", "--own-block",
            "-o", f".tmp/{board}-layout.place.json"], ok=(0, 1), quiet=True)   # 1 = bus members without `serves` (pcbopt places those)
        sh([f"{S}/pcbplace_k.py", "--board", board, f".tmp/{board}-layout.place.json", "--apply"], "re-read OK", quiet=True)
        snap0 = json.loads(p["pcb"].with_suffix(".snapshot.json").read_text(encoding="utf-8"))
        if a.fit_outline and not any(c.get("lock") for c in snap0["components"]):
            # the seed outline is a guess (pcbgen grows it to fit the seed rows); a floorplan
            # inside it sprawls to fill it. Clear it, let pcbfloor size a compact envelope
            # from the block area, and fit the real outline to the result in 4b.
            sh([f"{S}/outlinegen_k.py", "--board", board, "--clear", "--apply"], ok=(0, 1), quiet=True)
        if a.legacy_floor:
            say(board, f"3  pcbfloor (blocks as rigid bodies)")
            sh([f"{S}/kicadrun.py", "--board", board, "pcbfloor.py", f"boards/{board}/pcbplan.json", "--from", "@snap",
                "--density", str(a.density), "-o", f".tmp/{board}-floor.place.json"], quiet=True)
            sh([f"{S}/pcbplace_k.py", "--board", board, f".tmp/{board}-floor.place.json", "--apply"], "re-read OK", quiet=True)
            say(board, f"4  pcbopt (rotation + net separation + routing feedback), seed {seed}")
            out = sh([f"{S}/kicadrun.py", "--board", board, "pcbopt.py", "--board", board, "--from", "@snap", "--passes", str(a.passes),
                      "--seed", str(seed), *([] if a.no_rotate else ["--rotate"]), "--out", f".tmp/{board}-opt.place.json"])
            if "0 part(s) would move" not in out:
                sh([f"{S}/pcbplace_k.py", "--board", board, f".tmp/{board}-opt.place.json", "--apply"], "re-read OK", quiet=True)
            snap = json.loads(p["pcb"].with_suffix(".snapshot.json").read_text(encoding="utf-8"))
            xs = [q["at_mm"][0] for c in snap["components"] for q in c["pads"]]
            ys = [q["at_mm"][1] for c in snap["components"] for q in c["pads"]]
            ext = [min(xs) - 1, min(ys) - 1, max(xs) + 1, max(ys) + 1]
        else:
            # THE COMPOSITION: rigid tiles (pcblayout's, row templates, twins stamped from one
            # template) on a power spine along the top edge, a control shelf under it, connectors
            # on the edges, everything on the grid. Rotation by rat's nest, geometry by template.
            say(board, f"3  pcbcompose (power spine + control shelf, rigid tiles, twins stamped)")
            # THE HUMAN'S CONVENTIONS, WHEN MEASURED. block-templates.json (refplace_k) holds the
            # satellite slots read off the fabricated avionics board -- its RP2350 ring sits 2.2-2.5
            # mm pad-to-pad where the lane packer's first guess is ~3.3 -- and pcbcompose starts a
            # matched block from them. Off unless asked: a template is a starting pose, and on a
            # board whose blocks do not match the source it is noise.
            # THE OUTPUT OF THIS RUN, NEVER THE LAST ONE'S. pcbcompose exits before writing when
            # it refuses a plan (a part in two blocks, 2026-09-15); reading whatever file was
            # there applied the previous composition and scored it as this one -- an identical
            # scorecard for a different floorplan, and nothing said so.
            comp_p = ROOT / ".tmp" / f"{board}-compose.place.json"
            if comp_p.exists():
                comp_p.unlink()
            out = sh([f"{S}/kicadrun.py", "--board", board, "pcbcompose.py", f"boards/{board}/pcbplan.json", "--from", "@snap",
                      "-o", f".tmp/{board}-compose.place.json"] + (["--templates"] if getattr(a, "templates", False) else []),
                     ok=(0, 1))
            for l in out.splitlines():
                if l.startswith("  spine:") or l.startswith("  extent") or "twin(s)" in l:
                    print("     " + l.strip())
            if not comp_p.exists():
                print(out[-1500:])
                raise RuntimeError("pcbcompose refused the plan and wrote no composition (see above); "
                                   "nothing was placed")
            comp = json.loads(comp_p.read_text(encoding="utf-8"))
            # A COMPOSITION THAT DOES NOT FIT IS NOT A PLACEMENT. pcbcompose already exits 1 when
            # its tiles overlap, and this call passed ok=(0, 1) -- accepting the failure signal and
            # going on to write an illegal board (105 overlaps, 110 hard violations on avionics,
            # 2026-09-14). Read what it reported and stop on it.
            ovf = comp.get("_overflow_mm") or [0, 0]
            laps = comp.get("_tile_overlaps") or 0
            # tolerance is the packer's own 0.5 mm grid: a fit can come out GRID/2 past the
            # envelope and still be the pose that was checked. 0.01 stopped a board that fitted.
            if laps or ovf[0] > 0.25 or ovf[1] > 0.25:
                env = comp.get("_envelope_mm") or [0, 0]
                raise RuntimeError(
                    f"pcbcompose cannot fit this board: {laps} tile overlap(s), "
                    f"{ovf[0]:.1f} mm too wide and {ovf[1]:.1f} mm too tall for the usable "
                    f"{env[0]:.1f} x {env[1]:.1f} mm. Grow the outline, move parts to the other "
                    f"side, or re-block the design -- do not place over it.")
            sh([f"{S}/pcbplace_k.py", "--board", board, f".tmp/{board}-compose.place.json", "--apply"], "re-read OK", quiet=True)
            # THE STANDARD STEP AFTER ANY PLACEMENT WRITE (user, 2026-09-15): check every
            # courtyard, move the movable part of each overlapping pair, flag what cannot move.
            say(board, "4a tidy pass (rows aligned, runs pitched) then the overlap pass")
            td = sh([f"{S}/tidyrows_k.py", "--board", board, "--apply"], ok=(0, 1), quiet=True)
            for l in td.splitlines():
                if l.startswith("tidyrows"):
                    print("     " + l.strip()[:150])
            ov = sh([f"{S}/overlapfix_k.py", "--board", board, "--apply"], ok=tuple(range(0, 50)), quiet=True)
            for l in ov.splitlines():
                if l.startswith("overlapfix") or l.strip().startswith("FLAG"):
                    print("     " + l.strip()[:150])
            ext = comp["_extent_mm"]
        if a.fit_outline and not any(c.get("lock") for c in json.loads(p["pcb"].with_suffix(".snapshot.json").read_text(encoding="utf-8"))["components"]):
            # nothing is pinned by a human, so the outline is the seed's guess: fit it round the
            # COURTYARD extent (bodies, not pads: the choke can is 4x its pad span) with the margin,
            # 2 mm corners and, unless --holes 0, a mounting hole in each corner
            m = a.fit_margin
            for attempt in range(4):
                w, h = (ext[2] - ext[0]) + 2 * m, (ext[3] - ext[1]) + 2 * m
                sh([f"{S}/outlinegen_k.py", "--board", board, "--clear", "--apply"], ok=(0, 1), quiet=True)
                sh([f"{S}/outlinegen_k.py", "--board", board, "--rect", f"{w:.1f}x{h:.1f}", "--at", f"{ext[0] - m:.1f},{ext[1] - m:.1f}",
                    "--radius", "2", *(["--holes-in-corners", str(a.holes), "--margin", "4"] if a.holes else []), "--apply"], ok=(0, 1), quiet=True)
                if not a.holes:
                    break
                chk = sh([f"{S}/kicadrun.py", "--board", board, "placescore.py"], ok=(0, 1), quiet=True)
                clash = next((l for l in chk.splitlines() if l.strip().startswith("mounting-hole clash")), "")
                if clash.split()[2:3] == ["0"]:
                    break
                m += 1.5    # the holes move out with the outline, the parts stay
            say(board, f"4b outline fitted to the placement: {w:.0f} x {h:.0f} mm (margin {m:.1f})" + (f", {a.holes} mm corner holes" if a.holes else ""))
        ping_panel(board)
        say(board, f"5  placement gates")
        ps = sh([f"{S}/kicadrun.py", "--board", board, "placescore.py"], ok=(0, 1), quiet=True)   # 1 = hard violations, reported
        verdict = [l for l in ps.splitlines() if l.startswith("VERDICT")]
        print("      placescore:", verdict[0][:140] if verdict else "?")
        rt = sh([f"{S}/kicadrun.py", "--board", board, "--no-refresh", "routability.py", "--board", board, "--from", "@snap"], ok=(0, 1), quiet=True)
        rv = [l for l in rt.splitlines() if l.startswith("VERDICT")]
        print("      routability:", rv[0][:140] if rv else "?")
        td = sh([f"{S}/kicadrun.py", "--board", board, "--no-refresh", "tidyscore.py", "--out", f".tmp/{board}-tidy.json"], ok=(0, 1), quiet=True)
        tv = [l for l in td.splitlines() if l.startswith("TIDY")]
        print("      tidiness:   ", tv[0][:160] if tv else "?")
        if a.place_only:
            return {"board": board, "placed": True}
    # ---- 6 copper intent: the power copper is DRAWN (powerpoly_k: pad-fields + grid bars between
    # the high-current terminals) and poured NOW, before anything else exists on the board:
    # fan-out, ground vias and the router all treat it as what it is, and dsngen_k exports it
    # as (plane ...) so Freerouting connects the pins it covers and routes only the thin branches
    say(board, f"6  power copper: terminals + bars per high-current net")
    out = sh([f"{S}/powerpoly_k.py", "--board", board, "--write"], quiet=True)
    for line in out.splitlines():
        if line.startswith("  ") and ("mm2" in line or "nothing" in line or "!!" in line):
            print("     ", line.strip()[:170])
    plan = json.loads((p["dir"] / "powerpoly.plan.json").read_text(encoding="utf-8"))
    polygon_nets = {q["net"] for q in plan["pours"]}
    print(f"      {len(plan['pours'])} polygon(s), {len(plan.get('vias', []))} via(s) for: {', '.join(sorted(polygon_nets))}")
    if plan["pours"]:
        say(board, f"6a pour them (before fan-out, ground vias and routing)")
        sh([f"{S}/coppergen_k.py", "--board", board, str(p["dir"] / "powerpoly.plan.json"), "--apply"], ok=(0, 1), quiet=True)
        KicadCli().refill_zones(p["pcb"])   # FILLED now: fan-out and ground vias ask viaclear_k, which indexes the fills (a GND via inside a phase bar cut it in half, run 12)
    # ---- 6b fan-out: every fine-pitch part gets its escape stubs before any router runs
    say(board, f"6b fan-out of fine-pitch parts (locked escape stubs)")
    sh([f"{S}/fanout_k.py", "--board", board, "--apply", "--via"], ok=(0, 1))
    # ---- 6c ground vias BEFORE any router runs: when the outer layer carries no plane pour,
    # every GND pad needs its via to the inner plane, and it must be there before Freerouting
    # fills the space (placed after routing, 13 of 31 pads found no clear spot within 2 mm)
    plane_layers = (nc.get("plane") or {}).get("layers")
    no_top_pour = bool(plane_layers) and "F.Cu" not in plane_layers
    if no_top_pour:
        say(board, f"6c ground vias for every plane-net pad (the plane is on {', '.join(plane_layers)}; F.Cu has no pour)")
        sh([f"{S}/gndvias_k.py", "--board", board, "--apply", "--all", "--rounds", "1"], ok=(0, 1), quiet=True)
    if polygon_nets:
        KicadCli().refill_zones(p["pcb"])   # the fills now carry the fan-out and ground vias: dsngen exports the FILLED shapes
    # ---- 7 routing in order: power (polygon) nets first as LOCKED traces, then the classes
    board_nets = kb.net_names(p["pcb"])
    routable = {n for n in board_nets if not n.startswith("unconnected-")}
    planes = {kb.match_net(n, board_nets) or n for n in ((nc.get("plane") or {}).get("nets") or [])}
    poly_k = {kb.match_net(n, board_nets) or n for n in polygon_nets}
    groups = routing_groups(nc, board_nets, polygon_nets)
    if poly_k:
        groups.insert(0, {"name": "power (polygon nets)", "nets": sorted(poly_k), "lock": True})
        for g in groups[1:]:
            g["lock"] = g["lock"] and bool(((nc.get("hand_route_first") or {}).get("nets") or {}))
    k = KicadCli()
    for g in groups:
        if not g["nets"]:
            continue
        ignore = sorted((routable - set(g["nets"])) | planes)
        cap = ["--max-width", str(a.power_width)] if g["name"].startswith("power") else []
        say(board, f"7  route {g['name']}: {len(g['nets'])} net(s){' LOCKED' if g['lock'] else ''}"
              + (f" at <= {a.power_width} mm (the polygon carries the current)" if cap else ""))
        sh([f"{S}/freeroute_k.py", "--board", board, "--passes", str(a.fr_passes), "--ignore", ",".join(ignore),
            "--import", *cap, *(["--lock"] if g["lock"] else [])], ok=(0, 1), timeout=a.fr_timeout)
    say(board, f"7b plane pours + refill")
    sh([f"{S}/coppergen_k.py", "--board", board, "--gnd-pours", *(["--layers", ",".join(plane_layers)] if plane_layers else []), "--apply"],
       ok=(0, 1), quiet=True)
    k.refill_zones(p["pcb"])
    rep = k.drc(p["pcb"])
    left = unconnected_nets(rep)
    if no_top_pour or any(n in planes for n in left) or any(v.type == "starved_thermal" for v in rep.violations):
        say(board, f"7c plane pads -> gndvias_k" + (" --all (no plane pour on F.Cu: every GND pad gets its via)" if no_top_pour else ""))
        sh([f"{S}/gndvias_k.py", "--board", board, "--apply", *(["--all"] if no_top_pour else [])], ok=(0, 1), quiet=True)
        rep = k.drc(p["pcb"])
        left = unconnected_nets(rep)
    retry = sorted(n for n in left if n not in planes and n not in poly_k)   # polygon nets are done: their copper is the pour
    if retry:
        say(board, f"7d second Freerouting pass on the {len(retry)} net(s) still open")
        sh([f"{S}/freeroute_k.py", "--board", board, "--passes", str(2 * a.fr_passes), "--ignore", ",".join(sorted((routable - set(retry)) | planes)),
            "--import", "--max-width", str(a.power_width)], ok=(0, 1), timeout=a.fr_timeout)
        k.refill_zones(p["pcb"])
        rep = k.drc(p["pcb"])
        left = unconnected_nets(rep)
    sig_left = sorted(n for n in left if n not in planes)
    if sig_left:
        say(board, f"7c gridroute leftovers: {sig_left}")
        sh([f"{S}/kicadrun.py", "--board", board, "kicadboard.py", "--board", board], quiet=True)   # refresh .tmp/live-geom + all-pads
        plan_p = leftover_plan(board, set(sig_left))
        try:
            sh([f"{S}/kicadrun.py", "--board", board, "--no-refresh", "gridroute.py", "--plan", str(plan_p), "--nets", ",".join(sig_left),
                "--out", f".tmp/{board}-gridroute.plan.json"], ok=(0, 1))
            gp = json.loads((ROOT / ".tmp" / f"{board}-gridroute.plan.json").read_text(encoding="utf-8"))
            if gp.get("traces"):
                sh([f"{S}/tracegen_k.py", "--board", board, f".tmp/{board}-gridroute.plan.json", "--apply"], ok=(0, 1), quiet=True)
                k.refill_zones(p["pcb"])
        except Exception as e:  # noqa: BLE001
            print(f"      gridroute pass skipped: {e}")
    # ---- 8 stitch + final DRC
    say(board, f"8  stitching + silkscreen + refill + DRC")
    sh([f"{S}/stitchvias_k.py", "--board", board, "--apply"], ok=(0, 1), quiet=True)
    sh([f"{S}/silkname_k.py", "--board", board, "--apply"], ok=(0, 1), quiet=True)
    rep = k.drc(p["pcb"])
    hard = kb.drc_hard(rep)
    left = unconnected_nets(rep)
    st = board_stats(p["pcb"])
    score = {"board": board, "seed": seed, "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "seconds": round(time.time() - t0),
             "hard_errors": len(hard), "hard_by_type": {}, "unconnected_items": len(rep.unconnected),
             "unconnected_nets": left, "vias": st["vias"], "segments": st["segments"], "track_mm": st["track_mm"],
             "polygon_nets": sorted(polygon_nets), "routing_order": [g["name"] for g in groups]}
    for v in hard:
        score["hard_by_type"][v.type] = score["hard_by_type"].get(v.type, 0) + 1
    (p["dir"] / "route-score.json").write_text(json.dumps(score, indent=1), encoding="utf-8")
    fb = {"_doc": "written by autolayout_k after a routed run; pcbopt weights these nets next time",
          "nets": {n: {"unrouted": c, "vias": st["vias_per_net"].get(n, 0)} for n, c in left.items()}}
    for n, c in st["vias_per_net"].items():
        if n and n not in fb["nets"] and c >= 2:
            fb["nets"][n] = {"unrouted": 0, "vias": c}
    (p["dir"] / "route-feedback.json").write_text(json.dumps(fb, indent=1), encoding="utf-8")
    say(board, f"9  SCORE hard {score['hard_errors']} unconnected {score['unconnected_items']} "
          f"vias {score['vias']} track {score['track_mm']} mm ({score['seconds']} s)"
          + (f"  leftovers: {sorted(left)}" if left else ""))
    for t, n in sorted(score["hard_by_type"].items(), key=lambda kv: -kv[1])[:6]:
        print(f"      {n:4} {t}")
    return score


def rank(s: dict):
    return (s.get("hard_errors", 9e9), s.get("unconnected_items", 9e9), s.get("vias", 9e9), s.get("track_mm", 9e9))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--apply", action="store_true", help="work on the board itself instead of a lab copy")
    ap.add_argument("--candidates", type=int, default=1)
    ap.add_argument("--passes", type=int, default=4, help="pcbopt passes")
    ap.add_argument("--fr-passes", type=int, default=12, help="Freerouting optimisation passes per group")
    ap.add_argument("--fr-timeout", type=int, default=1200)
    ap.add_argument("--no-rotate", action="store_true")
    ap.add_argument("--legacy-floor", action="store_true",
                    help="place with pcbfloor + pcbopt (cost minimiser) instead of pcbcompose (the composition)")
    ap.add_argument("--holes", type=float, default=3.2, help="corner mounting holes on a fitted outline, mm (0 = none)")
    ap.add_argument("--no-fit-outline", dest="fit_outline", action="store_false",
                    help="keep the existing outline even when no part is locked (default: fit it to the placement)")
    ap.add_argument("--fit-margin", type=float, default=3.0)
    ap.add_argument("--density", type=float, default=0.55,
                    help="pcbfloor block-area / envelope-area when no outline constrains it (0.35 sprawled to 117 x 120 mm on n600)")
    ap.add_argument("--power-width", type=float, default=1.0,
                    help="routing width cap for polygon (power) nets; their copper is the polygon poured over the route")
    ap.add_argument("--route-only", action="store_true")
    ap.add_argument("--place-only", action="store_true")
    ap.add_argument("--templates", action="store_true",
                    help="start matched blocks from boards/<b>/block-templates.json (refplace_k: the human's measured slots)")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--keep", action="store_true", help="keep candidate copies")
    a = ap.parse_args()
    src = a.board
    if a.candidates <= 1:
        target = src if a.apply else f"_lab-{src}"
        if target != src:
            copy_board(src, target)
            print(f"working on a lab copy: boards/{target} (use --apply to work on {src} itself)")
        s = run_pipeline(target, a, a.seed)
        return 0 if s.get("placed") or (s["hard_errors"] == 0 and s["unconnected_items"] == 0) else 1
    scores = []
    for i in range(a.candidates):
        cand = f"_cand-{src}-{i}"
        copy_board(src, cand)
        print(f"\n=== candidate {i} (seed {a.seed + i}) ===")
        try:
            scores.append(run_pipeline(cand, a, a.seed + i))
        except Exception as e:  # noqa: BLE001
            print(f"candidate {i} failed: {e}")
    if not scores:
        return 1
    best = min(scores, key=rank)
    print("\n=== candidates ===")
    for s in sorted(scores, key=rank):
        print(f"  seed {s['seed']:3}  hard {s['hard_errors']:3}  unconnected {s['unconnected_items']:3}  vias {s['vias']:3}  "
              f"track {s['track_mm']:7.1f} mm  {'<- best' if s is best else ''}")
    target = src if a.apply else f"_lab-{src}"
    bp = kb.paths(best["board"])
    if target != src:
        copy_board(src, target)
    tp = kb.paths(target)
    shutil.copy(bp["pcb"], tp["pcb"])
    for name in ("powerpoly.plan.json", "route-score.json", "route-feedback.json"):
        if (bp["dir"] / name).exists():
            shutil.copy(bp["dir"] / name, tp["dir"] / name)
    print(f"best candidate (seed {best['seed']}) -> boards/{target}")
    if not a.keep:
        for s in scores:
            shutil.rmtree(kb.paths(s["board"])["dir"], ignore_errors=True)
    return 0 if best["hard_errors"] == 0 and best["unconnected_items"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
