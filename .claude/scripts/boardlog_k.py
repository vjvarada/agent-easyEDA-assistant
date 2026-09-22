#!/usr/bin/env python3
"""boardlog_k.py -- what each tool actually DID to the board, recorded at the moment it wrote.

    python boardlog_k.py --board <b>                 # the recent writes: when, by what, what changed
    python boardlog_k.py --board <b> --show 3        # one entry in full (every moved part, every net)
    python boardlog_k.py --board <b> --render 3      # before/after PNGs of that write -> .tmp/boardlog/
    python boardlog_k.py --board <b> --since 3       # everything from entry 3 to now, as one diff
    python boardlog_k.py --prune                     # drop all but the newest KEEP entries per board

Every write through `kicaddoc.save()` of a file under `boards/` journals its PRE-image (gzipped)
plus who wrote it, so the diff is available afterwards without anyone having planned for it. The
journal is in `.tmp/` -- deletable, never committed -- and is a ring of the newest KEEP writes.

Why it exists: the failures this fork actually ships are SILENT and VISUAL. A 3D body 2 mm off its
pads, a logo mirrored, a part moved by a solver that reported success -- DRC, parity and the offline
gates pass through all of them, because each is a change no gate is looking at. A structural diff of
every write is the one check that sees a change it was never told about, and `--render` puts the two
states side by side so the answer is a picture rather than a number (E11.11-E11.13 are three bugs
that a number said was fine).

The diff is SEMANTIC, not textual: footprints matched by Reference (moved / rotated / flipped /
added / removed / 3D offset changed), copper counted per class and per layer, free graphics by layer
bbox, zones by fill. kicaddoc round-trips losslessly, so a reformat shows as no change at all.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import kicaddoc as kd  # noqa: E402

JOURNAL = ROOT / ".tmp" / "boardlog"
KEEP = 24                      # writes kept per board; a full board is ~300 KB gzipped
MOVE_MM = 0.001                # below this a "move" is float noise, not a move

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


# ---------------------------------------------------------------- recording
def board_of(path: Path) -> str | None:
    """The board name a file belongs to, or None if it is not board content.

    Only files under `boards/` are journalled: the film writes hundreds of frames to `.tmp/` and a
    lab copy is a scratch board, neither of which is a change to a design."""
    try:
        rel = path.resolve().relative_to(ROOT)
    except ValueError:
        return None
    parts = rel.parts
    if len(parts) < 2 or parts[0] != "boards":
        return None
    if path.suffix not in (".kicad_pcb", ".kicad_sch"):
        return None
    return parts[1]


def _who() -> str:
    argv = sys.argv or []
    tool = Path(argv[0]).name if argv else "?"
    args = " ".join(str(q) for q in argv[1:12])
    return (tool + (" " + args if args else "")).strip()[:300]


def record(path: Path, new_text: str) -> None:
    """Journal one write. Never raises: a broken journal must not break a board write."""
    try:
        board = board_of(path)
        if board is None:
            return
        old = path.read_bytes() if path.exists() else b""
        new = new_text.encode("utf-8")
        if old == new:
            return
        d = JOURNAL / board
        d.mkdir(parents=True, exist_ok=True)
        seq = 1 + max([int(q.stem.split("-")[0]) for q in d.glob("*-meta.json")] or [0])
        (d / f"{seq:05d}-pre.gz").write_bytes(gzip.compress(old, 6))
        (d / f"{seq:05d}-meta.json").write_text(json.dumps({
            "seq": seq, "ts": time.time(), "file": path.name, "tool": _who(),
            "pre_sha": hashlib.sha256(old).hexdigest()[:16],
            "post_sha": hashlib.sha256(new).hexdigest()[:16],
            "pre_bytes": len(old), "post_bytes": len(new),
        }, indent=1), encoding="utf-8")
        _prune(d)
    except Exception:
        pass


def _prune(d: Path, keep: int = KEEP) -> None:
    metas = sorted(d.glob("*-meta.json"))
    for m in metas[:-keep] if len(metas) > keep else []:
        m.unlink(missing_ok=True)
        (m.parent / (m.name.split("-")[0] + "-pre.gz")).unlink(missing_ok=True)


def entries(board: str) -> list[dict]:
    d = JOURNAL / board
    out = []
    for m in sorted(d.glob("*-meta.json")):
        try:
            out.append(json.loads(m.read_text(encoding="utf-8")))
        except Exception:
            pass
    return out


def pre_text(board: str, seq: int) -> str | None:
    p = JOURNAL / board / f"{seq:05d}-pre.gz"
    if not p.exists():
        return None
    return gzip.decompress(p.read_bytes()).decode("utf-8", errors="replace")


# ---------------------------------------------------------------- the model a diff compares
def _lay(n) -> str:
    g = kd.first(n, "layer")
    return str(kd.atoms(g)[0]) if g is not None else ""


def _text_pose(fp) -> dict:
    """Where each of a footprint's own texts sits, and whether it is hidden.

    Without this the journal misses a whole class of work: silkname_k repositions every designator
    and nothing else, and a diff that only watched footprint poses called that "no semantic change"
    -- a journal that lies by omission is worse than none, because silence reads as proof."""
    out = {}
    for pr in kd.all_(fp, "property"):
        a = kd.atoms(pr)
        if not a:
            continue
        at = kd.first(pr, "at")
        if at is None:
            continue
        v = kd.atoms(at)
        out[str(a[0])] = (round(float(v[0]), 3), round(float(v[1]), 3),
                          round(float(v[2]), 1) if len(v) > 2 else 0.0,
                          kd.first(pr, "hide") is not None)
    return out


def _model_offset(fp) -> list | None:
    m = kd.first(fp, "model")
    if m is None:
        return None
    o = kd.first(m, "offset")
    if o is None:
        return None
    try:
        return [round(float(v), 4) for v in kd.atoms(kd.first(o, "xyz"))]
    except Exception:
        return None


EMPTY = {"fps": {}, "counts": {}, "gfx": {}, "zones": [], "seg_by_layer": {}}


def summarise(text: str) -> dict:
    """Everything a diff needs, in one parse. An empty pre-image means the write CREATED the file."""
    if not text.strip():
        return dict(EMPTY, fps={}, counts={}, gfx={}, zones=[], seg_by_layer={}, nets={})
    root = kd.parse(text)
    root = root[0] if isinstance(root, list) and root and isinstance(root[0], list) else root
    fps, counts, gfx, zones = {}, {}, {}, []
    seg_by_layer: dict[str, int] = {}
    # NET NAMES. A rename is invisible to every other field here -- same parts, same poses, same
    # copper -- so a run that re-spelled 562 net references on n600 was journalled as "no semantic
    # change". A journal that misses the one thing a tool did is worse than no journal, because it
    # reads as reassurance. Counted per name so a SPLIT (some references renamed, some not) shows
    # up as one name losing references while its twin gains them.
    nets: dict[str, int] = {}
    for node in kd.walk(root, "net"):
        ref = kd._net_ref(node)
        if ref and ref[1]:
            nets[ref[1]] = nets.get(ref[1], 0) + 1
    for n in root:
        if not isinstance(n, list):
            continue
        t = kd.tag(n)
        counts[t] = counts.get(t, 0) + 1
        if t == "footprint":
            ref = kd.prop(n, "Reference") or "?"
            x, y, rot = kd.at(n)
            fps.setdefault(ref, []).append({"lib": str(kd.atoms(n)[0]), "x": round(x, 4), "y": round(y, 4),
                                            "rot": rot or 0, "layer": _lay(n), "model": _model_offset(n),
                                            "text": _text_pose(n)})
        elif t == "segment":
            seg_by_layer[_lay(n)] = seg_by_layer.get(_lay(n), 0) + 1
        elif t in ("gr_poly", "gr_text", "gr_line", "gr_rect", "gr_circle", "gr_arc", "gr_curve", "gr_text_box"):
            xs, ys = [], []
            pts = kd.first(n, "pts")
            if pts is not None:
                for xy in kd.all_(pts, "xy"):
                    v = kd.atoms(xy); xs.append(float(v[0])); ys.append(float(v[1]))
            for k in ("at", "start", "end", "center", "mid"):
                g = kd.first(n, k)
                if g is not None:
                    v = kd.atoms(g); xs.append(float(v[0])); ys.append(float(v[1]))
            if xs:
                b = gfx.setdefault(_lay(n), [1e9, 1e9, -1e9, -1e9, 0])
                b[0] = min(b[0], min(xs)); b[1] = min(b[1], min(ys))
                b[2] = max(b[2], max(xs)); b[3] = max(b[3], max(ys)); b[4] += 1
        elif t == "zone":
            npts = sum(len(kd.all_(p, "xy")) for p in kd.walk(n, "filled_polygon"))
            ref = kd._net_ref(kd.first(n, "net"))
            zones.append({"net": (ref[1] if ref else ""), "layers": sorted({_lay(q) for q in kd.walk(n, "layer")}),
                          "fill_pts": npts})
    return {"fps": fps, "counts": counts, "gfx": gfx, "zones": zones, "seg_by_layer": seg_by_layer,
            "nets": nets}


def diff(a: dict, b: dict) -> dict:
    """What changed from a to b, in the terms a board designer uses."""
    out: dict = {"moved": [], "added": [], "removed": [], "reseated": [], "model": [], "counts": {},
                 "gfx": [], "zones": [], "text": [], "nets": [], "created": not (a["fps"] or a["counts"])}
    na, nb = a.get("nets") or {}, b.get("nets") or {}
    gone = {k: v for k, v in na.items() if k not in nb}
    came = {k: v for k, v in nb.items() if k not in na}
    for k in sorted(gone):
        # a rename shows as one name leaving and its twin arriving with the same weight
        twin = next((q for q in came if q.lstrip("/") == k.lstrip("/") and came[q] == gone[k]), None)
        out["nets"].append(f"{k} -> {twin} ({gone[k]} refs)" if twin
                           else f"{k} gone ({gone[k]} refs)")
    for k in sorted(came):
        if not any(k in q for q in out["nets"]):
            out["nets"].append(f"{k} new ({came[k]} refs)")
    moved_refs = [k for k in sorted(set(na) & set(nb)) if na[k] != nb[k]]
    for k in moved_refs[:6]:
        out["nets"].append(f"{k}: {na[k]} -> {nb[k]} refs")
    for ref in sorted(set(a["fps"]) | set(b["fps"])):
        fa, fb = a["fps"].get(ref), b["fps"].get(ref)
        if fa and not fb:
            out["removed"].append(ref)
            continue
        if fb and not fa:
            out["added"].append(ref)
            continue
        for ia, ib in zip(fa, fb):
            d = math.dist((ia["x"], ia["y"]), (ib["x"], ib["y"]))
            drot = ((ib["rot"] - ia["rot"] + 180) % 360) - 180
            if d > MOVE_MM or abs(drot) > 0.01 or ia["layer"] != ib["layer"]:
                out["moved"].append({"ref": ref, "mm": round(d, 3), "rot": round(drot, 2),
                                     "from": [ia["x"], ia["y"]], "to": [ib["x"], ib["y"]],
                                     "layer": None if ia["layer"] == ib["layer"] else f"{ia['layer']}->{ib['layer']}"})
            if ia.get("text") != ib.get("text"):
                for k in sorted(set(ia.get("text", {})) | set(ib.get("text", {}))):
                    va, vb = ia.get("text", {}).get(k), ib.get("text", {}).get(k)
                    if va != vb:
                        out["text"].append({"ref": ref, "field": k, "from": va, "to": vb})
            if ia["model"] != ib["model"]:
                out["model"].append({"ref": ref, "lib": ib["lib"], "from": ia["model"], "to": ib["model"]})
    for k in sorted(set(a["counts"]) | set(b["counts"])):
        va, vb = a["counts"].get(k, 0), b["counts"].get(k, 0)
        if va != vb:
            out["counts"][k] = [va, vb]
    for k in sorted(set(a["seg_by_layer"]) | set(b["seg_by_layer"])):
        va, vb = a["seg_by_layer"].get(k, 0), b["seg_by_layer"].get(k, 0)
        if va != vb:
            out["counts"].setdefault("segment@" + k, [va, vb])
    for k in sorted(set(a["gfx"]) | set(b["gfx"])):
        ga, gb = a["gfx"].get(k), b["gfx"].get(k)
        if ga == gb:
            continue
        if ga and gb:
            moved = max(abs(x - y) for x, y in zip(ga[:4], gb[:4]))
            out["gfx"].append({"layer": k, "n": [ga[4], gb[4]], "moved_mm": round(moved, 3),
                               "bbox_to": [round(q, 2) for q in gb[:4]]})
        else:
            out["gfx"].append({"layer": k, "n": [ga[4] if ga else 0, gb[4] if gb else 0], "moved_mm": None,
                               "bbox_to": [round(q, 2) for q in gb[:4]] if gb else None})
    za = {(z["net"], tuple(z["layers"])): z["fill_pts"] for z in a["zones"]}
    zb = {(z["net"], tuple(z["layers"])): z["fill_pts"] for z in b["zones"]}
    for k in sorted(set(za) | set(zb), key=str):
        if za.get(k) != zb.get(k):
            out["zones"].append({"net": k[0], "layers": list(k[1]), "fill_pts": [za.get(k), zb.get(k)]})
    return out


def is_empty(d: dict) -> bool:
    return (not d.get("created")
            and not any(d[k] for k in ("moved", "added", "removed", "model", "gfx", "zones", "text"))
            and not d["counts"])


def describe(d: dict, wide: bool = False) -> list[str]:
    out = []
    if d.get("created"):
        # a sheet has symbols and wires where a board has footprints and segments: report whatever
        # the file actually holds rather than a board-shaped list of zeroes
        parts = [(k, v[1]) for k, v in sorted(d["counts"].items())
                 if v[1] and "@" not in k and k not in ("version", "generator", "generator_version",
                                                        "paper", "layers", "setup", "general", "embedded_fonts")]
        out.append("  created: " + (", ".join("%d %s" % (n, k) for k, n in parts[:8]) if parts else "empty document"))
        return out
    if d.get("nets"):
        out.append("  nets: " + "; ".join(d["nets"][:6])
                   + ("" if len(d["nets"]) <= 6 else " (+%d more)" % (len(d["nets"]) - 6)))
    if d["added"]:
        out.append("  + %d part(s): %s" % (len(d["added"]), ", ".join(d["added"][:14])))
    if d["removed"]:
        out.append("  - %d part(s): %s" % (len(d["removed"]), ", ".join(d["removed"][:14])))
    if d["moved"]:
        big = sorted(d["moved"], key=lambda q: -q["mm"])
        out.append("  ~ %d part(s) moved, largest %.3f mm (%s)" % (len(big), big[0]["mm"], big[0]["ref"]))
        for m in (big if wide else big[:6]):
            out.append("      %-8s %7.3f mm  rot %+6.1f  (%.3f, %.3f) -> (%.3f, %.3f)%s"
                       % (m["ref"], m["mm"], m["rot"], m["from"][0], m["from"][1], m["to"][0], m["to"][1],
                          "  " + m["layer"] if m["layer"] else ""))
        if not wide and len(big) > 6:
            out.append("      ... %d more (--show for all)" % (len(big) - 6))
    if d["model"]:
        # one footprint's offset changes every instance of it; say that once, not 24 times
        by = {}
        for m in d["model"]:
            by.setdefault((m["lib"], str(m["from"]), str(m["to"])), []).append(m["ref"])
        for (lib, fr, to), refs in sorted(by.items()):
            who = refs[0] if len(refs) == 1 else "%d parts (%s%s)" % (
                len(refs), ", ".join(sorted(refs)[:4]), ", ..." if len(refs) > 4 else "")
            out.append("  3D %-34s %s -> %s   on %s" % (lib.split(":")[-1][:34], fr, to, who))
    if d["counts"]:
        out.append("  counts: " + ", ".join("%s %d->%d" % (k, v[0], v[1]) for k, v in sorted(d["counts"].items())))
    for g in d["gfx"]:
        if g["moved_mm"] is None:
            out.append("  graphics %-9s %d -> %d item(s)" % (g["layer"], g["n"][0], g["n"][1]))
        else:
            out.append("  graphics %-9s %d -> %d item(s), bbox moved %.2f mm -> %s"
                       % (g["layer"], g["n"][0], g["n"][1], g["moved_mm"], g["bbox_to"]))
    for z in d["zones"]:
        out.append("  zone %-14s %-22s fill pts %s -> %s" % (z["net"], ",".join(z["layers"]), z["fill_pts"][0], z["fill_pts"][1]))
    if d["text"]:
        moved = [t for t in d["text"] if t["from"] and t["to"] and t["from"][:3] != t["to"][:3]]
        hid = [t for t in d["text"] if t["from"] and t["to"] and t["from"][3] != t["to"][3]]
        bits = []
        if moved:
            far = max(moved, key=lambda t: abs(t["to"][0] - t["from"][0]) + abs(t["to"][1] - t["from"][1]))
            bits.append("%d text(s) repositioned, e.g. %s.%s %s -> %s"
                        % (len(moved), far["ref"], far["field"], far["from"][:2], far["to"][:2]))
        if hid:
            bits.append("%d shown/hidden" % len(hid))
        out.append("  silk: " + "; ".join(bits or ["%d field(s) changed" % len(d["text"])]))
    return out


# ---------------------------------------------------------------- the picture
def changed_bbox(d: dict, pad: float = 4.0) -> tuple | None:
    xs, ys = [], []
    for m in d["moved"]:
        xs += [m["from"][0], m["to"][0]]; ys += [m["from"][1], m["to"][1]]
    for g in d["gfx"]:
        if g["bbox_to"]:
            xs += [g["bbox_to"][0], g["bbox_to"][2]]; ys += [g["bbox_to"][1], g["bbox_to"][3]]
    if not xs:
        return None
    return (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)


def render_pair(board: str, before_text: str, after_text: str, d: dict, out_dir: Path, tag: str) -> list[Path]:
    """Before and after as the pcbnew canvas, whole board and (when the change is local) zoomed in."""
    import boardview_k as bv
    from PIL import Image, ImageDraw
    out_dir.mkdir(parents=True, exist_ok=True)
    pre_p = out_dir / f"{tag}-before.kicad_pcb"
    kd.save(pre_p, kd.parse(before_text))        # under .tmp, so this write is not itself journalled
    post_p = out_dir / f"{tag}-after.kicad_pcb"
    kd.save(post_p, kd.parse(after_text))
    made = []
    box_full = bv.board_bbox(kd.Pcb(post_p))
    boxes = [("board", box_full)]
    cb = changed_bbox(d)
    if cb is not None and (cb[2] - cb[0]) < (box_full[2] - box_full[0]) * 0.75:
        boxes.append(("zoom", cb))
    for name, box in boxes:
        panes = []
        for lbl, p in (("BEFORE", pre_p), ("AFTER", post_p)):
            pcb = kd.Pcb(p)
            view = bv.View(box, 760, 760, margin_mm=2.0)
            img = bv.draw(pcb, view).convert("RGB")
            dr = ImageDraw.Draw(img)
            for m in d["moved"]:                  # ring what moved, in both states
                q = m["from"] if lbl == "BEFORE" else m["to"]
                x, y = view.px(q[0], q[1])
                dr.ellipse([x - 13, y - 13, x + 13, y + 13], outline=(255, 80, 80), width=3)
            lab = Image.new("RGB", (760, 792), (14, 14, 14))
            lab.paste(img, (0, 32))
            ImageDraw.Draw(lab).text((10, 11), f"{lbl}   {tag}   {name}", fill=(255, 255, 255))
            panes.append(lab)
        sheet = Image.new("RGB", (1536, 792), (14, 14, 14))
        sheet.paste(panes[0], (0, 0)); sheet.paste(panes[1], (776, 0))
        f = out_dir / f"{tag}-{name}.png"
        sheet.save(f)
        made.append(f)
    pre_p.unlink(missing_ok=True); post_p.unlink(missing_ok=True)
    return made


# ---------------------------------------------------------------- CLI
def _fmt_when(ts: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(ts))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board")
    ap.add_argument("--show", type=int, help="one entry in full")
    ap.add_argument("--render", type=int, help="before/after PNGs for one entry")
    ap.add_argument("--since", type=int, help="one diff covering entry N .. now")
    ap.add_argument("--limit", type=int, default=12)
    ap.add_argument("--prune", action="store_true")
    ap.add_argument("--json", help="write the entry list here")
    a = ap.parse_args()
    if a.prune:
        for d in sorted(JOURNAL.glob("*")):
            if d.is_dir():
                _prune(d)
        print(f"pruned to the newest {KEEP} write(s) per board")
        return 0
    if not a.board:
        boards = sorted(q.name for q in JOURNAL.glob("*") if q.is_dir())
        print("journalled boards:", ", ".join(boards) if boards else "(none yet)")
        return 0
    import kicadboard as kb
    P = kb.paths(a.board)
    live_of = {P["pcb"].name: P["pcb"], P["sch"].name: P["sch"]}
    ents = entries(a.board)
    if not ents:
        print(f"no writes journalled for {a.board} yet (the journal fills as tools write the board)")
        return 0

    def state_after(i: int) -> str:
        """The board as it stood after entry i: the NEXT entry's pre-image, or the live file."""
        for e in ents:
            if e["seq"] > ents[i]["seq"] and e["file"] == ents[i]["file"]:
                t = pre_text(a.board, e["seq"])
                if t is not None:
                    return t
        f = live_of.get(ents[i]["file"])
        return f.read_text(encoding="utf-8") if (f and f.exists()) else None

    if a.show or a.render or a.since:
        seq = a.show or a.render or a.since
        idx = next((i for i, e in enumerate(ents) if e["seq"] == seq), None)
        if idx is None:
            print(f"no entry {seq}; have {[e['seq'] for e in ents]}")
            return 1
        before = pre_text(a.board, seq)
        after = (live_of.get(ents[idx]["file"]).read_text(encoding="utf-8")
                 if a.since and live_of.get(ents[idx]["file"]) and live_of[ents[idx]["file"]].exists()
                 else state_after(idx))
        if before is None or after is None:
            print("entry has no comparable state (its pre-image was pruned, or the file it wrote is gone)")
            return 1
        d = diff(summarise(before), summarise(after))
        head = ("entry %d .. now" % seq) if a.since else ("entry %d" % seq)
        print(f"{head}  {ents[idx]['file']}  {_fmt_when(ents[idx]['ts'])}  by {ents[idx]['tool']}")
        lines = describe(d, wide=True)
        print("\n".join(lines) if lines else "  (no semantic change -- formatting only)")
        if a.render:
            for f in render_pair(a.board, before, after, d, ROOT / ".tmp" / "boardlog", f"{a.board}-{seq}"):
                print("  ->", f)
        return 0

    rows = ents[-a.limit:]
    print(f"{a.board}: {len(ents)} write(s) journalled, showing {len(rows)}\n")
    print("%4s  %-8s  %-42s %s" % ("seq", "time", "tool", "change"))
    for i, e in enumerate(ents):
        if e not in rows:
            continue
        before = pre_text(a.board, e["seq"])
        after = state_after(i)
        if before is None:
            desc = "(pre-image pruned)"
        elif after is None:
            desc = "(no later state -- the file was removed)"
        else:
            d = diff(summarise(before), summarise(after))
            ls = describe(d)
            desc = "no semantic change" if is_empty(d) else ls[0].strip()
        print("%4d  %-8s  %-42s %s" % (e["seq"], _fmt_when(e["ts"]), e["tool"][:42], desc))
    print(f"\n--show N / --render N for one write, --since N for everything after it")
    if a.json:
        Path(a.json).write_text(json.dumps(ents, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
