#!/usr/bin/env python
"""edacheck.py -- full-chain diagnostic: is the live path safe to design on?

Every link in the chain fails the same way from a script's point of view: the
call didn't work. This walks them in dependency order, short-circuits whatever
is downstream of a break, and names the ONE link that is actually broken --
with the fix for that link, not a generic "reconnect".

    EasyEDA Pro --WS--> gateway --> bridge :49620 --HTTP--> scripts
                                    preview :3737 --> panel / Plan / Live tabs

Run it at the START of any session that will touch a board, and before any
destructive run. It is read-only: it never mutates a document.

  python .claude/scripts/edacheck.py            # human output
  python .claude/scripts/edacheck.py --json     # machine output
  python .claude/scripts/edacheck.py --quiet    # only non-pass lines

Exit codes:  0 = healthy   1 = blocking failure   2 = warnings only

Design notes, learned the hard way:
  * A check that fires on a routine, unavoidable state trains people to ignore
    it, so anything survivable is a WARN and anything that makes design unsafe
    is a FAIL. Nothing here is advisory noise.
  * The most dangerous state this catches is not a dead bridge -- it is a
    HEALTHY chain pointed at the wrong document. schgen wipes the sheet it is
    given; binding a board to a foreign document is the one error whose cost
    is another board's work.
"""
from __future__ import annotations

import json
import pathlib
import os
import sys
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
CACHE_DIR = pathlib.Path(os.environ.get("AGENT_CACHE_DIR") or (HERE / "cache"))  # KiCad fork: AGENT_CACHE_DIR selects the cache set
REPO = HERE.parents[1]
BOARDS = REPO / "boards"
sys.path.insert(0, str(HERE))

from edabridge import BRIDGE, health, ex                     # noqa: E402
from schsync import console_utf8                             # noqa: E402

PREVIEW = "http://localhost:3737"
DOC_KIND = {1: "schematic", 3: "pcb", 4: "footprint"}

ARGS = set(sys.argv[1:])
AS_JSON = "--json" in ARGS
QUIET = "--quiet" in ARGS

state: dict = {}          # findings carried between checks


def _get(url: str, timeout: int = 6):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read())


# --------------------------------------------------------------- checks --

def check_bridge():
    try:
        h = health()
    except (urllib.error.URLError, OSError) as e:
        return ("fail", f"no listener on {BRIDGE} ({type(e).__name__})",
                "start it: node ~/.claude/skills/easyeda-api/scripts/"
                "bridge-server.mjs")
    if h.get("service") != "easyeda-bridge":
        return ("fail", f"something else is on {BRIDGE}: {h.get('service')!r}",
                "another app took port 49620 -- stop it")
    state["health"] = h
    return ("pass", f"status {h.get('status')}", None)


def check_gateway():
    h = state["health"]
    if not h.get("edaConnected") or not h.get("edaWindowCount"):
        return ("fail",
                f"edaConnected={h.get('edaConnected')}, "
                f"windows={h.get('edaWindowCount')}",
                "the BRIDGE is healthy -- do not restart it. Open EasyEDA "
                "Pro (it auto-connects at startup), or click Agent Assistant "
                "-> Connect Bridge / API Gateway -> Reconnect")
    return ("pass", f"{h['edaWindowCount']} window(s) registered", None)


def check_single_window():
    n = state["health"].get("edaWindowCount", 0)
    if n > 1:
        return ("warn", f"{n} EasyEDA windows connected",
                "close all but one -- writes go to the registered window, so "
                "a Ctrl+S in the other saves a different document instance "
                "and the edits read as vanished")
    return ("pass", "1 window", None)


def check_active_document():
    try:
        info = ex("const i = await eda.dmt_SelectControl."
                  "getCurrentDocumentInfo();"
                  "return i ? {uuid: i.uuid, type: i.documentType, "
                  "project: i.parentProjectUuid} : null;",
                  timeout=20)
    except Exception as e:                              # noqa: BLE001
        return ("fail", f"could not read the active document: {e}",
                "is a document open? A blank/home tab reports type -1")
    if not info or not info.get("uuid") or (info.get("type") or -1) <= 0:
        return ("fail", "no document open (home/project-list tab)",
                "open the board's schematic or PCB in EasyEDA -- most eda.* "
                "calls return [] rather than erroring with no document")
    state["doc"] = info
    kind = DOC_KIND.get(info["type"], info["type"])
    return ("pass", f"{kind} {info['uuid'][:8]}", None)


