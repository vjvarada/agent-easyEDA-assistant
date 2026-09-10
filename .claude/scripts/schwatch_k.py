#!/usr/bin/env python3
"""schwatch_k.py -- the change DETECTOR for a KiCad schematic: polls the `.kicad_sch` file (no
app, no bridge), and when its content hash moves and then holds still for `--settle` seconds,
re-pulls `live.json`, re-diffs against `baseline.json` into `changes.json`, appends to the
edit journal and pings the preview panel.

    python schwatch_k.py --board <b> status      # instant, no parsing: has the sheet changed?
    python schwatch_k.py --board <b> once        # one-shot re-sync (ignores the hash)
    python schwatch_k.py --board <b> watch [--interval 2] [--settle 3]
    python schwatch_k.py --board <b> rebaseline  # promote live -> baseline (after an absorb)

eeschema writes the file on Ctrl+S, so "the human edited the sheet" is "the file changed";
the settle window absorbs KiCad's own write-then-touch sequence. State lives in
`.tmp/schwatch-k/<board>.json`; the journal in `boards/<b>/edits.jsonl`.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import schsync_k as ss  # noqa: E402

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PANEL = "http://localhost:3737"


def state_path(board: str) -> Path:
    d = HERE.parents[1] / ".tmp" / "schwatch-k"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{board}.json"


def load_state(board: str) -> dict:
    p = state_path(board)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"hash": None, "synced_hash": None, "edits": 0, "last_sync": None}


def save_state(board: str, st: dict) -> None:
    state_path(board).write_text(json.dumps(st, indent=1), encoding="utf-8")


def sync(board: str, st: dict) -> dict:
    p = ss.paths(board)
    live = ss.write_live(board)
    ch = ss.changes(board, live)
    st.update(hash=live["_source"]["hash"], synced_hash=live["_source"]["hash"], edits=len(ch["changes"]),
              last_sync=time.strftime("%Y-%m-%dT%H:%M:%S"))
    with (p["dir"] / "edits.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": st["last_sync"], "hash": st["hash"], "edits": st["edits"],
                            "kinds": sorted({c["kind"] for c in ch["changes"]})}) + "\n")
    try:
        urllib.request.urlopen(urllib.request.Request(f"{PANEL}/api/refresh", method="POST"), timeout=5).read()
    except Exception:  # noqa: BLE001
        pass
    save_state(board, st)
    return ch


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("cmd", choices=["status", "once", "watch", "rebaseline"])
    ap.add_argument("--interval", type=float, default=2.0)
    ap.add_argument("--settle", type=float, default=3.0)
    a = ap.parse_args()
    p = ss.paths(a.board)
    if not p["sch"].exists():
        sys.exit(f"{p['sch']} does not exist")
    st = load_state(a.board)
    if a.cmd == "status":
        h = ss.sheet_hash(p["sch"])
        if st.get("synced_hash") is None:
            # never synced: compare against the baseline's own hash if we have one
            b = p["baseline"]
            bh = json.loads(b.read_text(encoding="utf-8")).get("_source", {}).get("hash") if b.exists() else None
            moved = bh is not None and bh != h
            print(f"{a.board}: sheet hash {h}; never synced; baseline hash {bh or 'none'}; "
                  f"{'CHANGED since the baseline' if moved else ('matches the baseline' if bh else 'no baseline')}")
            return 1 if moved else (0 if bh else 2)
        moved = st["synced_hash"] != h
        print(f"{a.board}: sheet hash {h}; last sync {st.get('last_sync')}; "
              f"{'CHANGED since last sync' if moved else 'in sync'}; {st.get('edits', 0)} local edit(s) recorded")
        return 1 if moved else 0
    if a.cmd == "rebaseline":
        ss.write_live(a.board)
        p["baseline"].write_text(p["live"].read_text(encoding="utf-8"), encoding="utf-8")
        st.update(edits=0, synced_hash=ss.sheet_hash(p["sch"]))
        save_state(a.board, st)
        print("baseline promoted from live; local-edit count cleared")
        return 0
    if a.cmd == "once":
        ch = sync(a.board, st)
        print(f"synced: {len(ch['changes'])} local edit(s)")
        return 0
    print(f"watching {p['sch']} every {a.interval}s (settle {a.settle}s); Ctrl+C to stop")
    last = ss.sheet_hash(p["sch"])
    changed_at = None
    while True:
        time.sleep(a.interval)
        h = ss.sheet_hash(p["sch"]) if p["sch"].exists() else None
        if h != last:
            last, changed_at = h, time.time()
            continue
        if changed_at and time.time() - changed_at >= a.settle:
            changed_at = None
            ch = sync(a.board, st)
            print(f"{time.strftime('%H:%M:%S')} synced: {len(ch['changes'])} local edit(s)")


if __name__ == "__main__":
    sys.exit(main())
