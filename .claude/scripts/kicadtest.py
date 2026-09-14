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

        # A GENERATED SHEET LEAVES NOTHING HANGING -- checked HERE, while the sheet is still
        # exactly what schgen_k wrote, and before the co-editing steps below plant a hand edit on
        # purpose. Both of these are ERC *warnings*, so the "ERC 0 errors" step passes straight
        # over them and they accumulate unseen:
        #  * a promoted crossing-wire tail whose group was already named kept its wire and lost
        #    its port, leaving a 2.54 mm stub pointing at nothing -- 12 of them on Stratos 2
        #    comms, invisible at sheet zoom and real in the file;
        #  * a junction spur rounded to the nearest IR unit instead of the drawing GRID, which is
        #    a connection point no hand-drawn wire in eeschema can ever land on.
        import kicadcli as _kcl
        _rep = _kcl.KicadCli().erc(dst / f"{b}.kicad_sch")
        _loose = [v for v in _rep.violations if v.type == "unconnected_wire_endpoint"]
        _offgrid = [v for v in _rep.violations if v.type == "endpoint_off_grid"]
        assert not _loose, f"{len(_loose)} wire endpoint(s) left hanging by the generator"
        assert not _offgrid, f"{len(_offgrid)} endpoint(s) off the drawing grid"
        print("  PASS  the generated sheet leaves no loose or off-grid wire endpoint")

        # RUN IT HERE, before the planted hand edit below: from that point on the sheet is
        # deliberately out of step with the board, and this check would report the plant.
        # ... and the same thing end to end, which catches any other way of getting it wrong:
        # every pad on the generated board must carry the net the SCHEMATIC gives that REF.PIN.
        import kicadcli as _kcl2
        import kicaddoc as kd            # bound later in this function too; bind it before use
        _cli2 = _kcl2.KicadCli()
        _nl2 = _cli2.netlist(str(dst / f"{b}.kicad_sch"))
        _sch_of = {pin: n for n, pins in _nl2.items() for pin in pins}
        _pcb2 = kd.parse((dst / f"{b}.kicad_pcb").read_text(encoding="utf-8"))
        _wrong = []
        for _fp in kd.all_(_pcb2, "footprint"):
            _r = kd.prop(_fp, "Reference")
            for _pad in kd.all_(_fp, "pad"):
                _n2 = kd.first(_pad, "net")
                _have = str(_n2[-1]) if _n2 is not None and len(_n2) > 1 else ""
                _want = _sch_of.get(f"{_r}.{_pad[1]}")
                if _want and _have.lstrip("/") != _want.lstrip("/"):
                    _wrong.append((f"{_r}.{_pad[1]}", _have, _want))
        assert not _wrong, f"{len(_wrong)} pad(s) built on the wrong net: {_wrong[:4]}"
        print("  PASS  every pad carries the net the schematic gives its REF.PIN")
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
        # The schematic tidiness pass moves things that carry connectivity, and the failure mode is
        # SILENT: a shorted net is a legal schematic and ERC reports nothing, so the only witness is
        # a netlist diff. Both halves are asserted here, because a guard that has never FIRED is not
        # a guard -- first that the clearance check refuses a move it should refuse, then that a
        # real --apply leaves the netlist byte-identical.
        import schtidy_k as stk
        # two parallel stubs: sliding the left label right lands it on the right-hand wire
        wr = ((10.0, 0.0), (10.0, 20.0))
        segs = [((0.0, 5.0), (0.0, 9.0), ["wire"]), (wr[0], wr[1], ["other"])]
        pts = [(0.0, 5.0), (0.0, 9.0), wr[0], wr[1]]
        assert stk._clear_run((0.0, 5.0), (10.0, 5.0), segs[0][2], segs, pts) is None, (
            "clearance guard allowed a run whose ENDPOINT lands on another net's wire")
        assert stk._clear_run((0.0, 5.0), (0.0, 15.0), segs[0][2],
                              [((0.0, 12.0), (0.0, 18.0), ["third"])], []) is None, (
            "clearance guard allowed a collinear overlap, which MERGES the two wires")
        assert stk._clear_run((0.0, 5.0), (5.0, 5.0), segs[0][2], segs, pts) == 0, (
            "clearance guard refused a run that touches nothing")
        # ... and a proper X is COSTED, not refused: KiCad does not connect two wires that merely
        # cross (a T needs a junction), and refusing every crossing left `CANL` sitting ON three
        # of the GND wires it could not legally step over.
        assert stk._clear_run((0.0, 5.0), (12.0, 5.0), segs[0][2], segs, pts) == 1, (
            "a transverse crossing must be counted, not vetoed")
        # ... but a run through another wire's ENDPOINT is a T, not an X: KiCad bonds there, and
        # the sign test alone calls it a clean crossing.
        assert stk._clear_run((0.0, 5.0), (12.0, 5.0), segs[0][2],
                              [((10.0, 5.0), (10.0, 20.0), ["tee"])], []) is None, (
            "a run through another wire's endpoint was priced as a crossing; it BONDS there")
        # THE PIN KEY IS THE DESIGNATOR, NEVER THE PLAN ID. On a `semantic` board the two are
        # equal by construction, which is exactly why this survived: the smoke board above is
        # semantic and reported "parity 0" while stratos2-comms (numbered) built 24 pads on the
        # WRONG net -- `+4V0`, its 2.1 A GSM rail, came out as `LORA_NRESET`, and four nets never
        # reached the board at all. A test that only ever runs the case where two things are
        # equal cannot tell you which one the code used.
        import pcbgen_k as _pg
        _ir_n = {"parts": [{"id": "U3", "nets": {"34": "ir_gsm_rail"}}]}
        _refs_n = {"U3": "U5"}                      # numbered: plan U3 is the SHEET's U5 ...
        _live_n = {"U5.34": "+4V0", "U3.34": "LORA_NRESET"}   # ... and the sheet's U3 is another part
        _got_n = _pg.live_netnames(_ir_n, _refs_n, _live_n)
        assert _got_n == {"ir_gsm_rail": "+4V0"}, (
            f"board net names resolved by PLAN ID instead of designator: {_got_n} -- this is how "
            f"the GSM rail was built as LORA_NRESET")
        print("  PASS  board net names are looked up by designator, not plan id")

        # A PLAN KEY THAT MEANS SOMETHING TO THE BOARD MUST CROSS plan -> IR. Three flags have
        # now been dropped at that boundary (`dnp` on the mid-stack CAN terminator, and `silk`,
        # the "BRIDGE=BUS END" legend on the jumpers of the board that must ship bridged) -- and
        # the failure mode is fabricated copper that is silently missing an instruction, with
        # every gate green. The whitelist is the contract; this proves it is honoured.
        import schlayout as _sl
        import json as _json
        _irj = _json.loads((dst / "ir.json").read_text(encoding="utf-8"))
        _planj = _json.loads((dst / "plan.json").read_text(encoding="utf-8"))
        _pp = {q["id"]: q for b_ in _planj["blocks"] for q in b_.get("parts", [])}
        assert _sl.BOARD_PASSTHROUGH, "schlayout declares no board-facing passthrough keys"
        for _part in _irj["parts"]:
            for _k in _sl.BOARD_PASSTHROUGH:
                _want = (_pp.get(_part["id"]) or {}).get(_k)
                if _want is not None:
                    assert _part.get(_k) == _want, (
                        f"plan key {_k!r} on {_part['id']} was dropped compiling plan -> IR")
        print("  PASS  board-facing plan keys survive the plan -> IR boundary")


        print("  PASS  schtidy clearance guard refuses a bond and prices a crossing")

        # A LABEL'S BOX IS NOT JUST TEXT: it is a box, and somebody else's wire drawn through it
        # is the first thing a reader sees. Nothing modelled that -- `CANL` sat inside the stack
        # header's fan of GND wires with three of them through the chevron, while the text audit,
        # the symbol-body audit, ERC and the netlist all passed, because a wire crossing a BOX is
        # not a wire crossing a NET.
        _root = kd.parse((dst / f"{b}.kicad_sch").read_text(encoding="utf-8"))
        _its = stk.items(_root)
        _lab = next(q for q in _its if q["kind"] == "label")
        _lx, _ly, _lr = _lab["at"]
        _bx = _lab["box"]
        # ACROSS the box, PERPENDICULAR to the text and three quarters along it -- so it is nowhere
        # near the anchor. A wire through the anchor would be a wire this label is CONNECTED to,
        # which is not the defect: a label's own net running under it is how every stub is drawn.
        if int(_lr) % 180 == 0:
            _t = _bx[0] + 0.75 * (_bx[2] - _bx[0])
            _cross = [kd.S("wire", kd.S("pts", kd.S("xy", _t, _bx[1] - 2.0),
                                        kd.S("xy", _t, _bx[3] + 2.0)), kd.S("uuid", kd.new_uuid()))]
        else:
            _t = _bx[1] + 0.75 * (_bx[3] - _bx[1])
            _cross = [kd.S("wire", kd.S("pts", kd.S("xy", _bx[0] - 2.0, _t),
                                        kd.S("xy", _bx[2] + 2.0, _t)), kd.S("uuid", kd.new_uuid()))]
        assert not stk.label_on_wire(_root), "the clean sheet already has a label on a wire"
        _root.extend(_cross)
        _hit = stk.label_on_wire(_root)
        assert any(q[0]["text"] == _lab["text"] for q in _hit), (
            f"a wire drawn through {_lab['text']}'s box was not seen: {_hit}")
        assert stk.clashes_split(_root)[0] >= 1, "label-on-wire is missing from the ONE verdict"
        print("  PASS  a foreign wire through a label's box is an overlap")

        # A FRAME MUST CONTAIN WHAT IT FRAMES. Its bbox comes from schlayout, which sizes a block
        # from its PARTS -- it cannot know about the outward stub at every pin, the net name at
        # the end of it or the collector rail that gathers a multi-pin net. On Stratos 2 comms the
        # stack header's GND rail ran 6.35 mm past its block and the frame line was drawn straight
        # through eight wires and both `CANL` boxes.
        _root = kd.parse((dst / f"{b}.kicad_sch").read_text(encoding="utf-8"))   # without the plant
        _rects = [n for n in _root if isinstance(n, list) and kd.tag(n) == "rectangle"]
        assert _rects, "the generated sheet has no block frames, so this proves nothing"
        _cut = []
        for _r in _rects:
            _s0 = kd.atoms(kd.first(_r, "start"))
            _e0 = kd.atoms(kd.first(_r, "end"))
            _f = (min(float(_s0[0]), float(_e0[0])), min(float(_s0[1]), float(_e0[1])),
                  max(float(_s0[0]), float(_e0[0])), max(float(_s0[1]), float(_e0[1])))
            for _p, _q, _n in stk.wire_segs(_root):
                _pi = _f[0] <= _p[0] <= _f[2] and _f[1] <= _p[1] <= _f[3]
                _qi = _f[0] <= _q[0] <= _f[2] and _f[1] <= _q[1] <= _f[3]
                if _pi != _qi:
                    _cut.append((_f, _p, _q))
        assert not _cut, f"a block frame line is drawn through {len(_cut)} wire(s): {_cut[:2]}"
        print("  PASS  no block frame line is drawn through a wire")

        # A LABEL MUST POINT AWAY FROM ITS OWN STUB. `promote_crossings` negated the direction at
        # one end of every promoted tail, so that end's name printed along the very wire it names
        # and on into whatever lay beyond -- the `CANL` and `CANH` boxes at the stack header sat
        # across the fan of GND wires that way. Same net, so no connectivity check could object.
        _root = kd.parse((dst / f"{b}.kicad_sch").read_text(encoding="utf-8"))
        _segs = stk.wire_segs(_root)
        assert not stk.label_on_wire(_root), "a generated label already lies on a wire"
        def _parallel(q):
            """A label whose stub runs ALONG its text, so flipping the box lands it on the stub.
            A horizontal name on a vertical stub cannot be turned onto its own wire at all."""
            run = stk.own_stub_run(_segs, q["at"][0], q["at"][1])
            if run is None:
                return False
            (ax, ay), (bx2, by2) = run
            return (abs(by2 - ay) < 1e-6) == (int(q["at"][2]) % 180 == 0)
        _lab2 = next((q for q in stk.items(_root) if q["kind"] == "label" and _parallel(q)), None)
        assert _lab2 is not None, "no label on this sheet has a stub along its own text to test"
        stk._flip_side(_lab2["node"])                    # turn its box back down its own stub
        assert any(q[0]["text"] == _lab2["text"] for q in stk.label_on_wire(_root)), (
            f"{_lab2['text']} was turned back over its own stub and nothing saw it")
        print("  PASS  a label turned back over its own stub is an overlap")

        # THE CHAIN, NOT ONE TOOL. The frame refit was first written as a step of schgen_k and ran
        # last -- last WITHIN schgen_k. `schannotate_k --apply` then re-tidied the sheet, slid a
        # `CANL` port 6 mm further out and saved, and the frame no longer held its own drawing:
        # the user pointed at the same blue line a second time. A rule enforced by one writer is
        # not enforced, so the assertion is on the sheet the LAST writer leaves behind.
        _r = subprocess.run([sys.executable, str(HERE / "schannotate_k.py"), "--board", b,
                             "--apply"], cwd=str(ROOT), capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=900)
        assert _r.returncode == 0, "schannotate_k --apply failed: " + _r.stdout[-800:]
        _root = kd.parse((dst / f"{b}.kicad_sch").read_text(encoding="utf-8"))
        _fc = stk.frame_clashes(_root)
        assert not _fc, ("after the whole chain a frame line cuts through "
                         f"{len(_fc)} thing(s): {[q[0]['text'] for q in _fc][:4]}")
        print("  PASS  the frames still hold their drawing after the LAST writer in the chain")

        sch_t = dst / f"{b}.kicad_sch"
        import kicadcli as kcl
        _cli = kcl.KicadCli()
        net_before = {k: sorted(v) for k, v in _cli.netlist(str(sch_t)).items()}
        # PLANT the defect this pass exists for, or the checks below prove nothing. A designator is
        # dropped onto a live label: relievable (the label can slide out along its own stub, the
        # designator can move anywhere) and it exercises the dangerous path, which is the one that
        # moves a wire. Two labels stacked at the SAME point would not do -- neither can escape
        # along its own stub, schtidy correctly refuses, and the test would prove only that.
        doc_t = kd.Sch(sch_t)
        lab0 = next(n for n in doc_t.root if isinstance(n, list)
                    and kd.tag(n) in ("label", "global_label"))
        la = kd.atoms(kd.first(lab0, "at"))
        ref0 = next(pr for sym in doc_t.symbols() for pr in kd.all_(sym, "property")
                    if str(pr[1]) == "Reference" and not str(pr[2]).startswith("#"))
        kd.first(ref0, "at")[1:] = [float(la[0]), float(la[1]), 0.0]
        doc_t.save(sch_t)
        seen_p = subprocess.run([sys.executable, str(HERE / "schtidy_k.py"), "--board", b,
                                 "--sch", str(sch_t)], cwd=str(ROOT), capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=900)
        assert "0 overlap" not in seen_p.stdout, (
            "schtidy did not SEE a planted overlap: " + seen_p.stdout[-500:])
        print("  PASS  schtidy sees a planted text overlap")
        r = subprocess.run([sys.executable, str(HERE / "schtidy_k.py"), "--board", b,
                            "--sch", str(sch_t), "--apply"],
                           cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=900)
        assert r.returncode in (0, 1), "schtidy --apply failed: " + r.stdout[-800:]
        assert "REVERTED" not in r.stdout, "schtidy changed connectivity: " + r.stdout[-800:]
        assert "relieved 0," not in r.stdout, "schtidy relieved nothing: " + r.stdout[-600:]
        net_after = {k: sorted(v) for k, v in _cli.netlist(str(sch_t)).items()}
        assert net_before == net_after, "schtidy --apply changed the netlist"
        print("  PASS  schtidy relieves a planted overlap with the netlist identical")

        # a dry run must not touch the board's own co-editing state
        meta_p = dst / f"{b}.sheetmeta.json"
        base_p = dst / "baseline.json"
        stamp = [q.read_text(encoding="utf-8") if q.exists() else "" for q in (meta_p, base_p)]
        # --force because an earlier step deliberately hand-edited this sheet and the wipe guard
        # is doing its job; the point here is only that writing ELSEWHERE touches no board metadata
        sh([f"{S}/schgen_k.py", "--board", b, "--force",
            "--out", str(ROOT / ".tmp" / f"{b}-dry.kicad_sch")], "dry run")
        now = [q.read_text(encoding="utf-8") if q.exists() else "" for q in (meta_p, base_p)]
        assert stamp == now, "schgen_k --out elsewhere still rewrote the board's sheetmeta/baseline"
        print("  PASS  schgen_k --out elsewhere leaves board metadata alone")
        # Net RE-SPELL. Global-label terminators name a net "X" where a local label named it "/X",
        # and on these boards a net reference is a NAME with no index indirection -- so renaming the
        # pads alone SPLITS the net from its own tracks. n600 went 8 unconnected -> 31 that way with
        # schematic parity reading 0 and no DRC error naming the cause. Assert the rename is total,
        # and that it refuses to merge two nets that genuinely both exist.
        import kicadboard as kbb
        root = kd.parse('(kicad_pcb (net 1 "/LSS") (segment (net "/LSS")) '
                        '(footprint "x" (pad "1" (net "/LSS"))) (zone (net "/LSS")))')
        root = root[0] if isinstance(root, list) and root and isinstance(root[0], list) else root
        assert len([q for q in kd.walk(root, "net")]) == 4
        hits = kbb.rename_nets(root, {"/LSS": "LSS"})
        assert hits == 4, f"rename reached only {hits} of 4 net references"
        left = [kd._net_ref(q)[1] for q in kd.walk(root, "net")]
        assert left == ["LSS"] * 4, f"rename left something behind: {left}"
        assert kbb.slash_rename({"/LSS"}, ["LSS"]) == {"/LSS": "LSS"}
        assert kbb.slash_rename({"/LSS", "LSS"}, ["LSS"]) == {}, (
            "slash_rename would have merged two nets that both exist on the board")
        print("  PASS  net re-spell is total, and refuses to merge two existing nets")
        # Annotation. Two properties carry the weight: values must READ like values, and a
        # designator must be PERMANENT -- it is what the silkscreen, the BOM and the CPL say, and
        # on a fabricated board it is what the copper in someone's hand says.
        import schannotate_k as san
        assert san.eng(1e-7, "F") == "100nF", san.eng(1e-7, "F")
        assert san.eng(1.5e-11, "F") == "15pF", san.eng(1.5e-11, "F")
        assert san.eng(1e-5, "F") == "10uF", san.eng(1e-5, "F")
        assert san.eng(12e6, "Hz", 3) == "12MHz", san.eng(12e6, "Hz", 3)
        assert san.eng(10000.0, "") == "10k", san.eng(10000.0, "")
        assert san.value_from_query("capacitor 100nF 0402 16V X7R") == "100nF"
        assert san.value_from_query("10k 0402") == "10k"
        # STABILITY: an id that already has a designator keeps it, whatever else changes
        parts = {"C_A": {}, "C_B": {}, "R_A": {}}
        prev = {"C_B": {"ref": "C7"}}
        got = san.assign("x", parts, "numbered", prev)
        assert got["C_B"] == "C7", f"a fabricated part was renumbered: {got}"
        assert got["C_A"] != "C7" and got["R_A"].startswith("R"), got
        again = san.assign("x", dict(parts, C_C={}), "numbered",
                           {k: {"ref": v} for k, v in got.items()})
        assert all(again[k] == got[k] for k in got), f"adding a part renumbered its neighbours: {again}"
        assert san.assign("x", parts, "semantic", {})["C_A"] == "C_A"
        print("  PASS  values read as values; a designator once assigned is never reassigned")

        # A property's rotation is RELATIVE to its symbol. Reading the stored angle alone measured
        # 85% of Stratos 2's text in the wrong orientation and called a sheet with visible
        # Reference-over-Value collisions clean.
        rot_sheet = kd.parse('(kicad_sch (symbol (at 0 0 90) '
                             '(property "Reference" "C_5V" (at 0 0 0) (effects (font (size 1.27 1.27)))) '
                             '(property "Value" "100nF" (at 0 2.54 0) (effects (font (size 1.27 1.27))))))')
        rot_sheet = rot_sheet[0] if isinstance(rot_sheet, list) and rot_sheet and isinstance(rot_sheet[0], list) else rot_sheet
        its = [q for q in stk.items(rot_sheet) if q["kind"] == "prop"]
        assert len(its) == 2, its
        assert all(q["at"][2] == 90 for q in its), f"property orientation ignored its symbol: {its}"
        assert stk.clashes(its), "the rotated Reference/Value collision was not seen"
        print("  PASS  property text is measured in the orientation it is DRAWN")
        # A shaped label's BOX SIDE comes from `justify`, not from the angle: KiCad never draws
        # label text upside down, so rot 0 and 180 render identically and so do 90 and 270 (E12.8,
        # verified by rendering all eight combinations). Writing `justify left` unconditionally
        # made every port extend +x whatever direction was asked for, so a port on a right-hand
        # pin ran back across the pin numbers into the symbol -- invisible to the netlist, to ERC
        # and to a text-vs-text overlap check alike.
        import kicadsch as _ks
        bb = _ks.SheetBuilder("just")
        for rot, want_angle, want_just in ((0, 0, "left"), (180, 0, "right"),
                                           (90, 90, "left"), (270, 90, "right")):
            nd = bb.label("N", 10.0, 10.0, rot, kind="global", shape="bidirectional")
            ang = kd.atoms(kd.first(nd, "at"))[2]
            ju = [str(v) for v in kd.atoms(kd.first(kd.first(nd, "effects"), "justify"))]
            assert int(ang) == want_angle, f"rot {rot}: angle {ang} != {want_angle}"
            assert want_just in ju, f"rot {rot}: justify {ju} lacks {want_just}"
        print("  PASS  a port's box side follows the direction asked for, not just the angle")
        # ... and it carries NO vertical justify. `bottom` puts the text's baseline on the anchor
        # while KiCad centres the chevron BOX on it, so the glyphs ride up and the box's own top
        # edge cuts through them -- every port on the sheet read as text overflowing its box.
        for rot in (0, 90, 180, 270):
            nd = bb.label("N", 20.0, 20.0, rot, kind="global", shape="bidirectional")
            ju = [str(v) for v in kd.atoms(kd.first(kd.first(nd, "effects"), "justify"))]
            assert not ({"top", "bottom"} & set(ju)), f"rot {rot}: vertical justify {ju}"
        print("  PASS  a port's text is centred in its own box")

        # A PROPERTY's box side comes from justify too, and its symbol's rotation FLIPS the
        # justify (KiCad never draws text upside down). Every one of Stratos 2 comms' 1798
        # properties carries `justify left`, and modelling them all as CENTRED put every box half
        # a text-length away from its text -- `GND` printed straight through `C_VCCB` while the
        # audit called the sheet clean. 93 real overlaps were invisible that way.
        for srot, prot, want in ((0, 0, 0), (90, 0, 90), (180, 0, 180), (270, 0, 270)):
            nd = kd.parse(f'(property "Value" "GND" (at 0 0 {prot}) '
                          f'(effects (font (size 1.27 1.27)) (justify left)))')
            nd = nd[0] if isinstance(nd[0], list) else nd
            got = stk.prop_dir(srot, prot, nd)
            assert got == want, f"symbol {srot} + prop {prot}: box side {got} != {want}"
        nd = kd.parse('(property "Value" "GND" (at 0 0 0) (effects (font (size 1.27 1.27))))')
        nd = nd[0] if isinstance(nd[0], list) else nd
        assert stk.prop_dir(0, 0, nd) is None, "a property with no justify is centred, not sided"
        cross = kd.parse('(kicad_sch '
                         '(symbol (at 0 0 90) (property "Reference" "C_VCCB" (at 0 6.0 0) '
                         '  (effects (font (size 1.27 1.27)) (justify left)))) '
                         '(symbol (at 2 0 180) (property "Value" "GND" (at 2.0 1.0 0) '
                         '  (effects (font (size 1.27 1.27)) (justify left)))))')
        cross = cross[0] if isinstance(cross[0], list) else cross
        assert stk.clashes(stk.items(cross)), "text crossing at right angles read as no overlap"
        print("  PASS  a property's box follows justify, flipped by its symbol's rotation")

        # ONE definition of the verdict. relieve() once tallied only clashes() and dropped the
        # label-on-symbol half, and report() kept a third copy that predated prop_on_symbol -- so
        # the generator printed "0 left" on a sheet the CLI then called 1, and vice versa.
        import inspect
        for fn in (stk.report, stk._relieve_once, stk.relieve):
            src = inspect.getsource(fn)
            assert "clashes_split" in src, (
                f"{fn.__name__} states the overlap verdict itself instead of using clashes_split")
        # ... and the verdict has to KNOW about every class of object that is drawn. Each one that
        # was missing had the same symptom -- the sheet reported clean while a reader could point
        # at the defect: text-on-text alone missed ports sitting on IC pin numbers, that missed
        # names printed across wires, and that missed a frame line cutting through both.
        _verdict = inspect.getsource(stk.clashes_split)
        for _cls in ("clashes", "label_on_symbol", "prop_on_symbol", "label_on_wire",
                     "frame_clashes"):
            assert _cls in _verdict, f"clashes_split does not include {_cls}"
        # and the repair for the frame half must be reached through relieve(), because relieve()
        # is what every writer in the chain calls -- see the chain step below
        assert "fit_frames" in inspect.getsource(stk.relieve), (
            "relieve() does not refit the frames, so only whoever calls fit_frames directly gets it")
        import schgen_k as _sgk
        assert "fit_frames" not in inspect.getsource(_sgk.Generator), (
            "schgen_k keeps its own copy of the frame rule; it is not the last writer to the sheet")
        print("  PASS  the overlap verdict is defined in exactly one place, over every class")

        # A power symbol IS its glyph, and the pin is at the origin, so a fixed property offset
        # lands the net name inside its own arrow as soon as the symbol is rotated: 69 of Stratos
        # 2 comms' 180 power texts printed through their own glyph, and the overlap audit cannot
        # see it because power symbols are deliberately excluded as obstacles.
        pb = _ks.SheetBuilder("pwr")
        for prot in (0, 90, 180, 270):
            nd = pb.power("GND", 50.0, 50.0, prot)
            sym = next(q for q in kd.all_(kd.first(pb.root, "lib_symbols"), "symbol")
                       if str(q[1]) == str(kd.first(nd, "lib_id")[1]))
            pts = [_ks.pin_world(float(kd.atoms(xy)[0]), float(kd.atoms(xy)[1]), 50.0, 50.0, prot, None)
                   for sub in kd.walk(sym, "polyline") for xy in kd.all_(kd.first(sub, "pts"), "xy")]
            if not pts:
                continue
            glyph = (min(q[0] for q in pts), min(q[1] for q in pts),
                     max(q[0] for q in pts), max(q[1] for q in pts))
            pr = next(q for q in kd.all_(nd, "property") if str(q[1]) == "Value")
            px, py, _pr = stk._at(pr)
            box = stk.text_box("GND", px, py, 0, centre=stk.prop_dir(prot, 0, pr) is None)
            assert not stk.overlap(box, glyph, pad=0.0), (
                f"power symbol at {prot}: its name prints over its own glyph")
        print("  PASS  a power symbol's name never prints over its own glyph")

        # A SYMBOL'S NAME LIVES IN TWO PLACES and KiCad reads the one that is easy to forget: the
        # reference is in the `(instances ...)` block, and the `Reference` property is display
        # text. Setting only the property renamed nothing -- 112 of the comms board's 124 symbols
        # said `C18` in the property and `C_IO1` in the instance, and the sheet netlisted, rendered
        # and exported as `C_IO1`. `--style numbered` had never renumbered anything.
        import schannotate_k as _san
        pb2 = _ks.SheetBuilder("refs")
        nd2 = pb2.power("GND", 10.0, 10.0, 0)
        inst = [str(r[1]) for r in kd.walk(kd.first(nd2, "instances"), "reference")]
        assert inst and inst[0] == kd.prop(nd2, "Reference"), (
            f"instances says {inst} but the property says {kd.prop(nd2, 'Reference')!r}")
        for sym in kd.all_(kd.parse(sch.read_text(encoding="utf-8")), "symbol"):
            r = kd.prop(sym, "Reference") or ""
            ins = kd.first(sym, "instances")
            got = [str(q[1]) for q in kd.walk(ins, "reference")] if ins is not None else []
            assert not got or got[0] == r, f"{r}: instances says {got}"
        print("  PASS  a symbol's reference agrees with its instances block")

        # IDENTITY IS STAMPED, NOT INFERRED. Matching a plan id to "the symbol whose Reference
        # equals it" is only true while references ARE plan ids; once they are designators it
        # silently picks a different part -- the SIM holder's part number was written onto the
        # u.FL antenna connector that way, with the netlist, ERC and the BOM all still passing.
        symA, symB = ["symA"], ["symB"]                  # stand-ins; _claim only checks identity
        by_ref = {"J3": symA, "J5": symB}
        claimed = set()
        got_a = _san._claim(by_ref, {}, claimed, "J3", "J2")
        got_b = _san._claim(by_ref, {}, claimed, "J5", "J3")
        assert got_a is symA and got_b is symB, "a renumber cross-claimed another part's symbol"
        by_plan = {"J3": symA, "J5": symB}
        claimed = set()
        assert _san._claim({"J3": symB}, by_plan, claimed, "J3", "J2") is symA, "Plan ID must win"
        planned = [sym for sym in kd.all_(kd.parse(sch.read_text(encoding="utf-8")), "symbol")
                   if not (kd.prop(sym, "Reference") or "#").startswith("#")]
        assert planned and all(kd.prop(sym, "Plan ID") for sym in planned), (
            "the generator must stamp Plan ID on every placed symbol")
        print("  PASS  a symbol carries its plan id, and a renumber cannot cross-claim")

        # Two parts may never resolve to one designator: KiCad would netlist them as one component
        # and the BOM would lose the other.
        seen_ref = {}
        for _pid, _r in _san.designators(b).items():
            assert _r not in seen_ref, f"{seen_ref[_r]!r} and {_pid!r} both resolve to {_r!r}"
            seen_ref[_r] = _pid
        print("  PASS  no two plan ids resolve to the same designator")
        # THE PANEL'S SVG FOLD IS ONLY SAFE WHILE THE FILL CHECK HOLDS. Concatenating a group's
        # one-path-per-segment into subpaths of a single path is identical *for a stroke with no
        # fill* -- linecap and linejoin are per-subpath, so there is nothing to interact. Let it
        # fold a FILLED group and overlapping subpaths start cancelling under the fill rule, which
        # would quietly redraw pin circles and power-symbol bodies. Nothing else checks this.
        import kicadpreview as _kp
        _stroke = ('<svg><title>t</title>'
                   '<g style="fill:none; stroke:#840000; stroke-width:0.15;">'
                   '<path d="M1 1\nL2 2\n" /><path d="M2 2\nL3 3\n" /></g></svg>')
        _folded = _kp.fold_svg(_stroke)
        assert _folded.count('<path') == 1, "a stroke-only group must fold to ONE path"
        assert 'M1 1 L2 2 M2 2 L3 3' in _folded, f"fold lost or reordered geometry: {_folded}"
        assert 'stroke-width:0.15' in _folded, "hoisting styles to a class dropped a declaration"
        assert 'style="fill:none' not in _folded, "the repeated style string was not hoisted"

        _filled = ('<svg><title>t</title>'
                   '<g style="fill:#009600; stroke:#000;">'
                   '<path d="M1 1 L2 2" /><path d="M2 2 L3 3" /></g></svg>')
        assert _kp.fold_svg(_filled).count('<path') == 2, (
            "a FILLED group must never be folded -- subpaths would interact through the fill rule")

        _nested = ('<svg><title>t</title><g style="fill:none; stroke:#006464;">'
                   '<g class="stroked-text"><path d="M1 1 L2 2" /><path d="M2 2 L3 3" /></g>'
                   '</g></svg>')
        assert _kp.fold_svg(_nested).count('<path') == 1, (
            "fill:none must be INHERITED into a nested group, or glyph strokes never fold")
        print("  PASS  the panel folds stroke-only svg groups and refuses to fold filled ones")

        # AN INHERITED MECHANICAL POSITION IS ONE SIGN AWAY FROM UNMATEABLE. placement-constraints
        # states positions board-centre, y UP (the frame the ICD and the EasyEDA drawings use);
        # a .kicad_pcb is absolute, y DOWN. Get that flip wrong and the stack connector lands
        # mirrored about the board's waist -- every render still looks right, DRC is silent, and
        # the boards do not go together. Nothing else in the chain checks it.
        import pcbplace_k as _pp
        _pcb = kd.Pcb(dst / f"{b}.kicad_pcb")
        _cx, _cy = _pp.outline_centre(_pcb)
        _plan = _pp.plan_from_constraints(_pcb, {"placements": [
            {"designator": "X1", "at": [2.0, 10.0], "rotation": 0},
            {"designator": "X2", "at": [-3.0, -4.0]},
        ]})
        _got = {q["designator"]: q["at"] for q in _plan["placements"]}
        assert _got["X1"] == [round(_cx + 2.0, 3), round(_cy - 10.0, 3)], (
            f"y must NEGATE going to KiCad, not carry through: {_got['X1']}")
        assert _got["X2"] == [round(_cx - 3.0, 3), round(_cy + 4.0, 3)], (
            f"the flip must hold for a negative y too: {_got['X2']}")
        assert "locked" in _pp.KNOWN, "a constraints entry carries `locked`; the plan must accept it"

        # A lock is what makes an inherited position safe to hand to the placement engine, and
        # every solver here skips a locked footprint by contract -- so it has to actually land in
        # the file, and it has to be removable.
        _ref = next(_pp.kp.footprint_info(f)["ref"] for f in _pcb.footprints())
        _pp.set_lock(_pcb, {_ref: True})
        _fp = next(f for f in _pcb.footprints() if _pp.kp.footprint_info(f)["ref"] == _ref)
        assert kd.first(_fp, "locked") is not None, "set_lock did not write the lock"
        _pp.set_lock(_pcb, {_ref: False})
        _fp = next(f for f in _pcb.footprints() if _pp.kp.footprint_info(f)["ref"] == _ref)
        assert kd.first(_fp, "locked") is None, "set_lock could not remove a lock"
        print("  PASS  an inherited placement flips y into the KiCad frame, and locks stick")

        # A RENDER THAT FRAMES THE OUTLINE HIDES EVERY PART NOT YET ON THE BOARD. pcbgen_k seeds
        # unplaced parts outside the outline, so framing Edge.Cuts cropped 129 of 135 footprints
        # away and the picture read as an empty board -- the one failure mode a picture cannot
        # report about itself. And a hole is drawn in the colour of the BOARD: a non-plated hole's
        # pad and drill are the same diameter, so the fill landed on a zero-width annulus and all
        # four M3 holes rendered as bare background. Both were invisible to every other gate.
        import boardview_k as _bv
        _bpcb = kd.Pcb(dst / f"{b}.kicad_pcb")
        _ob = _bv.outline_bbox(_bpcb)
        assert _ob, "the scratch board should have an outline by now"
        _all = _bv.board_bbox(_bpcb, "all")
        _out = _bv.board_bbox(_bpcb, "outline")
        assert _out == _ob, "--fit outline must frame exactly the Edge.Cuts extent"
        assert (_all[0] <= _ob[0] + 1e-6 and _all[1] <= _ob[1] + 1e-6
                and _all[2] >= _ob[2] - 1e-6 and _all[3] >= _ob[3] - 1e-6), (
            f"--fit all must CONTAIN the outline, got {_all} vs outline {_ob}")

        # plant a part far outside and the default view must grow to hold it
        _far = next(f for f in _bpcb.footprints())
        _fx, _fy = kd.at(_far)[0], kd.at(_far)[1]
        _atn = kd.first(_far, "at")
        _atn[1], _atn[2] = _ob[2] + 60.0, _ob[3] + 40.0
        _grown = _bv.board_bbox(_bpcb, "all")
        assert _grown[2] >= _ob[2] + 59.0 and _grown[3] >= _ob[3] + 39.0, (
            f"a part 60 mm off the board must still be framed, got {_grown}")
        _rep = _bv.outside_report(_bpcb)
        assert "outside the board outline" in _rep.lower(), (
            f"the renderer must SAY that parts are off the board, not just draw them; got {_rep!r}")
        _atn[1], _atn[2] = _fx, _fy

        # a hole must be distinguishable from the board it is drilled in
        assert _bv.HOLE == _bv.BG, "this guard assumes a hole is painted in the board colour"
        assert _bv.HOLE_RIM != _bv.HOLE, "a hole drawn in the board colour needs a visible rim"
        # Silk TEXT is not the designator. A legend attached to a footprint so it reaches the
        # silkscreen Gerber (`BRIDGE=BUS END` beside a solder jumper that must ship bridged) was
        # in the file, in the Gerber, and invisible in every picture we check the board with.
        _sil = _bv.silk_texts(_bpcb)
        assert isinstance(_sil, list), "silk_texts must return a list"
        _plant = next(f for f in _bpcb.footprints())
        _li = _plant.index(kd.first(_plant, "layer"))
        _plant.insert(_li + 1, kd.S("fp_text", kd.Sym("user"), "BRIDGE=BUS END",
                                    kd.S("at", 0, 2.2, 0), kd.S("layer", "F.SilkS")))
        _after = _bv.silk_texts(_bpcb)
        assert len(_after) == len(_sil) + 1, "a silk fp_text must be picked up for drawing"
        assert any(t[0] == "BRIDGE=BUS END" for t in _after), "the legend's text was lost"
        kd.remove_children(_plant, "fp_text")
        print("  PASS  the board render frames what is drawn, a hole is visible, silk text prints")

        # A CACHE TOKEN MUST NAME THE BYTES. The panel serves artifact URLs `immutable` for a
        # year, so the token in the URL is a promise that those bytes never change. A rebuild
        # COUNTER cannot keep it: it lives in memory, restarts at 0 with the process, and then
        # re-issues `r=3` over different content -- a browser that cached the old r=3 shows it for
        # ever and never asks. That shipped, and rendered the comms board as a bare outline while
        # the server was serving a correct picture of 135 footprints (2026-09-14).
        #
        # The other half is reproducibility: kicad-cli stamps the export TIME into the sheet's
        # <title>, so without stripping it the token changes on every rebuild and the cache never
        # hits. Both directions are checked here because each alone is passable and useless.
        import kicadpreview as _kpv
        _tdir = ROOT / ".tmp" / "tokentest"
        shutil.rmtree(_tdir, ignore_errors=True)
        _tdir.mkdir(parents=True, exist_ok=True)
        (_tdir / "sch.svg").write_text("<svg><title>a</title></svg>", encoding="utf-8")
        (_tdir / "pcb.png").write_bytes(b"PNG-A")
        (_tdir / "index.json").write_text("{}", encoding="utf-8")
        _t1 = _kpv.artifact_token(_tdir)
        assert _t1 == _kpv.artifact_token(_tdir), "the token must not depend on WHEN it is asked"
        (_tdir / "pcb.png").write_bytes(b"PNG-B")
        assert _kpv.artifact_token(_tdir) != _t1, (
            "changed bytes MUST produce a new token, or a cached URL serves stale content")
        (_tdir / "pcb.png").write_bytes(b"PNG-A")
        assert _kpv.artifact_token(_tdir) == _t1, (
            "identical bytes must produce the SAME token, or the cache never hits")
        shutil.rmtree(_tdir, ignore_errors=True)

        # the sheet has to be reproducible for any of that to be worth having
        _stamped = ('<svg><title>SVG Image created as x.svg date 2026-09-14T10:21:23 </title>'
                    '<g style="fill:none; stroke:#000;"><path d="M1 1 L2 2" /></g></svg>')
        _clean = _kpv.SVG_DATE.sub("", _stamped)
        assert "2026-09-14" not in _clean, f"the export timestamp survived: {_clean[:120]}"
        assert "</title>" in _clean, "fold_svg anchors its stylesheet on </title>; it must remain"
        print("  PASS  the panel's cache token names the bytes, and the sheet is reproducible")

        # THE PLACEMENT ENGINE'S FOUR SILENT DEFECTS, measured 2026-09-14 against the human
        # placement of stratos2-avionics (placebench.py). Every one passed every existing gate.
        import pcbcompose as _pcm

        # 1. FREE SPACE MUST NOT INCLUDE AN OBSTACLE. The row shelf cannot use the gap beside an
        # obstacle two rows up, which is all a board with connectors pinned round it has; the
        # free-rectangle packer exists for that, and is worthless if its rectangles are wrong.
        _obs = [(10.0, 10.0, 20.0, 20.0), (40.0, 5.0, 50.0, 60.0)]
        _rects = _pcm.free_rects(70.0, 70.0, _obs, 0.5)
        assert _rects, "free_rects returned nothing for a board with room in it"
        for _r in _rects:
            assert _r[0] >= -1e-6 and _r[1] >= -1e-6 and _r[2] <= 70.0 + 1e-6 and _r[3] <= 70.0 + 1e-6, \
                f"free rectangle {_r} leaves the envelope"
            for _o in _obs:
                _ix = min(_r[2], _o[2]) - max(_r[0], _o[0])
                _iy = min(_r[3], _o[3]) - max(_r[1], _o[1])
                assert _ix <= 1e-6 or _iy <= 1e-6, f"free rectangle {_r} overlaps obstacle {_o}"
        # and the gap is honoured: nothing may come within `gap` of an obstacle
        for _r in _rects:
            for _o in _obs:
                _ix = min(_r[2], _o[2] + 0.5) - max(_r[0], _o[0] - 0.5)
                _iy = min(_r[3], _o[3] + 0.5) - max(_r[1], _o[1] - 0.5)
                assert _ix <= 1e-6 or _iy <= 1e-6, f"{_r} sits inside the gap around {_o}"

        # 2. THE GAP IS THE DESIGN'S CLEARANCE, NOT A CONSTANT. A flat 2 mm round 34 tiles cost
        # 1460 mm2 on a 5329 mm2 board -- 71 % occupancy became 99 %, which no packer can place.
        assert _pcm.TILE_GAP <= 2.0, "the inter-tile gap must not grow back into a fixed 2 mm"

        # 3. A LOCKED TILE HAS A REAL POSITION. Tile.x/.y are only assigned while a tile is being
        # COMPOSED, and a locked one never is -- left at (0,0) all 17 piled onto the origin, which
        # is why the clearance search could never find an offset that cleared them.
        _src = inspect.getsource(_pcm.build_tiles)
        assert 't.x, t.y, t.d = a["at_mm"][0], a["at_mm"][1], 0' in _src, \
            "a locked tile must carry its board position, or every gate reads it at the origin"

        # 4. TRUST IN A PLACED POSITION IS TRANSITIVE. pcblayout places only what declares
        # `serves`; a part serving something that was never placed is dragged out to the reset
        # grid with it. C_FLS `serves U6.8`, U6 was never placed, and the mcu "tile" measured
        # 178 mm tall on a 73 mm board.
        assert "trusted" in _src and "grew" in _src, \
            "build_tiles must close `serves` transitively before trusting a coordinate"

        # 5. A COMPOSITION THAT DOES NOT FIT MUST STOP THE PIPELINE. autolayout_k passed
        # ok=(0, 1) to pcbcompose -- accepting its failure exit and placing an illegal board.
        _al = (ROOT / ".claude" / "scripts" / "autolayout_k.py").read_text(encoding="utf-8")
        assert "_overflow_mm" in _al and "cannot fit this board" in _al, \
            "autolayout_k must read pcbcompose's overflow report and stop on it"
        print("  PASS  the placement engine bounds the board, and trusts only placed coordinates")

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