def _known_bindings() -> dict:
    """uuid -> [(board, slot, projectUuid), ...] from every boards/*/board.json.

    A LIST: a Save-As copy keeps every document uuid of its parent
    (stratos2-comms-v2 = stratos2-comms' 4b066ab5 / 7ec7e5cc), so one uuid can
    belong to two boards and only the board.json `projectUuid` tells them apart.
    A plain dict let whichever board sorted last win in silence."""
    out = {}
    if not BOARDS.is_dir():
        return out
    for d in sorted(BOARDS.iterdir()):
        f = d / "board.json"
        if not f.is_file():
            continue
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        for slot in ("schUuid", "pcbUuid"):
            if rec.get(slot):
                out.setdefault(rec[slot], []).append(
                    (rec.get("board", d.name), slot, rec.get("projectUuid")))
    return out


def check_board_identity():
    """Which board is the open document? The check that prevents the worst
    error: a healthy chain pointed at somebody else's sheet."""
    doc = state["doc"]
    known = _known_bindings()
    state["bindings"] = {k: [h[0] for h in v] for k, v in known.items()}
    if not known:
        return ("warn", "no boards/*/board.json bindings recorded",
                "the watcher records one on its first sync; until then "
                "nothing can tell which board the open document is")
    names = {h[0] for v in known.values() for h in v}
    hits = known.get(doc["uuid"]) or []
    if len(hits) > 1:
        mine = [h for h in hits if h[2] and h[2] == doc.get("project")]
        if len(mine) != 1:
            return ("warn",
                    f"{doc['uuid'][:8]} belongs to {len(hits)} boards "
                    f"({', '.join(sorted({h[0] for h in hits}))}) -- a Save-As "
                    f"copy keeps its parent's document uuids",
                    "record projectUuid in each of those board.json files so "
                    "the open PROJECT decides which board this is")
        hits = mine
    hit = hits[0][:2] if hits else None
    if not hit:
        return ("warn",
                f"{doc['uuid'][:8]} belongs to no known board "
                f"(known: {', '.join(sorted(names))})",
                "if this IS a tracked board's document, record it in "
                "boards/<board>/board.json -- otherwise every board-scoped "
                "command is pointed somewhere unintended")
    board, slot = hit
    state["board"] = board
    return ("pass", f"{board} ({slot})", None)


def check_watcher():
    """Unabsorbed hand edits are what make a regenerate destructive."""
    st_path = REPO / ".tmp" / "schwatch" / "state.json"
    if not st_path.is_file():
        return ("warn", "no watcher state (.tmp/schwatch/state.json)",
                "run: python .claude/scripts/schwatch.py once --board <b> "
                "-- without it, nothing knows if the sheet was hand-edited")
    try:
        st = json.loads(st_path.read_text(encoding="utf-8"))
    except (ValueError, OSError) as e:
        return ("warn", f"watcher state unreadable: {e}",
                "delete it and re-sync")
    board = state.get("board")
    rec = (st.get("boards") or {}).get(board or "", {})
    n = rec.get("changes", 0)
    if board and n:
        return ("warn", f"{board}: {n} unabsorbed schematic edit(s)",
                "regenerating would REVERT them -- absorb first "
                "(schlayout --absorb) or schgen will refuse without --force")
    if board:
        return ("pass", f"{board}: schematic in sync with baseline "
                "(PCB not covered -- after a hang, re-export + gbrdiff vs the release)", None)
    return ("warn", "no board resolved -- watcher status not board-scoped",
            "see the board identity check above")


def check_preview():
    try:
        _get(f"{PREVIEW}/api/health")
    except (urllib.error.URLError, OSError):
        return ("warn", f"no preview server on {PREVIEW}",
                "node .claude/scripts/bootstrap.mjs  (Plan/Live tabs, "
                "checkpoints and approval gates all live there)")
    return ("pass", "up", None)


def check_symbol_cache():
    f = CACHE_DIR / "symbol-metrics.json"
    if not f.is_file():
        return ("fail", "no symbol-metrics cache",
                "schlayout cannot compute geometry without it: "
                "python .claude/scripts/schlayout.py --measure ...")
    try:
        n = len(json.loads(f.read_text(encoding="utf-8")))
    except (ValueError, OSError) as e:
        return ("fail", f"symbol cache unreadable: {e}", "re-measure it")
    return ("pass", f"{n} symbols measured", None)


