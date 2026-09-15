#!/usr/bin/env python3
"""livehub.py -- what the agent is DOING, on the live panel, as it happens.

    import livehub
    livehub.note("_lab-stratos2-comms-kicad", "iteration 3/8: composing", stage="placeloop",
                 iter=3, max_iter=8)                       # a line on the panel's activity strip
    livehub.note(lab, "iteration 3: hard 53 - review 812", hard=53, review=812, hpwl=3011)

Every note is one JSON line appended to `.tmp/preview/activity.jsonl`; the panel
(`kicadpreview.py`, :3838) polls `/api/activity` every 1.5 s, shows the latest line in a strip
under its header, and -- with Follow on, the default -- switches itself to the board the note
names. So a placement run is watched, not reconstructed from a folder of PNGs afterwards: the
lab board is redrawn on every write (the panel watches the files), and the strip says which
iteration, which stage, and what the scorecard said.

Why a file and not a request: the journal survives a panel restart, needs no server to be up,
and a pipeline must never fail because nobody was watching it. `refresh=True` also asks the panel
to rebuild that board now (best effort, off-thread, silent).

    python livehub.py --tail 20          # read the journal
    python livehub.py --note BOARD MSG   # from a shell
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
JOURNAL = ROOT / ".tmp" / "preview" / "activity.jsonl"
PORT = os.environ.get("AGENT_KICAD_PREVIEW_PORT", "3838")
KEEP = 400            # lines kept when the journal is trimmed
TRIM_AT = 2000


def _tool() -> str:
    try:
        return Path(sys.argv[0]).stem or "python"
    except Exception:
        return "python"


def ping(board: str, timeout: float = 30.0) -> None:
    """Ask the panel to rebuild `board` now. Off-thread and silent: the panel rebuilds
    synchronously inside the request, and the pipeline must not wait on a picture."""
    def go():
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/refresh?board={board}",
                                   timeout=timeout).read(1)
        except Exception:
            pass
    threading.Thread(target=go, daemon=True).start()


def note(board: str, msg: str, stage: str | None = None, view: str = "pcb",
         refresh: bool = True, **kv) -> None:
    ev = {"ts": round(time.time(), 3), "board": board, "msg": str(msg), "stage": stage,
          "view": view, "tool": kv.pop("tool", None) or _tool()}
    ev.update({k: v for k, v in kv.items() if v is not None})
    try:
        JOURNAL.parent.mkdir(parents=True, exist_ok=True)
        with JOURNAL.open("a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        _trim()
    except Exception:
        pass
    if refresh and board:
        ping(board)


def _trim() -> None:
    try:
        if JOURNAL.stat().st_size < 512 * 1024:
            return
        lines = JOURNAL.read_text(encoding="utf-8", errors="replace").splitlines()
        if len(lines) > TRIM_AT:
            JOURNAL.write_text("\n".join(lines[-KEEP:]) + "\n", encoding="utf-8")
    except Exception:
        pass


def read(since: int = 0, limit: int = 80) -> dict:
    """The journal from line `since` on (at most the last `limit`), and the total line count so
    a client can ask only for what it has not seen."""
    if not JOURNAL.exists():
        return {"n": 0, "events": []}
    lines = JOURNAL.read_text(encoding="utf-8", errors="replace").splitlines()
    n = len(lines)
    start = max(since, n - limit, 0)
    out = []
    for i in range(start, n):
        try:
            ev = json.loads(lines[i])
            ev["i"] = i + 1
            out.append(ev)
        except Exception:
            continue
    return {"n": n, "events": out}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tail", type=int, help="print the last N notes")
    ap.add_argument("--note", nargs=2, metavar=("BOARD", "MSG"), help="append a note")
    ap.add_argument("--stage", default=None)
    a = ap.parse_args()
    if a.note:
        note(a.note[0], a.note[1], stage=a.stage, tool="shell")
        return 0
    for ev in read(limit=a.tail or 20)["events"]:
        print(f"{time.strftime('%H:%M:%S', time.localtime(ev['ts']))}  {ev.get('board','')}  "
              f"[{ev.get('tool','')}] {ev['msg']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
