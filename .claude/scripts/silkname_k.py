#!/usr/bin/env python3
"""silkname_k.py -- the designator silkscreen pass on a `.kicad_pcb`: the UNCHANGED `silkname`
solver (measured outlines, pads, board edge, holes; greedy most-crowded-first) reads the KiCad
board through the `KICAD_PCB` hook, and this writes its answer into every footprint's
Reference property.

    python silkname_k.py --board <b>              # dry run: solve + report
    python silkname_k.py --board <b> --apply      # write, re-read, DRC silk counts before/after
    python silkname_k.py --board <b> --size 32 --lw 6 --gap 0.15 --apply

KiCad stores a footprint text's position FOOTPRINT-LOCAL (rotated by -footprint orientation)
and its angle ABSOLUTE (`pcb_io_kicad_sexpr.cpp`, verified 2026-09-10), so a solved world
position goes through `kicadpcb.pad_local()`; the label's rotation is written as is. Style:
`--size` mil -> font size mm, `--lw` mil -> thickness, centred (no justify token), never hidden;
a back-side label keeps its `(justify mirror)`. Runs AFTER the placement is final and BEFORE
routing (pipeline stage P10); re-run after ANY re-place.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import kicaddoc as kd  # noqa: E402
import kicadlib  # noqa: E402
import kicadpcb as kp  # noqa: E402
from kicaddoc import S, Sym  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

MM = 0.0254


def kicad_read_attrs(pcb_path: Path):
    """silkname's attribute tuple: [id, parent, value, x_mil, y_mil, size_mil, lw_mil, rot, align]
    for every visible Reference, x/y WORLD in mil."""
    out = []
    for fp in kd.Pcb(pcb_path).footprints():
        info = kp.footprint_info(fp)
        pr = next((p for p in kd.all_(fp, "property") if p[1] == "Reference"), None)
        if pr is None or kd.first(pr, "hide") is not None:
            continue
        lx, ly, rot = kd.at(pr)
        wx, wy = kp.pad_world(info["x"], info["y"], info["rot"], lx, ly)
        eff = kd.first(pr, "effects")
        font = kd.first(eff, "font") if eff is not None else None
        size = float(kd.atoms(kd.first(font, "size"))[0]) if font is not None and kd.first(font, "size") is not None else 1.0
        th = float(kd.atoms(kd.first(font, "thickness"))[0]) if font is not None and kd.first(font, "thickness") is not None else 0.15
        out.append([info["ref"], info["ref"], info["ref"], wx / MM, wy / MM, round(size / MM, 2), round(th / MM, 2), rot, 1])
    return out


def write_labels(pcb_path: Path, result, size_mil: float, lw_mil: float) -> int:
    pcb = kd.Pcb(pcb_path)
    by_ref = {kp.footprint_info(fp)["ref"]: fp for fp in pcb.footprints()}
    n = 0
    for des, cx, cy, rot in result:
        fp = by_ref.get(des)
        if fp is None:
            continue
        info = kp.footprint_info(fp)
        pr = next((p for p in kd.all_(fp, "property") if p[1] == "Reference"), None)
        if pr is None:
            continue
        lx, ly = kp.pad_local(info["x"], info["y"], info["rot"], cx, cy)
        kd.set_atoms(kd.first(pr, "at"), [round(lx, 4), round(ly, 4), rot % 360])
        eff = kd.first(pr, "effects")
        if eff is None:
            eff = S("effects")
            pr.append(eff)
        font = kd.first(eff, "font")
        if font is None:
            font = S("font")
            eff.insert(1, font)
        kd.remove_children(font, "size")
        kd.remove_children(font, "thickness")
        font.insert(1, S("size", round(size_mil * MM, 4), round(size_mil * MM, 4)))
        font.insert(2, S("thickness", round(lw_mil * MM, 4)))
        j = kd.first(eff, "justify")
        mirrored = j is not None and any(str(a) == "mirror" for a in kd.atoms(j))
        kd.remove_children(eff, "justify")
        if mirrored:
            eff.append(S("justify", Sym("mirror")))
        kd.remove_children(pr, "hide")
        n += 1
    pcb.save(pcb_path)
    return n


def silk_counts(pcb_path: Path) -> dict:
    from kicadcli import KicadCli
    rep = KicadCli().drc(pcb_path)
    return {t: c for t, c in rep.by_type().items() if t.startswith("silk")}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--size", type=float, default=32, help="font size, mil")
    ap.add_argument("--lw", type=float, default=6, help="stroke, mil")
    ap.add_argument("--gap", type=float, default=0.15, help="label-to-part gap, mm")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    pcb_p = kicadlib.board_dir(a.board) / f"{a.board}.kicad_pcb"
    os.environ["KICAD_PCB"] = str(pcb_p)
    os.environ.setdefault("AGENT_CACHE_DIR", str(HERE / "cache-kicad"))
    import kicadsnap
    import silkname as sn
    snap = kicadsnap.snapshot(pcb_p)
    tmp = HERE.parents[1] / ".tmp"
    tmp.mkdir(exist_ok=True)
    (tmp / "board-holes.json").write_text(json.dumps({"holes_mm": snap["mounting_holes_mm"]}), encoding="utf-8")
    sn.read_attrs = lambda: kicad_read_attrs(pcb_p)
    result, misses, _by = sn.solve(argparse.Namespace(size=a.size, lw=a.lw, gap=a.gap))
    print(f"solved {len(result)} label(s); unplaceable: {misses or 'none'}")
    if not a.apply:
        print("dry run -- add --apply")
        return 0
    before = silk_counts(pcb_p)
    n = write_labels(pcb_p, result, a.size, a.lw)
    back = {r[0]: r for r in kicad_read_attrs(pcb_p)}
    bad = [des for des, cx, cy, rot in result
           if des not in back or abs(back[des][3] * MM - cx) > 0.05 or abs(back[des][4] * MM - cy) > 0.05]
    if bad:
        print(f"VERIFY FAILED for {len(bad)}: {bad[:10]}")
        return 1
    after = silk_counts(pcb_p)
    print(f"wrote {n} label(s), read back OK; DRC silk: {before} -> {after}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
