#!/usr/bin/env python3
"""kicadboard.py -- the board-level helpers every KiCad PCB tool shares, ONE implementation each.

Before 2026-09-10 the fork carried six copies of "collect the board's net names", five
divergent copies of "match a plan net to its KiCad name" (dict / sys.exit / set-map / inline
ternary), two `copper_layers`, two `insert_at` with DIFFERENT stop tokens (so copper written by
coppergen_k and by sesimport_k landed on different sides of the zones), and four layer-alias
maps. One quantity stated twice always drifts; import from here.

    import kicadboard as kb
    p = kb.paths(board)                        # {"dir","pcb","sch","pro","dru","netclasses"}
    nets = kb.net_names(pcb)                   # every (net "NAME") on pads/segments/vias/zones
    kb.require_net("GND", nets)                # "GND" or "/GND", else sys.exit with the list
    kb.copper_layers(pcb)                      # ["F.Cu", "In1.Cu", ..., "B.Cu"]
    kb.insert_at(root)                         # index before embedded_fonts (after zones)
    kb.insert_at(root, before=kb.BEFORE_ZONES) # index before the first zone (segments/vias)
    kb.drc_hard(rep)                           # error-severity violations, unconnected/parity apart
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kicaddoc as kd  # noqa: E402
import kicadlib  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# ---- layer names: the offline EasyEDA solvers speak TOP/BOTTOM/INNER_n, KiCad speaks F.Cu/B.Cu/Inn.Cu
ALIAS = {"TOP": "F.Cu", "BOTTOM": "B.Cu"}
ALIAS.update({f"INNER{n}": f"In{n}.Cu" for n in range(1, 33)})
ALIAS.update({f"INNER_{n}": f"In{n}.Cu" for n in range(1, 33)})
LAYER_ALIAS = {"F.Cu": "TOP", "B.Cu": "BOTTOM"}
LAYER_ALIAS.update({f"In{n}.Cu": f"INNER_{n}" for n in range(1, 33)})
FLIP = {"F.Cu": "B.Cu", "B.Cu": "F.Cu"}

BEFORE_ZONES = ("zone", "embedded_fonts")
BEFORE_FONTS = ("embedded_fonts",)


def layer_name(name: str, mirrored: bool = False) -> str:
    """EasyEDA or KiCad layer name -> KiCad name, flipped F/B when the anchor is on the back."""
    n = ALIAS.get(name.upper(), name)
    if mirrored:
        n = FLIP.get(n, n)
    return n


def paths(board: str) -> dict[str, Path]:
    bd = kicadlib.board_dir(board)
    return {"dir": bd, "pcb": bd / f"{board}.kicad_pcb", "sch": bd / f"{board}.kicad_sch",
            "pro": bd / f"{board}.kicad_pro", "dru": bd / f"{board}.kicad_dru", "netclasses": bd / "netclasses.json"}


# ---- freshness: which board state a picture was made from
#
# A render is evidence only if it shows the CURRENT board. A stale one is worse than none, because it
# reads as proof: a top render taken three minutes before a 3D-model fix was handed over as the fixed
# board, and the reasonable conclusion from it was that the fix had not worked. So every picture
# carries the sha of the board file it came from, and anything can ask whether that is still true.
PNG_KEY = "kicad-board"


def board_sha(path) -> str:
    import hashlib
    p = Path(path)
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16] if p.exists() else ""


def stamp_png(png, board_file, board: str | None = None) -> None:
    """Record which board state this PNG shows. Never fatal -- an unstamped picture is just unverified."""
    try:
        from PIL import Image
        from PIL.PngImagePlugin import PngInfo
        png, board_file = Path(png), Path(board_file)
        im = Image.open(png)
        meta = PngInfo()
        for k, v in (im.info or {}).items():
            if isinstance(v, str) and k != PNG_KEY:
                meta.add_text(k, v)
        meta.add_text(PNG_KEY, f"{board or board_file.stem}|{board_sha(board_file)}|{board_file.name}")
        im.save(png, pnginfo=meta)
    except Exception:
        pass


def png_freshness(png) -> dict:
    """{board, sha, live_sha, stale} -- stale is None when the picture carries no stamp."""
    out = {"board": None, "sha": None, "live_sha": None, "stale": None}
    try:
        from PIL import Image
        info = Image.open(Path(png)).info or {}
        raw = info.get(PNG_KEY)
        if not raw:
            return out
        board, sha, fname = (raw.split("|") + ["", ""])[:3]
        out.update(board=board, sha=sha)
        f = paths(board)["dir"] / fname if board else None
        if f and f.exists():
            out["live_sha"] = board_sha(f)
            out["stale"] = out["live_sha"] != sha
    except Exception:
        pass
    return out


# ---- nets (20260206 boards have no net table; nets live on pads/segments/vias/zones)
def net_names(pcb: kd.Pcb | Path | str) -> set[str]:
    doc = pcb if isinstance(pcb, kd.Pcb) else kd.Pcb(Path(pcb))
    out: set[str] = set()
    for node in kd.walk(doc.root, "net"):
        ref = kd._net_ref(node)
        if ref and ref[1]:
            out.add(ref[1])
    out.discard("")
    return out


def rename_nets(root, mapping: dict[str, str]) -> int:
    """Rename nets EVERYWHERE on the board. Returns the number of references rewritten.

    On these boards (KiCad 10.0.6) a net reference is `(net "GND")` -- a NAME, with no index
    indirection -- so a net is renamed only by rewriting every occurrence: the net table, pads,
    segments, vias, zones, all of it. Renaming one kind and not the others does not fail loudly;
    it SPLITS the net. Switching the sheet's signal terminators from local labels to global ones
    drops the leading `/` from every name, and a `pcbupdate_k` that set pad nets alone left n600's
    tracks and vias on `/LSS` while its pads moved to `LSS`: schematic parity read 0, DRC reported
    no error about it, and the board quietly went from 8 unconnected to 31.
    """
    n = 0
    for node in kd.walk(root, "net"):
        ref = kd._net_ref(node)
        if not ref or not ref[1] or ref[1] not in mapping:
            continue
        a = kd.atoms(node)
        new = mapping[ref[1]]
        if len(a) == 1:
            node[1:] = [new]
        else:
            node[1:] = [a[0], new]
        n += 1
    return n


def slash_rename(board_nets: set[str], sheet_nets) -> dict[str, str]:
    """{"/LSS": "LSS", ...} for every board net the sheet now names without the leading slash.

    Local labels name a net `/X`, global labels name it `X`; nothing else about the net changes.
    Restricted to that exact transformation on purpose -- a general "nearest name" match would
    happily rename a net onto a DIFFERENT one.
    """
    want = set(sheet_nets)
    out = {}
    for b in board_nets:
        if not b.startswith("/") or b[1:] not in want or b in want:
            continue
        if b[1:] in board_nets:
            # the board ALREADY carries the target name as a separate net. Renaming onto it would
            # merge two nets and look like a tidy-up. Refuse and say so; a genuine merge is the
            # owner's call, not a side effect of a label-style change.
            print(f"  net re-spell SKIPPED for {b}: the board already has a separate net {b[1:]!r}")
            continue
        out[b] = b[1:]
    return out


def match_net(name: str, nets: set[str]) -> str | None:
    """Plan name -> KiCad name: a local label is "/NAME", a power/global net is "NAME"."""
    for cand in (name, "/" + name):
        if cand in nets:
            return cand
    return None


def require_net(name: str, nets: set[str]) -> str:
    k = match_net(name, nets)
    if k is None:
        sys.exit(f"net {name!r} is not on the board (have: {sorted(nets)[:12]}...)")
    return k


def match_nets(names, nets: set[str]) -> tuple[dict[str, str], list[str]]:
    """{plan name: KiCad name} plus the plan names the board does not carry."""
    out, missing = {}, []
    for n in names:
        k = match_net(n, nets)
        if k is None:
            missing.append(n)
        else:
            out[n] = k
    return out, missing


def map_names(names, nets: set[str]) -> set[str]:
    """Best-effort set map (unknown names pass through unchanged) for ignore/plane lists."""
    return {match_net(n, nets) or n for n in names}


# ---- layers
def copper_layers(pcb: kd.Pcb) -> list[str]:
    names = [n for _i, n, t in pcb.layers() if n.endswith(".Cu") and t in ("signal", "mixed", "power", "jumper")]
    inner = sorted((n for n in names if n.startswith("In")), key=lambda s: int("".join(ch for ch in s if ch.isdigit()) or 0))
    return (["F.Cu"] if "F.Cu" in names else []) + inner + (["B.Cu"] if "B.Cu" in names else [])


def copper_layer_count(pcb: kd.Pcb) -> int:
    return len(copper_layers(pcb)) or 2


# ---- where new copper goes in the file (KiCad's own order: footprints, graphics, tracks, zones, fonts)
def insert_at(root: list, before: tuple[str, ...] = BEFORE_FONTS) -> int:
    for i, n in enumerate(root):
        if isinstance(n, list) and kd.tag(n) in before:
            return i
    return len(root)


# ---- project (.kicad_pro) readers
def load_pro(pro_p: Path) -> dict:
    return kd.load_pro(pro_p) if pro_p.exists() else {}


def min_track_width(pro_p: Path) -> float:
    return float((((load_pro(pro_p).get("board") or {}).get("design_settings") or {}).get("rules") or {}).get("min_track_width") or 0)


def netclass_assignments(pro_p: Path) -> dict[str, str]:
    """{net: class} from the project's netclass_assignments (each value is a one-element list)."""
    ns = load_pro(pro_p).get("net_settings") or {}
    return {n: v[0] for n, v in (ns.get("netclass_assignments") or {}).items() if v}


