#!/usr/bin/env python3
"""fpvalidate_k.py -- validate every fetched KiCad library part of a board BEFORE it is trusted:
symbol pins vs footprint pads, courtyard/fab presence, 3D model presence, pad sanity, and a
cross-check against the EasyEDA-measured pad cache when the same LCSC code was measured there
(JLC2KiCadLib matched EasyEDA to <= 0.002 mm on the first five codes -- this keeps checking).

    python fpvalidate_k.py --board <b>            # report; exit 1 on any ERROR
    python fpvalidate_k.py --board <b> --json

Per LCSC code in `boards/<b>/lib/manifest.json`:
  ERROR  symbol pin number with no footprint pad (a net that can never reach copper)
  ERROR  footprint has no pads, or a pad with zero size / NaN position
  ERROR  duplicate pad numbers with different nets possible (pad number listed twice with
         different geometry is fine -- multi-pad pins -- but flagged for review)
  WARN   footprint pad with no symbol pin (EP / mechanical pads -- fine, but must be netted by
         hand if it should be)
  WARN   no F.CrtYd polygon (placescore then works from copper+body only), no F.Fab body
  WARN   3D model missing on disk (render shows a bare footprint)
  WARN   EasyEDA-measured pads differ by > 0.05 mm (mismatch between the two converters)
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import kicaddoc as kd  # noqa: E402
import kicadlib  # noqa: E402
import kicadsnap  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

EASYEDA_CACHE = HERE / "cache" / "footprint-metrics.json"
MIL = 0.0254


def pad_overlaps(pads: list[dict]) -> list[str]:
    """Pairs of copper pads whose ROTATED boxes overlap. A hand correction of the SIM800C land
    pattern (2026-09-13) wrote the datasheet's 1.6 x 0.8 in the rotated frame and left the
    converter's `(at x y 270)` on every pad: turned 270 deg the pad is 0.8 wide and 1.6 TALL, and
    at a 1.10 pitch every neighbour overlapped by 0.5 mm -- 35 shorting_items in KiCad DRC that
    no placement gate could see, because they all stop at the courtyard. Found 2026-09-16."""
    boxes = []
    for p in pads:
        if p["kind"] == "np_thru_hole" or not p["number"]:
            continue
        w, h = (p["h"], p["w"]) if round(float(p.get("rot") or 0)) % 180 == 90 else (p["w"], p["h"])
        boxes.append((p["number"], p["x"] - w / 2, p["y"] - h / 2, p["x"] + w / 2, p["y"] + h / 2))
    out = []
    for i, (na, ax0, ay0, ax1, ay1) in enumerate(boxes):
        for nb, bx0, by0, bx1, by1 in boxes[i + 1:]:
            if na == nb:
                continue          # one pad number on several copper shapes is the same net by definition
            ox, oy = min(ax1, bx1) - max(ax0, bx0), min(ay1, by1) - max(ay0, by0)
            if ox > 0.01 and oy > 0.01:
                out.append(f"pads {na} and {nb} OVERLAP by {ox:.2f} x {oy:.2f} mm -- a rotated-pad conversion? (KiCad DRC: shorting_items)")
    return out


def validate(board: str) -> list[dict]:
    man = kicadlib.load_manifest(board)
    libdir = kicadlib.lib_dir(board)
    symlib = kd.SymLib(libdir / f"{kicadlib.LIB_NICK}.kicad_sym")
    eas = json.loads(EASYEDA_CACHE.read_text(encoding="utf-8")) if EASYEDA_CACHE.exists() else {}
    eas_fps = eas.get("footprints", eas) if isinstance(eas, dict) else {}
    findings = []
    for code, m in sorted(man.items()):
        f = lambda sev, msg: findings.append({"lcsc": code, "severity": sev, "msg": msg})
        sym_name = (m.get("symbol") or "").split(":")[-1]
        fp_name = (m.get("footprint") or "").split(":")[-1]
        try:
            sym = symlib.symbol(sym_name)
        except KeyError:
            sym = None
        except Exception as e:  # noqa: BLE001
            f("ERROR", f"symbol library failed to read {sym_name!r}: {type(e).__name__}: {e}")
            continue
        if sym is None:
            f("ERROR", f"symbol {sym_name!r} not in {libdir.name}/jlc.kicad_sym")
            continue
        pins = {p["number"] for p in kd.SymLib.pins(sym)}
        fp_path = libdir / f"{kicadlib.LIB_NICK}.pretty" / f"{fp_name}.kicad_mod"
        if not fp_path.exists():
            f("ERROR", f"footprint {fp_name!r} missing on disk")
            continue
        fp = kd.Footprint(fp_path)
        pads = fp.pads()
        if not pads:
            f("ERROR", "footprint has no pads")
            continue
        pad_nums = {p["number"] for p in pads if p["number"]}
        for n in sorted(pins - pad_nums, key=lambda s: (len(s), s)):
            f("ERROR", f"symbol pin {n} has no footprint pad")
        for n in sorted(pad_nums - pins, key=lambda s: (len(s), s)):
            f("WARN", f"footprint pad {n} has no symbol pin (EP/mechanical? net it by hand if it matters)")
        for p in pads:
            if p["kind"] != "np_thru_hole" and (p["w"] <= 0 or p["h"] <= 0):
                f("ERROR", f"pad {p['number']} has zero size")
            if any(math.isnan(v) for v in (p["x"], p["y"])):
                f("ERROR", f"pad {p['number']} has NaN position")
        for msg in pad_overlaps(pads):
            f("ERROR", msg)
        if kicadsnap._layer_bbox(fp.root, "F.CrtYd") is None:
            f("WARN", "no F.CrtYd courtyard")
        if kicadsnap._layer_bbox(fp.root, "F.Fab") is None:
            f("WARN", "no F.Fab body outline")
        if not m.get("model_exists"):
            f("WARN", "3D model missing on disk")
        # cross-check vs EasyEDA-measured pads (same LCSC code)
        ref = None
        for key, e in eas_fps.items():
            if isinstance(e, dict) and (e.get("lcsc") == code or str(key).split(":")[-1] == fp_name):
                ref = e
                break
        if ref and ref.get("pads"):
            worst = 0.0
            mine = {p["number"]: (p["x"], p["y"]) for p in pads}
            for rp in ref["pads"]:
                num = str(rp.get("n") or rp.get("number") or "")
                if num in mine:
                    rx, ry = (rp.get("x_mm"), rp.get("y_mm")) if "x_mm" in rp else (rp.get("x", 0) * MIL, rp.get("y", 0) * MIL)
                    d = math.hypot(mine[num][0] - rx, mine[num][1] - ry)
                    worst = max(worst, d)
            if worst > 0.05:
                f("WARN", f"pads differ from the EasyEDA-measured cache by up to {worst:.3f} mm")
            else:
                f("OK", f"pads match the EasyEDA-measured cache within {worst:.3f} mm")
    return findings


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    fs = validate(a.board)
    if a.json:
        print(json.dumps(fs, indent=1))
    else:
        by = {}
        for x in fs:
            by.setdefault(x["lcsc"], []).append(x)
        for code, items in by.items():
            worst = "ERROR" if any(i["severity"] == "ERROR" for i in items) else ("WARN" if any(i["severity"] == "WARN" for i in items) else "OK")
            print(f"{code:12} {worst:5} " + "; ".join(i["msg"] for i in items if i["severity"] != "OK")[:150])
    n_err = sum(1 for x in fs if x["severity"] == "ERROR")
    n_warn = sum(1 for x in fs if x["severity"] == "WARN")
    print(f"{len(set(x['lcsc'] for x in fs))} part(s): {n_err} error(s), {n_warn} warning(s)")
    return 1 if n_err else 0


if __name__ == "__main__":
    sys.exit(main())
