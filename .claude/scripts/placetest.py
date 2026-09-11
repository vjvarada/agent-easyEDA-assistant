#!/usr/bin/env python3
"""placetest.py -- the placement + routing engine's regression: run `autolayout_k` on a scratch copy
of a fixture board with a fixed seed and assert the routed result is not worse than the recorded
baseline, so a change to pcbopt / pcbfloor / pcblayout / powerpoly_k / the routing order cannot
silently regress what the engine achieves.

    python placetest.py                          # n600 fixture, ~5-8 min (three Freerouting passes)
    python placetest.py --board <b>              # another fixture (needs a recorded baseline)
    python placetest.py --record                 # (re)write the baseline from this run -- only after
                                                 # reading the numbers and deciding they are the new bar

Baseline: `.claude/scripts/fixtures/placetest-<board>.json` -- hard DRC errors, unconnected items,
vias, track length, placescore crossings. The assertion is monotone: hard errors and unconnected
must be <= baseline; vias and track length may grow by at most --slack (default 10 %).
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
FIX = HERE / "fixtures"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", default="n600-kicad")
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--slack", type=float, default=0.10)
    ap.add_argument("--fr-passes", type=int, default=8)
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    fixture = FIX / f"placetest-{a.board}.json"
    t0 = time.time()
    r = subprocess.run([sys.executable, str(HERE / "autolayout_k.py"), "--board", a.board, "--seed", "7",
                        "--fr-passes", str(a.fr_passes)], cwd=str(ROOT), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=3600)
    lab = ROOT / "boards" / f"_lab-{a.board}"
    score_p = lab / "route-score.json"
    if not score_p.exists():
        print(r.stdout[-3000:], r.stderr[-1500:])
        print("FAIL: no route-score.json (the pipeline did not finish)")
        return 1
    s = json.loads(score_p.read_text(encoding="utf-8"))
    ps = subprocess.run([sys.executable, str(HERE / "kicadrun.py"), "--board", f"_lab-{a.board}", "placescore.py"],
                        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    cross = next((int(l.split()[-1]) for l in ps.splitlines() if l.strip().startswith("MST crossings")), None)
    got = {"hard_errors": s["hard_errors"], "unconnected_items": s["unconnected_items"], "vias": s["vias"],
           "track_mm": s["track_mm"], "crossings": cross, "seconds": round(time.time() - t0)}
    print("result :", json.dumps(got))
    if a.record or not fixture.exists():
        FIX.mkdir(exist_ok=True)
        fixture.write_text(json.dumps({"board": a.board, "recorded": time.strftime("%Y-%m-%d"), **got}, indent=1), encoding="utf-8")
        print(f"baseline {'recorded' if a.record else 'CREATED (no baseline existed)'} -> {fixture}")
        rc = 0
    else:
        b = json.loads(fixture.read_text(encoding="utf-8"))
        print("baseline:", json.dumps({k: b.get(k) for k in got}))
        fails = []
        for k in ("hard_errors", "unconnected_items"):
            if got[k] > b[k]:
                fails.append(f"{k} {got[k]} > baseline {b[k]}")
        for k in ("vias", "track_mm"):
            if b.get(k) and got[k] > b[k] * (1 + a.slack):
                fails.append(f"{k} {got[k]} > baseline {b[k]} + {int(a.slack * 100)} %")
        if b.get("crossings") is not None and cross is not None and cross > b["crossings"] * (1 + a.slack) + 2:
            fails.append(f"crossings {cross} > baseline {b['crossings']} + slack")
        for f in fails:
            print("  FAIL", f)
        rc = 1 if fails else 0
        print("PLACEMENT REGRESSION:", "FAIL" if fails else "PASS", f"({got['seconds']} s)")
    if not a.keep and rc == 0:
        shutil.rmtree(lab, ignore_errors=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