# ---- provenance: copper the PIPELINE wrote, told apart from a human's by its own uuid
def auto_uuid(kind: str, *fields) -> str:
    """uuid5 of (kind, fields): a segment/via whose uuid equals auto_uuid of its own geometry was
    written by a tool (autolayout's locked first-class pass, coppergen's vias), so a rip-up can
    remove it while a HUMAN lock -- a random uuid -- is kept. Stateless: no sidecar to lose."""
    import uuid as _uuid
    return str(_uuid.uuid5(_uuid.NAMESPACE_URL, "agent-easyeda-assistant/" + kind + "/" + "/".join(str(f) for f in fields)))


def is_auto_locked(node: list) -> bool:
    """A locked segment/via carrying the pipeline's own uuid (see auto_uuid)."""
    if kd.first(node, "locked") is None:
        return False
    uid = kd.first(node, "uuid")
    net = kd._net_ref(kd.first(node, "net"))
    net = net[1] if net else ""
    tag = kd.tag(node)
    kinds = ("autolock", "fanout", "gndvias-stub")   # every pipeline writer of locked copper
    if tag == "segment":
        a, b = kd.first(node, "start"), kd.first(node, "end")
        wants = {auto_uuid(k, net, round(float(a[1]), 4), round(float(a[2]), 4), round(float(b[1]), 4), round(float(b[2]), 4)) for k in kinds}
    elif tag == "via":
        at = kd.first(node, "at")
        wants = {auto_uuid(k, net, round(float(at[1]), 4), round(float(at[2]), 4)) for k in kinds}
    else:
        return False
    return uid is not None and str(uid[1]) in wants


