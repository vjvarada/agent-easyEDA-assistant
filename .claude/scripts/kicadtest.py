#!/usr/bin/env python3
"""kicadtest.py -- the KiCad fork's end-to-end regression: one command that takes the 555 plan
through every stage on a scratch board and asserts each gate, so a change to any `*_k` script is
proven against the whole chain before it is trusted.

    python kicadtest.py                 # ~1 min: schematic -> board -> rules -> outline -> route ->
                                        #          pours -> stitch -> silk -> export, all asserted
    python kicadtest.py --keep          # leave boards/_smoke-555 for inspection
    python kicadtest.py --board <b>     # use another board's plan/lib as the fixture

Asserts: netlist == plan and ERC 0 (schgen_k); parity 0 (pcbgen_k/pcbupdate_k); rules file parses
(netrules_k --verify); ring closed (outlinegen_k); Freerouting 0 unrouted + KiCad DRC 0 hard
errors (freeroute_k --import); 0 unconnected after pours (coppergen_k); silk pass writes (silkname_k);
mfgexport_k produces the Gerber zip + BOM + CPL; the KiCad-mode solver regression passes; a
simulated hand edit is detected by schsync_k and the guard refuses schgen_k. Prints PASS/FAIL per
step; exit 1 on the first failure (the scratch board is kept for inspection then).
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SMOKE = "_smoke-555"


def sh(args: list[str], must: str | None = None, env: dict | None = None, ok_codes=(0,)) -> str:
    r = subprocess.run([sys.executable, *args], cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env={**os.environ, "AGENT_CACHE_DIR": str(HERE / "cache-kicad"), **(env or {})},
                       timeout=900)
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode not in ok_codes or (must and must not in out):
        raise AssertionError(f"{' '.join(Path(a).name for a in args[:3])}: exit {r.returncode}"
                             + (f", expected {must!r}" if must else "") + "\n" + out[-1500:])
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", default="555-astable-kicad", help="fixture board to copy plan/lib from")
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    src = ROOT / "boards" / a.board
    dst = ROOT / "boards" / SMOKE
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir()
    for f in ("plan.json", "netclasses.json", "sym-lib-table", "fp-lib-table"):
        if (src / f).exists():
            shutil.copy(src / f, dst / f)
    shutil.copytree(src / "lib", dst / "lib")
    for f in dst.glob("*-lib-table"):
        f.write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    S = str(HERE)
    b = SMOKE
    t0 = time.time()
    steps = [
        ("libraries", [f"{S}/kicadlib.py", "--board", b, "--from-plan", "metrics"], "measured"),
        ("plan -> IR", [f"{S}/schlayout.py", f"boards/{b}/plan.json", "-o", f"boards/{b}/ir.json"], "self-check PASS"),
        ("sheet: netlist == plan, ERC 0", [f"{S}/schgen_k.py", "--board", b], "MATCH; ERC: 0 error(s)"),
        ("solver regression (KiCad mode)", [f"{S}/schcheck.py", f"boards/{b}/ir.json"], "SOLVER REGRESSION: PASS"),
        ("board: parity 0", [f"{S}/pcbgen_k.py", "--board", b], "0 parity issue(s)"),
        ("rules: project + .kicad_dru", [f"{S}/netrules_k.py", "--board", b, "--apply"], "wrote"),
        ("rules verify (sentinel)", [f"{S}/netrules_k.py", "--board", b, "--verify"], "verify: OK"),
        ("outline + holes", [f"{S}/outlinegen_k.py", "--board", b, "--clear", "--apply"], None),
        ("outline drawn, ring closed", [f"{S}/outlinegen_k.py", "--board", b, "--rect", "30x30", "--at", "fit", "--radius", "2",
                                        "--holes-in-corners", "3.2", "--margin", "3", "--apply"], "ring closed; DRC invalid_outline: 0"),
        ("placement gates on the KiCad board", [f"{S}/kicadrun.py", "--board", b, "placescore.py"], "VERDICT"),
        ("Freerouting: 0 unrouted, import DRC clean", [f"{S}/freeroute_k.py", "--board", b, "--passes", "10", "--import"], "0 hard error(s)"),
        ("GND pours + refill: 0 unconnected", [f"{S}/coppergen_k.py", "--board", b, "--gnd-pours", "--apply", "--refill"], "0 unconnected, 0 hard error(s)"),
        ("stitching vias", [f"{S}/stitchvias_k.py", "--board", b, "--apply"], "stitching via(s)"),
        ("silkscreen", [f"{S}/silkname_k.py", "--board", b, "--apply"], "read back OK"),
        ("board sync (parity after everything)", [f"{S}/pcbupdate_k.py", "--board", b, "--apply"], "DRC parity issues: 0"),
        ("manufacturing export", [f"{S}/mfgexport_k.py", "--board", b, "--out", f".tmp/mfg-{b}", "--no-archive"], "cpl:"),
        ("health check", [f"{S}/kicadcheck.py", "--board", b, "--quiet"], None),
    ]
    try:
        for label, args, must in steps:
            t = time.time()
            # the health check exits 2 on warnings (a scratch board has no pcbplan) -- not a failure
            sh(args, must, ok_codes=(0, 2) if "kicadcheck" in args[0] else (0,))
            print(f"  PASS  {label}  ({time.time() - t:.1f} s)")
        # co-editing: simulate a hand edit, expect detection + guard refusal, then absorb
        import kicaddoc as kd
        sch = dst / f"{b}.kicad_sch"
        doc = kd.Sch(sch)
        for sym in doc.symbols():
            if kd.prop(sym, "Reference") == "R1":
                x, y, r = kd.at(sym); kd.set_at(sym, x + 2.54, y, r)
        doc.save(sch)
        out = sh([f"{S}/schsync_k.py", "--board", b, "changes"], "local edit(s) since the baseline", ok_codes=(1,))
        print("  PASS  hand edit detected by schsync_k")
        sh([f"{S}/schgen_k.py", "--board", b], "regenerating would revert them", ok_codes=(1,))
        print("  PASS  schgen_k guard refuses over un-absorbed edits")
        sh([f"{S}/schlayout.py", f"boards/{b}/plan.json", "--absorb", f"boards/{b}/live.json",
            "--absorb-out", f".tmp/{b}-absorbed.plan.json", "-o", f".tmp/{b}-absorbed.ir.json"], "exact: 7/7")
        print("  PASS  absorb reproduces the edited sheet exactly")

        # the write journal: every board write above should be in it, and the diff of the one that
        # imported the router's result must SEE the copper it added (a journal that reports nothing
        # is worse than none, because it reads as "nothing changed")
        import boardlog_k as bl
        ents = bl.entries(b)
        assert len(ents) >= 5, f"boardlog journalled only {len(ents)} write(s) for a full build"
        tools = " ".join(e["tool"] for e in ents)
        assert "pcbgen_k" in tools and "sesimport_k" in tools, f"boardlog missed a writer: {tools[:200]}"
        seen = 0
        for i, e in enumerate(ents):
            before = bl.pre_text(b, e["seq"])
            nxt = next((q for q in ents if q["seq"] > e["seq"] and q["file"] == e["file"]), None)
            after = bl.pre_text(b, nxt["seq"]) if nxt else None
            if before is None or after is None:
                continue
            d = bl.diff(bl.summarise(before), bl.summarise(after))
            if "sesimport_k" in e["tool"]:
                assert d["counts"].get("segment", [0, 0])[1] > 10, f"journal saw no routed copper: {d['counts']}"
                seen += 1
        assert seen, "no sesimport_k entry had a comparable later state"
        print("  PASS  boardlog journalled every write and saw the copper")

        # fillcheck on a KiCad board. A gate that has never FIRED is not a gate, so plant the exact
        # defect it exists for -- a netted gr_poly (no auto-clearance, unlike a zone) laid over a
        # foreign-net pad -- and require it to fail; then require it to pass without one.
        import os as _os
        import kicadsnap
        _os.environ["AGENT_CACHE_DIR"] = str(HERE / "cache-kicad")
        pcb_f = dst / f"{b}.kicad_pcb"
        snap = kicadsnap.snapshot(str(pcb_f))
        tgt = None
        for c in snap["components"]:
            if c.get("layer") == 1:
                for q in c["pads"]:
                    if q.get("net") and not q.get("hole"):
                        tgt = q
                        break
            if tgt:
                break
        assert tgt, "no netted top-side SMD pad to plant a fill short under"
        foreign = next((n for n in {str(q.get("net")) for c in snap["components"] for q in c["pads"]}
                        if n and n != str(tgt.get("net"))), None)
        assert foreign, "board has only one net"
        px, py = tgt["at_mm"]
        root = kd.parse(pcb_f.read_text(encoding="utf-8"))
        root = root[0] if isinstance(root, list) and root and isinstance(root[0], list) else root
        ring = [(px - 1.0, py - 1.0), (px + 1.0, py - 1.0), (px + 1.0, py + 1.0), (px - 1.0, py + 1.0)]
        root.append(kd.S("gr_poly", kd.S("pts", *[kd.S("xy", round(u, 4), round(v, 4)) for u, v in ring]),
                         kd.S("stroke", kd.S("width", 0), kd.S("type", kd.Sym("solid"))),
                         kd.S("fill", kd.Sym("yes")), kd.S("layer", "F.Cu"),
                         kd.S("net", foreign), kd.S("uuid", kd.new_uuid())))
        shorted = ROOT / ".tmp" / f"{b}-fillshort.kicad_pcb"
        _os.environ["KICAD_NO_BOARDLOG"] = "1"
        kd.save(shorted, root)
        del _os.environ["KICAD_NO_BOARDLOG"]
        env = {**_os.environ, "KICAD_PCB": str(shorted), "AGENT_CACHE_DIR": str(HERE / "cache-kicad")}
        r = subprocess.run([sys.executable, str(HERE / "fillcheck.py"), "--board", b],
                           capture_output=True, text=True, env=env, timeout=600)
        assert r.returncode == 1 and "SHORT" in r.stdout, \
            f"fillcheck did not see a planted fill short:\n{r.stdout[-500:]}"
        env["KICAD_PCB"] = str(pcb_f)
        r2 = subprocess.run([sys.executable, str(HERE / "fillcheck.py"), "--board", b],
                            capture_output=True, text=True, env=env, timeout=600)
        assert r2.returncode == 0, f"fillcheck failed on a clean board:\n{r2.stdout[-500:]}"
        shorted.unlink(missing_ok=True)
        print("  PASS  fillcheck catches a planted fill short and clears a clean board")

        # Logo counters. A `gr_poly` holds no hole, so the inside of an O has to be spliced into the
        # letter through a zero-width slit -- and the failure is invisible to every count and bbox we
        # had, so pin it with an AREA identity instead. Signed shoelace of a correctly fractured ring
        # is outer - hole (the bridge cancels), and a point in the counter must read OUTSIDE it.
        import easyedaimport_k as eei
        sq = lambda x0, y0, w: [(x0, y0), (x0 + w, y0), (x0 + w, y0 + w), (x0, y0 + w)]
        rings = [sq(0, 0, 10), sq(3, 3, 4)[::-1], sq(4, 4, 2)]     # letter, counter, island in it
        got = eei.fracture_rings(rings)
        assert len(got) == 2, f"expected letter + island, got {len(got)} outlines"
        areas = sorted(abs(eei._ring_area(r)) for r in got)
        assert abs(areas[0] - 4.0) < 1e-9, f"island area {areas[0]} != 4"
        assert abs(areas[1] - (100.0 - 16.0)) < 1e-9, f"letter area {areas[1]} != 84 (counter not cut)"
        letter = max(got, key=lambda r: abs(eei._ring_area(r)))
        assert not eei._in_ring((3.5, 3.5), letter), "the counter still fills"
        assert eei._in_ring((1.0, 1.0), letter), "the stroke stopped filling"
        print("  PASS  logo counters are cut out of the outline, island inside them kept")
    except AssertionError as e:
        print(f"  FAIL  {e}")
        print(f"scratch board kept at boards/{b}")
        return 1
    print(f"ALL PASS in {time.time() - t0:.0f} s")
    if not a.keep:
        shutil.rmtree(dst, ignore_errors=True)
        shutil.rmtree(ROOT / ".tmp" / f"mfg-{b}", ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
    sys.exit(main())
