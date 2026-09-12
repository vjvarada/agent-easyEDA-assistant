#!/usr/bin/env python3
"""schgen_k.py -- schgen IR -> `.kicad_sch` (the KiCad fork's schematic generator).

Consumes the SAME IR schlayout.py compiles (parts with lcsc/x/y/rot/mirror/nets, optional
routed wires, ports, frames, auto_flags, auto_ports, pages) and writes a KiCad 10 sheet
through kicadsch.SheetBuilder, then proves it with kicad-cli: the exported netlist must
equal the IR's nets (schlint's job on EasyEDA), and ERC must report no errors.

    python schgen_k.py --board <b> [--ir boards/<b>/ir.json] [--out boards/<b>/<b>.kicad_sch]

Contract (all verified in knowledge/kicad-semantics.md):
  * IR units are 10 mil (0.254 mm), y-DOWN; the sheet is mm, y-DOWN -> scale only, plus a
    translation that keeps every coordinate positive and on the 1.27 mm grid.
  * IR `rot` (schlayout.rot_point: (x,y)->(y,-x) at 90) is the SAME rotation KiCad writes,
    so `rot` maps 1:1. IR `mirror` is an x-negation BEFORE rotation; KiCad mirrors AFTER
    rotation, so (rot, mirror) -> KiCad (mirror y, rot = -rot mod 360). The generator
    checks its own prediction of every pin position against schlayout's model and refuses
    to write if they disagree.
  * Connectivity is by NAME, as on EasyEDA: every wired pin gets a stub wire of one grid
    step outward (the measured pin direction) ending in a marker -- a power symbol for
    `auto_flags` nets (Power up / Ground down, cloned from KiCad's power:VCC / power:GND so
    the glyphs are KiCad's own), a local label otherwise. Routed `wires[]` from the IR are
    drawn as given and get a junction wherever an endpoint lands mid-segment of another
    wire (E1: a T without a junction is NOT connected in KiCad).
  * Frames become a rectangle + title text on the sheet.
"""
from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadsch as ks  # noqa: E402
from kicaddoc import S, Sym  # noqa: E402
import kicadlib  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
UNIT = 0.254
GRID_UNITS = 5           # 5 x 10 mil = 1.27 mm
STUB_UNITS = 10          # 2.54 mm stub from the pin to its marker
MARGIN_UNITS = 100       # sheet margin
_DIR = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}   # IR frame, y-down


def rot_point(x, y, rot):
    r = rot % 360
    if r == 0:
        return x, y
    if r == 90:
        return y, -x
    if r == 180:
        return -x, -y
    return -y, x


