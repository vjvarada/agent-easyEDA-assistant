#!/usr/bin/env python3
"""pcbupdate_k.py -- "Update PCB from Schematic" WITHOUT re-placing: sync an existing
`.kicad_pcb` to a regenerated `.kicad_sch`, keeping every footprint where the human/solver put
it. This is what makes a schematic iteration cheap on a placed board (the EasyEDA side needed
`netmove.py` because its update re-placed every unlocked part off-board and stripped locks).

    python pcbupdate_k.py --board <b>            # dry run: what would change
    python pcbupdate_k.py --board <b> --apply    # write; DRC --schematic-parity must be 0

Per footprint (matched by REFERENCE):
  * schematic link `(path "/<sheet-uuid>/<symbol-uuid>")` rewritten -- schgen_k now writes
    STABLE uuid5 ids, so after one update the links stay valid across regenerations;
  * pad nets set to the sheet's netlist (`kicad-cli sch export netlist`), including KiCad's
    `unconnected-(...)` names on open pins; a pad whose net CHANGED is reported per pin, and
    copper on the old net is left in place for `ripup_k --nets` (a wrong net on a routed
    segment is what DRC will shout about, deliberately -- silently deleting copper is worse);
  * Value / LCSC / Datasheet fields refreshed from the sheet.
Parts on the sheet but not on the board are ADDED at a parking row below the outline (never
inside it); board footprints missing from the sheet are reported and removed only with
`--remove-extra` (mounting holes and anything `board_only` are never touched).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import kicaddoc as kd  # noqa: E402
import kicadlib  # noqa: E402
import kicadpcb as kp  # noqa: E402
from kicaddoc import S  # noqa: E402
from kicadcli import KicadCli  # noqa: E402
import kicadboard as kb  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--remove-extra", action="store_true")
    a = ap.parse_args()
    bd = kicadlib.board_dir(a.board)
    sch_p, pcb_p = bd / f"{a.board}.kicad_sch", bd / f"{a.board}.kicad_pcb"
    pcb = kd.Pcb(pcb_p)
    import schsync_k
    syms = schsync_k.sheet_symbols(a.board)   # page-aware paths
    live = KicadCli().netlist(sch_p)
    pin_net = {pin: n for n, pins in live.items() for pin in pins}
    man = kicadlib.load_manifest(a.board)
    by_ref = {kp.footprint_info(fp)["ref"]: fp for fp in pcb.footprints()}

    # A net that the sheet has merely RE-SPELLED gets renamed on the whole board first. The sheet's
    # signal terminators are global labels, which name a net `X` where a local label named it `/X`;
    # setting only the PAD to the new spelling leaves every track, via and zone on the old one and
    # splits the net in two. Parity still reads 0 and DRC says nothing useful -- n600 went from 8
    # unconnected to 31 that way. Do this before the pad pass, so the pads then already agree.
    ren = kb.slash_rename(kb.net_names(pcb), live.keys())
    if ren:
        hits = kb.rename_nets(pcb.root, ren)
        print(f"net re-spell: {len(ren)} net(s) lost a leading '/' on the sheet "
              f"({', '.join(sorted(ren)[:4])}...); {hits} reference(s) rewritten on the board")

    relinked, net_changes, field_changes, added, extra = 0, [], 0, [], []
    for ref, info in syms.items():
        fp = by_ref.get(ref)
        if fp is None:
            added.append(ref)
            continue
        # schematic link
        at_i = fp.index(kd.first(fp, "at")) + 1
        cur = kd.first(fp, "path")
        if cur is None or cur[1] != info["path"]:
            kd.remove_children(fp, "path"); kd.remove_children(fp, "sheetname"); kd.remove_children(fp, "sheetfile")
            fp.insert(at_i, S("path", info["path"])); fp.insert(at_i + 1, S("sheetname", info["sheetname"])); fp.insert(at_i + 2, S("sheetfile", info["sheetfile"]))
            relinked += 1
        # pad nets
        for pad in kd.all_(fp, "pad"):
            num = str(pad[1])
            want = pin_net.get(f"{ref}.{num}")
            have = kd._net_ref(kd.first(pad, "net"))
            have = have[1] if have else ""
            if want is None:
                # a pin the netlist does not list keeps what it has; stale unconnected-* names are
                # cleared. NO-CONNECT pins are NOT special-cased here: KiCad's parity wanted their
                # unconnected-* net on one sheet and no net on another (n600, 2026-09-10), so the
                # parity REPAIR pass below takes KiCad's own verdict instead of a guessed rule.
                if have.startswith("unconnected-"):
                    net_changes.append(f"{ref}.{num}: {have} -> (no net)")
                    kd.remove_children(pad, "net")
                continue
            if want == have:
                continue
            net_changes.append(f"{ref}.{num}: {have or '-'} -> {want}")
            kd.remove_children(pad, "net")
            lay = kd.first(pad, "layers")
            pad.insert(pad.index(lay) + 1 if lay is not None else len(pad), S("net", want))
        # fields
        for key, val in (("Value", info["value"].replace("{slash}", "/")), ("LCSC Part #", info["lcsc"]), ("Datasheet", info["datasheet"])):   # a symbol NAME escapes '/', a footprint value does not
            if val and (kd.prop(fp, key) or "") != val:
                kd.set_prop(fp, key, val, hide=(key != "Value"))
                field_changes += 1
    for ref, fp in by_ref.items():
        attr = kd.first(fp, "attr")
        if ref not in syms and not (attr is not None and any(str(x) == "board_only" for x in kd.atoms(attr))):
            extra.append(ref)
    print(f"relink {relinked} footprint(s); {len(net_changes)} pad net change(s); {field_changes} field(s); "
          f"add {added or 'none'}; extra on board {extra or 'none'}")
    for c in net_changes[:20]:
        print("   ", c)
    if not a.apply:
        print("dry run -- add --apply")
        return 0
    if added:
        # park new parts in a row below the outline
        from dsngen_k import outline_segments
        segs = outline_segments(pcb)
        ymax = max(max(p[1], q[1]) for p, q in segs) if segs else 0.0
        xmin = min(min(p[0], q[0]) for p, q in segs) if segs else 0.0
        fplib = kp.FootprintLib(project_libs={kicadlib.LIB_NICK: kicadlib.lib_dir(a.board) / f"{kicadlib.LIB_NICK}.pretty"})
        b = kp.BoardBuilder(copper_layers=kb.copper_layer_count(pcb), fplib=fplib)
        x = xmin
        for ref in added:
            info = syms[ref]
            m = man.get(info["lcsc"]) or {}
            fp_id = info["footprint"] or m.get("footprint")
            if not fp_id:
                print(f"  cannot add {ref}: no footprint on the sheet or in the manifest"); continue
            pad_nets = {k.split(".", 1)[1]: v for k, v in pin_net.items() if k.startswith(ref + ".")}
            node = b.place(fp_id, ref, round(x, 3), round(ymax + 8.0, 3), 0, "F.Cu", value=info["value"], pad_nets=pad_nets,
                           fields={"LCSC Part #": info["lcsc"], "Datasheet": info["datasheet"]})
            b.root.remove(node)
            i = node.index(kd.first(node, "at")) + 1
            node.insert(i, S("path", info["path"])); node.insert(i + 1, S("sheetname", info["sheetname"])); node.insert(i + 2, S("sheetfile", info["sheetfile"]))
            pcb.root.append(node)
            x += 6.0
            print(f"  added {ref} parked at ({x - 6.0:.1f}, {ymax + 8.0:.1f})")
    if extra and a.remove_extra:
        for ref in extra:
            pcb.root.remove(by_ref[ref])
        print(f"  removed {extra}")
    pcb.save(pcb_p)
    rep = KicadCli().drc(pcb_p, schematic_parity=True)
    # PARITY REPAIR: KiCad's own verdict decides the pad nets it could not agree with --
    # "Pad missing net given by schematic (X)" -> set X; "No corresponding pin found" -> clear.
    import re
    fixes = 0
    by_ref2 = {kp.footprint_info(fp)["ref"]: fp for fp in pcb.footprints()}
    for v in rep.parity:
        m = re.search(r"Pad missing net given by schematic \((.+)\)", v.description or "")
        for it in v.items:
            pm = re.match(r"Pad (\S+) \[.*?\] of (\S+)", it.description or "")
            if not pm or pm.group(2) not in by_ref2:
                continue
            for pad in kd.all_(by_ref2[pm.group(2)], "pad"):
                if str(pad[1]) != pm.group(1):
                    continue
                kd.remove_children(pad, "net")
                if m:
                    lay = kd.first(pad, "layers")
                    pad.insert(pad.index(lay) + 1 if lay is not None else len(pad), S("net", m.group(1)))
                fixes += 1
    if fixes:
        pcb.save(pcb_p)
        rep = KicadCli().drc(pcb_p, schematic_parity=True)
        print(f"parity repair: {fixes} pad net(s) set from KiCad's own verdict")
    print(f"wrote {pcb_p.name}; DRC parity issues: {len(rep.parity)}; {len(rep.unconnected)} unconnected; "
          f"{len(kb.drc_hard(rep))} other error(s)")
    for v in rep.parity[:8]:
        print("   ", v.type, v.description[:100])
    return 1 if kb.parity_hard(rep) else 0


if __name__ == "__main__":
    sys.exit(main())
