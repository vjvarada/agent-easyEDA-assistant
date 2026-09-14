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

# A net name that TERMINATES a stub is drawn as a port, not as bare text: KiCad puts a shape on a
# `global_label` and on nothing else -- a local label is always plain text, whatever its effects say.
# `bidirectional` is the chevron-both-ends box, the shape EasyEDA's net port reads as, and the only
# one that is never WRONG: an arrow that encodes direction needs pin electrical types we do not
# trust on vendor symbols, and a backwards arrow is worse than no arrow.
# The cost is real but already absorbed: a global label names its net `USB_DP` where a local one
# names it `/USB_DP`, and `kicadboard.match_net` has always tried both spellings -- so the board's
# names now equal the plan's instead of merely mapping to them.
PORT_SHAPE = "bidirectional"

# A wire that crosses this many others stops being a wire and becomes a pair of ports. The rule is
# the repo's own -- readability outranks wiring -- and the numbers say where to apply it: on
# Stratos 2 comms 543 of 626 segments cross NOTHING, while 18 segments cross three or more each and
# carry most of the 85 crossings between them. Redrawing the whole sheet to save those is the wrong
# trade; naming them is the right one. Below 3 a crossing is cheap to read and a port pair costs
# more than it saves.
CROSS_PROMOTE = 3
PROMOTE_MIN_MM = 12.0     # a short wire is legible however it crosses; leave it alone
TAIL_UNITS = 10           # 2.54 mm of wire left at each end of a promoted run, in IR units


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
    @property
    def refs(self) -> dict:
        """{plan id: designator}, resolved ONCE per build. A reference lives in the symbol's
        `instances` block, so it has to be right when the symbol is created -- see
        schannotate_k.designators for what happens when it is patched in afterwards."""
        if getattr(self, "_refs", None) is None:
            try:
                import schannotate_k
                self._refs = schannotate_k.designators(self.board)
            except Exception as e:
                print(f"  designators: falling back to plan ids ({e})")
                self._refs = {}
            # TWO PARTS, ONE NAME is not a cosmetic problem: KiCad would netlist them as the same
            # component and the BOM would lose one. Cheap to check, and the only reason it ever
            # happened was a stale annotation record, which is exactly the thing a guard is for.
            seen: dict = {}
            for pid, r in sorted(self._refs.items()):
                if r in seen:
                    raise SystemExit(f"designator collision: {seen[r]!r} and {pid!r} both resolve "
                                     f"to {r!r}. annotation.json is inconsistent -- delete it and "
                                     f"re-run schannotate_k to rebuild the map from the plan.")
                seen[r] = pid
        return self._refs

    def place_parts(self) -> None:
        for p in self.ir["parts"]:
            e = self.metrics[p["lcsc"]]
            m = self.man[p["lcsc"]]
            rot = int(p.get("rot", 0)) % 360
            mirror = bool(p.get("mirror"))
            k_rot = (-rot) % 360 if mirror else rot
            k_mirror = "y" if mirror else None
            X, Y = self.mm(p["x"], p["y"])
            # `Plan ID` is stamped HERE, by the generator, because it is the symbol's IDENTITY and
            # everything else about it can change. Inferring it later from the Reference is what
            # broke: schannotate matched plan id `J3` to the symbol whose reference read `J3` --
            # which, once references are designators rather than plan ids, is a different part
            # (the SIM holder), so the u.FL's part number landed on the SIM socket. The netlist is
            # by pin and did not notice; ERC did not notice; only reading the sheet did.
            fields = {"LCSC Part #": p["lcsc"], "LCSC": p["lcsc"], "Datasheet": m.get("datasheet", ""),
                      "Plan ID": p["id"]}
            node = self.b.place(m["symbol"], self.refs.get(p["id"], p["id"]), X, Y, k_rot, k_mirror, value=m.get("value", ""),
                                footprint=m.get("footprint", ""), fields=fields,
                                in_bom=not p.get("dnp"), dnp=bool(p.get("dnp")))
            # self-check: KiCad pin positions vs schlayout's model
            pred = self.b.pin_positions(self.refs.get(p["id"], p["id"]))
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
            pins = self.b.pin_positions(self.refs.get(p["id"], p["id"]))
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

    def promote_crossings(self, wires: list, marker_pts: set | None = None) -> tuple[list, list]:
        """A wire that crosses too many others is deleted and NAMED at both ends instead.

        Crossings are electrically harmless in KiCad and visually expensive -- they are the single
        biggest thing making a dense generated sheet hard to follow. The cheap fix is not a better
        router: it is not drawing the wire. Both ends take the same net name, so the net is intact
        (that is how the solver names every other group already), and the reader follows a name
        instead of tracing a line across the page.

        Greedy and re-counted each round, because removing the worst wire changes who is worst.
        Only a wire whose net HAS a name may go -- an unnamed group would be split into two nets by
        exactly the operation meant to keep it together.
        """
        def segs_of(w):
            pts = [tuple(w["line"][i:i + 2]) for i in range(0, len(w["line"]), 2)]
            return [(a, b) for a, b in zip(pts, pts[1:]) if a != b]

        def crosses(p, q):
            def cr(a, b, c):
                return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
            d1, d2 = cr(q[0], q[1], p[0]), cr(q[0], q[1], p[1])
            d3, d4 = cr(p[0], p[1], q[0]), cr(p[0], p[1], q[1])
            e = 1e-9
            return (((d1 > e and d2 < -e) or (d1 < -e and d2 > e))
                    and ((d3 > e and d4 < -e) or (d3 < -e and d4 > e)))

        def length(w):
            return sum(((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5 for a, b in segs_of(w))

        keep, promoted = list(wires), []
        for _round in range(len(wires)):
            cache = [segs_of(w) for w in keep]
            score = []
            for i, si in enumerate(cache):
                n = sum(1 for j, sj in enumerate(cache) if j != i
                        for a in si for b in sj if crosses(a, b))
                score.append(n)
            def ok(i):
                w = keep[i]
                if not (score[i] >= CROSS_PROMOTE and w.get("net") and length(w) >= PROMOTE_MIN_MM):
                    return False
                # A promoted wire loses its middle, so each end has to be able to carry a NAME. An
                # end that already holds a marker cannot also hold the tail's port -- that marker is
                # this wire's own terminus and gets suppressed (see draw_all). If BOTH ends are
                # markers there is no end left to name the stub, so the wire stays drawn.
                pts = [tuple(w["line"][k:k + 2]) for k in range(0, len(w["line"]), 2)]
                return not (marker_pts and pts[0] in marker_pts and pts[-1] in marker_pts)

            order = sorted(range(len(keep)), key=lambda i: -score[i])
            hit = next((i for i in order if ok(i)), None)
            if hit is None:
                break
            w = keep.pop(hit)
            pts = [tuple(w["line"][i:i + 2]) for i in range(0, len(w["line"]), 2)]
            # NOT deleted outright -- a TAIL is left at each end. Deleting the whole polyline is
            # what a first attempt did, and it stranded whatever the endpoint served: six ERC
            # errors on comms, three dangling ports and three bare power pins, because an endpoint
            # is usually a LEAF (a pin) rather than a junction. A short tail keeps every endpoint
            # attached to a wire exactly as before, carries the port, and still takes the long
            # crossing middle off the sheet -- which is the whole point and the only part that
            # was ever costing anything.
            for end, nxt in ((pts[0], pts[1]), (pts[-1], pts[-2])):
                dx = (nxt[0] > end[0]) - (nxt[0] < end[0])
                dy = (nxt[1] > end[1]) - (nxt[1] < end[1])
                run = abs(nxt[0] - end[0]) + abs(nxt[1] - end[1])
                # The tip is a NEW free end, and `add_junctions` bonds a free end that lands
                # mid-segment of another wire. The long runs being promoted are exactly the ones
                # that cross things, so a tip dropped at a crossing point bonds the two nets: this
                # is how CANH swallowed CANL and GND, through D1, with ERC still reporting zero.
                # Walk the tail back until the tip is on nothing but its own wire.
                # walk back a GRID step at a time -- a tip off the 1.27 mm grid is an
                # `endpoint_off_grid` ERC warning and a nuisance to anyone editing the sheet by hand
                tip = None
                top = min(TAIL_UNITS, max(GRID_UNITS, int(run * 0.5) // GRID_UNITS * GRID_UNITS))
                for step in range(top, 0, -GRID_UNITS):
                    cand = (end[0] + dx * step, end[1] + dy * step)
                    if not any(_on_segment(cand, a2, b2, eps=1e-6)
                               for w2 in keep for a2, b2 in segs_of(w2)):
                        tip = cand
                        break
                if tip is None:
                    continue
                # OUTWARD IS `end` -> `tip`, at both ends. The tail is the piece of wire that
                # SURVIVES, running from the old endpoint inward to the tip, and the name sits at
                # the tip -- so the box has to run on past it. This used to negate the direction
                # for the last point ("away"), which pointed that end's name back down its own
                # wire: `CANL` and `CANH` at the stack header each printed their box across the
                # wire they name and into the fan of GND wires beyond it. The tidy pass then had
                # to spend a move undoing it, and twice could not.
                d = ((tip[0] > end[0]) - (tip[0] < end[0]),
                     (tip[1] > end[1]) - (tip[1] < end[1]))
                promoted.append({"net": w["net"], "from": end, "to": tip, "dir": d, "wid": _round})
        if promoted:
            print(f"  promoted {len(promoted) // 2} crossing wire(s) to named tails "
                  f"({len(wires)} -> {len(keep)} routed wires)")
        return keep, promoted

    def dedupe_labels(self) -> int:
        """Drop a label whose own wire group ALREADY carries that net's name.

        Two different passes can name the same piece of wire: the junction-spur port that gives an
        intra-block node its name, and the caption the router leaves at each end of an MST edge it
        could not route. When those ends turn out to be wire-connected anyway -- by some other path
        the router did take -- the sheet grows two identical chevron boxes ten millimetres apart on
        one net, which is exactly what a reader stops at. Seven of them on Stratos 2 comms,
        including the pair of `SIM_DET` boxes hanging off the SIM socket's own junction.

        Safe by construction: the group keeps one name, so no net loses its identity, and a same-net
        duplicate carries no connectivity of its own. Verified anyway -- schgen_k re-proves the
        netlist against the IR after this runs, which is the only claim that matters.

        Deliberately NOT a distance rule. `CANH` and `CANL` each carry two labels 3.81 mm apart and
        both are needed: those ends are not wire-connected, so the name is the only thing joining
        them. Connectivity is the test, proximity is not.
        """
        root = self.b.root
        segs = []
        for w in kd.walk(root, "wire"):
            xy = [q for q in kd.first(w, "pts") if isinstance(q, list) and kd.tag(q) == "xy"]
            pts = [(round(float(q[1]), 4), round(float(q[2]), 4)) for q in xy]
            if len(pts) == 2 and pts[0] != pts[1]:
                segs.append((pts[0], pts[1]))
        parent: dict = {}

        def find(q):
            while parent.setdefault(q, q) != q:
                parent[q] = parent[parent[q]]
                q = parent[q]
            return q

        def union(a, b):
            parent[find(a)] = find(b)

        nodes = []
        for n in root:
            if isinstance(n, list) and kd.tag(n) in ("global_label", "label", "hierarchical_label"):
                a = kd.atoms(kd.first(n, "at"))
                nodes.append((str(n[1]), (round(float(a[0]), 4), round(float(a[1]), 4)), n))
        for _net, q, _n in nodes:
            find(q)
        for a, b in segs:
            union(a, b)
        for a, b in segs:                      # a point mid-segment is connected to it
            for q in list(parent):
                if q not in (a, b) and _on_segment(q, a, b, eps=1e-4):
                    union(q, a)

        deg: dict = {}
        for a, b in segs:
            deg[a] = deg.get(a, 0) + 1
            deg[b] = deg.get(b, 0) + 1

        # every point that something OTHER than a wire depends on: a symbol pin, a junction, a
        # no-connect. A wire end on one of these is not free, whatever its wire degree says.
        held = set()
        for ref in self.b.placed:
            try:
                for _num, pos in self.b.pin_positions(ref).items():
                    held.add((round(float(pos[0]), 4), round(float(pos[1]), 4)))
            except Exception:
                continue
        for n in root:
            if isinstance(n, list) and kd.tag(n) in ("junction", "no_connect"):
                a = kd.atoms(kd.first(n, "at"))
                held.add((round(float(a[0]), 4), round(float(a[1]), 4)))

        groups: dict = {}
        for net, q, n in nodes:
            groups.setdefault((net, find(q)), []).append((q, n))
        drop = trimmed = 0
        for (net, _g), members in groups.items():
            if len(members) < 2:
                continue
            # keep the one on the freest end -- a name at a leaf reads as the net leaving, a name
            # on a junction reads as clutter. Position breaks ties so the result is deterministic.
            members.sort(key=lambda m: (deg.get(m[0], 0), m[0]))
            for q, n in members[1:]:
                root.remove(n)
                drop += 1
                # The label was the END of a stub, so take the stub with it -- otherwise the wire
                # is left pointing at nothing, which is an `unconnected_wire_endpoint` warning and
                # the same litter the promoted tails used to leave.
                #
                # But wire-degree alone does NOT say an end is free: a stub whose end sits on a
                # symbol PIN has degree 1 and is the only thing holding that pin. Removing two such
                # stubs stranded D_SIM pins 1 and 3, and the netlist-vs-IR check caught it -- so
                # pins and junctions are in the obstacle set, and a stub goes only when BOTH ends
                # can spare it.
                if deg.get(q, 0) != 1 or q in held:
                    continue
                victim = far = None
                for w in root:
                    if not (isinstance(w, list) and kd.tag(w) == "wire"):
                        continue
                    xy = [z for z in kd.first(w, "pts") if isinstance(z, list) and kd.tag(z) == "xy"]
                    pts = [(round(float(z[1]), 4), round(float(z[2]), 4)) for z in xy]
                    if len(pts) == 2 and q in pts:
                        victim, far = w, (pts[1] if pts[0] == q else pts[0])
                        break
                if victim is None:
                    continue
                # The far end must survive on its own. Wire DEGREE is the wrong question there: a
                # tee is made by a wire ending on another wire's MIDDLE, so the far end is usually
                # degree 1 with a junction on it, and refusing on that basis kept all seven stubs.
                # Ask the real question instead -- is the point still on some other wire?
                if not _touches_wire(root, far, victim):
                    # The far end is a PIN, so the wire has to stay -- but it need not run all the
                    # way out to where the label used to be. Trim it back to the last point that
                    # is actually joined to something (usually the junction where its own branch
                    # leaves), which removes the overshoot instead of the connection.
                    cut = _trim_point(root, victim, q, far)
                    if cut is None:
                        continue
                    for z in kd.all_(kd.first(victim, "pts"), "xy"):
                        a = kd.atoms(z)
                        if (round(float(a[0]), 4), round(float(a[1]), 4)) == q:
                            z[1:] = [round(cut[0], 4), round(cut[1], 4)]
                            break
                    deg[q] = 0
                    trimmed += 1
                    continue
                root.remove(victim)
                deg[q] = 0
                deg[far] = max(0, deg.get(far, 1) - 1)
                # a junction that no longer joins anything is a dot drawn on a plain wire
                if deg[far] == 0:
                    for j in list(root):
                        if isinstance(j, list) and kd.tag(j) == "junction":
                            a = kd.atoms(kd.first(j, "at"))
                            if (round(float(a[0]), 4), round(float(a[1]), 4)) == far:
                                root.remove(j)
                                break
        if drop:
            print(f"  {drop} redundant label(s) removed: their wire group was already named"
                  + (f"; {trimmed} wire(s) trimmed back to their junction" if trimmed else ""))
        return drop

    def label(self, net: str, x: float, y: float, d) -> None:
        rot = {(1, 0): 0, (-1, 0): 180, (0, -1): 90, (0, 1): 270}[d]
        self.b.label(net, x, y, rot, kind="global", shape=PORT_SHAPE)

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
            pins = self.b.pin_positions(self.refs.get(p["id"], p["id"]))
            netted = set((p.get("nets") or {}).keys())
            names = {pin["number"]: pin["name"] for pin in self.b._pins_by_lib[self.b.placed[self.refs.get(p["id"], p["id"])]["lib_id"]]}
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
        marker_pts = {(m["x"], m["y"]) for m in ports + flags + labels}
        wires, promoted = self.promote_crossings(wires, marker_pts)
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

        # A promoted wire runs pin -> terminus, and its terminus is usually a MARKER the solver
        # already put there (a +5V power symbol, a CANH port). Take the wire's middle away and that
        # marker is left attached to nothing: three bare power pins and three dangling global
        # labels on Stratos 2 comms. Draw the tail anyway and the end that kept its marker gets a
        # 2.54 mm stub pointing at nothing instead -- twelve `unconnected_wire_endpoint` warnings,
        # invisible at sheet zoom and real in the file. Both were tried; neither is the answer.
        #
        # So a promoted end is named exactly ONCE, and the marker moves rather than being orphaned:
        #   * an end with no marker keeps its tail and takes the name at the tip;
        #   * an end that HAD a marker loses both the marker and the tail -- that marker was this
        #     wire's terminus, and the surviving tail carries its name for it, as the same KIND of
        #     marker so a power rail still ends in a power symbol rather than a text label.
        # A wire whose BOTH ends are markers is never promoted at all (promote_crossings refuses
        # it): there would be no end left to name the stub.
        seen: set = set()
        keptp = []
        for q in promoted:
            if q["to"] in seen:
                continue
            seen.add(q["to"])
            keptp.append(q)
        promoted = keptp

        flag_kind = {(f["x"], f["y"]): f["kind"] for f in flags}
        suppressed = {q["from"] for q in promoted if q["from"] in marker_pts}
        # what each surviving tail must put at its tip: the kind of marker its wire's OTHER end lost
        inherit: dict[int, str] = {}
        for q in promoted:
            if q["from"] in suppressed:
                inherit[q["wid"]] = flag_kind.get(q["from"], "")
        kept_tails = [q for q in promoted if q["from"] not in suppressed]

        for f in flags:
            if (f["x"], f["y"]) in suppressed:
                continue
            x, y = self.mm(f["x"], f["y"])
            self.power_marker(f["net"], f["kind"], x, y, outward(f["x"], f["y"]))
        for pt in ports:
            if (pt["x"], pt["y"]) in suppressed:
                continue
            x, y = self.mm(pt["x"], pt["y"])
            self.label(pt["net"], x, y, outward(pt["x"], pt["y"]))
        for lb in labels:
            if (lb["x"], lb["y"]) in suppressed:
                continue
            x, y = self.mm(lb["x"], lb["y"])
            self.label(lb["net"], x, y, outward(lb["x"], lb["y"], lb.get("dx"), lb.get("dy")))
        for q in kept_tails:
            A, B = self.mm(*q["from"]), self.mm(*q["to"])
            if A != B:
                self.b.wire(A[0], A[1], B[0], B[1])
            kind = inherit.get(q["wid"])
            if kind:
                self.power_marker(q["net"], kind, B[0], B[1], q["dir"])
            else:
                self.label(q["net"], B[0], B[1], q["dir"])
        if suppressed:
            print(f"  {len(suppressed)} promoted end(s) already carried a marker: marker and tail "
                  f"dropped there, the name moved to the tail at the other end")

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

        def bond_onsegment(pairs):
            """A free end landing MID-segment of another wire is connected (add_junctions bonds
            it). The graph has to say so too, or the naming pass reasons about groups that are not
            the groups on the sheet -- which is how CANH swallowed CANL and GND through D1 with
            ERC still reporting zero."""
            for a, b in pairs:
                for pp in list(parent):
                    if pp not in (a, b) and _on_segment(pp, a, b, eps=1e-6):
                        union(pp, a)

        segs = []
        for w in wires:
            pts = [tuple(w["line"][i:i + 2]) for i in range(0, len(w["line"]), 2)]
            for a, b in zip(pts, pts[1:]):
                union(a, b)
                segs.append((a, b))
        tail_segs = [(q["from"], q["to"]) for q in kept_tails if q["from"] != q["to"]]
        for a, b in tail_segs:
            union(a, b)
            segs.append((a, b))
        bond_onsegment(segs)

        named: set[tuple] = {find(m) for m in marker_pts if m not in suppressed}
        named |= {find(q["to"]) for q in kept_tails}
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
            for num, pt in self.b.pin_positions(self.refs.get(p["id"], p["id"])).items():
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
            for num, pt in self.b.pin_positions(self.refs.get(p["id"], p["id"])).items():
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
        # The frames are drawn here and REFITTED by schtidy_k, after the passes that move text:
        # a frame's bbox comes from schlayout, which sizes a block from its PARTS and cannot know
        # about the stub at every pin, the name at the end of it, or a multi-pin net's collector
        # rail. It is deliberately NOT a step of this file -- this file is not the last thing to
        # touch the sheet, and a rule enforced by one writer is not enforced.
        for f in self.ir.get("frames", []):
            x0, y0, x1, y1 = f["bbox"]
            a = self.mm(x0, y0); b = self.mm(x1, y1)
            self.b.rect(a[0], a[1], b[0], b[1])
            self.b.text(f.get("title") or f["name"], a[0] + 1.27, a[1] - 1.27, size=2.54)
        # GROUP frames last, so the outer box draws over nothing it should not, and
        # in a bigger type: the reader has to see at a glance that these blocks are
        # one circuit, because the PCB will place them as one rigid tile.
        for g in self.ir.get("groups", []):
            x0, y0, x1, y1 = g["bbox"]
            a = self.mm(x0, y0); b = self.mm(x1, y1)
            self.b.rect(a[0], a[1], b[0], b[1])
            self.b.text(g.get("title") or g["name"], a[0] + 2.54, a[1] - 4.5, size=5.08)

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
        # Last pass before the file exists: take the net names out of each other's way. It runs
        # HERE, inside the generator, so the netlist-vs-IR check and ERC below cover it -- a
        # tidiness pass that can move a wire is a pass that can short a net (schtidy_k's own
        # docstring records the run where it did), and it should never be the last thing to touch
        # a sheet that nothing then verifies.
        # Redundant names go BEFORE the tidy pass -- there is no point spending relief moves
        # arranging a label that should not be on the sheet at all.
        self.dedupe_labels()
        try:
            import schtidy_k
            moved, left, _ = schtidy_k.relieve(self.b.root)
            if moved or left:
                print(f"  tidy: relieved {moved} text overlap(s), {left} left")
        except Exception as e:                    # tidiness must never cost a correct sheet
            print(f"  tidy: skipped ({e})")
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

def _touches_wire(root, pt, exclude) -> bool:
    """Is `pt` still on some wire other than `exclude` -- as an endpoint, or mid-segment?

    Mid-segment counts: that is how a tee is drawn, and a point can be perfectly well connected
    while having a wire DEGREE of one.
    """
    for w in root:
        if not (isinstance(w, list) and kd.tag(w) == "wire") or w is exclude:
            continue
        xy = [z for z in kd.first(w, "pts") if isinstance(z, list) and kd.tag(z) == "xy"]
        pts = [(round(float(z[1]), 4), round(float(z[2]), 4)) for z in xy]
        if len(pts) != 2:
            continue
        if pt in pts or _on_segment(pt, pts[0], pts[1], eps=1e-4):
            return True
    return False

def _trim_point(root, wire, end, far):
    """The point nearest `end` on `wire` where some OTHER wire actually joins it, or None.

    Used when a label is removed from a wire whose far end is a pin: the wire must survive, but
    the run past its last real connection is now an overshoot pointing at nothing.
    """
    best = None
    for w in root:
        if not (isinstance(w, list) and kd.tag(w) == "wire") or w is wire:
            continue
        xy = [z for z in kd.first(w, "pts") if isinstance(z, list) and kd.tag(z) == "xy"]
        pts = [(round(float(z[1]), 4), round(float(z[2]), 4)) for z in xy]
        for q in pts:
            if q == end or q == far:
                continue
            if _on_segment(q, end, far, eps=1e-4):
                d = abs(q[0] - end[0]) + abs(q[1] - end[1])
                if best is None or d < best[0]:
                    best = (d, q)
    return best[1] if best else None


def _refs_for(board: str) -> dict:
    """{plan id: designator} for the netlist comparison, or {} when it cannot be resolved."""
    try:
        import schannotate_k
        return schannotate_k.designators(board)
    except Exception:
        return {}


def ir_nets(ir: dict, refs: dict | None = None) -> dict[str, set[str]]:
    """{net: {"REF.PIN", ...}} as the sheet should read it.

    The IR names parts by PLAN id; the sheet names them by DESIGNATOR, and on a `numbered` board
    those differ (`C_IO1` vs `C18`). Compare the wrong one and every net on the board reports a
    mismatch -- the gate would be measuring the rename, not the wiring."""
    refs = refs or {}
    nets: dict[str, set[str]] = {}
    for p in ir["parts"]:
        r = refs.get(p["id"], p["id"])
        for num, net in (p.get("nets") or {}).items():
            nets.setdefault(net, set()).add(f"{r}.{num}")
    return nets


def verify(sch: Path, ir: dict, refs: dict | None = None) -> bool:
    from kicadcli import KicadCli
    k = KicadCli()
    live = k.netlist(sch)
    want = ir_nets(ir, refs)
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
        return 0 if verify(sch, ir, _refs_for(a.board)) else 1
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
            onpage = {f["name"] for f in sub["frames"]}
            sub["groups"] = [g for g in (ir.get("groups") or [])
                             if set(g["blocks"]) & onpage]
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
    # `--out` somewhere else is a DRY RUN: it must not touch the board's own co-editing state.
    # It used to -- a run written to a scratch path still stamped the board's `sheetmeta.json`
    # with a `written` time for a sheet that was never written, and re-dated `baseline.json`.
    # The baseline still hashed the real sheet so nothing was corrupted, but metadata that says
    # a thing happened when it did not is exactly what a later session trusts and should not.
    to_board = out.resolve() == (bd / f"{a.board}.kicad_sch").resolve()
    ok = True if a.no_verify else verify(out, ir, _refs_for(a.board))
    if not to_board:
        print(f"  (dry run: {out.name} written elsewhere; board metadata left alone)")
        return 0 if ok else 1
    (bd / f"{a.board}.sheetmeta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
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
