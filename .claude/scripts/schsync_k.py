#!/usr/bin/env python3
"""schsync_k.py -- live-sheet reader + differ for a `.kicad_sch`: the co-editing signal that
tells the agent "the human edited the schematic in eeschema since we last wrote it", in the
SAME `live.json` / `baseline.json` / `changes.json` shapes the EasyEDA `schsync` and the
preview panel use, so `schlayout --absorb`, `schlive.py` and `changes_structured()` run
unchanged.

    python schsync_k.py --board <b> pull        # sheet -> boards/<b>/live.json (+ print counts)
    python schsync_k.py --board <b> baseline    # live -> baseline.json (what we last wrote)
    python schsync_k.py --board <b> changes     # baseline vs live -> changes.json, exit 1 if any
    python schsync_k.py --board <b> guard       # exit 1 if regenerating would destroy edits

Coordinates come back in the PLAN's units (0.254 mm, y-down, sheet origin removed) using the
offset `schgen_k` recorded in `boards/<b>/<b>.sheetmeta.json`; without that file positions are
sheet-mm/0.254 and only relative changes are meaningful. Part identity is the symbol uuid.
Rotation/mirror are mapped back through the schematic transform contract (E2): KiCad
`(mirror y)` with rot r  <->  plan mirror with rot (-r) mod 360.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import kicaddoc as kd  # noqa: E402
import kicadlib  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

UNIT = 0.254
GROUNDS = {"GND", "GNDA", "GNDD", "GNDPWR", "GNDREF", "AGND", "DGND", "PGND", "VSS"}


def paths(board: str) -> dict[str, Path]:
    bd = kicadlib.board_dir(board)
    return {"sch": bd / f"{board}.kicad_sch", "meta": bd / f"{board}.sheetmeta.json", "live": bd / "live.json",
            "baseline": bd / "baseline.json", "changes": bd / "changes.json", "dir": bd}


def sheet_hash(sch: Path) -> str:
    board = sch.stem
    if (sch.parent / f"{board}.kicad_sch") == sch and (sch.parent / f"{board}.sheetmeta.json").exists():
        return sheet_hash_all(board)
    b = sch.read_bytes()
    return f"{len(b)}:{hashlib.sha1(b).hexdigest()[:7]}"


def _pull_sheet(sch_p: Path, ox: float, oy: float, unit: float, page: str | None) -> dict:
    sch = kd.Sch(sch_p)

    def units(x: float, y: float) -> tuple[float, float]:
        return (round(x / unit - ox, 2), round(y / unit - oy, 2))

    parts, markers, wires, frames, texts = [], [], [], [], []
    for s in sch.symbols():
        lib_id = s[1] if len(s) > 1 and isinstance(s[1], str) else str(kd.first(s, "lib_id")[1])
        ref = kd.prop(s, "Reference") or ""
        X, Y, krot = kd.at(s)
        x, y = units(X, Y)
        mirror_node = kd.first(s, "mirror")
        if lib_id.startswith("power:") or ref.startswith("#"):
            value = kd.prop(s, "Value") or lib_id.split(":")[-1]
            if "PWR_FLAG" in lib_id:
                continue
            kind = "Netflag-Ground" if value.upper() in GROUNDS else "Netflag-Power"
            markers.append({"kind": kind, "net": value, "x": x, "y": y, "rot": krot, "page": page})
            continue
        mirror = mirror_node is not None
        rot = (-krot) % 360 if mirror else krot % 360
        parts.append({"des": ref, "lcsc": kd.prop(s, "LCSC Part #") or kd.prop(s, "LCSC") or "",
                      "x": x, "y": y, "rot": rot, "mirror": mirror, "uniqueId": (kd.first(s, "uuid") or ["", ""])[1],
                      "subPart": lib_id, "name": lib_id.split(":")[-1], "mpn": None, "mfr": None,
                      "footprint": (kd.prop(s, "Footprint") or "").split(":")[-1], "value": kd.prop(s, "Value") or "",
                      "dnp": kd.first(s, "dnp") is not None and str(kd.atoms(kd.first(s, "dnp"))[0]) == "yes",
                      "page": page})
    for lab in sch.labels():
        X, Y, rot = kd.at(lab)
        x, y = units(X, Y)
        markers.append({"kind": {"label": "Netport", "global_label": "Netport-Global", "hierarchical_label": "Netport-Hier"}[kd.tag(lab)],
                        "net": lab[1], "x": x, "y": y, "rot": rot, "page": page})
    for w in sch.wires():
        pts = [kd.atoms(xy) for xy in kd.all_(kd.first(w, "pts"), "xy")]
        if len(pts) >= 2:
            a = units(float(pts[0][0]), float(pts[0][1])); b = units(float(pts[-1][0]), float(pts[-1][1]))
            wires.append({"line": [a[0], a[1], b[0], b[1]], "net": "", "page": page})
    for r in kd.all_(sch.root, "rectangle"):
        a = kd.atoms(kd.first(r, "start")); b = kd.atoms(kd.first(r, "end"))
        x0, y0 = units(float(a[0]), float(a[1])); x1, y1 = units(float(b[0]), float(b[1]))
        frames.append({"x": min(x0, x1), "y": min(y0, y1), "w": abs(x1 - x0), "h": abs(y1 - y0), "page": page})
    for t in kd.all_(sch.root, "text"):
        X, Y, _r = kd.at(t)
        x, y = units(X, Y)
        eff = kd.first(t, "effects"); font = kd.first(eff, "font") if eff is not None else None
        size = float(kd.atoms(kd.first(font, "size"))[0]) / unit if font is not None and kd.first(font, "size") is not None else 5
        texts.append({"x": x, "y": y, "text": t[1], "size": round(size, 1), "page": page})
    return {"parts": parts, "markers": markers, "wires": wires, "frames": frames, "texts": texts}


def pull(board: str) -> dict:
    """Every page of the sheet -> one live.json (parts/markers/wires/frames/texts carry a `page`
    key on a multi-page board, None on a single sheet)."""
    p = paths(board)
    meta = json.loads(p["meta"].read_text(encoding="utf-8")) if p["meta"].exists() else {"offset": [0, 0], "unit": UNIT}
    unit = float(meta.get("unit", UNIT))
    out = {"parts": [], "markers": [], "wires": [], "frames": [], "texts": []}
    for key, sch_p, _prefix in pages(board):
        if not sch_p.exists():
            continue
        off = (meta.get("pages") or {}).get(key, {}).get("offset") if key else meta.get("offset", [0, 0])
        ox, oy = off or [0, 0]
        got = _pull_sheet(sch_p, ox, oy, unit, key)
        for k in out:
            out[k] += got[k]
    if all(x.get("page") is None for x in out["parts"]):
        for k in out:
            for x in out[k]:
                x.pop("page", None)
    netlist = None
    try:
        from kicadcli import KicadCli
        live = KicadCli().netlist(p["sch"])
        netlist = {}
        for n, pins in live.items():
            if n.startswith("unconnected-"):
                continue
            netlist[n[1:] if n.startswith("/") else n] = sorted(pins)
    except Exception as e:  # noqa: BLE001
        print(f"WARN: no netlist ({e})")
    out["netlist"] = netlist
    out["_source"] = {"sch": str(p["sch"]), "hash": sheet_hash_all(board), "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    return out


def sheet_hash_all(board: str) -> str:
    """Hash over every page file, so a child-page edit moves the fingerprint too."""
    h = hashlib.sha1()
    n = 0
    for _key, sch_p, _prefix in pages(board):
        if sch_p.exists():
            b = sch_p.read_bytes(); h.update(b); n += len(b)
    return f"{n}:{h.hexdigest()[:7]}"


def rebaseline(board: str, verified: bool = True) -> int:
    """Adopt the sheet as it now is as the baseline. For OUR OWN writes only.

    schsync exists to tell a human's edit from the generator's output, and it does that by diffing
    against the baseline -- so any tool that legitimately rewrites the sheet after schgen_k has to
    say so. schannotate_k and schtidy_k did not, and their edits came back as "118 local edit(s)",
    which would have made the next schgen_k refuse to regenerate over changes it had made itself.
    """
    import json as _json
    bd = kicadlib.board_dir(board)
    live = write_live(board)
    live.setdefault("_source", {})["verified"] = bool(verified)
    (bd / "baseline.json").write_text(_json.dumps(live, indent=1), encoding="utf-8")
    ch = bd / "changes.json"
    if ch.exists():
        ch.unlink()
    return len(live.get("parts") or [])


def write_live(board: str) -> dict:
    p = paths(board)
    live = pull(board)
    p["live"].write_text(json.dumps(live, indent=1), encoding="utf-8")
    return live


def changes(board: str, live: dict | None = None) -> dict:
    import schsync
    p = paths(board)
    live = live or (json.loads(p["live"].read_text(encoding="utf-8")) if p["live"].exists() else pull(board))
    if not p["baseline"].exists():
        return {"board": board, "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "hash": live["_source"]["hash"], "baseline": False,
                "counts": _counts(live), "changes": [], "note": "no baseline -- run schgen_k (writes one) or `baseline`"}
    base = json.loads(p["baseline"].read_text(encoding="utf-8"))
    recs = schsync.changes_structured(base, live)
    if live.get("netlist") is None or base.get("netlist") is None:
        # kicad-cli failed on one side: the connectivity diff is UNKNOWN, not clean
        recs.append({"kind": "netlist", "tag": "derived", "id": "*", "text": "netlist unavailable on "
                     + ("the live sheet" if live.get("netlist") is None else "the baseline") + " -- connectivity NOT compared; run kicadcli.py netlist"})
    out = {"board": board, "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "hash": live["_source"]["hash"], "baseline": True,
           "counts": _counts(live), "changes": recs}
    p["changes"].write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


def _counts(live: dict) -> dict:
    return {"parts": len(live["parts"]), "markers": len(live["markers"]), "wires": len(live["wires"]),
            "nets": len(live.get("netlist") or {})}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("cmd", choices=["pull", "baseline", "changes", "guard"])
    a = ap.parse_args()
    p = paths(a.board)
    if not p["sch"].exists():
        sys.exit(f"{p['sch']} does not exist")
    if a.cmd == "pull":
        live = write_live(a.board)
        print(f"live.json: {_counts(live)} (hash {live['_source']['hash']})")
        return 0
    if a.cmd == "baseline":
        live = write_live(a.board)
        p["baseline"].write_text(json.dumps(live, indent=1), encoding="utf-8")
        if p["changes"].exists():
            p["changes"].unlink()
        print(f"baseline.json written from the current sheet ({_counts(live)})")
        return 0
    live = write_live(a.board)
    ch = changes(a.board, live)
    n = len(ch["changes"])
    if not ch["baseline"]:
        print(ch["note"])
        return 0
    print(f"{n} local edit(s) since the baseline" + (":" if n else ""))
    for c in ch["changes"][:25]:
        print(f"  [{c.get('absorb', '?'):7}] {c['text']}")
    if a.cmd == "guard" and n:
        print("regenerating would revert these -- absorb them into the plan first, or pass --force")
    return 1 if n else 0



def nc_pins(sch: "kd.Sch") -> set[str]:
    """`REF.PIN` for every pin under a no_connect flag. KiCad's netlist export still lists such a
    pin under an `unconnected-(...)` net, but `drc --schematic-parity` expects the BOARD pad to
    carry NO net (n600 2026-09-10: five NC pads reported 'No corresponding pin found')."""
    import kicadsch as ks
    libs = kd.first(sch.root, "lib_symbols")
    syms = {s[1]: s for s in kd.all_(libs, "symbol")} if libs is not None else {}
    ncs = [tuple(float(v) for v in kd.atoms(kd.first(n, "at"))[:2]) for n in kd.all_(sch.root, "no_connect")]
    out: set[str] = set()
    if not ncs:
        return out
    for inst in sch.symbols():
        lib_id = inst[1] if isinstance(inst[1], str) else str(kd.first(inst, "lib_id")[1])
        ref = kd.prop(inst, "Reference") or ""
        sym = syms.get(lib_id)
        if sym is None or not ref:
            continue
        X, Y, rot = kd.at(inst)
        m = kd.first(inst, "mirror")
        mirror = str(kd.atoms(m)[0]) if m is not None else None
        un = kd.first(inst, "unit")
        u = int(kd.atoms(un)[0]) if un is not None else 1
        for pin in kd.SymLib.pins(sym):
            if not (pin["unit"].endswith(f"_{u}_1") or pin["unit"].endswith("_0_1")):
                continue
            wx, wy = ks.pin_world(pin["x"], pin["y"], X, Y, rot, mirror)
            if any(abs(wx - nx) < 0.02 and abs(wy - ny) < 0.02 for nx, ny in ncs):
                out.add(f"{ref}.{pin['number']}")
    return out


def pages(board: str) -> list[tuple[str | None, Path, str]]:
    """[(page key or None, sheet path, instance path prefix)] -- the root alone on a single-page
    board; on a multi-page board the root's `(sheet)` nodes name the child files and their uuids
    make the symbol instance path `/<root>/<sheet node>`."""
    p = paths(board)
    root = kd.Sch(p["sch"])
    root_uuid = kd.first(root.root, "uuid")[1]
    nodes = kd.all_(root.root, "sheet")
    if not nodes:
        return [(None, p["sch"], f"/{root_uuid}")]
    out = [(None, p["sch"], f"/{root_uuid}")]
    for n in nodes:
        f = kd.prop(n, "Sheetfile") or ""
        name = kd.prop(n, "Sheetname") or f
        out.append((name, p["dir"] / f, f"/{root_uuid}/{kd.first(n, 'uuid')[1]}"))
    return out


def sheet_symbols(board: str) -> dict[str, dict]:
    """ref -> {uuid, path, sheetname, sheetfile, value, footprint, lcsc, datasheet, page} across
    every page -- the ONE place the board's `(path ...)` links are computed."""
    out = {}
    for key, sch_p, prefix in pages(board):
        if not sch_p.exists():
            continue
        sch = kd.Sch(sch_p)
        for s in sch.symbols():
            ref = kd.prop(s, "Reference") or ""
            lib_id = s[1] if isinstance(s[1], str) else str(kd.first(s, "lib_id")[1])
            if not ref or ref.startswith("#") or lib_id.startswith("power:"):
                continue
            u = kd.first(s, "uuid")[1]
            out[ref] = {"uuid": u, "path": f"{prefix}/{u}", "sheetname": "/" if key is None else f"/{key}/",
                        "sheetfile": sch_p.name, "page": key,
                        "value": kd.prop(s, "Value") or "", "footprint": kd.prop(s, "Footprint") or "",
                        "lcsc": kd.prop(s, "LCSC Part #") or kd.prop(s, "LCSC") or "", "datasheet": kd.prop(s, "Datasheet") or "",
                        "description": kd.prop(s, "Description") or "", "plan_id": kd.prop(s, "Plan ID") or ""}
    return out


def nc_pins_all(board: str) -> set[str]:
    out: set[str] = set()
    for _key, sch_p, _prefix in pages(board):
        if sch_p.exists():
            out |= nc_pins(kd.Sch(sch_p))
    return out


if __name__ == "__main__":
    sys.exit(main())
