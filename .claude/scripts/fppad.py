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

WINDOWPANE PASTE on one pad (stratos2-comms-v2 U11, CC1101 RGP0020H stencil, 2026-10-05):

    python .claude/scripts/fppad.py --ref U11 --pads 21 --paste-windows 2x2 --window-mm 1.0 --pitch-mm 1.2 --on-board --apply

  closes the pad's own paste the way the system library's windowpane footprints do (ALL FOUR
  expansions explicit: mask 2 mil, paste -3937 mil top+bottom -- topPasteExpansion alone is ignored),
  then, with --on-board, draws the windows as Top Paste FILLs in the PCB centred on the PLACED pad
  (a symmetric window set, so the footprint->board transform cannot misplace it). Without
  --on-board it tries to keep the windows in the footprint, which EasyEDA V3.2.149 does NOT
  persist (source-added FILLs are dropped on save; pcb_PrimitiveFill.create throws in a footprint
  document) -- the script then reports NOT PERSISTED. Verify on a fresh paste Gerber either way.
  Source-write rules learned on the way: every record's ticket must equal its line index, and new
  records go inside their type's group, not at the end of the file.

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


PASTE_LAYER = 7      # Top Paste Mask layer id in an EasyEDA Pro footprint document


def push_source(fp: dict, text: str) -> dict:
    """setDocumentSource + save on the open footprint document (base64: the bridge mangles \\n)."""
    b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
    code = f"""
const info = await eda.dmt_SelectControl.getCurrentDocumentInfo();
if (!info || info.documentType !== 4 || info.uuid !== {js_str(fp['uuid'])}) return {{err: 'wrong document ' + JSON.stringify(info)}};
const bin = atob({js_str(b64)});
const bytes = new Uint8Array(bin.length);
for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
const ok = await eda.sys_FileManager.setDocumentSource(new TextDecoder('utf-8').decode(bytes));
await new Promise(r => setTimeout(r, 1500));
const saved = await eda.pcb_Document.save();
return {{ok, saved}};
"""
    r = ex(code, timeout=90)
    if r.get("err"):
        sys.exit(f"fppad: {r['err']}")
    return r


def reopen_pcb(pcb_tab: str, fp_uuid: str) -> None:
    """The open PCB keeps a footprint it has already loaded; closing and reopening its tab reloads it."""
    proj = pcb_tab.split("@", 1)[1]
    ex(f"return await eda.dmt_EditorControl.closeDocument({js_str(fp_uuid + '@' + proj)});", timeout=30)
    ex(f"return await eda.dmt_EditorControl.closeDocument({js_str(pcb_tab)});", timeout=30)
    time.sleep(2)
    ex(f"return await eda.dmt_EditorControl.openDocument({js_str(pcb_tab.split('@', 1)[0])});", timeout=60)
    time.sleep(5)


def _rec(line: str) -> tuple[dict, dict]:
    head, _, body = line.partition("||")
    return json.loads(head), json.loads(body.rstrip("|"))


