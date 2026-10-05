#!/usr/bin/env python3
"""Resize the pads of ONE placed component's PROJECT-LOCAL footprint, in the live EasyEDA Pro app.

The narrow tool for "the JLC footprint copies the package pads; use the manufacturer's land
pattern" (stratos2-comms-v2 U12, B4377 SAW, 2026-10-05). It exists as its own script so the owner
can grant exactly this write in Claude Code's permissions (`Bash(python .claude/scripts/fppad.py:*)`)
instead of a blanket bridge permission.

    python .claude/scripts/fppad.py --ref U12 --size 0.300x0.375            # dry run (default)
    python .claude/scripts/fppad.py --ref U12 --size 0.300x0.375 --apply    # write + save + verify

--size is WIDTHxHEIGHT in mm in the PAD's own frame (EasyEDA's width/height fields, before the
pad's rotation). The dry run prints each pad's resulting extent on the board axes, the copper gap
between neighbouring pads and the solder-mask dam (gap - 2 x mask expansion), so the axis mapping
is checked before anything is written. Centres, rotation, layer, mask/paste expansion: untouched.

What it refuses (each one is a reason to stop, not to detour):
  - a footprint that is not in THIS project's library (component footprint libraryUuid must be the
    open project's uuid): a shared/system/personal library is the owner's, per CLAUDE.md and the
    plan-guard SHARED-LIBRARY-MUTATION gate;
  - a footprint used by more than one placed component, unless --all-users (every user changes);
  - a resize that makes any copper gap smaller than --min-gap-mm (default 0.15).

--apply: backs the footprint source up to .tmp/fppad/, rewrites ONLY defaultPad.width/height of the
target PAD records in the footprint document source (setDocumentSource; pcb_PrimitivePad.modify
corrupts padAngle and mask expansion, see the comment at the write), saves the footprint, reads the source back (a write is not evidence), returns to the PCB tab and
reads the component's pads there. EasyEDA may not refresh a placed footprint by itself; if the PCB
still shows the old size the script says so -- then run Design > Update Components from Library
(or right-click the part) in the app and re-run with --verify.

Never calls lib_Footprint.modify/update*/create/delete. The library entry's metadata is untouched;
only the footprint document's PAD primitives change.
"""
from __future__ import annotations

import argparse
import base64
import itertools
import json
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from edabridge import ex  # noqa: E402

MIL_PER_MM = 39.37007874
REPO = pathlib.Path(__file__).resolve().parents[2]


def js_str(s: str) -> str:
    return json.dumps(s)


def read_component(ref: str) -> dict:
    code = f"""
const info = await eda.dmt_SelectControl.getCurrentDocumentInfo();
if (!info || info.documentType !== 3) return {{err: 'active document is not a PCB: ' + JSON.stringify(info)}};
const proj = await eda.dmt_Project.getCurrentProjectInfo();
const comps = await eda.pcb_PrimitiveComponent.getAll();
const c = comps.find(x => x.designator === {js_str(ref)});
if (!c) return {{err: 'no component ' + {js_str(ref)}}};
const users = comps.filter(x => x.footprint && c.footprint && x.footprint.uuid === c.footprint.uuid).map(x => x.designator);
const pins = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(c.primitiveId);
return {{pcbTab: info.tabId, pcbUuid: info.uuid, projectUuid: proj && proj.uuid, fp: c.footprint, users,
  pins: pins.map(p => [p.padNumber, p.net, p.x, p.y, p.pad])}};
"""
    r = ex(code, timeout=60)
    if not isinstance(r, dict) or r.get("err"):
        sys.exit(f"fppad: {r.get('err') if isinstance(r, dict) else r}")
    return r


