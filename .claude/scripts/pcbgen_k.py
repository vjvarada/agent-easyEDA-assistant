#!/usr/bin/env python3
"""pcbgen_k.py -- schematic IR + generated sheet -> a NETTED `.kicad_pcb` with a seed placement
(the KiCad fork's "Update PCB from Schematic", which has no headless form on KiCad 10.x).

    python pcbgen_k.py --board <b> [--outline WxH] [--layers 2|4] [--force]

Refuses to overwrite an existing `.kicad_pcb` (a placed board is synced by `pcbupdate_k`, never
regenerated); `--force` re-seeds it. Exit 1 when the new board has parity issues.

What it writes:
  * every IR part as a footprint from the board's `lib/jlc.pretty` (manifest lookup), with
    pad nets from the IR and the schematic `(path "/<sheet>/<symbol>")` link so that
    `kicad-cli pcb drc --schematic-parity` can match board to sheet;
  * a rectangular Edge.Cuts outline (auto-sized from total courtyard area x 3 unless given);
  * a SEED placement: parts grouped by IR block, each block a row, blocks stacked -- a legal,
    non-overlapping starting point for pcbfloor/pcbopt/the human, nothing more.
Then it snapshots the board (kicadsnap) and runs placescore + kicad-cli DRC, so the first
thing anyone sees about the new board is its gates, not a file name.
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadpcb as kp  # noqa: E402
import kicadlib  # noqa: E402
import kicadsnap  # noqa: E402
import kicadboard as kb  # noqa: E402
from kicaddoc import S, Sym  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def live_netnames(ir: dict, refs: dict, pin_to_live: dict) -> dict:
    """{IR net name: the name KiCad gives that net on the sheet}, matched pin by pin.

    **The pin key is the DESIGNATOR, never the plan id.** `pin_to_live` comes from
    `kicad-cli sch netlist`, which speaks references; the IR speaks plan ids. On a `semantic`
    board those are equal by construction and this distinction is invisible, which is why it
    survived: the 555 regression board is semantic and reported parity 0 throughout.

    On stratos2-comms (`designators: numbered`) plan `U3` is the SIM800C and the sheet's `U3` is
    a different part entirely, so looking up `U3.34` bound the IR's `+4V0` to whatever net that
    other part's pin 34 sat on. **24 pads were built on the wrong net** -- `+4V0` (the 2.1 A GSM
    rail) came out as `LORA_NRESET`, `GSM_ANT_FEED` as `SIM_VDD`, `VDD_EXT` as `GSM_RXD_2V8` --
    and four nets never reached the board at all. The netlist-vs-plan check passes, because that
    checks the SHEET; only `drc --schematic-parity` could see it, and it reported it as a warning
    among 300 others.

    Same defect as the `_claim` cross-claim (E12.11): identity inferred from a name that means
    something else after a rename.
    """
    out: dict[str, str] = {}
    for p in ir["parts"]:
        ref = refs.get(p["id"], p["id"])
        for num, net in (p.get("nets") or {}).items():
            ln = pin_to_live.get(f"{ref}.{num}")
            if ln and not ln.startswith("unconnected-"):
                out.setdefault(net, ln)
    return out


def fp_extent(node: list) -> tuple[float, float, float, float]:
    """Courtyard bbox if present, else pads+fab, local frame."""
    crt = kicadsnap._layer_bbox(node, "F.CrtYd")
    if crt:
        return crt
    pads = kd.Footprint(root=node).pads()
    xs = [p["x"] - p["w"] / 2 for p in pads] + [p["x"] + p["w"] / 2 for p in pads]
    ys = [p["y"] - p["h"] / 2 for p in pads] + [p["y"] + p["h"] / 2 for p in pads]
    fab = kicadsnap._layer_bbox(node, "F.Fab")
    if fab:
        xs += [fab[0], fab[2]]; ys += [fab[1], fab[3]]
    return (min(xs), min(ys), max(xs), max(ys)) if xs else (-1, -1, 1, 1)


def generate(board: str, outline: tuple[float, float] | None, layers: int, gap: float = 1.0) -> Path:
    bd = kicadlib.board_dir(board)
    ir = json.loads((bd / "ir.json").read_text(encoding="utf-8"))
    man = kicadlib.load_manifest(board)
    sch_path = bd / f"{board}.kicad_sch"
    sch = kd.Sch(sch_path) if sch_path.exists() else None
    try:
        import schannotate_k
        refs = schannotate_k.designators(board)
    except Exception:
        refs = {}
    sym_uuid: dict[str, dict] = {}
    if sch is not None:
        import schsync_k
        sym_uuid = schsync_k.sheet_symbols(board)   # page-aware: /<root>/<sheet node>/<symbol>
    # KiCad's OWN net names for parity: a local label makes "/NAME", a power symbol "NAME".
    # Read them from the sheet's netlist and map every IR net through the pins it carries.
    netname: dict[str, str] = {}
    pin_to_live: dict[str, str] = {}
    nc_pins: set[str] = set()
    if sch is not None:
        import schsync_k
        nc_pins = schsync_k.nc_pins_all(board)
        from kicadcli import KicadCli
        live = KicadCli().netlist(sch_path)
        pin_to_live = {pin: n for n, pins in live.items() for pin in pins}
        netname = live_netnames(ir, refs, pin_to_live)
    fplib = kp.FootprintLib(project_libs={kicadlib.LIB_NICK: kicadlib.lib_dir(board) / f"{kicadlib.LIB_NICK}.pretty"})
    b = kp.BoardBuilder(copper_layers=layers, fplib=fplib)

    # group by block, measure extents
    blocks: dict[str, list[dict]] = {}
    for p in ir["parts"]:
        blocks.setdefault(p.get("block", "misc"), []).append(p)
    nodes = {}
    for p in ir["parts"]:
        m = man[p["lcsc"]]
        node = fplib.node(m["footprint"])
        nodes[p["id"]] = (node, fp_extent(node), m)
    total_area = sum((e[2] - e[0] + gap) * (e[3] - e[1] + gap) for _, e, _ in nodes.values())
    if outline is None:
        side = math.ceil(math.sqrt(total_area * 3) / 5) * 5
        W = H = max(side, 20)
    else:
        W, H = outline
    margin = 3.0  # >= the 0.5 mm edge clearance with room for the human to work

    # seed: one row per block
    y = margin
    ymax = 0.0
    for name, parts in blocks.items():
        x = margin
        row_h = 0.0
        for p in parts:
            node, (x0, y0, x1, y1), m = nodes[p["id"]]
            if x - x0 + (x1 - x0) > W - margin:
                x = margin
                y += row_h + gap
                row_h = 0.0
            cx, cy = x - x0, y - y0
            # The footprint is named by the DESIGNATOR, like the symbol. `nodes` above is an
            # internal dict keyed by plan id and stays that way; everything that has to agree with
            # the SHEET -- the netlist keys, the no-connect list, the symbol uuid path, schematic
            # parity -- speaks references. On a `numbered` board those differ from the plan id.
            ref = refs.get(p["id"], p["id"])
            # every pad carries the sheet's own net name -- including KiCad's `unconnected-(REF-PIN-PadN)`
            # names for open pins, or `drc --schematic-parity` reports a net_conflict on each of them
            pad_nets = {num: netname.get(net, net) for num, net in (p.get("nets") or {}).items()}
            # ... INCLUDING the no-connect pins. The comment above is the contract and the code
            # used to contradict it: `continue`-ing on nc_pins left those pads netless, and KiCad
            # reports a `net_conflict` for every one (61 of them here) -- a wall of warnings that
            # hid 24 genuinely wrong nets in the same list. A single-pad `unconnected-` net is
            # what KiCad's own netlister produces and is inert on the board.
            for num, ln in ((k.split(".", 1)[1], v) for k, v in pin_to_live.items() if k.startswith(ref + ".")):
                pad_nets.setdefault(num, ln)
            b.place(m["footprint"], ref, round(cx, 3), round(cy, 3), 0, "F.Cu", value=m.get("value", ""), dnp=bool(p.get("dnp")),
                    pad_nets=pad_nets, node=node,
                    fields={"LCSC Part #": p["lcsc"], "LCSC": p["lcsc"], "Datasheet": m.get("datasheet", ""),
                            "Plan ID": p["id"]})
            fp = b.refs[ref]
            # A PART'S OWN SILK LEGEND. An assembly instruction that lives in a `_note`, a spec
            # section or a chat message is an instruction nobody assembling the board will ever
            # see -- `JP_T1`/`JP_T2` are normally-OPEN solder jumpers that this board (the bus
            # END) must ship BRIDGED, and the only record of that was prose. Attaching the text to
            # the FOOTPRINT rather than to a coordinate means it travels with the part through
            # placement and lands in the silkscreen Gerber, which is the one artefact the
            # assembler actually reads.
            if p.get("silk"):
                fp.append(S("fp_text", Sym("user"), str(p["silk"]),
                            S("at", 0, float(p.get("silk_offset", 2.2)), 0),
                            S("layer", "F.SilkS"),
                            S("uuid", kd.new_uuid()),
                            S("effects", S("font", S("size", 0.8, 0.8), S("thickness", 0.15)))))
            if ref in sym_uuid:
                # KiCad writes (path ...) after (uuid ...)/(at ...)
                info = sym_uuid[ref]
                i = fp.index(kd.first(fp, "at")) + 1
                fp.insert(i, S("path", info["path"]))
                fp.insert(i + 1, S("sheetname", info["sheetname"]))
                fp.insert(i + 2, S("sheetfile", info["sheetfile"]))
            x += (x1 - x0) + gap
            row_h = max(row_h, y1 - y0)
            ymax = max(ymax, y + row_h)
        y += row_h + gap * 2
    if outline is None and ymax + margin > H:
        # the row packing overran the area guess: grow the outline so no seed part sits on the edge
        H = math.ceil((ymax + margin) / 5) * 5
    b.outline_rect(0, 0, W, H)
    out = bd / f"{board}.kicad_pcb"
    b.save(out)
    print(f"wrote {out}: {len(ir['parts'])} footprints, outline {W}x{H} mm, {len(blocks)} block rows")
    return out


def gates(board: str, pcb: Path) -> int:
    from kicadcli import KicadCli
    snap = kicadsnap.snapshot(pcb)
    snap_p = pcb.with_suffix(".snapshot.json")
    snap_p.write_text(json.dumps(snap, indent=1), encoding="utf-8")
    c = kicadsnap.metrics_cache(pcb)
    kicadsnap.write_cache(c)
    r = subprocess.run([sys.executable, str(Path(__file__).parent / "placescore.py"), "--from", str(snap_p)],
                       capture_output=True, text=True, env={**os.environ, "AGENT_CACHE_DIR": str(kicadsnap.CACHE_DIR)})
    tail = [l for l in r.stdout.splitlines() if l.strip()]
    print("placescore:", " | ".join(l.strip() for l in tail[-2:]))
    k = KicadCli()
    rep = k.drc(pcb, schematic_parity=True)
    print(f"DRC: {rep.count('error')} error(s), {rep.count('warning')} warning(s), {len(rep.unconnected)} unconnected, {len(rep.parity)} parity issue(s)")
    for t, n in rep.by_type().items():
        print(f"   {n:4} {t}")
    return 1 if kb.parity_hard(rep) else 0


def _main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--outline", help="WxH in mm, e.g. 40x30")
    ap.add_argument("--layers", type=int, default=2)
    ap.add_argument("--force", action="store_true", help="overwrite an existing .kicad_pcb (re-seeds the placement)")
    a = ap.parse_args()
    existing = kicadlib.board_dir(a.board) / f"{a.board}.kicad_pcb"
    if existing.exists() and not a.force:
        sys.exit(f"{existing.name} exists -- sync it with pcbupdate_k --apply, or re-seed with --force")
    outline = tuple(float(v) for v in a.outline.lower().split("x")) if a.outline else None
    pcb = generate(a.board, outline, a.layers)
    return gates(a.board, pcb)


if __name__ == "__main__":
    sys.exit(_main())
