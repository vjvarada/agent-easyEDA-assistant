#!/usr/bin/env python3
"""kicadsch.py -- build `.kicad_sch` sheets from code (the KiCad fork's schematic writer).

Sits on `kicaddoc.py`. Knows how to embed library symbols (flattening `extends`),
place symbol instances, draw wires/labels/junctions/no-connects, add power symbols,
and compute every placed pin's WORLD position from the library pin geometry using the
transform fitted in the E2 experiment (`--experiment frames`).

Coordinate contract (mm, verified 2026-09-09 against KiCad 10.0.6 with kicad-cli ERC
pin positions as the oracle -- see knowledge/kicad-semantics.md):
    library space: x right, y UP        (as written in .kicad_sym)
    sheet space:   x right, y DOWN      (as written in .kicad_sch)
    a pin at library (px, py) on a symbol placed at (X, Y, rot, mirror) lands at
        world = (X, Y) + M(mirror) . R(rot) . (px, -py)
    with R the rotation as KiCad writes it in the y-DOWN frame (matrix [[cos, sin],
    [-sin, cos]] for angle rot in degrees) and M the mirror applied AFTER rotation, in
    SHEET space: (mirror x) negates the world y offset, (mirror y) negates the world x
    offset.  Fitted mirror-before-rotation first and it failed on every mirrored
    90/270 case; the fit below is exact (0.0000 mm residual on 36 pin samples).
    kicad-cli ERC JSON `pos` values are the sheet coordinate / 100 (verified: a pin at
    45.72 mm reports 0.4572 with coordinate_units "mm") -- scale them back.

Wire-connectivity physics (E1, same experiment file): see knowledge/kicad-semantics.md;
`pin_world()` is what the wire solver uses to know where a stub must end.
"""
from __future__ import annotations

import math
import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
from kicaddoc import S, Sym  # noqa: E402

SCH_VERSION = 20260306
GENERATOR = "agent-easyeda-assistant"
GENERATOR_VERSION = "kicad-fork"
GRID = 1.27  # 50 mil, the KiCad schematic default grid
ERC_POS_SCALE = 100.0  # kicad-cli 10.0.6 ERC/DRC JSON `pos` = mm / 100 (verified in E2)

