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
import math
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
EPRO_SILK_LAYER = {3: "F.SilkS", 4: "B.SilkS"}


def stable_uuid(*parts) -> str:
    """A uuid derived from CONTENT, so re-running a transplant produces a byte-identical board.

    With random uuids every re-run rewrote all 138 graphics and showed as a ~350-line diff that said
    nothing -- noise that hides the one line that matters. Same artwork in, same uuid out."""
    import uuid as _uuid
    return str(_uuid.uuid5(_uuid.NAMESPACE_URL, "easyedaimport_k:" + "|".join(str(q) for q in parts)))


def _epro_pcb_lines(epro: Path) -> list:
    """Every record of the project's PCB document, parsed. The .epro is a zip of newline-delimited
    JSON arrays, one per object, tagged by their first element."""
    import zipfile
    with zipfile.ZipFile(epro) as z:
        name = next((n for n in z.namelist() if n.upper().startswith("PCB/") and n.lower().endswith(".epcb")), None)
        if name is None:
            return []
        text = z.read(name).decode("utf-8", errors="replace")
    out = []
    for ln in text.splitlines():
        ln = ln.strip()
        if ln.startswith("["):
            try:
                out.append(json.loads(ln))
            except ValueError:
                pass
    return out


def _epro_outline(records: list) -> tuple[float, float, float, float] | None:
    """The board rectangle in EasyEDA units (x0, y0, x1, y1), y UP."""
    for v in records:
        if v and v[0] == "POLY" and len(v) > 6 and isinstance(v[6], list) and v[6][:1] == ["R"]:
            x, y, w, h = (float(q) for q in v[6][1:5])
            return (x, y - h, x + w, y)
    return None


def _ring_area(ring: list) -> float:
    """Signed area; the SIGN is the winding, which is what tells a counter from a letter."""
    s, n = 0.0, len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return s / 2.0


