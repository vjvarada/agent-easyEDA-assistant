#!/usr/bin/env python3
"""pcbplace_k.py -- placement plan JSON (mm) -> move / rotate / flip footprints in a
`.kicad_pcb`, files-first (no pcbnew needed), with the same plan schema, unknown-key guard
and LOCK CONTRACT as the EasyEDA `pcbplace.py`.

    python pcbplace_k.py --board <b> plan.json            # dry run
    python pcbplace_k.py --board <b> plan.json --apply    # rewrite the board, verify by re-reading
    python pcbplace_k.py --board <b> --dump               # current placements as a plan

Plan schema (mm, KiCad board frame = y DOWN; rotation in degrees CCW as KiCad shows it;
layer TOP/BOTTOM):
{
  "name": "555-first-pass",
  "placements": [
    {"designator": "U1", "at": [10.0, 8.0], "rotation": 90, "layer": "TOP"},
    {"designator": "C1", "at": [1.8, -2.0], "relative_to": "U1"},
    {"designator": "R3", "rotation": 180}
  ]
}
`relative_to`: the offset is expressed in the anchor's OWN frame (its rotation applied;
mirrored across x when the anchor sits on the bottom), resolved after earlier entries moved it.

HOW A MOVE IS WRITTEN. A KiCad board footprint stores pad angles ABSOLUTE (library angle +
footprint rotation) and a bottom part is the library footprint flipped about x with F./B.
layers swapped (contracts E2b/E2c, knowledge/kicad-semantics.md). Rather than patch those
in place, every moved footprint is REBUILT from its library `.kicad_mod` through the same
`BoardBuilder.place()` the generator uses, then the instance's identity is transplanted:
uuid, schematic `path`/sheetname/sheetfile, pad nets by pad number, every `property`, and
`attr`. Cost: a hand-moved reference text on that footprint returns to the library default
(silkname re-places designators anyway). Parts whose library cannot be resolved are refused,
never approximated.

Verification is a RE-READ of the written file plus `kicad-cli pcb drc --schematic-parity`
(parity proves the transplant kept every pad net; DRC proves the file still parses).
Locked footprints (`(locked yes)`) are never moved, even when the plan asks.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadlib  # noqa: E402
import kicadpcb as kp  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

KNOWN = {"designator", "at", "rotation", "layer", "relative_to", "note", "_note", "_doc",
         "locked", "part"}
TOL = 0.001


def board_paths(board: str) -> Path:
    return kicadlib.board_dir(board) / f"{board}.kicad_pcb"


def current(pcb: kd.Pcb) -> dict[str, dict]:
    out = {}
    for fp in pcb.footprints():
        info = kp.footprint_info(fp)
        out[info["ref"]] = info
    return out


def cmd_dump(pcb: kd.Pcb) -> None:
    plan = {"name": "current-placements", "placements": [
        {"designator": r, "at": [round(c["x"], 3), round(c["y"], 3)], "rotation": c["rot"],
         "layer": "BOTTOM" if c["layer"] == "B.Cu" else "TOP", **({"note": "locked"} if c["locked"] else {})}
        for r, c in sorted(current(pcb).items())]}
    print(json.dumps(plan, indent=2))


def anchor_transform(anchor: dict, dx: float, dy: float) -> tuple[float, float]:
    """Offset in the anchor's frame -> board frame. Board frame is y-down, KiCad rotation is
    CCW on screen, i.e. R = [[c, s], [-s, c]] on (x, y_down) -- the same matrix pad_world uses."""
    if anchor["layer"] == "B.Cu":
        dx = -dx
    r = math.radians(anchor["rot"])
    c, s = math.cos(r), math.sin(r)
    return anchor["x"] + c * dx + s * dy, anchor["y"] - s * dx + c * dy


def rebuild(fp_old: list, x: float, y: float, rot: float, layer: str, fplib: kp.FootprintLib, builder: kp.BoardBuilder) -> list:
    """A fresh footprint node at the new pose carrying the old instance's identity."""
    lib_id = fp_old[1]
    node = fplib.node(lib_id)
    pad_nets = {}
    for p in kd.all_(fp_old, "pad"):
        ref = kd._net_ref(kd.first(p, "net"))
        if ref and ref[1]:
            pad_nets[str(p[1])] = ref[1]
    fields = {}
    for pr in kd.all_(fp_old, "property"):
        if pr[1] not in ("Reference", "Value"):
            fields[pr[1]] = pr[2] if len(pr) > 2 and isinstance(pr[2], str) else ""
    fp_new = builder.place(lib_id, kd.prop(fp_old, "Reference") or "?", round(x, 4), round(y, 4), rot % 360, layer,
                           value=kd.prop(fp_old, "Value") or "", pad_nets=pad_nets, fields=fields, node=node,
                           locked=kd.first(fp_old, "locked") is not None)
    builder.root.remove(fp_new)  # the builder appended it to ITS board; we splice it into ours
    # identity transplant: uuid, schematic link, attr
    u_old, u_new = kd.first(fp_old, "uuid"), kd.first(fp_new, "uuid")
    if u_old is not None and u_new is not None:
        u_new[1] = u_old[1]
    at_i = fp_new.index(kd.first(fp_new, "at")) + 1
    for tag in ("sheetfile", "sheetname", "path"):
        n = kd.first(fp_old, tag)
        if n is not None:
            fp_new.insert(at_i, kd.deepcopy(n))
    kd.remove_children(fp_new, "attr")
    a = kd.first(fp_old, "attr")
    if a is not None:
        fp_new.insert(at_i, kd.deepcopy(a))
    return fp_new


