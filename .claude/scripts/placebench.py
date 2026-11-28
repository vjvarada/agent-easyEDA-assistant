#!/usr/bin/env python3
"""placebench.py -- score two or more placements of the SAME board side by side.

    python placebench.py --board stratos2-avionics-kicad \\
        human=boards/stratos2-avionics-kicad/stratos2-avionics-kicad.kicad_pcb \\
        engine=boards/_lab-stratos2-avionics-kicad/_lab-stratos2-avionics-kicad.kicad_pcb

WHY THIS EXISTS. `placetest.py` asserts a run is "not worse than the recorded baseline" -- it
catches regressions and says nothing about whether the placement is any GOOD, because the bar it
compares against is the engine's own previous output. An engine measured only against itself can
converge on something no engineer would accept and every number still improves.

The bar that means something is a HUMAN EXPERT placement of the same board with the same
footprints. `boards/stratos2-avionics-kicad` is exactly that: rebuilt from the plan but carrying
the placement of the board that was actually fabricated. So the question stops being "did we get
worse?" and becomes "where, specifically, does the engine lose to a person?"

Every metric comes from the existing gates (placescore, tidyscore, routability) run over a
kicadsnap snapshot of each file -- no new scoring code, so a number here cannot disagree with the
number the pipeline's own gates report. Each row carries the direction that counts as better, and
the verdict lists only the rows where a candidate is worse than the baseline by more than a
stated tolerance.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CACHE = HERE / "cache-kicad"

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# (label, path in the report, "lo" = lower is better / "hi" = higher is better, tolerance,
#  format). Tolerance is the fraction by which a candidate may be worse before it is called out;
# a hard gate has tolerance 0 because "slightly illegal" is not a thing.
METRICS = [
    ("courtyard overlaps",  ("hard", "courtyard_overlaps", "count"),   "lo", 0.0,  "{:.0f}"),
    ("overlap area mm2",    ("hard", "courtyard_overlaps", "total_area_mm2"), "lo", 0.0, "{:.2f}"),
    ("outside outline",     ("hard", "outside_outline", "__len__"),    "lo", 0.0,  "{:.0f}"),
    ("edge clearance viol", ("hard", "edge_clearance", "count"),       "lo", 0.0,  "{:.0f}"),
    ("HPWL mm",             ("cost", "hpwl_mm"),                       "lo", 0.05, "{:.1f}"),
    ("rat's-nest MST mm",   ("cost", "mst_mm"),                        "lo", 0.05, "{:.1f}"),
    ("MST crossings",       ("cost", "mst_crossings"),                 "lo", 0.10, "{:.0f}"),
    ("net sep min mm",      ("cost", "net_separation", "min_margin_mm"), "hi", 0.10, "{:.3f}"),
    ("net sep mean mm",     ("cost", "net_separation", "mean_margin_mm"), "hi", 0.10, "{:.3f}"),
    ("interpenetrating",    ("cost", "net_separation", "interpenetrating"), "lo", 0.0, "{:.0f}"),
    ("RUDY max cell",       ("cost", "rudy", "max_cell"),              "lo", 0.10, "{:.3f}"),
    ("RUDY mean cell",      ("cost", "rudy", "mean_cell"),             "lo", 0.10, "{:.3f}"),
    ("decap over thresh",   ("domain", "decoupling", "over_threshold"), "lo", 0.0, "{:.0f}"),
]

TIDY = [
    ("rows aligned %",      ("rows", "pct"),          "hi", 0.10, "{:.0f}"),
    ("orientation agree %", ("orientation", "pct"),   "hi", 0.10, "{:.0f}"),
    ("twin worst offset mm", ("twins", "worst_mm"),   "lo", 0.10, "{:.3f}"),
    ("fill %",              ("fill", "pct"),          "hi", 0.15, "{:.0f}"),
    ("isolated parts",      ("isolated", "count"),    "lo", 0.0,  "{:.0f}"),
    ("dead space top mm2",  ("freespace", "sides", "top", "dead_mm2"), "lo", 0.10, "{:.1f}"),
]


def dig(d, path):
    """Walk a report path; `__len__` counts a list. Missing or null -> None, never a crash: a
    gate legitimately reports None for something it could not evaluate (no outline, no plan)."""
    cur = d
    for k in path:
        if cur is None:
            return None
        if k == "__len__":
            return len(cur) if isinstance(cur, (list, dict)) else None
        if not isinstance(cur, dict):
            return None
        cur = cur.get(k)
    return cur


def run(cmd, env, cwd=ROOT):
    r = subprocess.run([sys.executable, *cmd], capture_output=True, text=True,
                       cwd=str(cwd), env=env)
    return r


def measure(label: str, pcb: Path, board: str, tmp: Path) -> dict:
    """Every number for one placement, from the pipeline's own gates."""
    env = {**os.environ, "KICAD_PCB": str(pcb), "AGENT_CACHE_DIR": str(CACHE),
           "AGENT_BOARD": board, "PYTHONIOENCODING": "utf-8"}
    snap = tmp / f"{label}.snap.json"
    r = run([str(HERE / "kicadsnap.py"), str(pcb), "--snapshot", str(snap), "--cache"], env)
    if not snap.exists():
        sys.exit(f"{label}: could not snapshot {pcb}\n{r.stderr[-600:]}")

    out = {"label": label, "pcb": str(pcb)}
    r = run([str(HERE / "placescore.py"), "--from", str(snap), "--json"], env)
    try:
        out["score"] = json.loads(r.stdout)
    except json.JSONDecodeError:
        sys.exit(f"{label}: placescore gave no JSON\n{r.stdout[-400:]}\n{r.stderr[-600:]}")

    tidy_out = tmp / f"{label}.tidy.json"
    # tidyscore wants the PCB plan (blocks with an `anchor`), not the schematic plan --
    # handing it plan.json makes every tidiness row read "--" and half the table dead.
    plan = ROOT / "boards" / board / "pcbplan.json"
    ncls = ROOT / "boards" / board / "netclasses.json"
    cmd = [str(HERE / "tidyscore.py"), "--from", str(snap), "--out", str(tidy_out)]
    if plan.exists():
        cmd += ["--plan", str(plan)]
    if ncls.exists():
        cmd += ["--netclasses", str(ncls)]
    run(cmd, env)
    out["tidy"] = json.loads(tidy_out.read_text(encoding="utf-8")) if tidy_out.exists() else {}

    r = run([str(HERE / "routability.py"), "--board", board, "--from", str(snap)], env)
    out["routability"] = (r.stdout or "").strip().splitlines()[-1:] or [""]
    return out