def board_windows(a, comp: dict, fp: dict, p: dict, wins: list, problems: list) -> None:
    """Footprint FILLs on the paste layer do not persist (setDocumentSource-added ones are dropped on
    save, pcb_PrimitiveFill.create throws in a footprint document; 2026-10-05). So the windows are
    drawn in the PCB, relative to the PLACED pad's centre, which the footprint-to-board transform
    cannot get wrong for a window set symmetric about that centre (checked here)."""
    cx, cy = p["x"], p["y"]
    rel = [((x0 + x1) / 2 - cx, (y0 + y1) / 2 - cy, x1 - x0, y1 - y0) for x0, y0, x1, y1 in wins]
    sym = all(any(abs(dx + ex_) < 1e-3 and abs(dy + ey) < 1e-3 for ex_, ey, _, _ in rel) for dx, dy, _, _ in rel)
    if not sym:
        sys.exit("fppad: --on-board needs a window set symmetric about the pad centre (rotation-proof)")
    proj = comp["pcbTab"].split("@", 1)[1]
    ex(f"return await eda.dmt_EditorControl.closeDocument({js_str(fp['uuid'] + '@' + proj)});", timeout=30)
    reopen_pcb(comp["pcbTab"], fp["uuid"])
    comp2 = read_component(a.ref)
    pin = [q for q in comp2["pins"] if q[0] == p["num"]]
    if len(pin) != 1:
        sys.exit(f"fppad: pad {p['num']} not found on the placed part")
    bx, by = pin[0][2], pin[0][3]
    hw = max(abs(dx) + w / 2 for dx, dy, w, h in rel)
    hh = max(abs(dy) + h / 2 for dx, dy, w, h in rel)
    polys = json.dumps([[bx + dx - w / 2, by + dy + h / 2, "L", bx + dx + w / 2, by + dy + h / 2,
                         bx + dx + w / 2, by + dy - h / 2, bx + dx - w / 2, by + dy - h / 2,
                         bx + dx - w / 2, by + dy + h / 2] for dx, dy, w, h in rel])
    r = ex(f"""
const info = await eda.dmt_SelectControl.getCurrentDocumentInfo();
if (!info || info.documentType !== 3) return {{err: 'not on the PCB'}};
const L = {PASTE_LAYER};
const nums = (o, acc) => {{ if (typeof o === 'number') acc.push(o); else if (Array.isArray(o)) o.forEach(v => nums(v, acc)); else if (o && typeof o === 'object') Object.values(o).forEach(v => nums(v, acc)); return acc; }};
const inBox = f => {{ try {{ const n = nums(f.complexPolygon || f.polygon || [], []);
  const xs = n.filter((_, i) => i % 2 === 0), ys = n.filter((_, i) => i % 2 === 1);
  return xs.length > 0 && xs.every(x => Math.abs(x - {bx}) <= {hw} + 1) && ys.every(y => Math.abs(y - {by}) <= {hh} + 1); }} catch (e) {{ return false; }} }};
const old = (await eda.pcb_PrimitiveFill.getAll(L)).filter(inBox).map(f => f.primitiveId);
if (old.length) await eda.pcb_PrimitiveFill.delete(old);
const made = [];
for (const src of {polys}) {{
  const poly = eda.pcb_MathPolygon.createComplexPolygon(src);
  const f = poly ? await eda.pcb_PrimitiveFill.create(L, poly, '') : null;
  made.push(f ? f.primitiveId : null);
}}
const saved = await eda.pcb_Document.save();
const now = (await eda.pcb_PrimitiveFill.getAll(L)).filter(inBox).length;
return {{removed: old.length, made, saved, now}};
""", timeout=120)
    if r.get("err"):
        sys.exit(f"fppad: {r['err']}")
    print(f"board: pad {p['num']} of {a.ref} at ({bx:.3f}, {by:.3f}) mil; removed {r['removed']} old window(s), "
          f"created {r['made']}, PCB saved {r['saved']}; Top Paste fills over the pad now: {r['now']}")
    if r["now"] != len(wins) or None in r["made"]:
        problems.append(f"board windows: {r['now']} present, expected {len(wins)}")
    print("board windows: " + ("OK" if not problems else "PROBLEM: " + "; ".join(problems)))
    print("Verify on a fresh Gerber: the pad's own GTP flash gone, the windows present.")
    sys.exit(1 if problems else 0)