def outline_centre(pcb: kd.Pcb) -> tuple[float, float]:
    """The centre of the Edge.Cuts extent -- the only frame two boards in a stack share."""
    xs, ys = [], []
    for kind in ("gr_line", "gr_arc", "gr_rect"):
        for g in kd.all_(pcb.root, kind):
            lay = kd.first(g, "layer")
            if not lay or str(lay[1]) != "Edge.Cuts":
                continue
            for tag in ("start", "end", "mid"):
                e = kd.first(g, tag)
                if e:
                    xs.append(float(e[1]))
                    ys.append(float(e[2]))
    if not xs:
        sys.exit("the board has no Edge.Cuts outline, so there is no centre to place against")
    return (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2


def plan_from_constraints(pcb: kd.Pcb, cons: dict) -> dict:
    """`placement-constraints.json` -> a placement plan in this board's own absolute frame.

    The constraints file states MECHANICAL positions -- the ones a board inherits from the other
    boards it has to mate with -- relative to the board centre and **y UP**, which is the frame
    the EasyEDA-era drawings and the ICD use. A `.kicad_pcb` is absolute and **y DOWN**. That
    single sign is the whole risk: flip it by hand in a throwaway script and the stack connector
    lands mirrored about the board's waist, every render still looks right, and the two boards
    do not mate. So the conversion lives here, once, next to the outline it is measured from.
    """
    cx, cy = outline_centre(pcb)
    out = []
    for item in cons.get("placements", []):
        # A constraints file is a RECORD, not a plan: it carries provenance and notes this tool
        # has no opinion about (`silk_alias`, `_source`, per-entry commentary). Keep what a
        # placement means and drop the rest, rather than refusing the whole file over a key that
        # was never addressed to us.
        q = {k: v for k, v in item.items() if k in KNOWN}
        if "at" in q:
            x, y = float(q["at"][0]), float(q["at"][1])
            q["at"] = [round(cx + x, 3), round(cy - y, 3)]
        out.append(q)
    return {"name": "placement-constraints", "placements": out}


def set_lock(pcb: kd.Pcb, refs: dict[str, bool]) -> list[str]:
    """A lock is a DECISION, so it is written into the board, not remembered in a plan.

    Every solver in this repo skips a locked footprint by contract, which is exactly what makes
    an inherited mechanical position safe to hand to the placement engine.
    """
    done = []
    for fp in pcb.footprints():
        ref = kp.footprint_info(fp)["ref"]
        want = refs.get(ref)
        if want is None:
            continue
        has = kd.first(fp, "locked") is not None
        if want and not has:
            li = fp.index(kd.first(fp, "layer"))
            fp.insert(li + 1, kd.S("locked", kd.Sym("yes")))
            done.append(f"{ref} locked")
        elif not want and has:
            kd.remove_children(fp, "locked")
            done.append(f"{ref} unlocked")
    return done


def apply_plan(pcb: kd.Pcb, plan: dict, board: str) -> tuple[list[tuple], list[str]]:
    for i, item in enumerate(plan.get("placements", [])):
        unknown = sorted(set(item) - KNOWN)
        if unknown:
            sys.exit(f"placement[{i}] ({item.get('designator', '?')}): unknown key(s) {unknown}. "
                     f"Did you mean 'rotation'? Known keys: {sorted(KNOWN)}")
    state = current(pcb)
    moves, locked = [], []
    for item in plan.get("placements", []):
        des = item["designator"]
        if des not in state:
            sys.exit(f"'{des}' is not on the board")
        st = state[des]
        if st["locked"]:
            locked.append(des)
            continue
        x, y, rot, layer = st["x"], st["y"], st["rot"], st["layer"]
        if "at" in item:
            if item.get("relative_to"):
                anc = state.get(item["relative_to"])
                if not anc:
                    sys.exit(f"relative_to '{item['relative_to']}' not found")
                x, y = anchor_transform(anc, float(item["at"][0]), float(item["at"][1]))
            else:
                x, y = float(item["at"][0]), float(item["at"][1])
        if "rotation" in item:
            rot = float(item["rotation"]) % 360
        if "layer" in item:
            layer = "B.Cu" if item["layer"].upper() == "BOTTOM" else "F.Cu"
        if abs(x - st["x"]) < TOL and abs(y - st["y"]) < TOL and abs((rot - st["rot"]) % 360) < TOL and layer == st["layer"]:
            continue
        moves.append((des, x, y, rot, layer))
        state[des].update(x=x, y=y, rot=rot, layer=layer)
    return moves, locked


def write_moves(pcb: kd.Pcb, moves: list[tuple], board: str, layers: int) -> None:
    fplib = kp.FootprintLib(project_libs={kicadlib.LIB_NICK: kicadlib.lib_dir(board) / f"{kicadlib.LIB_NICK}.pretty"})
    builder = kp.BoardBuilder(copper_layers=layers, fplib=fplib)
    by_ref = {kp.footprint_info(fp)["ref"]: fp for fp in pcb.footprints()}
    for des, x, y, rot, layer in moves:
        old = by_ref[des]
        try:
            new = rebuild(old, x, y, rot, layer, fplib, builder)
        except (KeyError, FileNotFoundError) as e:
            sys.exit(f"{des}: cannot rebuild from library ({e}); its `.kicad_mod` must be in the board's lib")
        pcb.root[pcb.root.index(old)] = new


def verify(pcb_path: Path, moves: list[tuple]) -> int:
    from kicadcli import KicadCli
    after = current(kd.Pcb(pcb_path))
    bad = []
    for des, x, y, rot, layer in moves:
        c = after.get(des)
        if not c:
            bad.append(f"{des} vanished"); continue
        if abs(c["x"] - x) > TOL or abs(c["y"] - y) > TOL:
            bad.append(f"{des} at ({c['x']}, {c['y']}) not ({x:.3f}, {y:.3f})")
        if abs((c["rot"] - rot) % 360) > 0.01 and abs(360 - (c["rot"] - rot) % 360) > 0.01:
            bad.append(f"{des} rot {c['rot']} not {rot}")
        if c["layer"] != layer:
            bad.append(f"{des} on {c['layer']} not {layer}")
    if bad:
        print("VERIFY FAILED: " + "; ".join(bad))
        return 1
    rep = KicadCli().drc(pcb_path, schematic_parity=True)
    import kicadboard as kb
    hard, soft = kb.parity_hard(rep), kb.parity_soft(rep)
    print(f"re-read OK: {len(moves)} footprint(s) at the planned pose; DRC {rep.count('error')} error(s) "
          f"({len(rep.unconnected)} unconnected), {len(hard)} parity error(s)"
          + (f", {len(soft)} parity warning(s)" if soft else ""))
    for v in soft[:3]:
        print(f"  parity warning (not blocking): {v.description[:120]}")
    return 1 if hard else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("plan", nargs="?")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dump", action="store_true")
    ap.add_argument("--constraints", action="store_true",
                    help="apply boards/<b>/placement-constraints.json (board-centre, y-up)")
    ap.add_argument("--lock", action="store_true",
                    help="with --constraints: LOCK everything the file places. A constraints file "
                         "states what must not move; without this the board does not enforce it, "
                         "and a rebuild silently loses the user's decisions (seen on avionics: 17 "
                         "recorded locks, 0 on the rebuilt board).")
    a = ap.parse_args()
    pcb_path = board_paths(a.board)
    pcb = kd.Pcb(pcb_path)
    if a.dump:
        cmd_dump(pcb)
        return 0
    if a.constraints:
        cpath = kicadlib.board_dir(a.board) / "placement-constraints.json"
        if not cpath.exists():
            sys.exit(f"no {cpath.name} for {a.board}")
        cons = json.loads(cpath.read_text(encoding="utf-8"))
        plan = plan_from_constraints(pcb, cons)
        if a.lock:
            for q in plan["placements"]:
                q["locked"] = True
        cx, cy = outline_centre(pcb)
        print(f"{cpath.name}: outline centre ({cx:.3f}, {cy:.3f}), "
              f"{len(plan['placements'])} inherited placement(s), y flipped to KiCad")
    elif not a.plan:
        sys.exit("give a plan JSON, --constraints, or --dump")
    else:
        plan = json.loads(Path(a.plan).read_text(encoding="utf-8"))
    moves, locked = apply_plan(pcb, plan, a.board)
    for des, x, y, rot, layer in moves:
        print(f"{des:8} -> ({x:.3f}, {y:.3f}) mm  rot {rot:g}  {'BOTTOM' if layer == 'B.Cu' else 'TOP'}")
    if locked:
        print("LOCKED (untouched, human placement wins): " + ", ".join(locked))
    want_lock = {q["designator"]: bool(q["locked"])
                 for q in plan.get("placements", []) if "locked" in q}
    if not moves and not want_lock:
        print("plan contains no effective moves")
        return 0
    if not a.apply:
        if want_lock:
            print("would set lock: " + ", ".join(f"{k}={'yes' if v else 'no'}"
                                                 for k, v in sorted(want_lock.items())))
        print("dry run only -- re-run with --apply")
        return 0
    import kicadboard as kb
    if moves:
        write_moves(pcb, moves, a.board, kb.copper_layer_count(pcb))
    # AFTER the move: write_moves rebuilds the footprint from the library, which would drop a
    # lock set before it, and apply_plan refuses to move a part that is already locked.
    for line in set_lock(pcb, want_lock):
        print(f"  {line}")
    pcb.save(pcb_path)
    print(f"wrote {pcb_path.name}")
    return verify(pcb_path, moves)


if __name__ == "__main__":
    sys.exit(main())