def check_footprint_cache():
    """Is the PLACEMENT geometry cache complete, not merely present?

    The footprint cache is built by two independent passes -- `measure`
    (pads) and `bodies` (the layer-48 package outline) -- and the dangerous
    state is a PARTIAL cache, not a missing one. Every placement gate reads
    outline_local() = copper UNION body, so entries with no `body_mm` yield
    copper-only courtyards that cannot see an overhanging package, and the
    gates then report "0 overlaps" with full confidence on a board that
    physically interferes (verified 2026-08-23: two real overlaps hidden,
    one of them a 0402 inside a locked header's plastic).
    """
    f = CACHE_DIR / "footprint-metrics.json"
    if not f.is_file():
        return ("warn", "no footprint-metrics cache",
                "placement gates fall back to pad extent: "
                "python .claude/scripts/pcbmetrics.py measure --all")
    try:
        import pcbmetrics as _pm
        cov = _pm.cache_coverage(json.loads(f.read_text(encoding="utf-8")))
    except Exception as e:                              # noqa: BLE001
        return ("warn", f"footprint cache unreadable: {e}", "re-measure it")
    if not cov["total"]:
        return ("warn", "footprint cache is empty",
                "python .claude/scripts/pcbmetrics.py measure --all")
    if cov["complete"]:
        return ("pass",
                f"{cov['total']} footprints, bodies {cov['with_body']}/"
                f"{cov['total']}", None)
    return ("warn",
            f"{cov['without_body']}/{cov['total']} footprint(s) have NO "
            f"package body -- courtyards are copper-only and UNDERSTATE "
            f"overhanging packages",
            "placement overlap results are UNPROVEN until: "
            "python .claude/scripts/pcbmetrics.py bodies")


def drift_verdict(returncode: int, out: str):
    """Parse `edabridge.py --check`. Pure, so it is testable both ways.

    The signal is a DRIFT line, not the exit code alone -- an earlier version
    keyed on the string "0 issue" and warned on the CLEAN output ("drift
    check: clean"), i.e. it fired on the good case, which is how a check
    becomes noise people learn to skip.
    """
    out = (out or "").strip()
    drifted = [ln.strip() for ln in out.splitlines()
               if ln.strip().startswith("DRIFT")]
    if returncode == 0 and not drifted:
        return ("pass", "vendored bridge forks match", None)
    return ("warn", drifted[0] if drifted else (out or "drift check failed"),
            "a vendored copy has diverged from .claude/scripts/edabridge.py "
            "-- reconcile before trusting skill scripts")


def check_fork_drift():
    try:
        import subprocess
        r = subprocess.run([sys.executable, str(HERE / "edabridge.py"),
                            "--check"], capture_output=True, text=True,
                           timeout=30)
    except Exception as e:                              # noqa: BLE001
        return ("warn", f"drift check did not run: {e}", None)
    return drift_verdict(r.returncode, r.stdout)


CHECKS = [
    ("bridge",     "bridge http",     check_bridge,          []),
    ("gateway",    "easyeda gateway", check_gateway,         ["bridge"]),
    ("window",     "single window",   check_single_window,   ["gateway"]),
    ("document",   "active document", check_active_document, ["gateway"]),
    ("board",      "board identity",  check_board_identity,  ["document"]),
    ("watcher",    "local edits",     check_watcher,         []),
    ("preview",    "preview server",  check_preview,         []),
    ("symbols",    "symbol cache",    check_symbol_cache,    []),
    ("footprints", "footprint cache", check_footprint_cache, []),
    ("drift",      "script drift",    check_fork_drift,      []),
]


def main() -> int:
    console_utf8()
    results = []
    for cid, label, fn, needs in CHECKS:
        blocked = next((n for n in needs
                        if next((r for r in results if r["id"] == n),
                                {}).get("status") != "pass"), None)
        if blocked:
            results.append({"id": cid, "label": label, "status": "skip",
                            "detail": f"blocked by {blocked}", "fix": None})
            continue
        try:
            status, detail, fix = fn()
        except Exception as e:                          # noqa: BLE001
            status, detail, fix = "fail", f"{type(e).__name__}: {e}", None
        results.append({"id": cid, "label": label, "status": status,
                        "detail": detail, "fix": fix})

    fails = [r for r in results if r["status"] == "fail"]
    warns = [r for r in results if r["status"] == "warn"]
    code = 1 if fails else (2 if warns else 0)

    if AS_JSON:
        print(json.dumps({"ok": code == 0, "exitCode": code,
                          "results": results, "state": state}, indent=1))
        return code

    mark = {"pass": "ok  ", "fail": "FAIL", "warn": "warn", "skip": "--  "}
    print(f"\n  EasyEDA chain check -- {BRIDGE}\n")
    for r in results:
        if QUIET and r["status"] == "pass":
            continue
        print(f"  {mark[r['status']]}  {r['label']:<18} {r['detail']}")
        if r["fix"]:
            print(f"        -> {r['fix']}")
    verdict = (f"{len(fails)} blocking failure(s)" if fails else
               f"{len(warns)} warning(s), chain usable" if warns else
               "chain healthy end to end")
    print(f"\n  VERDICT: {verdict}\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
