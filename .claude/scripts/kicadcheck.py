#!/usr/bin/env python3
"""kicadcheck.py -- full-chain diagnostic for the KiCad fork (the `edacheck` of the files-first
toolchain). Run it FIRST in any session that touches a KiCad board, and before any wipe.

    python kicadcheck.py                    # environment only
    python kicadcheck.py --board <b>        # + the board's files, libs, caches, sync state
    python kicadcheck.py --board <b> --json --quiet

Walks, in dependency order, and prints the FIX for the first broken link:
  kicad-cli    -> version, on the expected path
  freerouting  -> jar + a Java >= 25 runtime
  python deps  -> kipy (protobuf >= 5.29.6), shapely/numpy (placement gates)
  wizard       -> kicad_common.json do_not_show_again flags (the start wizard blocks the API)
  pcbnew       -> running? (kicadroute refuses while one is open; IPC reachable?)
  board files  -> .kicad_sch/.kicad_pro/.kicad_pcb/.kicad_dru, netclasses.json, plan/ir, lib tables
  libraries    -> manifest vs symbols/footprints/3D on disk
  caches       -> cache-kicad symbol/footprint metrics cover the board's parts
  sync         -> baseline.json present, sheet hash vs baseline (human edits pending?)
  parity       -> board footprints vs sheet symbols (refs), kicad-cli DRC parity count
Exit 0 healthy / 1 blocking / 2 warnings.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

KICAD_BIN = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "KiCad" / "10.0" / "bin"
FR_DIR = Path(os.environ.get("LOCALAPPDATA", "")) / "freerouting"


class Report:
    def __init__(self):
        self.rows: list[dict] = []

    def add(self, name: str, ok: bool | None, detail: str, fix: str = ""):
        self.rows.append({"check": name, "status": "ok" if ok else ("warn" if ok is None else "FAIL"), "detail": detail, "fix": fix})
        return ok


def env_checks(r: Report) -> bool:
    kc = KICAD_BIN / "kicad-cli.exe"
    if not kc.exists():
        r.add("kicad-cli", False, f"not at {kc}", "install KiCad 10 per-user: winget install KiCad.KiCad")
        return False
    v = subprocess.run([str(kc), "version"], capture_output=True, text=True).stdout.strip()
    r.add("kicad-cli", v.startswith("10."), v or "no version", "KiCad 10.x expected")
    jars = sorted(FR_DIR.glob("freerouting-*.jar"))
    javas = list(FR_DIR.glob("jre25/**/bin/java.exe"))
    r.add("freerouting", bool(jars and javas), f"{jars[-1].name if jars else 'no jar'}, {'java25 ok' if javas else 'no Java 25'}",
          "download freerouting-2.4.1.jar + Temurin JRE 25 into %LOCALAPPDATA%/freerouting")
    try:
        import kipy  # noqa: F401
        import google.protobuf
        ok = tuple(int(x) for x in google.protobuf.__version__.split(".")[:3]) >= (5, 29, 6)
        r.add("kicad-python", ok, f"kipy ok, protobuf {google.protobuf.__version__}", 'pip install -U "protobuf>=5.29.6,<6"')
    except Exception as e:  # noqa: BLE001
        r.add("kicad-python", None, f"{e}", "pip install kicad-python (only needed for kicadroute)")
    try:
        import shapely, numpy  # noqa: F401
        r.add("placement deps", True, "shapely + numpy")
    except Exception:  # noqa: BLE001
        r.add("placement deps", None, "shapely/numpy missing", "pip install shapely numpy scipy")
    cfg = Path(os.environ.get("APPDATA", "")) / "kicad" / "10.0" / "kicad_common.json"
    if cfg.exists():
        d = json.loads(cfg.read_text(encoding="utf-8"))
        dn = d.get("do_not_show_again", {})
        r.add("start wizard", bool(dn.get("data_collection_prompt") and dn.get("update_check_prompt")),
              "suppressed" if dn.get("data_collection_prompt") else "NOT suppressed (blocks the API server)",
              "set do_not_show_again.data_collection_prompt/update_check_prompt = true (kicadroute does this)")
        r.add("api server", bool((d.get("api") or {}).get("enable_server")), "enabled" if (d.get("api") or {}).get("enable_server") else "disabled",
              "kicad_common.json api.enable_server = true")
    running = "pcbnew.exe" in subprocess.run(["tasklist", "/FI", "IMAGENAME eq pcbnew.exe"], capture_output=True, text=True).stdout
    r.add("pcbnew", None if running else True, "RUNNING (kicadroute refuses; the file may be edited under you)" if running else "not running")
    annealing_check(r)
    return True


def annealing_check(r: Report) -> None:
    """The self-annealing loop only works if someone reads the log: surface the OPEN count and the
    age of the last review, so a growing backlog is a WARN at session start rather than folklore."""
    import datetime
    root = HERE.parents[1]
    log = root / "skill-observations" / "log.md"
    stamp = root / "skill-observations" / "last-review-date.txt"
    if not log.exists():
        return
    n_open = log.read_text(encoding="utf-8").count("**Status:** OPEN")
    age = None
    if stamp.exists():
        try:
            age = (datetime.date.today() - datetime.date.fromisoformat(stamp.read_text(encoding="utf-8").strip())).days
        except ValueError:
            age = None
    stale = age is None or age > 30
    r.add("annealing log", None if (stale or n_open > 10) else True,
          f"{n_open} OPEN observation(s); last review {age if age is not None else '?'} d ago",
          "review skill-observations/log.md, action or archive entries, bump last-review-date.txt")


def spec_drift_check(r: Report) -> None:
    """An input document COPIED into this repo DRIFTS, and a stale spec is worse than a missing one.

    `inputs/stratos-2/stack_bus_icd.md` sat at v1.4 while its master in the product repo had been
    at v1.5 for three weeks. Two independent schematic reviews then read the stale copy and raised
    the comms board's *correct* v1.5 CAN contact-bond (pins 21/22 tied to 17/18) as an ICD
    violation -- and the proposed remedy was to change the board. A stale copy does not merely
    fail to help; it argues, with citations, for breaking something that works.

    No configuration: the master is wherever the board is actually git-tracked. A junction under
    `boards/` resolves into the product repo, and the repo root above it holds the documents.
    """
    root = HERE.parents[1]
    inputs = root / "inputs"
    boards = root / "boards"
    if not inputs.is_dir() or not boards.is_dir():
        return
    masters: list = []
    for b in boards.iterdir():
        try:
            real = b.resolve()
        except OSError:
            continue
        if real == b or not real.exists():
            continue                      # a real directory here, not a junction elsewhere
        for up in [real, *real.parents]:
            if (up / ".git").exists():
                if up not in masters:
                    masters.append(up)
                break
    if not masters:
        return
    index: dict = {}
    for m in masters:
        for depth in ("*.md", "*/*.md"):
            for f in m.glob(depth):
                index.setdefault(f.name, f)
    stale, checked = [], 0
    for copy in inputs.glob("*/*.md"):
        src = index.get(copy.name)
        if src is None:
            continue
        checked += 1
        try:
            if src.read_bytes() != copy.read_bytes():
                stale.append(copy.relative_to(root).as_posix())
        except OSError:
            continue
    if not checked:
        return
    r.add("input docs", not stale,
          (f"{checked} copied doc(s) match their master"
           if not stale else
           f"{len(stale)} of {checked} STALE vs the product repo: " + ", ".join(stale[:3])),
          "copy the master over the stale copy before reading it -- it is the authority")


def board_checks(r: Report, board: str) -> None:
    import kicaddoc as kd
    import kicadlib
    bd = kicadlib.board_dir(board)
    files = {k: bd / f"{board}.{k}" for k in ("kicad_sch", "kicad_pro", "kicad_pcb", "kicad_dru")}
    for k, p in files.items():
        r.add(f"file {k}", p.exists() if k != "kicad_dru" else (True if p.exists() else None), str(p.name) if p.exists() else "missing",
              {"kicad_sch": "schgen_k", "kicad_pcb": "pcbgen_k", "kicad_pro": "schgen_k", "kicad_dru": "netrules_k --apply"}[k])
    for name, fix in (("plan.json", "author the block plan"), ("ir.json", "schlayout with AGENT_CACHE_DIR=cache-kicad"),
                      ("netclasses.json", "author widths (netrules_k)"), ("pcbplan.json", "pcbplan_k --write"),
                      ("sym-lib-table", "kicadlib tables"), ("fp-lib-table", "kicadlib tables")):
        p = bd / name
        r.add(f"file {name}", True if p.exists() else None, "present" if p.exists() else "missing", fix)
    if not (bd / "lib" / "manifest.json").exists():
        r.add("libraries", False, "no lib/manifest.json", "kicadlib --board <b> --from-plan fetch")
    else:
        man = kicadlib.load_manifest(board)
        missing = [c for c, m in man.items() if not (kicadlib.lib_dir(board) / "jlc.pretty" / f"{m['footprint'].split(':')[-1]}.kicad_mod").exists()]
        nomodel = [c for c, m in man.items() if not m.get("model_exists")]
        r.add("libraries", not missing, f"{len(man)} parts; {len(missing)} footprint(s) missing; {len(nomodel)} without 3D",
              "kicadlib fetch --force")
    cache = HERE / "cache-kicad" / "symbol-metrics.json"
    if cache.exists() and (bd / "ir.json").exists():
        sm = json.loads(cache.read_text(encoding="utf-8"))
        ir = json.loads((bd / "ir.json").read_text(encoding="utf-8"))
        codes = {p["lcsc"] for p in ir["parts"]}
        miss = sorted(codes - set(sm))
        r.add("symbol cache", not miss, f"{len(codes - set(miss))}/{len(codes)} parts measured", "kicadlib --from-plan metrics")
    fm = HERE / "cache-kicad" / "footprint-metrics.json"
    r.add("footprint cache", True if fm.exists() else None, "present" if fm.exists() else "missing", "kicadrun refreshes it")
    if files["kicad_sch"].exists():
        import schsync_k
        b = bd / "baseline.json"
        if not b.exists():
            r.add("sheet sync", None, "no baseline.json", "schgen_k writes one; or schsync_k baseline")
        else:
            src = json.loads(b.read_text(encoding="utf-8")).get("_source", {})
            bh = src.get("hash")
            h = schsync_k.sheet_hash(files["kicad_sch"])
            r.add("sheet sync", True if bh == h else None, "sheet matches the baseline" if bh == h else "SHEET EDITED since baseline -- absorb before regenerating",
                  "schsync_k changes; schlayout --absorb live.json")
            if "verified" in src:
                r.add("sheet verified", True if src["verified"] else None, "netlist == IR and ERC 0 at the last schgen_k" if src["verified"]
                      else "the last schgen_k run FAILED verification (netlist/ERC) -- the sheet on disk is not proven", "schgen_k --board <b>")
    if files["kicad_sch"].exists() and files["kicad_pcb"].exists():
        pcb = kd.Pcb(files["kicad_pcb"])
        srefs = set(schsync_k.sheet_symbols(board))   # every page
        prefs = {kd.prop(f, "Reference") for f in pcb.footprints()}
        r.add("board identity", bool(srefs & prefs), f"{len(srefs & prefs)} refs shared, {len(srefs - prefs)} sheet-only, {len(prefs - srefs)} board-only",
              "pcbupdate_k --apply")
        try:
            from kicadcli import KicadCli
            import kicadboard as kb
            rep = KicadCli().drc(files["kicad_pcb"], schematic_parity=True)
            r.add("parity + DRC", not kb.parity_hard(rep), f"{len(kb.parity_hard(rep))} parity, {rep.count('error')} errors ({len(rep.unconnected)} unconnected), {rep.count('warning')} warnings",
                  "pcbupdate_k --apply")
        except Exception as e:  # noqa: BLE001
            r.add("parity + DRC", False, str(e)[:100], "kicad-cli pcb drc failed")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()
    r = Report()
    ok_env = env_checks(r)
    spec_drift_check(r)
    if ok_env and a.board:
        board_checks(r, a.board)
    worst = 0
    for row in r.rows:
        if row["status"] == "FAIL":
            worst = 1
        elif row["status"] == "warn" and worst == 0:
            worst = 2
    if a.json:
        print(json.dumps(r.rows, indent=1))
    elif not a.quiet:
        for row in r.rows:
            mark = {"ok": " ok ", "warn": "WARN", "FAIL": "FAIL"}[row["status"]]
            fix = f"   -> {row['fix']}" if row["status"] != "ok" and row["fix"] else ""
            print(f"[{mark}] {row['check']:18} {row['detail']}{fix}")
    print({0: "healthy", 1: "BLOCKING", 2: "warnings"}[worst])
    return worst


if __name__ == "__main__":
    sys.exit(main())
