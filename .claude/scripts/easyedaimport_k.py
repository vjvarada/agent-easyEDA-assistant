#!/usr/bin/env python3
"""easyedaimport_k.py -- a ONE-TO-ONE replica of the live EasyEDA Pro board in KiCad, and the
pieces a rebuilt board borrows from it.

    python easyedaimport_k.py --board <b> --export            # bridge: sys_FileManager.getProjectFile(.., "epro") -> .tmp/<b>.epro
    python easyedaimport_k.py --board <b> --import            # KiCad's own EasyEDA Pro importer (SWIG pcbnew, headless)
                                                              #   -> boards/<b>/<b>-easyeda-replica.kicad_pcb  (footprints, tracks,
                                                              #   vias, zones, silk, edge, nets: everything the EasyEDA PCB holds)
    python easyedaimport_k.py --board <b> --placement-plan    # -> .tmp/<b>-easyeda-placement.json  (pcbplace_k plan: every
                                                              #   referenced footprint's at / rotation / layer, for the REBUILT board)
    python easyedaimport_k.py --board <b> --outline-into      # Edge.Cuts of the replica transplanted into boards/<b>/<b>.kicad_pcb
    python easyedaimport_k.py --board <b> --graphics-into     # the replica's FREE graphics (the logos, the board title,
                                                              #   the connector labels) into boards/<b>/<b>.kicad_pcb -- a
                                                              #   board generated from the plan has NO artwork, because the
                                                              #   plan holds none; --graphics-layers restricts it
    python easyedaimport_k.py --board <b> --footprints SJ_2S-NO,Test-Point-0.5mm
                                                              # those footprints extracted from the replica into lib/jlc.pretty
                                                              #   (board pad angles are ABSOLUTE: subtracted back to the library frame)

Verified 2026-09-12 on Stratos 2 (135 parts, 4 layers): export 447 KB in one bridge call; import
142 footprints / 1658 segments / 280 vias / 8 zones / 90 nets in ~3 s; the rebuilt board (plan ->
schgen_k -> pcbgen_k, placed from the plan above) matched the replica pad-for-pad, 510 of 514
within 0.05 mm (the other four are EasyEDA free pads: fiducials + a hole). KiCad's SWIG API is
still shipped by 10.0.6 (`<KiCad>/bin/python.exe -c "import pcbnew"`); the IPC API has no
importer. Layer names come through as EasyEDA's ("Top Layer", "Inner1") -- a replica is a
reference, not a build target; `netrules_k` / the pipeline run on the REBUILT board.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadboard as kb  # noqa: E402
from kicaddoc import S  # noqa: E402

HERE = Path(__file__).resolve().parent
TMP = HERE.parents[1] / ".tmp"
BRIDGE = "http://localhost:49620/execute"
KICAD_PY = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/KiCad/10.0/bin/python.exe"


def replica_path(board: str) -> Path:
    return kb.paths(board)["dir"] / f"{board}-easyeda-replica.kicad_pcb"


def export_epro(board: str, name: str) -> Path:
    code = (f'const f = await eda.sys_FileManager.getProjectFile("{name}", undefined, "epro");'
            'if (!f) return null; const b = new Uint8Array(await f.arrayBuffer()); let s = "";'
            'for (let i = 0; i < b.length; i += 8192) s += String.fromCharCode.apply(null, b.subarray(i, i + 8192));'
            'return {size: b.length, b64: btoa(s)};')
    req = urllib.request.Request(BRIDGE, data=json.dumps({"code": code}).encode(), headers={"Content-Type": "application/json"})
    r = json.load(urllib.request.urlopen(req, timeout=180))
    res = r.get("result")
    if not res:
        sys.exit(f"bridge returned no file: {str(r)[:300]}")
    data = base64.b64decode(res["b64"])
    if len(data) != res["size"]:
        sys.exit(f"size mismatch {len(data)} vs {res['size']}")
    TMP.mkdir(exist_ok=True)
    out = TMP / f"{board}.epro"
    out.write_bytes(data)
    print(f"exported {out} ({len(data)} bytes)")
    return out


def import_epro(board: str, epro: Path) -> Path:
    if not KICAD_PY.exists():
        sys.exit(f"KiCad python not found at {KICAD_PY}")
    out = replica_path(board)
    script = f"""