# ---- DRC verdicts (kicadcli.Report keeps unconnected and parity in their own lists; count() sums all three)
def drc_hard(rep) -> list:
    """Error-severity violations that are NOT unconnected items or parity: the ones that block copper."""
    return [v for v in rep.violations if v.severity == "error" and not v.excluded]


def parity_hard(rep) -> list:
    """Parity violations that actually describe a different BOARD.

    `--schematic-parity` reports two very different things under one heading. A missing or extra
    footprint, or a pad on the wrong net, means the board is not the schematic -- KiCad grades
    those `error`. A `Description` or footprint-library field whose text differs is graded
    `warning`, and means someone's prose is out of step. Counting the rows treats the second like
    the first: on stratos2-avionics two fields differing by a TRAILING SPACE stopped the whole
    placement engine (2026-09-14). Use KiCad's own severity rather than inventing one.
    """
    return [v for v in rep.parity if v.severity == "error" and not v.excluded]


def parity_soft(rep) -> list:
    """Parity violations that are text, not connectivity -- worth printing, never worth stopping for."""
    return [v for v in rep.parity if v.severity != "error" and not v.excluded]


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="print a board's nets and copper layers")
    ap.add_argument("--board", required=True)
    a = ap.parse_args()
    p = paths(a.board)
    doc = kd.Pcb(p["pcb"])
    print("layers:", copper_layers(doc))
    print("nets:", sorted(net_names(doc)))
