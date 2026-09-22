#!/usr/bin/env python3
"""freeroute_k.py -- run Freerouting headless on a board's DSN and (optionally) import the SES.

    python freeroute_k.py --board <b>                       # dsngen_k -> freerouting -> report
    python freeroute_k.py --board <b> --import              # ...and sesimport_k --apply + DRC
    python freeroute_k.py --board <b> --ignore-classes plane,pwr-main --passes 10 --fanout

Class-at-a-time recipe (knowledge/kicad-research/08 §D): route one class per run with the
others excluded (`--ignore-classes` maps to Freerouting `-inc` AND to dsngen_k's obstacle
treatment), import, DRC, then the next run sees the previous copper as `(type protect)`.

Engine: Freerouting 2.4.1 + Temurin JRE 25 in %LOCALAPPDATA%\\freerouting (override with
FREEROUTING_JAR / FREEROUTING_JAVA). Judge a run by completion and via count, never by
Freerouting's own violation count (its clearance model is the class clearance, not the DRC
matrix) -- the DRC that matters is `kicad-cli pcb drc` after import.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
FR_DIR = Path(os.environ.get("LOCALAPPDATA", "")) / "freerouting"


def find_engine() -> tuple[Path, Path]:
    jar = os.environ.get("FREEROUTING_JAR")
    java = os.environ.get("FREEROUTING_JAVA")
    if not jar:
        cands = sorted(FR_DIR.glob("freerouting-*.jar"), key=lambda p: [int(x) for x in re.findall(r"\d+", p.stem)])
        if not cands:
            sys.exit(f"no freerouting-*.jar under {FR_DIR}")
        jar = str(cands[-1])
    if not java:
        cands = list(FR_DIR.glob("jre25/**/bin/java.exe")) + list(FR_DIR.glob("jre*/**/bin/java.exe"))
        if not cands:
            sys.exit(f"no JRE under {FR_DIR} (Freerouting 2.3+ needs Java 25)")
        java = str(cands[0])
    return Path(java), Path(jar)


def run(dsn: Path, ses: Path, passes: int, threads: int, ignore_classes: list[str], fanout: bool,
        drc_json: Path | None, timeout: int, extra: list[str]) -> tuple[int, str]:
    java, jar = find_engine()
    cmd = [str(java), "-jar", str(jar), "-de", str(dsn), "-do", str(ses), "--gui.enabled=false",
           "-mp", str(passes), "-mt", str(threads), "-oit", "0.1"]
    if ignore_classes:
        cmd += ["-inc", ",".join(ignore_classes)]
    if fanout:
        cmd += ["--router.fanout.enabled=true"]
    if drc_json:
        # `-drc` is a CHECK-ONLY mode: with it Freerouting loads the DSN, writes the report and
        # exits without routing (verified 2.4.1, 2026-09-10) -- so it is a separate invocation
        cmd += ["-drc", str(drc_json)]
    cmd += extra
    print("$", " ".join(cmd[2:]))
    t0 = time.time()
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired as e:
        return 124, (e.stdout or "") + (e.stderr or "")
    log = (r.stdout or "") + (r.stderr or "")
    print(f"freerouting exit {r.returncode} in {time.time() - t0:.1f} s")
    return r.returncode, log


def summarize(log: str) -> dict:
    out = {}
    for pat, key in ((r"(\d+)\s+(?:unrouted|incomplete)", "unrouted"), (r"(\d+)\s+vias?", "vias"),
                     (r"(?:score|Score)[^0-9]*([0-9.]+)", "score"), (r"(\d+)\s+(?:clearance )?violations?", "violations")):
        m = list(re.finditer(pat, log))
        if m:
            out[key] = m[-1].group(1)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--dsn"); ap.add_argument("--ses")
    ap.add_argument("--passes", type=int, default=20); ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--ignore-classes", default="")
    ap.add_argument("--ignore", default="", help="nets to keep off the router (passed to dsngen_k)")
    ap.add_argument("--fanout", action="store_true"); ap.add_argument("--route-planes", action="store_true")
    ap.add_argument("--max-width", type=float, help="forwarded to dsngen_k: cap the routing width")
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--import", dest="do_import", action="store_true")
    ap.add_argument("--lock", action="store_true", help="import the copper LOCKED (forwarded to sesimport_k)")
    ap.add_argument("--no-regen", action="store_true", help="reuse the existing DSN")
    ap.add_argument("--drc-only", action="store_true", help="Freerouting's own DRC report on the DSN, no routing")
    ap.add_argument("--fr-args", default="", help="extra raw Freerouting arguments")
    a = ap.parse_args()
    dsn = Path(a.dsn) if a.dsn else ROOT / ".tmp" / f"{a.board}.dsn"
    ses = Path(a.ses) if a.ses else dsn.with_suffix(".ses")
    here = Path(__file__).parent
    ic = [c for c in a.ignore_classes.split(",") if c]
    if not a.no_regen:
        cmd = [sys.executable, str(here / "dsngen_k.py"), "--board", a.board, "-o", str(dsn)]
        if ic:
            cmd += ["--ignore-classes", ",".join(ic)]
        if a.ignore:
            cmd += ["--ignore", a.ignore]
        if a.route_planes:
            cmd.append("--route-planes")
        if a.max_width:
            cmd += ["--max-width", str(a.max_width)]
        r = subprocess.run(cmd, text=True)
        if r.returncode:
            return r.returncode
    if ses.exists():
        ses.replace(ses.with_suffix(".ses.prev"))   # the last good session survives a failed run
    if a.drc_only:
        code, log = run(dsn, ses, a.passes, a.threads, ic, False, dsn.with_suffix(".fr-drc.json"), a.timeout, [])
        print(f"Freerouting DRC report -> {dsn.with_suffix('.fr-drc.json')}")
        return code
    code, log = run(dsn, ses, a.passes, a.threads, ic, a.fanout, None, a.timeout,
                    a.fr_args.split() if a.fr_args else [])
    (dsn.with_suffix(".fr.log")).write_text(log, encoding="utf-8")
    tail = [l for l in log.splitlines() if re.search(r"(?i)rout|via|score|unrout|complet|error", l)][-8:]
    for l in tail:
        print("  ", l[:160])
    print("summary:", summarize(log), f"log -> {dsn.with_suffix('.fr.log').name}")
    if not ses.exists():
        print("no SES written -- Freerouting failed; read the log")
        return 1
    if a.do_import:
        return subprocess.run([sys.executable, str(here / "sesimport_k.py"), "--board", a.board, "--ses", str(ses), "--apply",
                               *(["--lock"] if a.lock else [])]).returncode
    print(f"SES -> {ses}; import with: python .claude/scripts/sesimport_k.py --board {a.board} --ses {ses} --apply")
    return 0


if __name__ == "__main__":
    sys.exit(main())