def _in_ring(pt, ring) -> bool:
    x, y = pt
    inside, n = False, len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def _crosses(a, b, c, d, eps=1e-9) -> bool:
    """Do ab and cd cross at a point interior to BOTH? Meeting at an endpoint is not a crossing --
    a bridge is allowed to START on the outline and END on the hole."""
    def cr(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    d1, d2, d3, d4 = cr(c, d, a), cr(c, d, b), cr(a, b, c), cr(a, b, d)
    return (((d1 > eps and d2 < -eps) or (d1 < -eps and d2 > eps))
            and ((d3 > eps and d4 < -eps) or (d3 < -eps and d4 > eps)))


def _fracture_one(outer: list, holes: list) -> list:
    """Splice every hole into one outline through a zero-width slit."""
    sgn = 1.0 if _ring_area(outer) > 0 else -1.0
    # a hole must run OPPOSITE to its outline, or the spliced ring winds the same way twice and a
    # nonzero fill never empties it
    holes = [h if _ring_area(h) * sgn < 0 else h[::-1] for h in holes]
    holes.sort(key=lambda h: -max(q[0] for q in h))       # rightmost first, as earcut does
    ring, pending = list(outer), list(holes)
    for hole in holes:
        pending.remove(hole)
        obst = [(ring[i], ring[(i + 1) % len(ring)]) for i in range(len(ring))]
        for h2 in pending + [hole]:
            obst += [(h2[i], h2[(i + 1) % len(h2)]) for i in range(len(h2))]
        cands = sorted(((ring[oi][0] - hole[hi][0]) ** 2 + (ring[oi][1] - hole[hi][1]) ** 2, oi, hi)
                       for oi in range(len(ring)) for hi in range(len(hole)))
        cut = None
        for _d, oi, hi in cands:
            o, h = ring[oi], hole[hi]
            mid = ((o[0] + h[0]) / 2.0, (o[1] + h[1]) / 2.0)
            if not _in_ring(mid, outer) or any(_in_ring(mid, q) for q in holes):
                continue                                  # the bridge would run outside the glyph
            if any(_crosses(o, h, c, e) for c, e in obst):
                continue                                  # ... or through another stroke
            cut = (oi, hi)
            break
        if cut is None:
            continue      # no sightline: leave that counter filled rather than corrupt the letter
        oi, hi = cut
        ring = ring[:oi + 1] + hole[hi:] + hole[:hi + 1] + ring[oi:]
    return ring


def fracture_rings(rings: list) -> list:
    """The sub-paths of one logo as filled outlines with their COUNTERS CUT OUT.

    A `gr_poly` is a single outline -- outside a zone KiCad has no polygon-with-holes primitive --
    so the counter of an O, which EasyEDA stores as a second, oppositely-wound sub-path inside the
    letter, has nowhere to go. Filling every sub-path solid turns O into a disc; KiCad's own EasyEDA
    importer instead DROPS the inner rings, which fills the counter just the same. Both are wrong,
    and both were on this board: the importer left 24 of 32 rings on B.SilkS, the rebuild put all 32
    down as fills.

    So do what KiCad's own bitmap2component does (`SHAPE_POLY_SET::Fracture`): splice each hole into
    its parent through a zero-width slit, giving one simply-connected ring that every scanline fill
    -- Clipper's nonzero, PIL's even-odd, the gerber renderer -- empties correctly. Nesting is by
    DEPTH PARITY, not "inner ring = hole", so the star inside the roundel's counter is an outline
    again rather than a bite taken out of it."""
    if not rings:
        return rings
    info = [{"ring": r, "area": abs(_ring_area(r))} for r in rings]
    for i, a in enumerate(info):                          # parent = the SMALLEST ring containing it
        par = None
        for j, b in enumerate(info):
            if i != j and b["area"] > a["area"] and _in_ring(a["ring"][0], b["ring"])                and (par is None or b["area"] < info[par]["area"]):
                par = j
        a["parent"] = par
    for i in range(len(info)):
        d, j, seen = 0, i, set()
        while info[j]["parent"] is not None and j not in seen:
            seen.add(j)
            j = info[j]["parent"]
            d += 1
        info[i]["depth"] = d
    out = []
    for i, a in enumerate(info):
        if a["depth"] % 2:
            continue                                      # odd depth is a hole in the ring above it
        holes = [b["ring"] for j, b in enumerate(info) if b["parent"] == i and b["depth"] % 2]
        out.append(_fracture_one(a["ring"], holes) if holes else a["ring"])
    return out


def image_rings(records: list, to_kicad) -> list[dict]:
    """Each IMAGE record (a placed logo) as KiCad-frame polygon rings.

    EasyEDA stores the artwork as sub-paths CENTRED on the origin, plus the placed size (w, h), the
    top-left of the UNROTATED bounding box as the anchor, and a rotation ABOUT THAT ANCHOR, y UP.
    Rebuilding from this is exact -- it reproduces the un-rotated logo KiCad's own importer produced
    to 0.0003 mm -- which is what makes it safe to use for the rotated one, where that importer is
    WRONG: it mirrors the y component about the anchor, and Stratos 2's bottom wordmark (rot 270) landed
    5.0 mm off the top board edge because of it."""
    out = []
    for v in records:
        if not v or v[0] != "IMAGE" or len(v) < 11:
            continue
        layer, ax, ay, w, h, rot = int(v[3]), float(v[4]), float(v[5]), float(v[6]), float(v[7]), float(v[8])
        paths = []
        for sp in v[10]:
            pts, i = [], 0
            while i < len(sp):
                if isinstance(sp[i], str):
                    i += 1
                    continue
                pts.append((float(sp[i]), float(sp[i + 1])))
                i += 2
            if len(pts) >= 3:
                paths.append(pts)
        if not paths:
            continue
        xs = [q[0] for sp in paths for q in sp]
        span = max(xs) - min(xs)
        if span <= 0:
            continue
        sc = w / span
        cx0, cy0 = ax + w / 2.0, ay - h / 2.0
        # Bottom-side artwork is stored as it READS FROM BELOW, so it mirrors into KiCad's top-view
        # frame. A logo with no rotation cannot show this (the top one lands to 0.0003 mm either way);
        # the bottom wordmark is rotated, and getting it wrong puts the letters back to front.
        mx = -1.0 if layer in (2, 4, 6, 8, 10) else 1.0
        t = math.radians(rot)
        rings = []
        for sp in paths:
            ring = []
            for px, py in sp:
                dx, dy = cx0 + mx * px * sc - ax, cy0 + py * sc - ay
                ex = ax + dx * math.cos(t) - dy * math.sin(t)
                ey = ay + dx * math.sin(t) + dy * math.cos(t)
                ring.append(to_kicad(ex, ey))
            rings.append(ring)
        out.append({"layer": layer, "rot": rot, "rings": fracture_rings(rings)})
    return out



def graphics_into(board: str, layers: list[str] | None = None, epro: Path | None = None) -> None:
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
        nu = stable_uuid(kd.tag(c), lay(c), kd.dumps(kd.first(c, "pts") or kd.first(c, "at") or c))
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
        c.append(S("uuid", stable_uuid("group", *sorted(kept)[:4], len(kept))))
        c.append(S("members", *kept))
        new.append(c)
        groups += 1

    i = kb.insert_at(tgt.root)
    tgt.root[i:i] = new
    shape = ", ".join(f"{v} on {k}" for k, v in sorted(per_layer.items()))
    note = rebuild_images(tgt, epro) if epro else ""
    tgt.save(tgt_p)
    print(f"graphics: {len(old)} free item(s) removed, {len(new) - groups} transplanted from the replica"
          f" ({shape}) in {groups} group(s) -> {tgt_p.name}" + note)


def rebuild_images(tgt: "kd.Pcb", epro: Path) -> str:
    """Replace each transplanted logo with the same logo rebuilt from the EasyEDA archive.

    KiCad's EasyEDA importer places a ROTATED image wrongly (it mirrors the y component about the
    image's anchor). Rebuilding from the source record is exact for the un-rotated ones too, so every
    image goes through the same path and the un-rotated ones double as the check: they must land where
    the importer already put them."""
    recs = _epro_pcb_lines(epro)
    out = _epro_outline(recs)
    exs, eys = [], []
    for n in tgt.root:
        if isinstance(n, list) and kd.tag(n) in ("gr_line", "gr_arc") and kd.first(n, "layer") is not None                 and str(kd.atoms(kd.first(n, "layer"))[0]) == "Edge.Cuts":
            for t in ("start", "end", "mid"):
                g = kd.first(n, t)
                if g is not None:
                    exs.append(float(kd.atoms(g)[0])); eys.append(float(kd.atoms(g)[1]))
    edge = (min(exs), min(eys), max(exs), max(eys)) if exs else None
    if out is None or edge is None:
        return "; no outline to align the archive against, images left as imported"
    ex0, ey0, ex1, ey1 = out
    kx0, ky0, kx1, ky1 = edge
    sx = (kx1 - kx0) / (ex1 - ex0)

    def to_kicad(ex, ey):
        return (kx0 + (ex - ex0) * sx, ky0 + (ey1 - ey) * sx)

    imgs = image_rings(recs, to_kicad)
    msgs = []
    for im in imgs:
        lname = EPRO_SILK_LAYER.get(im["layer"])
        if lname is None:
            continue
        olds = [n for n in tgt.root if isinstance(n, list) and kd.tag(n) == "gr_poly"
                and kd.first(n, "layer") is not None and str(kd.atoms(kd.first(n, "layer"))[0]) == lname]
        if not olds:
            continue
        keep_uuids = {str(kd.atoms(kd.first(n, "uuid"))[0]) for n in olds if kd.first(n, "uuid") is not None}
        pts_before = [q for n in olds for q in
                      [tuple(float(z) for z in kd.atoms(xy)) for xy in kd.all_(kd.first(n, "pts"), "xy")]]
        for n in olds:
            tgt.root.remove(n)
        new_nodes, new_uuids = [], []
        for ring in im["rings"]:
            u = stable_uuid("image", lname, im["rot"], round(ring[0][0], 4), round(ring[0][1], 4), len(ring))
            new_uuids.append(u)
            new_nodes.append(kd.S("gr_poly",
                                  kd.S("pts", *[kd.S("xy", round(x, 6), round(y, 6)) for x, y in ring]),
                                  kd.S("stroke", kd.S("width", 0), kd.S("type", kd.Sym("default"))),
                                  kd.S("fill", kd.Sym("yes")), kd.S("layer", lname), kd.S("uuid", u)))
        i = kb.insert_at(tgt.root)
        tgt.root[i:i] = new_nodes
        for g in [n for n in tgt.root if isinstance(n, list) and kd.tag(n) == "group"]:
            mem = kd.first(g, "members")
            if mem is not None and keep_uuids & {str(q) for q in kd.atoms(mem)}:
                kd.remove_children(g, "members")
                kd.remove_children(g, "uuid")
                g.append(kd.S("uuid", stable_uuid("imagegroup", lname, len(new_uuids))))
                g.append(kd.S("members", *new_uuids))
        pts_after = [q for ring in im["rings"] for q in ring]
        bb = lambda P: (min(q[0] for q in P), max(q[0] for q in P), min(q[1] for q in P), max(q[1] for q in P))
        b0, b1 = bb(pts_before), bb(pts_after)
        moved = max(abs(a - b) for a, b in zip(b0, b1))
        msgs.append("%s rot %g: %d poly -> %d, %s" % (lname, im["rot"], len(olds), len(new_nodes),
                    "unchanged (%.4f mm)" % moved if moved < 0.01 else "MOVED %.2f mm (the importer had it wrong)" % moved))
    return ("; rebuilt from " + epro.name + " -- " + "; ".join(msgs)) if msgs else ""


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
        src = epro if (epro and epro.exists()) else None
        if src is None:
            for cand in (TMP / f"{a.board}.epro", TMP / f"{a.board.replace('-kicad', '')}.epro", TMP / "stratos2.epro"):
                if cand.exists():
                    src = cand
                    break
        graphics_into(a.board, [x for x in (a.graphics_layers or "").split(",") if x] or None, src)
    return 0


if __name__ == "__main__":
    sys.exit(main())