import pcbnew, os
b = pcbnew.LoadBoard({str(epro.resolve())!r}, pcbnew.PCB_IO_MGR.EASYEDAPRO)
fps = list(b.GetFootprints()); tr = list(b.GetTracks())
print("footprints", len(fps), "segments", sum(1 for t in tr if t.GetClass() == "PCB_TRACK"), "vias", sum(1 for t in tr if t.GetClass() == "PCB_VIA"),
      "zones", len(list(b.Zones())), "nets", b.GetNetCount(), "copper layers", b.GetCopperLayerCount())
pcbnew.SaveBoard({str(out.resolve())!r}, b)
"""
    p = subprocess.run([str(KICAD_PY), "-c", script], capture_output=True, text=True, timeout=600)
    if p.returncode != 0:
        sys.exit(f"import failed:\n{p.stdout[-1500:]}\n{p.stderr[-1500:]}")
    print(p.stdout.strip())
    print(f"replica -> {out}")
    return out


def placement_plan(board: str) -> Path:
    rep = kd.Pcb(replica_path(board))
    tgt = kb.paths(board)["pcb"]
    gen = set()
    if tgt.exists():
        import kicadpcb as kp
        gen = {kp.footprint_info(fp)["ref"] for fp in kd.Pcb(tgt).footprints()}
    rows, skipped = [], []
    for fp in rep.footprints():
        ref = kd.prop(fp, "Reference") or ""
        if not ref or (gen and ref not in gen):
            skipped.append(ref or str(fp[1]))
            continue
        x, y, r = kd.at(fp)
        rows.append({"designator": ref, "at": [round(x, 4), round(y, 4)], "rotation": r, "layer": str(kd.atoms(kd.first(fp, "layer"))[0])})
    out = TMP / f"{board}-easyeda-placement.json"
    out.write_text(json.dumps({"name": "easyeda-replica", "_doc": "every referenced footprint where the EasyEDA board has it", "placements": rows}, indent=1), encoding="utf-8")
    print(f"{len(rows)} placement(s) -> {out}" + (f"; not on the rebuilt board / unreferenced: {skipped}" if skipped else ""))
    return out


def edge_nodes(root):
    return [n for n in root if isinstance(n, list) and kd.tag(n) in ("gr_line", "gr_arc", "gr_circle", "gr_rect", "gr_poly")
            and kd.first(n, "layer") is not None and str(kd.atoms(kd.first(n, "layer"))[0]) == "Edge.Cuts"]


def outline_into(board: str) -> None:
    rep = kd.Pcb(replica_path(board))
    tgt_p = kb.paths(board)["pcb"]
    tgt = kd.Pcb(tgt_p)
    old = edge_nodes(tgt.root)
    for n in old:
        tgt.root.remove(n)
    new = []
    for n in edge_nodes(rep.root):
        c = kd.deepcopy(n)
        kd.remove_children(c, "uuid")
        c.append(S("uuid", kd.new_uuid()))
        new.append(c)
    i = kb.insert_at(tgt.root)
    tgt.root[i:i] = new
    tgt.save(tgt_p)
    print(f"outline: {len(old)} Edge.Cuts item(s) replaced by {len(new)} from the replica -> {tgt_p.name}")


def extract_footprints(board: str, names: list[str]) -> None:
    rep = kd.Pcb(replica_path(board))
    pretty = kb.paths(board)["dir"] / "lib" / "jlc.pretty"
    pretty.mkdir(parents=True, exist_ok=True)
    done = set()
    for fp in rep.footprints():
        name = str(fp[1]).split(":")[-1]
        if name not in names or name in done:
            continue
        _fx, _fy, frot = kd.at(fp)
        node = kd.deepcopy(fp)
        node[1] = name
        drop = {"at", "path", "sheetname", "sheetfile", "uuid", "tstamp", "locked", "placed"}
        node[:] = [c for c in node if not (isinstance(c, list) and kd.tag(c) in drop)]
        for pad in kd.all_(node, "pad"):
            kd.remove_children(pad, "net")
            kd.remove_children(pad, "uuid")
            at = kd.first(pad, "at")
            a = kd.atoms(at)
            if len(a) >= 3:   # board pad angles are ABSOLUTE (kicad-semantics E2b): back to the library frame
                kd.set_atoms(at, [a[0], a[1], (float(a[2]) - frot) % 360])
        for c in kd.walk(node):
            if kd.tag(c) in ("fp_text", "property", "fp_line", "fp_circle", "fp_rect", "fp_poly", "fp_arc"):
                kd.remove_children(c, "uuid")
        for pr in kd.all_(node, "property"):
            if kd.atoms(pr)[0] == "Reference":
                kd.set_atoms(pr, ["Reference", "REF**"])
        node[2:2] = [S("version", 20241229), S("generator", "agent"), S("generator_version", "10.0")]
        if kd.first(node, "layer") is None:
            node.insert(5, S("layer", "F.Cu"))
        (pretty / f"{name}.kicad_mod").write_text(kd.dumps(node), encoding="utf-8")
        done.add(name)
        print(f"footprint {name} -> {pretty.name} (instance rot {frot:g} removed from pad angles)")
    missing = [n for n in names if n not in done]
    if missing:
        print(f"not on the replica: {missing}")
    try:
        from kicadpcb import _kicad_cli
        subprocess.run([_kicad_cli(), "fp", "upgrade", str(pretty)], capture_output=True, text=True, timeout=120)
    except Exception as e:  # noqa: BLE001
        print(f"(fp upgrade skipped: {e})")


LAYER_MAP = {"Top Layer": "F.Cu", "Bottom Layer": "B.Cu", "Inner1": "In1.Cu", "Inner2": "In2.Cu", "Inner3": "In3.Cu", "Inner4": "In4.Cu",
             "Top Silkscreen": "F.SilkS", "Bottom Silkscreen": "B.SilkS", "Edge.Cuts": "Edge.Cuts"}


def copper_into(board: str) -> None:
    """The replica's segments, arcs, vias and zones transplanted into the rebuilt board: EasyEDA's
    layer names mapped to KiCad's, nets matched by name ('CANL' == '/CANL'), zone fills carried
    so the render is right before any refill. The rebuilt board's own copper is removed first."""
    rep = kd.Pcb(replica_path(board))
    tgt_p = kb.paths(board)["pcb"]
    tgt = kd.Pcb(tgt_p)
    # kicaddoc resolves every net reference to its NAME on load ((net "VBAT_COIN")); the rebuilt
    # board names a local-label net "/CANL" where EasyEDA said "CANL"
    tgt_names = kb.net_names(tgt)

    def tgt_net(node):
        ref = kd._net_ref(kd.first(node, "net"))
        if not ref or not ref[1]:
            return None
        name = str(ref[1])
        for cand in (name, "/" + name, name.lstrip("/")):
            if cand in tgt_names:
                return cand, name
        return None, name

    def map_layers(node):
        for ln in kd.walk(node, "layer"):
            a = kd.atoms(ln)
            if a:
                ln[1:] = [LAYER_MAP.get(str(a[0]), str(a[0]))] + list(ln[1 + len(a):]) if False else [LAYER_MAP.get(str(a[0]), str(a[0]))]
        for ln in kd.walk(node, "layers"):
            a = kd.atoms(ln)
            ln[1:] = [LAYER_MAP.get(str(v), str(v)) for v in a]
    old = [n for n in tgt.root if isinstance(n, list) and kd.tag(n) in ("segment", "arc", "via", "zone")]
    for n in old:
        tgt.root.remove(n)
    new, unmapped = [], set()
    for n in rep.root:
        if not isinstance(n, list) or kd.tag(n) not in ("segment", "arc", "via", "zone"):
            continue
        c = kd.deepcopy(n)
        map_layers(c)
        tn = tgt_net(c)
        if tn is not None:
            mapped, name = tn
            if mapped is None:
                unmapped.add(name)
                continue
            kd.first(c, "net")[1:] = [mapped]
            nn = kd.first(c, "net_name")
            if nn is not None:
                nn[1:] = [mapped]
        kd.remove_children(c, "uuid")
        c.append(S("uuid", kd.new_uuid()))
        new.append(c)
    i = kb.insert_at(tgt.root)
    tgt.root[i:i] = new
    tgt.save(tgt_p)
    print(f"copper: {len(old)} item(s) removed, {len(new)} transplanted from the replica"
          + (f"; nets not on the rebuilt board (their copper left out): {sorted(unmapped)}" if unmapped else ""))


