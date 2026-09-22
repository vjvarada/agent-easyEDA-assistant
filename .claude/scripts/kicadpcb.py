#!/usr/bin/env python3
"""kicadpcb.py -- build and read `.kicad_pcb` boards from code (the KiCad fork's PCB writer).

Sits on `kicaddoc.py`. Provides:
  * `BoardBuilder` -- a minimal, KiCad-10-valid board: layers, setup, nets, footprints
    placed from `.kicad_mod` files (top or bottom), segments, vias, Edge.Cuts lines.
    This is the core of the netlist->board writer (there is no headless "Update PCB
    from Schematic" on KiCad 10.x).
  * `pad_world()` -- footprint pad (local, from the file) -> board position, using the
    transform fitted by `--experiment pcbframes` against `kicad-cli pcb drc`'s
    unconnected-item positions (the same oracle trick as kicadsch E2).
  * `flip_to_bottom()` -- the library->bottom-side flip KiCad applies (verified by the
    `--experiment flip` round-trip through the live IPC API).

Coordinate contract (mm, board space is y-DOWN):
  pad_world = fp_at + R(fp_rot) . pad_local_from_file      (R = [[cos, sin], [-sin, cos]])
  pad angle in the file is ABSOLUTE (library pad angle + footprint rotation); the
  library-frame angle is file_angle - fp_rot.
  No implicit mirror on read: a bottom-side footprint's pad locals are stored ALREADY
  flipped in the file. The flip KiCad applies when a library footprint goes to B.Cu is
  recorded by `--experiment flip` into knowledge/kicad-semantics.md.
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
from kicaddoc import S, Sym  # noqa: E402

PCB_VERSION = 20260206
GENERATOR = "agent-easyeda-assistant"
KICAD_SHARE = Path(os.environ.get("KICAD10_SHARE", str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/KiCad/10.0/share/kicad")))
FOOTPRINT_DIR = KICAD_SHARE / "footprints"

COPPER_LAYERS_2 = [(0, "F.Cu", "signal"), (2, "B.Cu", "signal")]
COPPER_LAYERS_4 = [(0, "F.Cu", "signal"), (4, "In1.Cu", "signal"), (6, "In2.Cu", "signal"), (2, "B.Cu", "signal")]
TECH_LAYERS = [
    (9, "F.Adhes", "user", "F.Adhesive"), (11, "B.Adhes", "user", "B.Adhesive"),
    (13, "F.Paste", "user"), (15, "B.Paste", "user"),
    (5, "F.SilkS", "user", "F.Silkscreen"), (7, "B.SilkS", "user", "B.Silkscreen"),
    (1, "F.Mask", "user"), (3, "B.Mask", "user"),
    (17, "Dwgs.User", "user", "User.Drawings"), (19, "Cmts.User", "user", "User.Comments"),
    (21, "Eco1.User", "user", "User.Eco1"), (23, "Eco2.User", "user", "User.Eco2"),
    (25, "Edge.Cuts", "user"), (27, "Margin", "user"),
    (31, "F.CrtYd", "user", "F.Courtyard"), (29, "B.CrtYd", "user", "B.Courtyard"),
    (35, "F.Fab", "user"), (33, "B.Fab", "user"),
]


def _rot(deg: float):
    r = math.radians(deg)
    c, s = round(math.cos(r), 12), round(math.sin(r), 12)
    return c, s


def pad_world(fp_x: float, fp_y: float, fp_rot: float, lx: float, ly: float) -> tuple[float, float]:
    """Footprint-local (as stored in the board file) -> board position."""
    c, s = _rot(fp_rot)
    return (round(fp_x + c * lx + s * ly, 4), round(fp_y - s * lx + c * ly, 4))


def pad_local(fp_x: float, fp_y: float, fp_rot: float, wx: float, wy: float) -> tuple[float, float]:
    c, s = _rot(fp_rot)
    dx, dy = wx - fp_x, wy - fp_y
    return (round(c * dx - s * dy, 4), round(s * dx + c * dy, 4))


# --------------------------------------------------------------------------- footprint sourcing


class FootprintLib:
    """Finds `.kicad_mod` files by lib id ("Resistor_SMD:R_0402_1005Metric" or "jlc:C0402")."""

    def __init__(self, dirs: list[Path] | None = None, project_libs: dict[str, Path] | None = None):
        self.dirs = dirs or [FOOTPRINT_DIR]
        self.project_libs = project_libs or {}  # nick -> .pretty dir

    def path(self, lib_id: str) -> Path:
        nick, name = lib_id.split(":", 1)
        if nick in self.project_libs:
            p = Path(self.project_libs[nick]) / f"{name}.kicad_mod"
            if p.exists():
                return p
        for d in self.dirs:
            p = d / f"{nick}.pretty" / f"{name}.kicad_mod"
            if p.exists():
                return p
        raise FileNotFoundError(f"footprint {lib_id!r} not found")

    def node(self, lib_id: str) -> list:
        return kd.load(self.path(lib_id))


# --------------------------------------------------------------------------- board builder


class BoardBuilder:
    def __init__(self, copper_layers: int = 2, thickness: float = 1.6, paper: str = "A4",
                 fplib: FootprintLib | None = None):
        self.fplib = fplib or FootprintLib()
        cu = COPPER_LAYERS_2 if copper_layers == 2 else COPPER_LAYERS_4
        layers = S("layers")
        for row in cu:
            layers.append([row[0], row[1], Sym(row[2])])
        for row in TECH_LAYERS:
            n = [row[0], row[1], Sym(row[2])]
            if len(row) > 3:
                n.append(row[3])
            layers.append(n)
        self.root = S("kicad_pcb",
                      S("version", PCB_VERSION),
                      S("generator", GENERATOR),
                      S("generator_version", "10.0"),
                      S("general", S("thickness", thickness), S("legacy_teardrops", Sym("no"))),
                      S("paper", paper),
                      layers,
                      S("setup", S("pad_to_mask_clearance", 0),
                        S("allow_soldermask_bridges_in_footprints", Sym("no")),
                        S("pcbplotparams", S("layerselection", Sym("0x00000000_00000000_00000000_000000af")),
                          S("plot_on_all_layers_selection", Sym("0x00000000_00000000_00000000_00000000")),
                          S("usegerberextensions", Sym("yes")), S("usegerberattributes", Sym("yes")),
                          S("usegerberadvancedattributes", Sym("yes")), S("creategerberjobfile", Sym("yes")),
                          S("subtractmaskfromsilk", Sym("yes")), S("outputdirectory", ""))),
                      )
        self.nets: dict[str, int] = {"": 0}  # ids kept for callers; the 20260206 format stores nets BY NAME only
        self.refs: dict[str, list] = {}

    # ---- nets
    def net(self, name: str) -> int:
        if name not in self.nets:
            nid = max(self.nets.values()) + 1
            self.nets[name] = nid
        return self.nets[name]

    # ---- footprints
    def place(self, lib_id: str, ref: str, x: float, y: float, rot: float = 0, layer: str = "F.Cu",
              value: str = "", pad_nets: dict[str, str] | None = None, fields: dict[str, str] | None = None,
              locked: bool = False, node: list | None = None, dnp: bool = False) -> list:
        fp = kd._deepcopy(node) if node is not None else self.fplib.node(lib_id)
        fp[1] = lib_id
        value = value.replace("{slash}", "/")   # a symbol NAME escapes '/', a footprint VALUE does not: parity compares the unescaped text
        if dnp:   # the sheet's (dnp yes)(in_bom no) must be mirrored here or --schematic-parity flags every DNP part twice
            attr = kd.first(fp, "attr")
            if attr is None:
                attr = kd.S("attr")
                fp.append(attr)
            for tok in ("dnp", "exclude_from_bom"):
                if not any(str(x) == tok for x in kd.atoms(attr)):
                    attr.append(kd.Sym(tok))
        kd.remove_children(fp, "version")
        kd.remove_children(fp, "generator")
        kd.remove_children(fp, "generator_version")
        # header tokens KiCad writes right after the name
        kd.set_child(fp, S("layer", layer))
        # insert (uuid) (at) after layer
        li = fp.index(kd.first(fp, "layer"))
        fp.insert(li + 1, S("uuid", kd.new_uuid()))
        fp.insert(li + 2, S("at", x, y, rot))
        if locked:
            fp.insert(li + 1, S("locked", Sym("yes")))
        # properties
        kd.set_prop(fp, "Reference", ref)
        kd.set_prop(fp, "Value", value or lib_id.split(":")[-1])
        for p in kd.all_(fp, "property"):
            if p[1] in ("Reference", "Value"):
                # text goes on the silk/fab layer at footprint origin; KiCad rotates it with the part
                lay = kd.first(p, "layer")
                if lay is None:
                    p.insert(3, S("layer", "F.SilkS" if p[1] == "Reference" else "F.Fab"))
        for k, v in (fields or {}).items():
            pr = kd.set_prop(fp, k, v, hide=True)
            if kd.first(pr, "layer") is None:
                pr.insert(3, S("layer", "F.Fab"))
        # path (schematic link) -- optional; keep pads netted
        if layer == "B.Cu":
            flip_to_bottom(fp)
        # pad (at x y ANGLE) inside a BOARD footprint is ABSOLUTE: library angle + footprint
        # rotation (verified on a KiCad-saved board: a footprint at -90 carries pads at 270).
        # Positions stay local; only the angle absorbs the rotation.
        for pad in kd.all_(fp, "pad"):
            a = kd.first(pad, "at")
            if a is not None and rot:
                v = kd.atoms(a)
                ang = (float(v[2]) if len(v) > 2 else 0.0) + rot
                ang = ang % 360
                kd.set_atoms(a, [v[0], v[1], ang] if ang else [v[0], v[1]])
        for pad in kd.all_(fp, "pad"):
            n = str(pad[1])
            netname = (pad_nets or {}).get(n)
            kd.remove_children(pad, "net")
            if netname:
                # KiCad puts (net ..) after (layers ..)
                lay = kd.first(pad, "layers")
                i = pad.index(lay) + 1 if lay is not None else len(pad)
                self.net(netname)
                pad.insert(i, S("net", netname))
            if kd.first(pad, "uuid") is None:
                pad.append(S("uuid", kd.new_uuid()))
        self.root.append(fp)
        self.refs[ref] = fp
        return fp

    # ---- copper
    def segment(self, net: str, layer: str, x1: float, y1: float, x2: float, y2: float, width: float, locked: bool = False) -> list:
        n = S("segment", S("start", x1, y1), S("end", x2, y2), S("width", width), S("layer", layer))
        if locked:
            n.append(S("locked", Sym("yes")))
        self.net(net)
        n += [S("net", net), S("uuid", kd.new_uuid())]
        self.root.append(n)
        return n

    def via(self, net: str, x: float, y: float, size: float, drill: float, layers=("F.Cu", "B.Cu"), locked: bool = False) -> list:
        n = S("via", S("at", x, y), S("size", size), S("drill", drill), S("layers", *layers))
        if locked:
            n.append(S("locked", Sym("yes")))
        self.net(net)
        n += [S("net", net), S("uuid", kd.new_uuid())]
        self.root.append(n)
        return n

    def gr_line(self, layer: str, x1: float, y1: float, x2: float, y2: float, width: float = 0.1, locked: bool = False) -> list:
        n = S("gr_line", S("start", x1, y1), S("end", x2, y2), S("stroke", S("width", width), S("type", Sym("solid"))), S("layer", layer))
        if locked:
            n.append(S("locked", Sym("yes")))
        n.append(S("uuid", kd.new_uuid()))
        self.root.append(n)
        return n

    def outline_rect(self, x0: float, y0: float, x1: float, y1: float) -> None:
        for a, b in (((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))):
            self.gr_line("Edge.Cuts", a[0], a[1], b[0], b[1], 0.05)

    def save(self, path: str | os.PathLike) -> Path:
        if kd.first(self.root, "embedded_fonts") is None:
            self.root.append(S("embedded_fonts", Sym("no")))
        kd.save(path, self.root)
        return Path(path)


def flip_to_bottom(fp: list) -> None:
    """Apply KiCad's library->B.Cu flip to a footprint node in place.

    KiCad flips about the footprint's X axis: every local y is negated, every layer name
    swaps F.<->B., text is mirrored, and angles are negated. Verified by `--experiment flip`
    (IPC-placed bottom footprint read back from the file).
    """
    def swap_layer(name: str) -> str:
        if name.startswith("F."):
            return "B." + name[2:]
        if name.startswith("B."):
            return "F." + name[2:]
        return name

    def fix_node(n: list) -> None:
        t = kd.tag(n)
        if t == "at":
            v = kd.atoms(n)
            if len(v) >= 2:
                new = [v[0], -v[1]]
                if len(v) > 2:
                    new.append(-v[2])
                kd.set_atoms(n, new)
        elif t in ("start", "end", "center", "mid", "xy"):
            v = kd.atoms(n)
            if len(v) >= 2:
                kd.set_atoms(n, [v[0], -v[1], *v[2:]])
        elif t == "layer":
            n[1] = swap_layer(n[1])
        elif t == "layers":
            kd.set_atoms(n, [swap_layer(str(a)) if isinstance(a, str) else a for a in kd.atoms(n)])
        for k in kd.children(n):
            fix_node(k)

    def mirror_text(n: list) -> None:
        """KiCad writes `(effects ... (justify mirror))` on every text that lands on a back
        layer; without it DRC raises `nonmirrored_text_on_back_layer` (seen 2026-09-10)."""
        eff = kd.first(n, "effects")
        if eff is None:
            eff = S("effects")
            n.append(eff)
        j = kd.first(eff, "justify")
        if j is None:
            eff.append(S("justify", Sym("mirror")))
        elif not any(str(a) == "mirror" for a in kd.atoms(j)):
            j.append(Sym("mirror"))

    for k in kd.children(fp):
        if kd.tag(k) == "at":
            continue  # the footprint's own position stays
        fix_node(k)
    lay = kd.first(fp, "layer")
    if lay is not None:
        lay[1] = swap_layer(lay[1])
    for k in kd.children(fp):
        if kd.tag(k) in ("property", "fp_text"):
            l2 = kd.first(k, "layer")
            if l2 is not None and str(l2[1]).startswith("B."):
                mirror_text(k)


# --------------------------------------------------------------------------- reading


def footprint_info(fp: list) -> dict:
    x, y, rot = kd.at(fp)
    layer = (kd.first(fp, "layer") or ["", "F.Cu"])[1]
    return {
        "ref": kd.prop(fp, "Reference") or "?", "value": kd.prop(fp, "Value") or "",
        "lib_id": fp[1], "x": x, "y": y, "rot": rot, "layer": layer,
        "locked": kd.first(fp, "locked") is not None,
        "node": fp,
    }


def footprint_pads_world(fp: list) -> list[dict]:
    info = footprint_info(fp)
    out = []
    for p in kd.Footprint(root=fp).pads():
        wx, wy = pad_world(info["x"], info["y"], info["rot"], p["x"], p["y"])
        out.append({**p, "wx": wx, "wy": wy, "abs_rot": p["rot"]})
    return out


# --------------------------------------------------------------------------- experiments


def _kicad_cli() -> str:
    return str(KICAD_SHARE.parent.parent / "bin" / "kicad-cli.exe")


def experiment_pcbframes(workdir: Path) -> int:
    """E2b: fit the footprint pad transform. Oracle = DRC unconnected_items pad positions."""
    workdir.mkdir(parents=True, exist_ok=True)
    b = BoardBuilder()
    b.outline_rect(0, 0, 200, 120)
    cases = []
    i = 0
    for layer in ("F.Cu", "B.Cu"):
        for rot in (0, 90, 180, 270, 45):
            ref = f"Q{i + 1}"
            X, Y = 20 + (i % 5) * 35, 30 + (i // 5) * 50
            # SOT-23: three pads, asymmetric -> distinguishes every transform
            b.place("Package_TO_SOT_SMD:SOT-23", ref, X, Y, rot, layer, pad_nets={"1": "NA", "2": "NB", "3": "NC"})
            cases.append((ref, X, Y, rot, layer))
            i += 1
    p = b.save(workdir / "e2b-frames.kicad_pcb")
    out = workdir / "e2b-frames.drc.json"
    subprocess.run([_kicad_cli(), "pcb", "drc", "--format", "json", "--severity-all", "-o", str(out), str(p)], check=True, capture_output=True)
    rep = json.loads(out.read_text(encoding="utf-8"))
    observed: dict[str, dict[str, tuple[float, float]]] = {}
    for v in rep.get("unconnected_items", []):
        for it in v["items"]:
            d = it["description"]  # "Pad 1 [NA] of Q1 on F.Cu"
            if d.startswith("Pad ") and " of " in d:
                num = d.split()[1]
                ref = d.split(" of ")[1].split()[0]
                observed.setdefault(ref, {})[num] = (round(it["pos"]["x"], 4), round(it["pos"]["y"], 4))  # pcb drc pos IS mm (unlike sch erc)
    board = kd.Pcb(p)
    worst = 0.0
    n = 0
    for ref, X, Y, rot, layer in cases:
        fp = board.footprint(ref)
        pred = {pp["number"]: (pp["wx"], pp["wy"]) for pp in footprint_pads_world(fp)}
        obs = observed.get(ref, {})
        res = max((math.dist(pred[k], obs[k]) for k in obs if k in pred), default=float("inf"))
        worst = max(worst, res)
        n += len(obs)
        print(f"{ref:3} {layer:5} rot={rot:3}  residual={res:.4f}  pred={pred}  obs={obs}")
    print(f"E2b: {n} pad samples, worst residual {worst:.4f} mm -> {'PASS' if worst < 0.002 else 'FAIL'}")
    return 0 if worst < 0.002 else 1


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--experiment", choices=["pcbframes"])
    ap.add_argument("--workdir", default=".tmp/kicad-experiments")
    a = ap.parse_args()
    if a.experiment == "pcbframes":
        sys.exit(experiment_pcbframes(Path(a.workdir)))
    ap.print_help()