def table(rows, results, getter, title):
    labels = [r["label"] for r in results]
    w = max(22, max(len(t) for t, *_ in rows) + 1)
    print(f"\n{title}")
    head = f"  {'metric':<{w}}" + "".join(f"{l:>16}" for l in labels) + "   better"
    print(head)
    print("  " + "-" * (len(head) - 2))
    verdict = []
    for name, path, direction, tol, fmt in rows:
        vals = [dig(getter(r), path) for r in results]
        cells = "".join(f"{(fmt.format(v) if isinstance(v, (int, float)) else '--'):>16}" for v in vals)
        print(f"  {name:<{w}}{cells}   {'lower' if direction == 'lo' else 'higher'}")
        base = vals[0]
        if not isinstance(base, (int, float)):
            continue
        for lab, v in zip(labels[1:], vals[1:]):
            if not isinstance(v, (int, float)):
                continue
            if direction == "lo":
                worse = v > base * (1 + tol) + (1e-9 if base else 0) if base else v > 0
            else:
                worse = v < base * (1 - tol) - 1e-9
            if worse:
                verdict.append((lab, name, base, v, fmt))
    return verdict


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True, help="board name (for plan.json / netclasses.json)")
    ap.add_argument("placements", nargs="+", metavar="LABEL=PCB",
                    help="first is the BASELINE everything else is judged against")
    ap.add_argument("--json", help="also write the raw reports here")
    a = ap.parse_args()

    pairs = []
    for spec in a.placements:
        if "=" not in spec:
            sys.exit(f"expected LABEL=PATH, got {spec!r}")
        lab, _, path = spec.partition("=")
        p = Path(path)
        if not p.exists():
            sys.exit(f"{lab}: no such board file: {p}")
        pairs.append((lab, p))
    if len(pairs) < 2:
        sys.exit("give at least a baseline and one candidate")

    with tempfile.TemporaryDirectory(prefix="placebench-") as td:
        tmp = Path(td)
        results = [measure(lab, p, a.board, tmp) for lab, p in pairs]

    print(f"PLACEMENT BENCHMARK -- {a.board}")
    print(f"  baseline: {pairs[0][0]}  ({pairs[0][1]})")
    v1 = table(METRICS, results, lambda r: r["score"], "LEGALITY + ROUTING COST  (placescore)")
    v2 = table(TIDY, results, lambda r: r["tidy"], "TIDINESS  (tidyscore)")

    print("\nROUTABILITY")
    for r in results:
        print(f"  {r['label']:<10} {r['routability'][0][:110]}")

    bad = v1 + v2
    print()
    if not bad:
        print("VERDICT: no candidate is worse than the baseline on any measured axis")
    else:
        print(f"VERDICT: {len(bad)} axis/axes where a candidate LOSES to {pairs[0][0]}")
        for lab, name, base, v, fmt in bad:
            print(f"  {lab:<10} {name:<24} {fmt.format(base)} -> {fmt.format(v)}")

    if a.json:
        Path(a.json).parent.mkdir(parents=True, exist_ok=True)
        Path(a.json).write_text(json.dumps(results, indent=1), encoding="utf-8")
        print(f"\nraw reports -> {a.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