GFX_TAGS = ("gr_poly", "gr_text", "gr_line", "gr_arc", "gr_rect", "gr_circle", "gr_curve", "gr_text_box")


def graphics_into(board: str, layers: list[str] | None = None) -> None:
    """The replica's FREE graphics -- the logos (each a group of silk polygons), the board title and
    the connector labels, the drawing-layer block names -- transplanted into the rebuilt board.

    A rebuilt board is generated from the plan, and the plan has no artwork in it, so everything the
    human drew in EasyEDA that is not a footprint, a track or the outline is simply absent: on Stratos 2
    that is both Constellation Aerospace logos (72 F.SilkS + 24 B.SilkS polygons) and 42 free texts.
    Edge.Cuts is NOT touched here -- `--outline-into` owns it. Groups are carried across with their
    members remapped onto the new uuids, so each logo stays one selectable object in pcbnew."""
    rep = kd.Pcb(replica_path(board))
    tgt_p = kb.paths(board)["pcb"]
    tgt = kd.Pcb(tgt_p)

    def lay(node):
        ln = kd.first(node, "layer")
        return LAYER_MAP.get(str(kd.atoms(ln)[0]), str(kd.atoms(ln)[0])) if ln is not None else None

    def map_layers(node):
        for ln in kd.walk(node, "layer"):
            a = kd.atoms(ln)
            if a:
                ln[1:] = [LAYER_MAP.get(str(a[0]), str(a[0]))]
        for ln in kd.walk(node, "layers"):
            ln[1:] = [LAYER_MAP.get(str(v), str(v)) for v in kd.atoms(ln)]

    old = [n for n in tgt.root if isinstance(n, list) and kd.tag(n) in GFX_TAGS + ("group",)
           and lay(n) != "Edge.Cuts"]
    for n in old:
        tgt.root.remove(n)

    uuid_map, new, per_layer = {}, [], {}
    for n in rep.root:
        if not isinstance(n, list) or kd.tag(n) not in GFX_TAGS:
            continue
        c = kd.deepcopy(n)
        map_layers(c)
        if lay(c) == "Edge.Cuts":
            continue
        if layers and lay(c) not in layers:
            continue
        u = kd.first(c, "uuid")
        nu = kd.new_uuid()
        if u is not None:
            uuid_map[str(kd.atoms(u)[0])] = nu
        kd.remove_children(c, "uuid")
        c.append(S("uuid", nu))
        per_layer[lay(c)] = per_layer.get(lay(c), 0) + 1
        new.append(c)

    groups = 0
    for n in rep.root:
        if not isinstance(n, list) or kd.tag(n) != "group":
            continue
        mem = kd.first(n, "members")
        kept = [uuid_map[str(v)] for v in kd.atoms(mem) if str(v) in uuid_map] if mem is not None else []
        if not kept:
            continue                      # a group whose members were all filtered out is not a group
        c = kd.deepcopy(n)
        kd.remove_children(c, "uuid")
        kd.remove_children(c, "members")
        c.append(S("uuid", kd.new_uuid()))
        c.append(S("members", *kept))
        new.append(c)
        groups += 1

    i = kb.insert_at(tgt.root)
    tgt.root[i:i] = new
    tgt.save(tgt_p)
    shape = ", ".join(f"{v} on {k}" for k, v in sorted(per_layer.items()))
    print(f"graphics: {len(old)} free item(s) removed, {len(new) - groups} transplanted from the replica"
          f" ({shape}) in {groups} group(s) -> {tgt_p.name}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--export", action="store_true")
    ap.add_argument("--project-name", default=None, help="name for the exported .epro (default: the board name)")
    ap.add_argument("--import", dest="do_import", action="store_true")
    ap.add_argument("--epro", help="use this archive instead of exporting")
    ap.add_argument("--placement-plan", action="store_true")
    ap.add_argument("--outline-into", action="store_true")
    ap.add_argument("--footprints", help="comma list of replica footprint names to extract into lib/jlc.pretty")
    ap.add_argument("--copper-into", action="store_true", help="the replica's tracks/vias/zones onto the rebuilt board (layers + nets mapped)")
    ap.add_argument("--graphics-into", action="store_true",
                    help="the replica's FREE graphics (logos, silk text, drawing-layer labels) onto the rebuilt board; Edge.Cuts left to --outline-into")
    ap.add_argument("--graphics-layers", default=None,
                    help="comma list restricting --graphics-into to these KiCad layers (default: every layer but Edge.Cuts)")
    a = ap.parse_args()
    epro = Path(a.epro) if a.epro else None
    if a.export:
        epro = export_epro(a.board, a.project_name or a.board)
    if a.do_import:
        epro = epro or (TMP / f"{a.board}.epro")
        if not epro.exists():
            sys.exit(f"no archive: run with --export (bridge up, project open) or --epro <file>")
        import_epro(a.board, epro)
    if a.placement_plan:
        placement_plan(a.board)
    if a.outline_into:
        outline_into(a.board)
    if a.footprints:
        extract_footprints(a.board, [n for n in a.footprints.split(",") if n])
    if a.copper_into:
        copper_into(a.board)
    if a.graphics_into:
        graphics_into(a.board, [x for x in (a.graphics_layers or "").split(",") if x] or None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