def open_footprint(fp: dict) -> dict:
    code = f"""
const t = await eda.lib_Footprint.openInEditor({js_str(fp['uuid'])}, {js_str(fp['libraryUuid'])});
await new Promise(r => setTimeout(r, 2500));
const info = await eda.dmt_SelectControl.getCurrentDocumentInfo();
return {{t, info}};
"""
    r = ex(code, timeout=60)
    info = r.get("info") or {}
    if info.get("documentType") != 4 or info.get("uuid") != fp["uuid"]:
        sys.exit(f"fppad: footprint editor did not open on {fp['uuid']}: {info}")
    return info


def read_fp_pads() -> tuple[list[dict], str]:
    code = """
const info = await eda.dmt_SelectControl.getCurrentDocumentInfo();
if (!info || info.documentType !== 4) return {err: 'not a footprint document'};
return {src: await eda.sys_FileManager.getDocumentSource()};
"""
    r = ex(code, timeout=60)
    if r.get("err"):
        sys.exit(f"fppad: {r['err']}")
    return parse_pads(r["src"]), r["src"]


def parse_pads(src: str) -> list[dict]:
    pads = []
    for line in src.splitlines():
        if not line.startswith('{"type":"PAD"'):
            continue
        head, _, body = line.partition("||")
        h = json.loads(head)
        b = json.loads(body.rstrip("|"))
        pads.append({
            "id": h["id"], "num": b["num"], "x": b["centerX"], "y": b["centerY"],
            "angle": b["padAngle"] or 0, "shape": b["defaultPad"]["padType"],
            "w": b["defaultPad"]["width"], "h": b["defaultPad"]["height"],
            "mask": b.get("topSolderExpansion", 0) or 0,
        })
    return pads


def extent(p: dict, w: float, h: float) -> tuple[float, float]:
    """Board-axis extent (dx, dy) in mil of a w x h rect at the pad's angle (multiples of 90)."""
    a = round(p["angle"]) % 180
    if a not in (0, 90):
        sys.exit(f"fppad: pad {p['num']} angle {p['angle']} is not a multiple of 90; refusing")
    return (w, h) if a == 0 else (h, w)