KICAD_SHARE = Path(os.environ.get("KICAD10_SHARE", str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/KiCad/10.0/share/kicad")))
SYMBOL_DIR = KICAD_SHARE / "symbols"


# --------------------------------------------------------------------------- transform


def _rot(deg: float) -> tuple[float, float, float, float]:
    r = math.radians(deg)
    c, s = round(math.cos(r), 12), round(math.sin(r), 12)
    return (c, s, -s, c)  # y-down CCW as KiCad writes it: [x'] = [c s; -s c] [x]


def pin_world(px: float, py: float, X: float, Y: float, rot: float, mirror: str | None) -> tuple[float, float]:
    """Library pin (px, py) -> sheet position. Contract in the module docstring."""
    x, y = px, -py  # library y-up -> sheet y-down
    a, b, c, d = _rot(rot)
    wx, wy = a * x + b * y, c * x + d * y
    if mirror == "x":      # (mirror x) = flip about the sheet X axis, applied AFTER rotation
        wy = -wy
    elif mirror == "y":    # (mirror y) = flip about the sheet Y axis, applied AFTER rotation
        wx = -wx
    return (round(X + wx, 4), round(Y + wy, 4))


# --------------------------------------------------------------------------- library access


class LibCache:
    """Reads symbols out of `.kicad_sym` libraries; flattens `extends`."""

    def __init__(self, dirs: list[Path] | None = None):
        self.dirs = dirs or [SYMBOL_DIR]
        self._libs: dict[str, kd.SymLib] = {}

    def lib(self, nick: str) -> kd.SymLib:
        if nick not in self._libs:
            for d in self.dirs:
                p = d / f"{nick}.kicad_sym"
                if p.exists():
                    self._libs[nick] = kd.SymLib(p)
                    break
            else:
                raise FileNotFoundError(f"symbol library {nick!r} not found in {self.dirs}")
        return self._libs[nick]

    def symbol(self, lib_id: str) -> list:
        """A FLATTENED, deep-copied library symbol renamed to its full lib_id ("Device:R")."""
        nick, name = lib_id.split(":", 1)
        lib = self.lib(nick)
        node = lib.symbol(name)
        if node is None:
            raise KeyError(f"{lib_id} not in {nick}.kicad_sym")
        node = _deepcopy(node)
        parent_name = kd.SymLib.extends(node)
        if parent_name:
            parent = self.symbol(f"{nick}:{parent_name}")
            node = _flatten(node, parent, name)
        node[1] = lib_id
        # unit sub-symbols are named "<name>_<unit>_<style>": KiCad keeps the bare name there
        return node


def _deepcopy(n: Any) -> Any:
    if isinstance(n, list):
        return [_deepcopy(x) for x in n]
    return n


def _flatten(child: list, parent: list, name: str) -> list:
    """Derived symbol = parent's graphics/pins + child's property overrides (KiCad's flatten rule)."""
    out = _deepcopy(parent)
    kd.remove_children(out, "extends")
    # rename unit sub-symbols from parent name to child name
    pname = parent[1].split(":", 1)[-1]
    for u in kd.all_(out, "symbol"):
        if isinstance(u[1], str) and u[1].startswith(pname + "_"):
            u[1] = name + u[1][len(pname):]
    for p in kd.all_(child, "property"):
        kd.set_child(out, _deepcopy(p))
    for t in ("pin_names", "pin_numbers", "exclude_from_sim", "in_bom", "on_board", "in_pos_files"):
        c = kd.first(child, t)
        if c is not None:
            kd.set_child(out, _deepcopy(c))
    return out


# --------------------------------------------------------------------------- sheet builder


class SheetBuilder:
    def __init__(self, project: str, paper: str = "A3", title: str | None = None, uuid: str | None = None,
                 instance_path: str | None = None, child: bool = False):
        self.project = project
        self.uuid = uuid or kd.new_uuid()
        # symbol instance paths: "/<root uuid>" on a root sheet, "/<root>/<sheet node uuid>" on a
        # child page (KiCad hierarchical convention); a child file carries no sheet_instances
        self.instance_path = instance_path or ("/" + self.uuid)
        self.child = child
        self.root = S("kicad_sch",
                      S("version", SCH_VERSION),
                      S("generator", GENERATOR),
                      S("generator_version", GENERATOR_VERSION),
                      S("uuid", self.uuid),
                      S("paper", paper))
        if title:
            self.root.append(S("title_block", S("title", title)))
        self.root.append(S("lib_symbols"))
        self._embedded: set[str] = set()
        self.libs = LibCache()
        self._pins_by_lib: dict[str, list[dict]] = {}
        self.placed: dict[str, dict] = {}  # ref -> {lib_id, x, y, rot, mirror, node}

    # ---- library symbols
    def embed(self, lib_id: str) -> list[dict]:
        if lib_id not in self._embedded:
            sym = self.libs.symbol(lib_id)
            kd.first(self.root, "lib_symbols").append(sym)
            self._embedded.add(lib_id)
            self._pins_by_lib[lib_id] = kd.SymLib.pins(sym)
        return self._pins_by_lib[lib_id]

    # ---- instances
    def place(self, lib_id: str, ref: str, x: float, y: float, rot: float = 0, mirror: str | None = None,
              value: str | None = None, footprint: str = "", fields: dict[str, str] | None = None,
              unit: int = 1, in_bom: bool = True, on_board: bool = True, dnp: bool = False,
              hide_value: bool = False) -> list:
        pins = self.embed(lib_id)
        node = S("symbol",
                 S("lib_id", lib_id),
                 S("at", x, y, rot),
                 *([S("mirror", Sym(mirror))] if mirror else []),
                 S("unit", unit),
                 S("body_style", 1),
                 S("exclude_from_sim", Sym("no")),
                 S("in_bom", Sym("yes" if in_bom else "no")),
                 S("on_board", Sym("yes" if on_board else "no")),
                 S("in_pos_files", Sym("yes")),
                 S("dnp", Sym("yes" if dnp else "no")),
                 S("uuid", kd.new_uuid()))
        # properties: KiCad requires Reference/Value/Footprint/Datasheet/Description
        node.append(_prop("Reference", ref, x + 2.54, y - 1.27))
        node.append(_prop("Value", value if value is not None else lib_id.split(":")[-1], x + 2.54, y + 1.27, hide=hide_value))
        node.append(_prop("Footprint", footprint, x, y, hide=True))
        node.append(_prop("Datasheet", (fields or {}).get("Datasheet", ""), x, y, hide=True))
        node.append(_prop("Description", (fields or {}).get("Description", ""), x, y, hide=True))
        for k, v in (fields or {}).items():
            if k in ("Datasheet", "Description"):
                continue
            node.append(_prop(k, v, x, y, hide=True))
        for p in pins:
            if p["unit"].endswith(f"_{unit}_1") or p["unit"].endswith("_0_1"):
                node.append(S("pin", p["number"], S("uuid", kd.new_uuid())))
        node.append(S("instances", S("project", self.project,
                                     S("path", self.instance_path, S("reference", ref), S("unit", unit)))))
        self.root.append(node)
        self.placed[ref] = {"lib_id": lib_id, "x": x, "y": y, "rot": rot, "mirror": mirror, "unit": unit, "node": node}
        return node

    def pin_positions(self, ref: str) -> dict[str, tuple[float, float]]:
        p = self.placed[ref]
        out = {}
        for pin in self._pins_by_lib[p["lib_id"]]:
            if not (pin["unit"].endswith(f"_{p['unit']}_1") or pin["unit"].endswith("_0_1")):
                continue
            out[pin["number"]] = pin_world(pin["x"], pin["y"], p["x"], p["y"], p["rot"], p["mirror"])
        return out

    def power(self, net: str, x: float, y: float, rot: float = 0, ref: str | None = None, lib: str = "power",
              lib_id: str | None = None) -> list:
        """A power symbol (`power:GND`, `power:+3V3` ...). Its Value IS the net name; `lib_id`
        overrides the symbol used (a project-library clone for a rail KiCad does not ship)."""
        lib_id = lib_id or f"{lib}:{net}"
        ref = ref or f"#PWR{len([r for r in self.placed if r.startswith('#PWR')]) + 1:03d}"
        node = self.place(lib_id, ref, x, y, rot, value=net, in_bom=False, on_board=False)
        # KiCad hides the reference of power symbols
        for p in kd.all_(node, "property"):
            if p[1] == "Reference":
                kd._set_hide(p, True)
        return node

    # ---- graphics
    def wire(self, x1: float, y1: float, x2: float, y2: float) -> list:
        node = S("wire", S("pts", S("xy", x1, y1), S("xy", x2, y2)),
                 S("stroke", S("width", 0), S("type", Sym("default"))), S("uuid", kd.new_uuid()))
        self.root.append(node)
        return node

    def label(self, text: str, x: float, y: float, rot: float = 0, kind: str = "label", shape: str = "input") -> list:
        tagname = {"label": "label", "global": "global_label", "hier": "hierarchical_label"}[kind]
        node = S(tagname, text)
        if kind != "label":
            node.append(S("shape", Sym(shape)))
        node += [S("at", x, y, rot),
                 S("effects", S("font", S("size", 1.27, 1.27)), S("justify", Sym("left"), Sym("bottom"))),
                 S("uuid", kd.new_uuid())]
        self.root.append(node)
        return node

    def junction(self, x: float, y: float) -> list:
        node = S("junction", S("at", x, y), S("diameter", 0), S("color", 0, 0, 0, 0), S("uuid", kd.new_uuid()))
        self.root.append(node)
        return node

    def no_connect(self, x: float, y: float) -> list:
        node = S("no_connect", S("at", x, y), S("uuid", kd.new_uuid()))
        self.root.append(node)
        return node

    def text(self, s: str, x: float, y: float, size: float = 1.27) -> list:
        node = S("text", s, S("exclude_from_sim", Sym("no")), S("at", x, y, 0),
                 S("effects", S("font", S("size", size, size)), S("justify", Sym("left"), Sym("bottom"))),
                 S("uuid", kd.new_uuid()))
        self.root.append(node)
        return node

    def rect(self, x1: float, y1: float, x2: float, y2: float) -> list:
        node = S("rectangle", S("start", x1, y1), S("end", x2, y2),
                 S("stroke", S("width", 0), S("type", Sym("default"))), S("fill", S("type", Sym("none"))),
                 S("uuid", kd.new_uuid()))
        self.root.append(node)
        return node

    # ---- hierarchical sheets (multi-page)
    def sheet(self, name: str, file: str, x: float, y: float, w: float, h: float, page: int,
              uuid: str | None = None) -> list:
        """A `(sheet ...)` node on a ROOT sheet pointing at a child file; KiCad numbers pages
        through the (instances (project (path "/<root>" (page N)))) block."""
        u = uuid or kd.new_uuid()
        node = S("sheet", S("at", x, y), S("size", w, h), S("exclude_from_sim", Sym("no")), S("in_bom", Sym("yes")),
                 S("on_board", Sym("yes")), S("dnp", Sym("no")), S("fields_autoplaced", Sym("yes")),
                 S("stroke", S("width", 0.1524), S("type", Sym("solid"))), S("fill", S("color", 0, 0, 0, 0.0)),
                 S("uuid", u),
                 S("property", "Sheetname", name, S("at", x, y - 0.7, 0),
                   S("effects", S("font", S("size", 1.524, 1.524)), S("justify", Sym("left"), Sym("bottom")))),
                 S("property", "Sheetfile", file, S("at", x, y + h + 0.6, 0),
                   S("effects", S("font", S("size", 1.524, 1.524)), S("justify", Sym("left"), Sym("top")))),
                 S("instances", S("project", self.project, S("path", "/" + self.uuid, S("page", str(page))))))
        self.root.append(node)
        return node

    # ---- finish
    def finish(self) -> list:
        if not self.child:
            self.root.append(S("sheet_instances", S("path", "/", S("page", "1"))))
        self.root.append(S("embedded_fonts", Sym("no")))
        return self.root

    def save(self, path: str | os.PathLike) -> Path:
        if kd.first(self.root, "embedded_fonts") is None:
            self.finish()
        kd.save(path, self.root)
        return Path(path)


def _prop(name: str, value: str, x: float, y: float, hide: bool = False, rot: float = 0) -> list:
    p = S("property", name, value, S("at", x, y, rot), S("show_name", Sym("no")), S("do_not_autoplace", Sym("no")))
    if hide:
        p.append(S("hide", Sym("yes")))
    p.append(S("effects", S("font", S("size", 1.27, 1.27)), S("justify", Sym("left"))))
    return p


# --------------------------------------------------------------------------- experiments (Phase 0)


def _kicad_cli() -> str:
    return str(KICAD_SHARE.parent.parent / "bin" / "kicad-cli.exe")


def _erc_items(sch_path: Path, types: set[str]) -> list[dict]:
    import json
    import subprocess
    out = sch_path.with_suffix(".erc.json")
    subprocess.run([_kicad_cli(), "sch", "erc", "--format", "json", "--severity-all", "-o", str(out), str(sch_path)],
                   check=True, capture_output=True)
    rep = json.loads(out.read_text(encoding="utf-8"))
    items = []
    for sheet in rep["sheets"]:
        for v in sheet["violations"]:
            if v["type"] in types:
                items.append(v)
    return items


def _netlist(sch_path: Path) -> dict[str, list[str]]:
    import subprocess
    out = sch_path.with_suffix(".net")
    subprocess.run([_kicad_cli(), "sch", "export", "netlist", "--format", "kicadsexpr", "-o", str(out), str(sch_path)],
                   check=True, capture_output=True)
    n = kd.load(out)
    nets: dict[str, list[str]] = {}
    for net in kd.children(kd.first(n, "nets")):
        name = kd.first(net, "name")[1]
        nets[name] = sorted(f"{kd.first(nd, 'ref')[1]}.{kd.first(nd, 'pin')[1]}" for nd in kd.all_(net, "node"))
    return nets


def experiment_frames(workdir: Path) -> int:
    """E2: fit/verify the pin transform. Oracle = ERC 'pin_not_connected' item positions."""
    workdir.mkdir(parents=True, exist_ok=True)
    b = SheetBuilder("e2")
    cases = []
    x0, y0 = 50.8, 50.8
    i = 0
    for mirror in (None, "x", "y"):
        for rot in (0, 90, 180, 270):
            ref = f"Q{i + 1}"
            X, Y = x0 + (i % 6) * 38.1, y0 + (i // 6) * 38.1
            b.place("Transistor_BJT:Q_NPN_BCE", ref, X, Y, rot, mirror)
            cases.append((ref, X, Y, rot, mirror))
            i += 1
    p = b.save(workdir / "e2-frames.kicad_sch")
    items = _erc_items(p, {"pin_not_connected"})
    observed: dict[str, set[tuple[float, float]]] = {}
    for v in items:
        for it in v["items"]:
            # "Symbol Q1 pin 1 [B, Input]" -> Q1
            desc = it["description"]
            ref = desc.split()[1] if desc.startswith("Symbol") else None
            if ref:
                observed.setdefault(ref, set()).add((round(it["pos"]["x"] * ERC_POS_SCALE, 4), round(it["pos"]["y"] * ERC_POS_SCALE, 4)))
    worst = 0.0
    n = 0
    for ref, X, Y, rot, mirror in cases:
        pred = set(b.pin_positions(ref).values())
        obs = observed.get(ref, set())
        for pt in pred:
            d = min((math.dist(pt, o) for o in obs), default=float("inf"))
            worst = max(worst, d)
            n += 1
        flag = "ok" if pred == obs else "MISMATCH"
        print(f"{ref:4} rot={rot:3} mirror={mirror or '-':1}  predicted={sorted(pred)}  observed={sorted(obs)}  {flag}")
    print(f"E2: {n} pin samples, worst residual {worst:.4f} mm -> {'PASS' if worst < 0.001 else 'FAIL'}")
    return 0 if worst < 0.001 else 1


def experiment_wires(workdir: Path) -> int:
    """E1: wire-connectivity physics. Oracle = kicad-cli netlist."""
    workdir.mkdir(parents=True, exist_ok=True)
    results = []

    def run(name: str, build) -> dict[str, list[str]]:
        b = SheetBuilder("e1")
        build(b)
        p = b.save(workdir / f"e1-{name}.kicad_sch")
        nets = _netlist(p)
        results.append((name, nets))
        return nets

    # Two vertical resistors: R1 at (50.8, 50.8) pins at y=47.0/54.6 ; R2 at (76.2, 50.8)
    def two_r(b: SheetBuilder):
        b.place("Device:R", "R1", 50.8, 50.8)
        b.place("Device:R", "R2", 76.2, 50.8)
        b.place("Device:R", "R3", 101.6, 50.8)

    # a) endpoints coincide: R1.1 -> R2.1 via one wire through both pin ends
    def a(b):
        two_r(b)
        (x1, y1), (x2, y2) = b.pin_positions("R1")["1"], b.pin_positions("R2")["1"]
        b.wire(x1, y1, x1, y1 - 5.08); b.wire(x1, y1 - 5.08, x2, y2 - 5.08); b.wire(x2, y2 - 5.08, x2, y2)
    # b) T without junction: R3.1 wire ends mid-segment of the R1-R2 bus wire
    def bcase(b):
        a(b)
        (x3, y3) = b.pin_positions("R3")["1"]
        xm = 63.5  # mid of the horizontal run at y = 47.0-5.08
        b.wire(x3, y3, x3, y3 - 5.08); b.wire(x3, y3 - 5.08, xm, y3 - 5.08)
    # c) same T WITH junction
    def c(b):
        bcase(b)
        (x3, y3) = b.pin_positions("R3")["1"]
        b.junction(63.5, y3 - 5.08)
    # d) collinear overlap: two separate wires overlapping on the same line, no shared endpoint
    def d(b):
        two_r(b)
        (x1, y1), (x2, y2) = b.pin_positions("R1")["1"], b.pin_positions("R2")["1"]
        b.wire(x1, y1, x1, y1 - 5.08); b.wire(x2, y2, x2, y2 - 5.08)
        b.wire(x1, y1 - 5.08, 66.04, y1 - 5.08)      # from R1 to x=66.04
        b.wire(60.96, y2 - 5.08, x2, y2 - 5.08)      # from x=60.96 to R2 -> overlaps 60.96..66.04
    # e) crossing wires (R1-R2 horizontal, R3 vertical crossing it), no junction
    def e(b):
        a(b)
        (x3, y3) = b.pin_positions("R3")["1"]
        b.wire(63.5, y3 - 12.7, 63.5, y3 + 2.54)  # vertical through the horizontal run at y = y3-5.08
        b.wire(63.5, y3 + 2.54, x3, y3 + 2.54); b.wire(x3, y3 + 2.54, x3, y3)  # ... hmm this touches R3.1 stub; keep
    # f) label mid-wire vs at endpoint: two named stubs, label anchored mid-segment of one, at the end of other
    def f(b):
        two_r(b)
        (x1, y1), (x2, y2) = b.pin_positions("R1")["1"], b.pin_positions("R2")["1"]
        b.wire(x1, y1, x1, y1 - 7.62); b.label("NETA", x1, y1 - 3.81)          # mid-segment anchor
        b.wire(x2, y2, x2, y2 - 7.62); b.label("NETA", x2, y2 - 7.62)          # endpoint anchor
    # g) label anchored NEAR but not ON the wire (0.5 mm off) -> expect NOT connected
    def g(b):
        two_r(b)
        (x1, y1), (x2, y2) = b.pin_positions("R1")["1"], b.pin_positions("R2")["1"]
        b.wire(x1, y1, x1, y1 - 7.62); b.label("NETB", x1 + 0.5, y1 - 3.81)
        b.wire(x2, y2, x2, y2 - 7.62); b.label("NETB", x2, y2 - 7.62)
    # h) wire passing THROUGH a pin end (not ending on it): R3.1 pin end lies mid-segment of a wire
    def h(b):
        two_r(b)
        (x3, y3) = b.pin_positions("R3")["1"]
        b.wire(x3 - 10, y3, x3 + 10, y3)
    # i) power symbols: two GND symbols, no wires -> same net; plus a pin wired to one
    def i_(b):
        two_r(b)
        (x1, y1) = b.pin_positions("R1")["2"]
        b.power("GND", x1, y1 + 5.08); b.wire(x1, y1, x1, y1 + 5.08)
        (x2, y2) = b.pin_positions("R2")["2"]
        b.power("GND", x2, y2)  # directly on the pin end, no wire
    # j) global label vs local label with the same text -> separate nets?
    def j(b):
        two_r(b)
        (x1, y1), (x2, y2) = b.pin_positions("R1")["1"], b.pin_positions("R2")["1"]
        b.wire(x1, y1, x1, y1 - 7.62); b.label("SIG", x1, y1 - 7.62)
        b.wire(x2, y2, x2, y2 - 7.62); b.label("SIG", x2, y2 - 7.62, kind="global")

    for name, fn in [("a-endpoints", a), ("b-tee-nojunction", bcase), ("c-tee-junction", c), ("d-collinear-overlap", d),
                     ("e-crossing", e), ("f-label-mid-vs-end", f), ("g-label-off-wire", g), ("h-wire-through-pin", h),
                     ("i-power-symbols", i_), ("j-global-vs-local", j)]:
        nets = run(name, fn)
        print(f"== {name}")
        for k, v in sorted(nets.items()):
            print(f"   {k:28} {v}")
    return 0


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--experiment", choices=["frames", "wires"], help="run a Phase-0 semantics experiment")
    ap.add_argument("--workdir", default=".tmp/kicad-experiments")
    args = ap.parse_args()
    if args.experiment == "frames":
        sys.exit(experiment_frames(Path(args.workdir)))
    if args.experiment == "wires":
        sys.exit(experiment_wires(Path(args.workdir)))
    ap.print_help()