def rot_dir_cw(d, rot):
    x, y = d
    for _ in range((rot // 90) % 4):
        x, y = y, -x
    return x, y


class Generator:
    def __init__(self, board: str, ir: dict, project: str | None = None, page: str | None = None,
                 multipage: bool = False, flagged: set[str] | None = None):
        self.board = board
        self.ir = ir
        self.project = project or board
        self.page = page              # page key on a multi-page board, else None
        self.multipage = multipage    # cross-page nets need GLOBAL labels
        # one PWR_FLAG per rail on the WHOLE schematic: a shared set across pages (two flags on
        # one rail is an ERC pin_to_pin error, seen on the 2-page n600 test)
        self._flagged_shared = flagged
        self.man = kicadlib.load_manifest(board)
        self.board = board
        cache_p = kicadlib.CACHE_DIR / "symbol-metrics.json"
        self.metrics = json.loads(cache_p.read_text(encoding="utf-8"))
        self.libdir = kicadlib.lib_dir(board)
        self._pending_lib: list[list] = []   # PWR_<net> clones, flushed to jlc.kicad_sym only once the sheet is proven
        if page:
            self.b = ks.SheetBuilder(self.project, paper="A3", title=f"{board} - {page}",
                                     uuid=stable_uuid(board, f"page:{page}"),
                                     instance_path=f"/{stable_uuid(board, '')}/{stable_uuid(board, f'sheetnode:{page}')}",
                                     child=True)
        else:
            self.b = ks.SheetBuilder(self.project, paper="A3", title=board, uuid=stable_uuid(board, ""))
        self.b.libs = ks.LibCache([self.libdir, ks.SYMBOL_DIR])
        self._power_templates: dict[str, list] = {}
        self._flagged: set[str] = self._flagged_shared if self._flagged_shared is not None else set()
        self.offset = (0, 0)
        self.errors: list[str] = []

    # ---- coordinates
    def _fit(self) -> None:
        xs, ys = [], []
        for p in self.ir["parts"]:
            e = self.metrics[p["lcsc"]]
            bb = e["bbox"]
            xs += [p["x"] + bb[0] - 60, p["x"] + bb[2] + 60]
            ys += [p["y"] + bb[1] - 60, p["y"] + bb[3] + 60]
        for f in self.ir.get("frames", []):
            bb = f["bbox"]; xs += [bb[0], bb[2]]; ys += [bb[1], bb[3]]
        x0, y0 = min(xs), min(ys)
        # translate by a multiple of the grid so the plan's own snap survives
        ox = -math.floor((x0 - MARGIN_UNITS) / GRID_UNITS) * GRID_UNITS
        oy = -math.floor((y0 - MARGIN_UNITS) / GRID_UNITS) * GRID_UNITS
        self.offset = (ox, oy)

    def mm(self, x: float, y: float) -> tuple[float, float]:
        return (round((x + self.offset[0]) * UNIT, 4), round((y + self.offset[1]) * UNIT, 4))

    # ---- parts
    def place_parts(self) -> None:
        for p in self.ir["parts"]:
            e = self.metrics[p["lcsc"]]
            m = self.man[p["lcsc"]]
            rot = int(p.get("rot", 0)) % 360
            mirror = bool(p.get("mirror"))
            k_rot = (-rot) % 360 if mirror else rot
            k_mirror = "y" if mirror else None
            X, Y = self.mm(p["x"], p["y"])
            fields = {"LCSC Part #": p["lcsc"], "LCSC": p["lcsc"], "Datasheet": m.get("datasheet", "")}
            node = self.b.place(m["symbol"], p["id"], X, Y, k_rot, k_mirror, value=m.get("value", ""),
                                footprint=m.get("footprint", ""), fields=fields,
                                in_bom=not p.get("dnp"), dnp=bool(p.get("dnp")))
            # self-check: KiCad pin positions vs schlayout's model
            pred = self.b.pin_positions(p["id"])
            for num, (px, py) in e["pins"].items():
                lx, ly = (-px, py) if mirror else (px, py)
                rx, ry = rot_point(lx, ly, rot)
                want = self.mm(p["x"] + rx, p["y"] + ry)
                got = pred.get(num)
                if got is None and num not in (p.get("nets") or {}):
                    continue   # a pin on an unplaced unit of a multi-unit symbol (DS3231's NC unit) with no net: nothing to check
                if got is None or abs(got[0] - want[0]) > 0.002 or abs(got[1] - want[1]) > 0.002:
                    self.errors.append(f"{p['id']} pin {num}: schlayout model {want} vs KiCad {got}")
            self._place_texts(node, e, rot, mirror, X, Y)
            # STABLE identity (Copperhead's convention, adopted): the symbol uuid is uuid5 of
            # "<board>/<ref>", so a regenerated sheet keeps every board footprint's schematic
            # `(path ...)` valid and `pcbupdate_k` can sync nets without re-placing anything.
            kd.first(node, "uuid")[1] = stable_uuid(self.board, p["id"])
            p["_node"] = node

    def _place_texts(self, node: list, e: dict, rot: int, mirror: bool, X: float, Y: float) -> None:
        """Reference above / Value below a horizontal part, both to the right of a vertical one,
        computed from the measured body bbox so labels never sit on the symbol or its stubs."""
        x0, y0, x1, y1 = e["bbox"]
        if mirror:
            x0, x1 = -x1, -x0
        corners = [rot_point(x, y, rot) for x, y in ((x0, y0), (x1, y0), (x0, y1), (x1, y1))]
        bx0 = min(c[0] for c in corners); bx1 = max(c[0] for c in corners)
        by0 = min(c[1] for c in corners); by1 = max(c[1] for c in corners)
        tall = (by1 - by0) > (bx1 - bx0)
        if tall:
            ref = (X + (bx1 + 5) * UNIT, Y - 2.54 * 0.5)
            val = (X + (bx1 + 5) * UNIT, Y + 2.54 * 0.5)
            justify = "left"
        else:
            ref = (X + bx0 * UNIT, Y + (by0 - 5) * UNIT)
            val = (X + bx0 * UNIT, Y + (by1 + 5) * UNIT)
            justify = "left"
        for pr in kd.all_(node, "property"):
            if pr[1] in ("Reference", "Value"):
                x, y = ref if pr[1] == "Reference" else val
                kd.set_atoms(kd.first(pr, "at"), [round(x, 4), round(y, 4), 0])
                eff = kd.first(pr, "effects")
                kd.remove_children(eff, "justify")
                eff.append(S("justify", Sym(justify)))

    # ---- stubs + markers
    def draw_stubs(self) -> None:
        flags = self.ir.get("auto_flags") or {}
        for p in self.ir["parts"]:
            e = self.metrics[p["lcsc"]]
            rot = int(p.get("rot", 0)) % 360
            mirror = bool(p.get("mirror"))
            pins = self.b.pin_positions(p["id"])
            for num, net in (p.get("nets") or {}).items():
                if num not in pins:
                    self.errors.append(f"{p['id']}: net {net} on unknown pin {num}")
                    continue
                d = _DIR[int(e["pindirs"].get(num, 0))]
                if mirror:
                    d = (-d[0], d[1])
                d = rot_dir_cw(d, rot)
                x1, y1 = pins[num]
                x2, y2 = round(x1 + d[0] * STUB_UNITS * UNIT, 4), round(y1 + d[1] * STUB_UNITS * UNIT, 4)
                self.b.wire(x1, y1, x2, y2)
                kind = flags.get(net)
                if kind in ("Power", "Ground"):
                    self.power_marker(net, kind, x2, y2, d)
                else:
                    self.label(net, x2, y2, d)

    def label(self, net: str, x: float, y: float, d) -> None:
        rot = {(1, 0): 0, (-1, 0): 180, (0, -1): 90, (0, 1): 270}[d]
        # a local label is one sheet's scope; on a multi-page board every signal name must
        # reach across pages, so labels become global (power symbols already are)
        self.b.label(net, x, y, rot, kind="global" if self.multipage else "label")

    def power_marker(self, net: str, kind: str, x: float, y: float, d) -> None:
        lib_id = self._power_symbol(net, kind)
        if kind == "Ground":
            rot = {(0, 1): 0, (1, 0): 90, (0, -1): 180, (-1, 0): 270}[d]
        else:
            rot = {(0, -1): 0, (-1, 0): 90, (0, 1): 180, (1, 0): 270}[d]
        self.b.power(net, x, y, rot, lib_id=lib_id)
        # KiCad ERC wants every power net DRIVEN: one PWR_FLAG per rail/ground net, placed on
        # the first marker's stub end, turned 90 deg from the rail glyph so the two do not overlap.
        if net not in self._flagged:
            self._flagged.add(net)
            self.b.embed("power:PWR_FLAG")
            flg = self.b.place("power:PWR_FLAG", f"#FLG{len(self._flagged):03d}", x, y, (rot + 90) % 360,
                               value="PWR_FLAG", in_bom=False, on_board=False, hide_value=True)
            for pr in kd.all_(flg, "property"):
                if pr[1] == "Reference":
                    kd._set_hide(pr, True)

    def _power_symbol(self, net: str, kind: str) -> str:
        """`power:<net>` if KiCad ships it, else a clone of power:VCC / power:GND renamed."""
        lib_id = f"power:{net}"
        if lib_id in self.b._embedded:
            return lib_id
        try:
            self.b.embed(lib_id)
            return lib_id
        except KeyError:
            pass
        # A rail KiCad does not ship is cloned INTO THE PROJECT LIBRARY (jlc.kicad_sym) as
        # PWR_<net>, so the embedded copy matches a real library symbol -- an embedded
        # `power:<net>` that no library holds is an ERC lib_symbol_issues warning per instance
        # (50 on n600 before this).
        name = f"PWR_{net}"
        lib_id = f"{kicadlib.LIB_NICK}:{name}"
        if lib_id in self.b._embedded:
            return lib_id
        tmpl = self.b.libs.symbol("power:GND" if kind == "Ground" else "power:VCC")
        tmpl[1] = name
        base = "GND" if kind == "Ground" else "VCC"
        for u in kd.all_(tmpl, "symbol"):
            if isinstance(u[1], str) and u[1].startswith(base + "_"):
                u[1] = name + u[1][len(base):]
        kd.set_prop(tmpl, "Value", net)
        kd.set_prop(tmpl, "Description", f"Power symbol creates a global label with name \"{net}\"")
        for pin in kd.walk(tmpl, "pin"):
            nm = kd.first(pin, "name")
            if nm is not None:
                nm[1] = net
        self._pending_lib.append(kd.deepcopy(tmpl))
        emb = kd.deepcopy(tmpl)
        emb[1] = lib_id
        kd.first(self.b.root, "lib_symbols").append(emb)
        self.b._embedded.add(lib_id)
        self.b._pins_by_lib[lib_id] = kd.SymLib.pins(emb)
        return lib_id

    def flag_nc_pins(self) -> None:
        """ncflag policy (a no-connect flag is a DESIGN ASSERTION): only ROUTINE pin names
        (NC/DNC/RSVD...) get an automatic no_connect; every other open pin stays an ERC finding
        for a human to clear with a datasheet quote. Runs in both wiring modes."""
        import re
        self._nc_flags = 0
        # the plan's `nc_pins` ["U7.6", ...] are DISPOSITIONED open pins (a reviewer's datasheet-backed
        # decision, e.g. the Stratos stage-G ledger) -- they get the flag; every other open pin stays an ERC error
        plan_p = kicadlib.board_dir(self.board) / "plan.json"
        extra = set((json.loads(plan_p.read_text(encoding="utf-8")).get("nc_pins") or [])) if plan_p.exists() else set()
        for p in self.ir["parts"]:
            pins = self.b.pin_positions(p["id"])
            netted = set((p.get("nets") or {}).keys())
            names = {pin["number"]: pin["name"] for pin in self.b._pins_by_lib[self.b.placed[p["id"]]["lib_id"]]}
            for num, (x, y) in pins.items():
                if num in netted:
                    continue
                if f"{p['id']}.{num}" in extra or re.fullmatch(r"(?i)(NC|N\.?C\.?|N/C|DNC|NIC|RSVD|RESERVED)\d*", (names.get(num) or "").strip()):
                    self.b.no_connect(x, y)
                    self._nc_flags += 1

    # ---- the overlap-free wiring solver (schgen.build_routed_wires), drawn as KiCad wires
    def draw_solver(self) -> None:
        """auto_route IRs: run the UNCHANGED EasyEDA wiring solver offline (schcheck does the
        same) and draw its output -- polyline wires, ports as local labels, flags as power
        symbols, captions as labels -- in KiCad terms. Junctions follow from the geometry."""
        os.environ.setdefault("AGENT_CACHE_DIR", str(Path(__file__).resolve().parent / "cache-kicad"))
        import schgen as eg
        import schpreview as ep
        parts = self.ir["parts"]
        placed = ep.synth_placed(parts, ep.load_cache())
        wires, ports, flags, labels = eg.build_routed_wires(parts, placed, self.ir.get("auto_ports"), self.ir.get("auto_flags"))
        end_dir: dict[tuple, tuple] = {}
        for w in wires:
            pts = [tuple(w["line"][i:i + 2]) for i in range(0, len(w["line"]), 2)]
            for a, b in zip(pts, pts[1:]):
                if a == b:
                    continue
                A, B = self.mm(*a), self.mm(*b)
                self.b.wire(A[0], A[1], B[0], B[1])
                dx = (b[0] > a[0]) - (b[0] < a[0]); dy = (b[1] > a[1]) - (b[1] < a[1])
                end_dir[b] = (dx, dy)
                end_dir.setdefault(a, (-dx, -dy))

        def outward(x, y, dx=None, dy=None):
            d = (dx, dy) if dx is not None and (dx or dy) else end_dir.get((x, y), (1, 0))
            return d

        for f in flags:
            x, y = self.mm(f["x"], f["y"])
            self.power_marker(f["net"], f["kind"], x, y, outward(f["x"], f["y"]))
        for p in ports:
            x, y = self.mm(p["x"], p["y"])
            self.label(p["net"], x, y, outward(p["x"], p["y"]))
        for lb in labels:
            x, y = self.mm(lb["x"], lb["y"])
            self.label(lb["net"], x, y, outward(lb["x"], lb["y"], lb.get("dx"), lb.get("dy")))
        # EVERY WIRE GROUP NEEDS A NAME. EasyEDA merges same-named wires by the wire's own net
        # param, so the solver names a net ONCE; a KiCad net split into two wire groups (555:
        # TIM's C1/R2 side vs the U1 side) is two nets until each group carries a label.
        parent: dict[tuple, tuple] = {}

        def find(p):
            while parent.setdefault(p, p) != p:
                parent[p] = parent[parent[p]]
                p = parent[p]
            return p

        def union(a, b):
            parent[find(a)] = find(b)

        segs = []
        for w in wires:
            pts = [tuple(w["line"][i:i + 2]) for i in range(0, len(w["line"]), 2)]
            for a, b in zip(pts, pts[1:]):
                union(a, b)
                segs.append((a, b))
        for a, b in segs:
            for p in list(parent):
                if p not in (a, b) and _on_segment(p, a, b, eps=1e-6):
                    union(p, a)
        named: set[tuple] = set()
        for m in ports + flags + labels:
            named.add(find((m["x"], m["y"])))
        added = 0
        for w in wires:
            end = (w["line"][-2], w["line"][-1])
            g = find(end)
            if g in named or not w.get("net"):
                continue
            named.add(g)
            x, y = self.mm(*end)
            self.label(w["net"], x, y, outward(*end))
            added += 1
        self.add_junctions()

    # ---- routed wires from the IR
    def draw_wires(self) -> None:
        wires = self.ir.get("wires") or []
        segs = []
        for w in wires:
            x1, y1, x2, y2 = w["line"]
            a = self.mm(x1, y1); b = self.mm(x2, y2)
            self.b.wire(a[0], a[1], b[0], b[1])
            segs.append((a, b))   # net identity comes from the stub labels; routed wires are cosmetic joins
        for pt in self.ir.get("ports") or []:
            x, y = self.mm(pt["x"], pt["y"])
            d = _DIR[int(pt.get("rot", 0)) % 360]
            self.label(pt["net"], x, y, d)
        self.add_junctions()

    def add_junctions(self) -> None:
        wires = [(tuple(kd.atoms(xy)[:2]) for xy in kd.all_(kd.first(w, "pts"), "xy")) for w in self.b.root if kd.tag(w) == "wire"]
        segs = [tuple(w) for w in wires]
        ends: dict[tuple, int] = {}
        for a, b in segs:
            for p in (a, b):
                ends[p] = ends.get(p, 0) + 1
        junctions = set()
        for p, n in ends.items():
            if n >= 3:
                junctions.add(p)
        for p in ends:
            for a, b in segs:
                if p in (a, b):
                    continue
                if _on_segment(p, a, b):
                    junctions.add(p)
        for x, y in junctions:
            self.b.junction(x, y)

    def lint_wires_vs_pins(self) -> None:
        """A wire may END on a pin (that is how it connects) and it may run along a row of pins of
        ITS OWN net (a rail through a regulator's two VOUT pins). It may never pass through a pin of
        another net: KiCad connects a pin that lies on a wire, so the nets merge silently
        (Stratos 2, 2026-09-12: J1's GND collector rail ran through D1 pin 1 and CANH became GND).
        The wire's net is read from what sits at its endpoints: a pin (IR net), a label, a power
        symbol. A segment with no such evidence is not judged."""
        segs = [tuple(tuple(float(v) for v in kd.atoms(xy)[:2]) for xy in kd.all_(kd.first(w, "pts"), "xy"))
                for w in self.b.root if kd.tag(w) == "wire"]
        at_pt: dict[tuple, set] = {}
        pin_net: dict[tuple, str] = {}
        for p in self.ir["parts"]:
            nets = p.get("nets") or {}
            for num, pt in self.b.pin_positions(p["id"]).items():
                q = (round(float(pt[0]), 3), round(float(pt[1]), 3))
                if num in nets:
                    at_pt.setdefault(q, set()).add(nets[num])
                    pin_net[q] = nets[num]
        for n in self.b.root:
            tag = kd.tag(n)
            if tag in ("label", "global_label", "hierarchical_label"):
                a = kd.atoms(kd.first(n, "at")); at_pt.setdefault((round(float(a[0]), 3), round(float(a[1]), 3)), set()).add(str(kd.atoms(n)[0]))
            elif tag == "symbol" and (kd.prop(n, "Reference") or "").startswith("#PWR"):
                a = kd.atoms(kd.first(n, "at")); at_pt.setdefault((round(float(a[0]), 3), round(float(a[1]), 3)), set()).add(str(kd.prop(n, "Value")))
        for p in self.ir["parts"]:
            nets = p.get("nets") or {}
            for num, pt in self.b.pin_positions(p["id"]).items():
                q = (round(float(pt[0]), 3), round(float(pt[1]), 3))
                for a, b in segs:
                    ra, rb = (round(a[0], 3), round(a[1], 3)), (round(b[0], 3), round(b[1], 3))
                    if q in (ra, rb) or not _on_segment(q, a, b):
                        continue
                    evidence = at_pt.get(ra, set()) | at_pt.get(rb, set())
                    mine = nets.get(num)
                    if evidence and (mine is None or mine not in evidence):
                        self.errors.append(f"wire ({a[0]:.2f},{a[1]:.2f})-({b[0]:.2f},{b[1]:.2f}) [{'/'.join(sorted(evidence))}] passes THROUGH "
                                           f"{p['id']} pin {num} [{mine or 'open'}] at ({q[0]:.2f},{q[1]:.2f})")

    # ---- frames
    def draw_frames(self) -> None:
        for f in self.ir.get("frames", []):
            x0, y0, x1, y1 = f["bbox"]
            a = self.mm(x0, y0); b = self.mm(x1, y1)
            self.b.rect(a[0], a[1], b[0], b[1])
            self.b.text(f.get("title") or f["name"], a[0] + 1.27, a[1] - 1.27, size=2.54)

    # ---- run
    def generate(self, out: Path) -> Path:
        self._fit()
        self.place_parts()
        if self.ir.get("auto_route"):
            self.draw_solver()   # routed sheet: the wiring solver's wires, ports, flags, captions
        else:
            self.draw_stubs()    # labels-first sheet: one stub + label/power symbol per pin
            self.draw_wires()
        self.flag_nc_pins()
        self.lint_wires_vs_pins()
        self.draw_frames()
        if self.errors:
            for e in self.errors[:20]:
                print("  ERROR", e)
            raise SystemExit(f"{len(self.errors)} model disagreement(s); nothing written")
        self._flush_lib()
        self.b.save(out)
        return out

    def _flush_lib(self) -> None:
        """Write the cloned power symbols into the project library -- after the error check, so an
        aborted run leaves the library untouched."""
        if not self._pending_lib:
            return
        lib_p = self.libdir / f"{kicadlib.LIB_NICK}.kicad_sym"
        lib = kd.SymLib(lib_p)
        have = set(lib.names())
        added = 0
        for tmpl in self._pending_lib:
            if tmpl[1] not in have:
                lib.root.append(tmpl); have.add(tmpl[1]); added += 1
        if added:
            lib.save(lib_p)
        self._pending_lib = []


def stable_uuid(board: str, ref: str) -> str:
    import uuid as _uuid
    return str(_uuid.uuid5(_uuid.NAMESPACE_URL, f"agent-easyeda-assistant/kicad/{board}/{ref}"))


def _on_segment(p, a, b, eps=1e-3) -> bool:
    (px, py), (ax, ay), (bx, by) = p, a, b
    cross = (bx - ax) * (py - ay) - (by - ay) * (px - ax)
    if abs(cross) > eps:
        return False
    dot = (px - ax) * (bx - ax) + (py - ay) * (by - ay)
    if dot < eps:
        return False
    L2 = (bx - ax) ** 2 + (by - ay) ** 2
    return dot < L2 - eps


def ir_nets(ir: dict) -> dict[str, set[str]]:
    nets: dict[str, set[str]] = {}
    for p in ir["parts"]:
        for num, net in (p.get("nets") or {}).items():
            nets.setdefault(net, set()).add(f"{p['id']}.{num}")
    return nets


def verify(sch: Path, ir: dict) -> bool:
    from kicadcli import KicadCli
    k = KicadCli()
    live = k.netlist(sch)
    want = ir_nets(ir)
    got: dict[str, set[str]] = {}
    for name, pins in live.items():
        n = name[1:] if name.startswith("/") else name
        if n.startswith("unconnected-"):
            continue
        got[n] = set(pins)
    ok = True
    for n, pins in sorted(want.items()):
        if got.get(n) != pins:
            ok = False
            print(f"  NET MISMATCH {n}: want {sorted(pins)} got {sorted(got.get(n, []))}")
    extra = set(got) - set(want)
    if extra:
        ok = False
        print(f"  EXTRA nets in KiCad: {sorted(extra)}")
    rep = k.erc(sch)
    errs = [v for v in rep.violations if v.severity == "error"]
    warns = [v for v in rep.violations if v.severity == "warning"]
    print(f"  netlist: {len(want)} nets {'MATCH' if ok else 'DIFFER'}; ERC: {len(errs)} error(s), {len(warns)} warning(s)")
    for v in errs[:10]:
        print(f"    [error] {v.type}: {v.description} {[i.description for i in v.items][:2]}")
    from collections import Counter
    for t, c in Counter(v.type for v in warns).most_common(6):
        print(f"    [warn x{c}] {t}")
    return ok and not errs


def write_project(board: str, out_sch: Path) -> Path:
    pro = out_sch.with_suffix(".kicad_pro")
    if not pro.exists():
        pro.write_text(json.dumps({"meta": {"filename": pro.name, "version": 3},
                                   "board": {"design_settings": {"defaults": {}, "rules": {}}},
                                   "net_settings": {"classes": [{"name": "Default", "clearance": 0.2, "track_width": 0.25,
                                                                 "via_diameter": 0.6, "via_drill": 0.3, "wire_width": 6, "bus_width": 12,
                                                                 "diff_pair_gap": 0.25, "diff_pair_width": 0.2, "diff_pair_via_gap": 0.25,
                                                                 "line_style": 0, "microvia_diameter": 0.3, "microvia_drill": 0.1,
                                                                 "priority": 2147483647, "pcb_color": "rgba(0, 0, 0, 0.000)",
                                                                 "schematic_color": "rgba(0, 0, 0, 0.000)"}],
                                                    "meta": {"version": 4}},
                                   "sheets": [], "text_variables": {}}, indent=2), encoding="utf-8")
    return pro


def _main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--ir")
    ap.add_argument("--out")
    ap.add_argument("--no-verify", action="store_true")
    ap.add_argument("--verify-only", action="store_true",
                    help="do not draw anything: prove the sheet ON DISK against the plan (netlist == IR, ERC) "
                         "-- the standalone correctness gate for a sheet someone edited by hand")
    ap.add_argument("--force", action="store_true", help="regenerate even over un-absorbed human edits")
    a = ap.parse_args()
    bd = kicadlib.board_dir(a.board)
    ir = json.loads(Path(a.ir or bd / "ir.json").read_text(encoding="utf-8"))
    if a.verify_only:
        # schlint's job on the KiCad side: kicad-cli exports the sheet's real netlist and it is
        # compared with the plan's IR. Nothing is drawn, so this is safe on a hand-edited sheet --
        # which is the only time the question is interesting.
        sch = Path(a.out) if a.out else bd / f"{a.board}.kicad_sch"
        if not sch.exists():
            sys.exit(f"no sheet at {sch}")
        return 0 if verify(sch, ir) else 1
    out = Path(a.out or bd / f"{a.board}.kicad_sch")
    # THE GUARD: this generator WIPES the sheet. If the human edited it in eeschema since the
    # last baseline, refuse -- absorb the edits into the plan first (schlayout --absorb) or --force.
    import schsync_k
    if out.exists() and (bd / "baseline.json").exists() and not a.force:
        ch = schsync_k.changes(a.board, schsync_k.pull(a.board))
        if ch["changes"]:
            for c in ch["changes"][:12]:
                print(f"  [{c.get('absorb', '?'):7}] {c['text']}")
            sys.exit(f"{len(ch['changes'])} local edit(s) on the sheet since the baseline -- regenerating would "
                     f"revert them. Absorb them (schlayout --absorb boards/{a.board}/live.json) or pass --force.")
    meta = {"unit": UNIT, "grid": GRID_UNITS, "generator": "schgen_k",
            "written": __import__("time").strftime("%Y-%m-%dT%H:%M:%S")}
    pages = ir.get("pages") or []
    if pages:
        # MULTI-PAGE: one child file per page (parts/frames tagged with that page key), a root
        # sheet of `(sheet)` nodes with stable ids, global labels across pages
        keys = [pg["key"] for pg in pages]
        root = ks.SheetBuilder(a.board, paper="A3", title=a.board, uuid=stable_uuid(a.board, ""))
        root.libs = ks.LibCache([kicadlib.lib_dir(a.board), ks.SYMBOL_DIR])
        meta["pages"] = {}
        counts = []
        flagged_rails: set[str] = set()
        for i, pg in enumerate(pages):
            key = pg["key"]
            sub = dict(ir)
            sub["parts"] = [p for p in ir["parts"] if (p.get("page") or keys[0]) == key]
            sub["frames"] = [f for f in (ir.get("frames") or []) if (f.get("page") or keys[0]) == key]
            if not sub["parts"]:
                continue
            g = Generator(a.board, sub, page=key, multipage=True, flagged=flagged_rails)
            child = out.with_name(f"{a.board}-{key}.kicad_sch")
            g.generate(child)
            meta["pages"][key] = {"offset": list(g.offset), "file": child.name, "title": pg.get("title", key)}
            root.sheet(pg.get("title", key), child.name, 25.4 + 60 * i, 25.4, 50.8, 25.4, i + 2,
                       uuid=stable_uuid(a.board, f"sheetnode:{key}"))
            counts.append(f"{key}: {len(sub['parts'])} parts, {len(kd.all_(g.b.root, 'wire'))} wires")
        root.save(out)
        meta["offset"] = [0, 0]
        print(f"wrote {out} (root) + {len(meta['pages'])} page(s): " + "; ".join(counts))
    else:
        g = Generator(a.board, ir)
        g.generate(out)
        meta["offset"] = list(g.offset)
        r = g.b.root
        print(f"wrote {out}: {len(ir['parts'])} parts, {len(kd.all_(r, 'wire'))} wires, "
              f"{len(kd.all_(r, 'label')) + len(kd.all_(r, 'global_label'))} labels, {len(kd.all_(r, 'junction'))} junctions")
    write_project(a.board, out)
    (bd / f"{a.board}.sheetmeta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    ok = True if a.no_verify else verify(out, ir)
    # what we last wrote, so schsync_k/schwatch_k can tell a human edit from our own output
    live = schsync_k.write_live(a.board)
    # the baseline is what we last wrote even when verification failed (or the next run would read
    # our own output as a human edit), but it says so: kicadcheck/kicadstatus surface `verified`
    live.setdefault("_source", {})["verified"] = bool(ok)
    (bd / "baseline.json").write_text(json.dumps(live, indent=1), encoding="utf-8")
    if (bd / "changes.json").exists():
        (bd / "changes.json").unlink()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(_main())