def gaps(pads: list[dict], size: dict[str, tuple[float, float]]) -> list[tuple[str, str, float, float]]:
    """Copper gap and mask dam (mil) for each pad pair that faces along one axis."""
    out = []
    for a, b in itertools.combinations(pads, 2):
        ea, eb = extent(a, *size[a["id"]]), extent(b, *size[b["id"]])
        gx = abs(a["x"] - b["x"]) - (ea[0] + eb[0]) / 2
        gy = abs(a["y"] - b["y"]) - (ea[1] + eb[1]) / 2
        if gx > 0 and gy > 0:      # diagonal neighbours: corner distance
            g = (gx * gx + gy * gy) ** 0.5
        else:
            g = max(gx, gy)
        out.append((a["num"], b["num"], g, g - a["mask"] - b["mask"]))
    return sorted(out, key=lambda t: t[2])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--ref", required=True, help="designator of the placed component, e.g. U12")
    ap.add_argument("--size", help="WxH in mm, pad frame (EasyEDA width x height)")
    ap.add_argument("--pads", default="", help="comma list of pad numbers (default: every pad)")
    ap.add_argument("--min-gap-mm", type=float, default=0.15)
    ap.add_argument("--all-users", action="store_true", help="allow a footprint shared by several parts")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--verify", action="store_true", help="only read the PCB pads of --ref")
    ap.add_argument("--base", help="footprint source whose PAD records are the reference (a .tmp/fppad backup)")
    a = ap.parse_args()

    comp = read_component(a.ref)
    fp = comp["fp"]
    print(f"{a.ref}: footprint {fp.get('name')} uuid {fp['uuid']} library {fp['libraryUuid'][:12]}...")
    for n, net, x, y, pad in comp["pins"]:
        print(f"  PCB pad {n:>3} {net or '-':<10} ({x:.3f}, {y:.3f}) {pad}")
    if a.verify:
        return
    if not a.size:
        sys.exit("fppad: --size WxH (mm) is required unless --verify")

    if fp["libraryUuid"] != comp["projectUuid"]:
        sys.exit(f"fppad: REFUSED -- footprint lives in library {fp['libraryUuid']}, not this project "
                 f"({comp['projectUuid']}). A shared library is the owner's to edit.")
    if len(comp["users"]) > 1 and not a.all_users:
        sys.exit(f"fppad: REFUSED -- footprint used by {comp['users']}; pass --all-users if every one should change")

    w_mm, h_mm = (float(v) for v in a.size.lower().split("x"))
    w, h = round(w_mm * MIL_PER_MM, 3), round(h_mm * MIL_PER_MM, 3)

    open_footprint(fp)
    pads, src = read_fp_pads()
    if a.base:      # judge geometry on the reference records, not on a possibly damaged live copy
        pads = parse_pads(pathlib.Path(a.base).read_text(encoding="utf-8"))
    sel = {s.strip() for s in a.pads.split(",") if s.strip()}
    targets = [p for p in pads if not sel or p["num"] in sel]
    if not targets:
        sys.exit("fppad: no pads matched")

    before = {p["id"]: (p["w"], p["h"]) for p in pads}
    after = {p["id"]: ((w, h) if p in targets else (p["w"], p["h"])) for p in pads}
    print(f"\nfootprint pads ({len(targets)} to change -> {w_mm:.3f} x {h_mm:.3f} mm = {w} x {h} mil):")
    for p in pads:
        eb, ea = extent(p, *before[p["id"]]), extent(p, *after[p["id"]])
        mark = "*" if p in targets else " "
        print(f" {mark}pad {p['num']:>3} centre ({p['x']:.3f}, {p['y']:.3f}) mil angle {p['angle']:g}  "
              f"board extent x*y {eb[0]/MIL_PER_MM:.3f}x{eb[1]/MIL_PER_MM:.3f} -> "
              f"{ea[0]/MIL_PER_MM:.3f}x{ea[1]/MIL_PER_MM:.3f} mm  mask exp {p['mask']/MIL_PER_MM:.3f} mm")
    worst = gaps(pads, after)[:6]
    print("\nclosest pad pairs after the change (copper gap / mask dam, mm):")
    for n1, n2, g, d in worst:
        print(f"  {n1}-{n2}: {g/MIL_PER_MM:.3f} / {d/MIL_PER_MM:.3f}")
    if worst and worst[0][2] / MIL_PER_MM < a.min_gap_mm:
        sys.exit(f"fppad: REFUSED -- copper gap {worst[0][2]/MIL_PER_MM:.3f} mm < --min-gap-mm {a.min_gap_mm}")

    if not a.apply:
        ex(f"return await eda.dmt_EditorControl.activateDocument({js_str(comp['pcbTab'])});", timeout=30)
        print("\ndry run: nothing written (--apply to write). Back on the PCB tab.")
        return

    bdir = REPO / ".tmp" / "fppad"
    bdir.mkdir(parents=True, exist_ok=True)
    bfile = bdir / f"{fp['uuid']}-{time.strftime('%Y%m%d-%H%M%S')}.src"
    bfile.write_text(src, encoding="utf-8")
    print(f"\nbackup: {bfile}")

    # Source-level edit. pcb_PrimitivePad.modify() is NOT usable here (verified 2026-10-05 on
    # V3.2.149, footprint editor): it re-serialises the whole PAD record from the getter's values,
    # so padAngle 270 (degrees) was written back as 4.7124 (radians) and topSolderExpansion
    # 1.969 mil as 0.1969. Instead every PAD line is taken from the BASE source (--base, default
    # the source just read) with only defaultPad.width/height changed on the target pads.
    base_src = pathlib.Path(a.base).read_text(encoding="utf-8") if a.base else src
    base_pads = {json.loads(l.partition("||")[0])["id"]: l for l in base_src.splitlines()
                 if l.startswith('{"type":"PAD"')}
    tid = {t["id"] for t in targets}
    out_lines = []
    for line in src.splitlines():
        if line.startswith('{"type":"PAD"'):
            head = line.partition("||")[0]
            pid = json.loads(head)["id"]
            bl = base_pads.get(pid, line)
            bhead, _, bbody = bl.partition("||")
            if pid in tid:
                body = json.loads(bbody.rstrip("|"))
                body["defaultPad"]["width"], body["defaultPad"]["height"] = w, h
                bl = bhead + "||" + json.dumps(body, ensure_ascii=False, separators=(",", ":")) + "|"
            line = bl
        out_lines.append(line)
    nl = chr(10)
    patched = nl.join(out_lines) + (nl if src.endswith(nl) else "")
    b64 = base64.b64encode(patched.encode("utf-8")).decode("ascii")
    code = f"""
const info = await eda.dmt_SelectControl.getCurrentDocumentInfo();
if (!info || info.documentType !== 4 || info.uuid !== {js_str(fp['uuid'])}) return {{err: 'wrong document ' + JSON.stringify(info)}};
const bin = atob({js_str(b64)});
const bytes = new Uint8Array(bin.length);
for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
const src = new TextDecoder('utf-8').decode(bytes);
const ok = await eda.sys_FileManager.setDocumentSource(src);
await new Promise(r => setTimeout(r, 1500));
const saved = await eda.pcb_Document.save();
return {{ok, saved}};
"""
    r = ex(code, timeout=90)
    if r.get("err"):
        sys.exit(f"fppad: {r['err']}")
    print(f"setDocumentSource: {r['ok']}  save: {r['saved']}")

    _, src2 = read_fp_pads()
    now = {json.loads(l.partition("||")[0])["id"]: json.loads(l.partition("||")[2].rstrip("|"))
           for l in src2.splitlines() if l.startswith('{"type":"PAD"')}
    problems = []
    for pid, bl in base_pads.items():
        b = json.loads(bl.partition("||")[2].rstrip("|"))
        n = now.get(pid)
        if n is None:
            problems.append(f"{pid}: missing")
            continue
        want = dict(b)
        if pid in tid:
            want["defaultPad"] = dict(b["defaultPad"], width=w, height=h)
        diff = sorted(k for k in set(want) | set(n) if want.get(k) != n.get(k))
        if diff:
            problems.append(f"pad {b['num']}: " + ", ".join(f"{k} {want.get(k)!r}->{n.get(k)!r}" for k in diff))
    bad = moved = problems
    print("footprint read-back vs base: " + ("OK, only width/height changed" if not problems
                                             else "MISMATCH" + nl + "  " + (nl + "  ").join(problems)))

    ex(f"return await eda.dmt_EditorControl.activateDocument({js_str(comp['pcbTab'])});", timeout=30)
    time.sleep(2)
    comp2 = read_component(a.ref)
    print(f"\nPCB {a.ref} after save:")
    stale = 0
    for n, net, x, y, pad in comp2["pins"]:
        dims = sorted(pad[1:3]) if isinstance(pad, list) else []
        ok = len(dims) == 2 and abs(dims[0] - min(w, h)) < 0.05 and abs(dims[1] - max(w, h)) < 0.05
        stale += 0 if ok else 1
        print(f"  pad {n:>3} {net or '-':<10} {pad}  {'new' if ok else 'OLD'}")
    if stale:
        print("\nThe PCB still shows the old pads: refresh U12 from the project library in the app "
              "(Design > Update Components from Library, or right-click the part), save, then "
              f"`python .claude/scripts/fppad.py --ref {a.ref} --verify`.")
    else:
        print("\nPCB carries the new pads. Next: save the PCB, re-pour, DRC + netconnect + fillcheck + rfcheck.")
    sys.exit(1 if bad or moved else 0)


if __name__ == "__main__":
    main()