def paste_windows(a, comp: dict, fp: dict) -> None:
    """Windowpane paste on ONE pad: the pad's own paste opening is closed (topPasteExpansion = -half
    the pad's smaller side) and NXxNY square/rect FILLs are drawn on the Top Paste layer inside it.

    The vendor's stencil drawing is the source of the numbers (CC1101 RGP0020H: 2x2 windows of
    1.0 mm at 1.2 mm pitch, 69 % coverage). Re-running replaces windows an earlier run drew."""
    sel = [s.strip() for s in a.pads.split(",") if s.strip()]
    if len(sel) != 1:
        sys.exit("fppad: --paste-windows needs exactly one pad (--pads N)")
    nx, ny = (int(v) for v in a.paste_windows.lower().split("x"))
    ww_mm, wh_mm = (float(v) for v in (a.window_mm.lower().split("x") * 2)[:2])
    ww, wh, pitch = ww_mm * MIL_PER_MM, wh_mm * MIL_PER_MM, a.pitch_mm * MIL_PER_MM

    open_footprint(fp)
    pads, src = read_fp_pads()
    tgt = [p for p in pads if p["num"] == sel[0]]
    if len(tgt) != 1:
        sys.exit(f"fppad: pad {sel[0]} not found once in the footprint")
    p = tgt[0]
    pw, ph = extent(p, p["w"], p["h"])
    cx, cy = p["x"], p["y"]
    wins = []
    for i in range(nx):
        for j in range(ny):
            x = cx + (i - (nx - 1) / 2) * pitch
            y = cy + (j - (ny - 1) / 2) * pitch
            wins.append((round(x - ww / 2, 3), round(y - wh / 2, 3), round(x + ww / 2, 3), round(y + wh / 2, 3)))
    inside = all(x0 >= cx - pw / 2 - 1e-6 and x1 <= cx + pw / 2 + 1e-6 and y0 >= cy - ph / 2 - 1e-6
                 and y1 <= cy + ph / 2 + 1e-6 for x0, y0, x1, y1 in wins)
    gap = (pitch - ww) / MIL_PER_MM
    cover = nx * ny * ww * wh / (pw * ph)
    print(f"\npad {p['num']}: {pw/MIL_PER_MM:.3f} x {ph/MIL_PER_MM:.3f} mm at ({cx:.3f}, {cy:.3f}) mil")
    print(f"windows {nx}x{ny} of {ww_mm:.3f} x {wh_mm:.3f} mm, pitch {a.pitch_mm:.3f} mm, gap {gap:.3f} mm, "
          f"edge margin {(pw - (nx - 1) * pitch - ww) / 2 / MIL_PER_MM:.3f} mm")
    print(f"paste coverage {cover*100:.1f} % of the pad (was 100 %); every window inside the pad: {inside}")
    if not inside:
        sys.exit("fppad: REFUSED -- a window falls outside the pad")
    if not a.apply:
        ex(f"return await eda.dmt_EditorControl.activateDocument({js_str(comp['pcbTab'])});", timeout=30)
        print("\ndry run: nothing written (--apply to write). Back on the PCB tab.")
        return

    bdir = REPO / ".tmp" / "fppad"
    bdir.mkdir(parents=True, exist_ok=True)
    bfile = bdir / f"{fp['uuid']}-{time.strftime('%Y%m%d-%H%M%S')}.src"
    bfile.write_text(src, encoding="utf-8")
    print(f"\nbackup: {bfile}")

    lines = src.splitlines()
    tickets = [_rec(l)[0].get("ticket", 0) for l in lines if l.startswith("{")]
    t = max(tickets) + 1
    # Closing a pad's own paste: copy what the working windowpane footprints in the system library do
    # (CC1190 VQFN-16 EP): ALL FOUR expansions explicit -- mask 2 mil, paste -3937 mil (100 mm), top
    # and bottom. Setting topPasteExpansion alone while the others stay null ("follow the rule") is
    # silently ignored by setDocumentSource (2026-10-05, tried at -0.5 mm and -1.2 mm).
    exp = -3937.0 if a.pad_paste_exp_mm is None else round(a.pad_paste_exp_mm * MIL_PER_MM, 3)
    want_pad = {"topPasteExpansion": exp, "bottomPasteExpansion": exp}

    def in_pad_paste_fill(line: str) -> bool:
        if not line.startswith('{"type":"FILL"'):
            return False
        _, b = _rec(line)
        if b.get("layerId") != PASTE_LAYER:
            return False
        xs = [v for v in b["path"][0] if isinstance(v, (int, float))]
        pts = list(zip(xs[0::2], xs[1::2]))
        return all(abs(x - cx) <= pw / 2 + 0.01 and abs(y - cy) <= ph / 2 + 0.01 for x, y in pts)

    out, removed, last_fill = [], 0, None
    for line in lines:
        if in_pad_paste_fill(line):
            removed += 1
            continue
        if line.startswith('{"type":"PAD"') and _rec(line)[0]["id"] == p["id"]:
            h, b = _rec(line)
            b.update(want_pad)
            for k in ("topSolderExpansion", "bottomSolderExpansion"):
                if b.get(k) is None:
                    b[k] = a.pad_mask_exp_mil
                    want_pad[k] = a.pad_mask_exp_mil
            line = json.dumps(h, separators=(",", ":")) + "||" + json.dumps(b, ensure_ascii=False, separators=(",", ":")) + "|"
        out.append(line)
        if line.startswith('{"type":"FILL"'):
            last_fill = len(out)
    new = []
    for k, (x0, y0, x1, y1) in enumerate(wins):
        h = {"type": "FILL", "ticket": t + k, "id": f"e{t + k}"}
        b = {"groupId": 0, "netName": "", "layerId": PASTE_LAYER, "width": 0.2, "fillStyle": "SOLID",
             "path": [[x0, y1, "L", x1, y1, x1, y0, x0, y0, x0, y1]], "locked": False, "zIndex": t + k,
             "isBridgingCopper": False, "networkList": [], "refs": None}
        new.append(json.dumps(h, separators=(",", ":")) + "||" + json.dumps(b, separators=(",", ":")) + "|")
    # Records are grouped by type: new FILLs go right after the last FILL (appended at the end of
    # the file they were silently dropped although setDocumentSource returned true), and every
    # ticket is then renumbered to its line index (with stale tickets it returned false), 2026-10-05.
    # ...and NOT through the source at all: FILLs written by setDocumentSource show in the editor's
    # source but are dropped on save (persisted pad changes, zero persisted windows, 2026-10-05).
    # The source write below only changes the pad and removes earlier windows; the windows are
    # created through the app's own model (pcb_PrimitiveFill.create) after it.
    # Every record's ticket is its line index (DOCHEAD = line 0, no ticket); a source whose tickets
    # do not match is rejected (setDocumentSource -> false). Renumber after any add/remove.
    for idx in range(1, len(out)):
        if out[idx].startswith("{"):
            hh, _, bb = out[idx].partition("||")
            hd = json.loads(hh)
            if "ticket" in hd and hd["ticket"] != idx:
                hd["ticket"] = idx
                out[idx] = json.dumps(hd, separators=(",", ":")) + "||" + bb
    nl = chr(10)
    r = push_source(fp, nl.join(out) + (nl if src.endswith(nl) else ""))
    print(f"setDocumentSource: {r['ok']}  save: {r['saved']}  (removed {removed} earlier window(s))")
    polys = json.dumps([[x0, y1, "L", x1, y1, x1, y0, x0, y0, x0, y1] for x0, y0, x1, y1 in wins])
    if a.on_board:
        return board_windows(a, comp, fp, p, wins, [] if r["ok"] is True else ["footprint setDocumentSource returned " + repr(r["ok"])])
    rc = ex(f"""
const info = await eda.dmt_SelectControl.getCurrentDocumentInfo();
if (!info || info.documentType !== 4 || info.uuid !== {js_str(fp['uuid'])}) return {{err: 'wrong document ' + JSON.stringify(info)}};
const made = [];
for (const src of {polys}) {{
  const L = (typeof EPCB_LayerId !== 'undefined' && EPCB_LayerId.TOP_PASTE_MASK) || (eda.EPCB_LayerId && eda.EPCB_LayerId.TOP_PASTE_MASK) || {PASTE_LAYER};
  // the call forms, in order; the first one the app accepts is used (and reported)
  const forms = [
    ['polygon,2', () => eda.pcb_PrimitiveFill.create(L, eda.pcb_MathPolygon.createPolygon(src))],
    ['complex,2', () => eda.pcb_PrimitiveFill.create(L, eda.pcb_MathPolygon.createComplexPolygon(src))],
    ['polygon,net', () => eda.pcb_PrimitiveFill.create(L, eda.pcb_MathPolygon.createPolygon(src), undefined)],
  ];
  let f = null, used = null, errs = [];
  for (const [name, fn] of forms) {{
    try {{ f = await fn(); if (f) {{ used = name; break; }} errs.push(name + ': undefined'); }}
    catch (e) {{ errs.push(name + ': ' + String(e).slice(0, 60)); }}
  }}
  made.push(f ? [f.primitiveId, used] : ['FAILED', errs]);
}}
await new Promise(r => setTimeout(r, 1000));
const saved = await eda.pcb_Document.save();
return {{made, saved}};
""", timeout=90)
    if rc.get("err"):
        sys.exit(f"fppad: {rc['err']}")
    print(f"windows created through the model: {rc['made']}  save: {rc['saved']}")
    if r["ok"] is not True:
        problems_pre = ["setDocumentSource returned " + repr(r["ok"]) + ": the app rejected the source"]
    else:
        problems_pre = []

    time.sleep(3)
    _, src2 = read_fp_pads()
    pl = [l for l in src2.splitlines() if l.startswith('{"type":"PAD"') and _rec(l)[0]["id"] == p["id"]]
    print(f"read-back: pad {p['num']} topPasteExpansion={_rec(pl[0])[1].get('topPasteExpansion') if pl else None}, "
          f"layer-{PASTE_LAYER} fills inside the pad={sum(1 for l in src2.splitlines() if in_pad_paste_fill(l))}")
    def body_set(s):
        return {l for l in s.splitlines() if l.startswith("{") and not l.startswith('{"type":"DOCHEAD"')}
    gone, came = body_set(src) - body_set(src2), body_set(src2) - body_set(src)
    problems = []
    for l in gone:
        if in_pad_paste_fill(l):
            continue
        if l.startswith('{"type":"PAD"') and _rec(l)[0]["id"] == p["id"]:
            continue
        if l.startswith(('{"type":"ATTR"', '{"type":"RULE_SELECTOR"')):
            continue      # the app re-tickets by line order and normalises rule selectors
        problems.append("lost: " + l[:120])
    pad_now = [l for l in src2.splitlines() if l.startswith('{"type":"PAD"') and _rec(l)[0]["id"] == p["id"]]
    if pad_now:
        b_old = _rec([l for l in lines if l.startswith('{"type":"PAD"') and _rec(l)[0]["id"] == p["id"]][0])[1]
        b_new = _rec(pad_now[0])[1]
        diff = sorted(k for k in set(b_old) | set(b_new) if b_old.get(k) != b_new.get(k))
        if sorted(diff) != sorted(want_pad) or any(b_new.get(k) != v for k, v in want_pad.items()):
            problems.append(f"pad {p['num']} fields changed: {diff}, wanted {want_pad}, got "
                            f"{ {k: b_new.get(k) for k in want_pad} }")
    else:
        problems.append(f"pad {p['num']} missing")
    fills = [l for l in src2.splitlines() if in_pad_paste_fill(l)]   # what is THERE, not what changed
    others = [l for l in came if not in_pad_paste_fill(l) and not (l.startswith('{"type":"PAD"') and _rec(l)[0]["id"] == p["id"])
              and not l.startswith(('{"type":"ATTR"', '{"type":"RULE_SELECTOR"'))]
    if len(fills) != len(wins):
        problems.append(f"{len(fills)} paste windows read back, expected {len(wins)}")
    problems += ["unexpected: " + l[:120] for l in others]
    problems = problems_pre + problems
    print("footprint read-back: " + ("OK -- pad paste closed, " + f"{len(fills)} windows on layer {PASTE_LAYER}, nothing else changed"
                                     if not problems else "MISMATCH" + nl + "  " + (nl + "  ").join(problems)))
    # A second save once the read-back shows the new records: the first save can run before the app
    # has taken the new FILLs into its model, and closing the tab then discards them (2026-10-05:
    # the pad change persisted, the four windows did not).
    print(f"second save: {ex('return await eda.pcb_Document.save();', timeout=60)}")
    time.sleep(2)
    proj = comp["pcbTab"].split("@", 1)[1]
    ex(f"return await eda.dmt_EditorControl.closeDocument({js_str(fp['uuid'] + '@' + proj)});", timeout=30)
    time.sleep(2)
    open_footprint(fp)
    _, src3 = read_fp_pads()
    persisted = sum(1 for l in src3.splitlines() if in_pad_paste_fill(l))
    pl3 = [l for l in src3.splitlines() if l.startswith('{"type":"PAD"') and _rec(l)[0]["id"] == p["id"]]
    pad3 = {k: _rec(pl3[0])[1].get(k) for k in want_pad} if pl3 else None
    print(f"after close + reopen from the library: {persisted} window(s), pad {p['num']} {pad3}")
    if persisted != len(wins) or pad3 != want_pad:
        problems.append("NOT PERSISTED in the library copy")
    if a.no_reopen:
        sys.exit(1 if problems else 0)
    reopen_pcb(comp["pcbTab"], fp["uuid"])
    print("PCB tab reopened so it reloads the footprint. Verify the stencil on a fresh Gerber (GTP).")
    sys.exit(1 if problems else 0)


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
    ap.add_argument("--paste-windows", help="NXxNY windowpane paste on ONE pad (--pads N), e.g. 2x2")
    ap.add_argument("--window-mm", default="1.0", help="paste window W or WxH in mm (with --paste-windows)")
    ap.add_argument("--pitch-mm", type=float, default=1.2, help="window centre-to-centre pitch in mm")
    ap.add_argument("--pad-paste-exp-mm", type=float, default=None, help="paste expansion for the pad itself (default: -half its smaller side = closed)")
    ap.add_argument("--pad-mask-exp-mil", type=float, default=2.0,
                    help="mask expansion written when the pad's is null (rule-following); 2 mil = the board's 0.051 mm")
    ap.add_argument("--on-board", action="store_true",
                    help="draw the paste windows as Top Paste FILLs in the PCB over the placed pad (the footprint keeps only the closed pad paste)")
    ap.add_argument("--no-reopen", action="store_true", help="do not close/reopen the PCB tab afterwards")
    a = ap.parse_args()

    comp = read_component(a.ref)
    fp = comp["fp"]
    print(f"{a.ref}: footprint {fp.get('name')} uuid {fp['uuid']} library {fp['libraryUuid'][:12]}...")
    for n, net, x, y, pad in comp["pins"]:
        print(f"  PCB pad {n:>3} {net or '-':<10} ({x:.3f}, {y:.3f}) {pad}")
    if a.verify:
        return
    if not a.size and not a.paste_windows:
        sys.exit("fppad: --size WxH (mm) or --paste-windows NXxNY is required unless --verify")

    if fp["libraryUuid"] != comp["projectUuid"]:
        sys.exit(f"fppad: REFUSED -- footprint lives in library {fp['libraryUuid']}, not this project "
                 f"({comp['projectUuid']}). A shared library is the owner's to edit.")
    if len(comp["users"]) > 1 and not a.all_users:
        sys.exit(f"fppad: REFUSED -- footprint used by {comp['users']}; pass --all-users if every one should change")

    if a.paste_windows:
        return paste_windows(a, comp, fp)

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
