#!/usr/bin/env python3
"""schwatch.py -- EasyEDA is the source of truth; keep the local copy honest.

The co-editing loop had a hole: nothing NOTICED when the user edited the
sheet. `schsync changes` could see edits, but only when something thought to
ask, and a full pull costs ~30 s -- far too expensive to poll. So the local
mirror silently rotted between runs and the agent worked from stale data.

This is the detector. It polls a CHEAP fingerprint (schsync.fingerprint: one
bridge call, hashes computed inside the app, ~40 bytes on the wire), and only
when the hash actually moves -- and then holds still for `--settle` seconds,
so it does not fire mid-drag -- does it pay for a full sync:

    schematic (documentType 1)   pull -> boards/<b>/live.json
                                 diff vs baseline.json -> changes.json
                                 render -> live-preview.svg
                                 append -> edits.jsonl   (the edit journal)
    pcb       (documentType 3)   POST /api/refresh so the panel re-extracts

Every cycle publishes to the preview panel (POST /api/live), which is what
turns this into a UI: the panel shows "in sync" / "N local edits" live.

    python .claude/scripts/schwatch.py watch --board stratos2-avionics
    python .claude/scripts/schwatch.py status      # instant, NO bridge call
    python .claude/scripts/schwatch.py once  --board stratos2-avionics
    python .claude/scripts/schwatch.py pause / resume
    python .claude/scripts/schwatch.py rebaseline --board stratos2-avionics

`rebaseline` promotes live.json to baseline.json and re-diffs off-bridge --
the step that CLEARS "N local edits" after those edits have been folded into
the plan. It is only sound once the plan provably reproduces the sheet
(schlayout --absorb printing `exact: N/N`); the panel's "Absorb into plan"
runs it as the last step of that chain. Run it by hand and you are asserting
that guarantee yourself.

`status` is the one to run at the START of a turn: it reads the state file
only, so it costs nothing and answers "has the user touched the board since I
last looked?" before any plan is trusted.

Only the ACTIVE document is visible to the API (`getDocumentSource` returns
whatever tab is focused), so the watcher tracks documents by uuid and simply
reports which one it is currently able to see. Editing a document it has
never been told about is recorded, not guessed at.
"""
from __future__ import annotations

import json
import pathlib
import sys
import time
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

REPO = HERE.parent.parent
TMP = REPO / ".tmp" / "schwatch"
STATE = TMP / "state.json"
PAUSE = TMP / "pause"
BOARDS = REPO / "boards"

import schsync                                             # noqa: E402
from schsync import console_utf8                           # noqa: E402
from edabridge import BridgeDisconnected                   # noqa: E402

DOC_SCH, DOC_PCB = 1, 3
DOC_KIND = {DOC_SCH: "schematic", DOC_PCB: "pcb", 4: "footprint"}
PANEL = "http://localhost:3737"


# ------------------------------------------------------------ state file --

def _blank() -> dict:
    return {"updatedAt": None, "bridge": "unknown", "paused": False,
            "active": None, "docs": {}, "boards": {}}


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _blank()


def save_state(st: dict) -> None:
    TMP.mkdir(parents=True, exist_ok=True)
    st["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    STATE.write_text(json.dumps(st, indent=1), encoding="utf-8")


def publish(st: dict, panel: str = PANEL) -> None:
    """Push the watcher state to the preview panel. Never fatal."""
    try:
        req = urllib.request.Request(
            f"{panel}/api/live", method="POST",
            data=json.dumps(st).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=4).read()
    except (urllib.error.URLError, OSError):
        pass            # panel not running; the state file is still the truth


def panel_refresh(panel: str = PANEL) -> bool:
    try:
        req = urllib.request.Request(
            f"{panel}/api/refresh", method="POST", data=b"{}",
            headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=90).read()
        return True
    except (urllib.error.URLError, OSError):
        return False


# ----------------------------------------------------------------- sync --

def board_dir(name: str) -> pathlib.Path:
    return BOARDS / name


def identity_path(board: str) -> pathlib.Path:
    return board_dir(board) / "board.json"


def load_identity(board: str) -> dict:
    """Tracked board<->document binding, or {} if the board has none yet."""
    p = identity_path(board)
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}


def save_identity(board: str, slot: str, uuid: str) -> None:
    """Persist a learned binding into the board's own tracked source.

    The watcher's state.json lives in .tmp/ and is deletable by policy, but
    this binding is NOT regenerable -- it is learned from whatever document
    happened to be active. Losing it means the next run can bind the board to
    a different sheet, and live.json would then mirror a document the plan has
    nothing to do with. So the binding belongs with the board, in git.
    """
    p = identity_path(board)
    rec = load_identity(board)
    rec.setdefault("board", board)
    rec[slot] = uuid
    rec["learnedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(rec, indent=1) + "\n", encoding="utf-8")
    except OSError:
        pass          # a read-only board dir must not kill the watcher


def _sibling_page(bound_uuid: str, active_uuid: str) -> bool:
    """True when both uuids are pages of the SAME schematic (multi-page).

    One bridge call, cached per process; false on any doubt -- a wrong True
    here would mirror a foreign sheet, which is the exact disaster the
    binding exists to prevent."""
    global _SIBLINGS
    try:
        if _SIBLINGS is None:
            import json as _json
            from edabridge import ex
            raw = ex("return JSON.stringify(await "
                     "eda.dmt_Schematic.getCurrentSchematicInfo());",
                     timeout=20)
            info = _json.loads(raw) if raw else {}
            _SIBLINGS = {p["uuid"] for p in info.get("page") or []}
    except Exception:                              # noqa: BLE001
        return False
    return bound_uuid in _SIBLINGS and active_uuid in _SIBLINGS


_SIBLINGS: set | None = None


def claim(st: dict, board: str, uuid: str, dtype: int) -> str | None:
    """Map a live document uuid onto a board slot, or explain why not.

    Refusing to write another document's contents into this board's mirror
    matters more than convenience: a wrong claim would make live.json
    describe a sheet the plan has nothing to do with.

    boards/<board>/board.json is AUTHORITATIVE when it records the slot --
    a wiped .tmp/ must not let the board re-bind to whatever tab is open.
    """
    slot = "schUuid" if dtype == DOC_SCH else "pcbUuid"
    rec = st["boards"].setdefault(board, {})
    pinned = load_identity(board).get(slot)
    if pinned and pinned != uuid and dtype == DOC_SCH \
            and _sibling_page(pinned, uuid):
        # multi-page schematic: any page of the bound schematic is ours --
        # the mirror follows the ACTIVE page (live.json carries which)
        return None
    if pinned and pinned != uuid:
        return (f"active {DOC_KIND.get(dtype, dtype)} {uuid[:8]} is not "
                f"{board}'s ({pinned[:8]}, pinned in board.json) -- "
                f"not mirroring it")
    if pinned:
        rec[slot] = pinned
        rec.setdefault("name", board)
        return None
    if not rec.get(slot):
        rec[slot] = uuid
        rec.setdefault("name", board)
        save_identity(board, slot, uuid)
        return None
    if rec[slot] != uuid:
        return (f"active {DOC_KIND.get(dtype, dtype)} {uuid[:8]} is not "
                f"{board}'s ({rec[slot][:8]}) -- not mirroring it")
    save_identity(board, slot, uuid)   # backfill boards bound before board.json
    return None


def sync_schematic(board: str, fp: dict) -> dict:
    """Full pull + diff + local render. The expensive path, run rarely."""
    bd = board_dir(board)
    bd.mkdir(parents=True, exist_ok=True)
    live = schsync.pull()
    # Stamp the mirror with the document it came from. Without this, live.json
    # is a faithful copy of SOME sheet with no record of which -- and a
    # mis-binding is then undetectable downstream (absorb reads live.json).
    live["doc"] = {"uuid": fp.get("uuid", ""),
                   "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    (bd / "live.json").write_text(json.dumps(live, indent=1), encoding="utf-8")

    base_path = baseline_path(board, fp.get("uuid", ""))
    changes: list[dict] = []
    if base_path.is_file():
        base = json.loads(base_path.read_text(encoding="utf-8"))
        changes = schsync.changes_structured(base, live)
    payload = {"board": board, "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
               "hash": fp["hash"], "baseline": base_path.is_file(),
               "counts": {"parts": len(live["parts"]),
                          "markers": len(live["markers"]),
                          "wires": len(live["wires"]),
                          "nets": len(live.get("netlist") or {})},
               "changes": changes}
    (bd / "changes.json").write_text(json.dumps(payload, indent=1),
                                     encoding="utf-8")

    # The edit JOURNAL. changes.json is "what differs from the baseline right
    # now" and is overwritten; this is the history, so a sequence of small
    # edits is still readable after the fact.
    if changes:
        with (bd / "edits.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": payload["at"], "hash": fp["hash"],
                                 "changes": changes}) + "\n")

    svg_note = ""
    try:
        import schlive
        svg = schlive.render_live(live, changes)
        (bd / "live-preview.svg").write_text(svg, encoding="utf-8")
    except Exception as exc:                               # noqa: BLE001
        svg = None
        svg_note = f"live render failed: {type(exc).__name__}: {exc}"

    # Page-addressed copies: the panel's page switcher serves these straight
    # from disk so flipping pages is instant (no app round-trip). The
    # unsuffixed files stay the "most recent sync" for everything single-page.
    u8 = (fp.get("uuid") or "")[:8]
    if u8:
        (bd / f"live-{u8}.json").write_text(
            json.dumps(live, indent=1), encoding="utf-8")
        (bd / f"changes-{u8}.json").write_text(
            json.dumps(payload, indent=1), encoding="utf-8")
        if svg is not None:
            (bd / f"live-preview-{u8}.svg").write_text(svg, encoding="utf-8")

    return {"ok": True, "counts": payload["counts"], "changes": changes,
            "note": svg_note}


def sync_pcb(board: str, panel: str) -> dict:
    """Mirror the live PCB to the board's SNAPSHOT (and poke the :3737 panel).

    The :3838 hub (kicadpreview.py in EasyEDA mode) is a file watcher by design -- it
    never calls the bridge -- and draws the board from `boards/<b>/<b>.snapshot.json`,
    the same file the placement gates read. So a hand edit in EasyEDA reaches the hub
    only if something writes that file: this does, through placescore's `--save`, when
    the watcher sees the PCB document's fingerprint change and settle (user, 2026-09-17:
    "will the hub also auto update?"). The :3737 panel keeps its own extraction, so it
    still just gets the refresh."""
    import os
    import subprocess
    bd = board_dir(board)
    snap = bd / f"{board}.snapshot.json"
    r = subprocess.run([sys.executable, str(HERE / "placescore.py"), "--board", board,
                        "--save", str(snap)], capture_output=True, text=True,
                       cwd=str(HERE.parent.parent), env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    ok_snap = r.returncode == 0 and snap.is_file()

    # ...and the COPPER, which the snapshot does not carry. placescore records
    # parts and the outline; a routed board is invisible in the hub without
    # this, and "the hub is not updating" is what that looks like from outside
    # (user, 2026-09-20). boardview_k reads it through --geom.
    ok_cu, cu_counts = False, {}
    try:
        import coppersnap                                   # noqa: PLC0415
        cu_counts = coppersnap.capture(board)
        ok_cu = True
    except Exception as e:                                  # noqa: BLE001
        cu_err = str(e)[:160]

    ok_panel = panel_refresh(panel)
    note = []
    if not ok_cu:
        note.append("copper not written: " + locals().get("cu_err", "?"))
    if not ok_snap:
        note.append("snapshot not written: " + (r.stderr or r.stdout or "placescore failed").strip()[-200:])
    if not ok_panel:
        note.append("preview server not running; :3737 PCB mirror not refreshed")
    counts = {}
    if ok_snap:
        try:
            s = json.loads(snap.read_text(encoding="utf-8"))
            counts = {"parts": len(s.get("components") or [])}
            if ok_cu:
                counts["tracks"] = cu_counts.get("segs", 0)
                counts["vias"] = cu_counts.get("vias", 0)
                counts["pours"] = cu_counts.get("pours", 0)
        except Exception:                                  # noqa: BLE001
            pass
    return {"ok": ok_snap, "counts": counts, "changes": [], "note": "; ".join(note)}


def baseline_path(board: str, page_uuid: str) -> pathlib.Path:
    """The baseline file for a page: baseline.json for the BOUND page (page 1,
    compat with everything that predates multi-page), baseline-<uuid8>.json
    for its sibling pages. Diffing a page against another page's baseline
    reports the entire sheet as edits (verified: 297 phantom edits)."""
    bd = board_dir(board)
    bound = load_identity(board).get("schUuid")
    if not page_uuid or not bound or page_uuid == bound:
        return bd / "baseline.json"
    return bd / f"baseline-{page_uuid[:8]}.json"


def redo_diff(st: dict, board: str) -> None:
    """Re-diff the cached live.json against a CHANGED baseline.

    Costs nothing on the bridge -- both files are already on disk. Exists
    because absorbing edits into the plan and re-baselining does not touch
    the sheet, so the document hash never moves and the watcher would keep
    serving its old verdict forever.
    """
    bd = board_dir(board)
    try:
        live = json.loads((bd / "live.json").read_text(encoding="utf-8"))
        bpath = baseline_path(board, (live.get("doc") or {}).get("uuid", ""))
        base = json.loads(bpath.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    changes = schsync.changes_structured(base, live)
    try:
        payload = json.loads((bd / "changes.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        payload = {"board": board}
    payload["changes"] = changes
    payload["at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    # this diff WAS against a baseline (the read above would have returned
    # otherwise); a payload from before the first rebaseline still says false
    payload["baseline"] = True
    (bd / "changes.json").write_text(json.dumps(payload, indent=1),
                                     encoding="utf-8")
    # ...and the PAGE-addressed copies sync_schematic writes beside it. Without
    # them a multi-page board's per-page verdict (the :3838 hub's page tabs,
    # the :3737 page switcher) kept the pre-rebaseline edit count for ever:
    # nothing re-pulls a page whose document hash never moved.
    u8 = ((live.get("doc") or {}).get("uuid") or "")[:8]
    if u8:
        (bd / f"changes-{u8}.json").write_text(json.dumps(payload, indent=1),
                                               encoding="utf-8")
    rec = st["boards"].setdefault(board, {})
    rec["changes"] = len(changes)
    rec["absorb"] = sorted({c["absorb"] for c in changes})
    try:
        import schlive
        svg = schlive.render_live(live, changes)
        (bd / "live-preview.svg").write_text(svg, encoding="utf-8")
        if u8:
            (bd / f"live-preview-{u8}.svg").write_text(svg, encoding="utf-8")
    except Exception:                                      # noqa: BLE001
        pass


def do_sync(st: dict, board: str, fp: dict, panel: str) -> dict:
    dtype = fp["type"]
    if dtype not in (DOC_SCH, DOC_PCB):
        return {"ok": False, "changes": [],
                "note": f"active document is a {DOC_KIND.get(dtype, dtype)};"
                        " nothing to mirror"}
    refused = claim(st, board, fp["uuid"], dtype)
    if refused:
        return {"ok": False, "changes": [], "note": refused}
    if dtype == DOC_SCH:
        return sync_schematic(board, fp)
    return sync_pcb(board, panel)


# ----------------------------------------------------------------- loop --

def cycle(st: dict, board: str, settle: float, panel: str,
          force: bool = False, min_sync: float = 30.0) -> bool:
    """One poll. Returns True when a full sync ran this cycle.

    `min_sync` is a floor between full pulls. It exists because the
    fingerprint's stability on a real document could not be proven here (no
    document could be opened over the API in local-projects mode -- see
    `verify`). If the serialiser turns out to be noisy, this bounds the cost
    to one pull per min_sync instead of a continuous storm, and the
    noise counter below widens the floor further on its own.
    """
    if PAUSE.is_file() and not force:
        st["bridge"] = "paused"
        st["paused"] = True
        return False
    st["paused"] = False

    try:
        fp = schsync.fingerprint()
    except BridgeDisconnected as exc:
        st["bridge"] = "disconnected"
        st["error"] = str(exc).split("\n", 1)[0]
        return False
    except Exception as exc:                               # noqa: BLE001
        st["bridge"] = "error"
        st["error"] = f"{type(exc).__name__}: {exc}"
        return False

    st["bridge"] = "ok"
    st.pop("error", None)
    # documentType -1 is the project-list / home tab (uuid "tab_page1"), not a
    # document -- there is nothing to mirror and nothing to fingerprint.
    if not fp["uuid"] or fp["type"] <= 0:
        st["active"] = None
        st["bridge"] = "no-document"
        return False

    now = time.time()
    d = st["docs"].setdefault(fp["uuid"], {
        "hash": None, "syncedHash": None, "lastChangeAt": 0})
    d["type"] = fp["type"]
    d["kind"] = DOC_KIND.get(fp["type"], str(fp["type"]))
    d["name"] = fp["name"]
    d["bytes"] = fp["bytes"]
    st["active"] = fp["uuid"]

    if fp["hash"] != d["hash"]:
        d["hash"] = fp["hash"]
        d["lastChangeAt"] = now
        d["dirty"] = d["syncedHash"] is not None
        if not force:
            return False        # let it settle before paying for a full pull

    # The verdict also goes stale when the BASELINE moves rather than the
    # sheet: re-baselining left the watcher reporting "144 local edits"
    # indefinitely, because the document hash had not changed so nothing
    # re-diffed. A baseline change needs no new pull -- re-diff the live.json
    # we already have.
    stale = False
    bpath = board_dir(board) / "baseline.json"
    try:
        bstamp = bpath.stat().st_mtime_ns
    except OSError:
        bstamp = 0
    rec0 = st["boards"].setdefault(board, {})
    if rec0.get("baselineStamp") != bstamp:
        rec0["baselineStamp"] = bstamp
        stale = rec0.get("changes") is not None    # not the first ever sync
    if stale and fp["type"] == DOC_SCH:
        redo_diff(st, board)

    # `force` (the `once` command / the panel's "Check now") means "tell me
    # what is on the sheet NOW", so it re-syncs even when the content hash is
    # unchanged. Without that, changes.json silently kept a verdict computed
    # by an older comparator and no amount of re-running would refresh it.
    if not force and (d["hash"] == d["syncedHash"]
                      or (now - d["lastChangeAt"]) < settle):
        return False
    if not force and d.get("failedHash") == d["hash"]:
        return False                    # already tried this exact content
    floor = min_sync * (1 + d.get("noise", 0))
    if not force and (now - d.get("syncedEpoch", 0)) < floor:
        return False

    res = do_sync(st, board, fp, panel)
    # A hash that moved while the CONTENT did not means the fingerprint is
    # noisier than the sheet. Widen the floor rather than pull every cycle
    # forever; three quiet syncs in a row reset it.
    if res.get("ok") and fp["type"] == DOC_SCH:
        if not res["changes"] and d.get("syncedHash") is not None:
            d["noise"] = min(d.get("noise", 0) + 1, 10)
        else:
            d["noise"] = 0
    d["syncedEpoch"] = now
    d["syncedHash"] = d["hash"]         # never retry-hammer the same content
    d["dirty"] = False
    d["syncedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    d["note"] = res.get("note", "")
    if not res.get("ok"):
        d["failedHash"] = d["hash"]
    else:
        d.pop("failedHash", None)
    rec = st["boards"].setdefault(board, {})
    if res.get("ok") and fp["type"] == DOC_SCH:
        rec["changes"] = len(res["changes"])
        rec["absorb"] = sorted({c["absorb"] for c in res["changes"]})
        rec["counts"] = res.get("counts", {})
        rec["syncedAt"] = d["syncedAt"]
    return True


def verify(samples: int = 5, gap: float = 3.0) -> int:
    """Is the document fingerprint STABLE when nothing is being edited?

    The whole watcher rests on this: if EasyEDA's serialiser embedded a
    timestamp, or reordered records run to run, the hash would move on every
    poll and the watcher would pull continuously. It could not be checked
    while no document was open (the project list cannot be opened over the
    API in local-projects mode), so it is a command rather than an
    assumption -- run it once with a sheet open.
    """
    console_utf8()
    seen = []
    for i in range(samples):
        try:
            fp = schsync.fingerprint()
        except Exception as exc:                           # noqa: BLE001
            print(f"FAIL - {type(exc).__name__}: {exc}")
            return 2
        if fp["type"] <= 0:
            print("no document open (documentType -1 = project list).")
            print("  Open a schematic or PCB in EasyEDA, then re-run.")
            return 2
        seen.append(fp["hash"])
        print(f"  {i + 1}/{samples}  {fp['name'] or fp['uuid'][:8]}  "
              f"type={fp['type']}  {fp['bytes']} bytes  hash={fp['hash']}")
        if i < samples - 1:
            time.sleep(gap)
    if len(set(seen)) == 1:
        print("\nSTABLE - the hash held still across "
              f"{samples} polls / {(samples - 1) * gap:.0f}s.")
        print("  Now nudge something in EasyEDA and re-run: the hash MUST "
              "change, or edits would go unnoticed.")
        return 0
    print(f"\nUNSTABLE - {len(set(seen))} distinct hashes with no edit.")
    print("  Either the sheet really is changing, or the serialiser is "
          "noisy. If noisy, raise --settle and --min-sync; the watcher also "
          "backs off on its own when syncs find no changes.")
    return 1


def watch(board: str, interval: float, settle: float, idle: float,
          panel: str, min_sync: float = 30.0) -> int:
    st = load_state()
    st["board"] = board
    print(f"schwatch: {board} -- poll {interval}s, settle {settle}s "
          f"(idle backoff {idle}s). Ctrl-C to stop.")
    quiet_since = time.time()
    while True:
        try:
            synced = cycle(st, board, settle, panel,
                           min_sync=min_sync)
        except KeyboardInterrupt:
            raise
        except Exception as exc:                           # noqa: BLE001
            st["bridge"] = "error"
            st["error"] = f"{type(exc).__name__}: {exc}"
            synced = False
        save_state(st)
        publish(st, panel)
        if synced:
            rec = st["boards"].get(board, {})
            n = rec.get("changes", 0)
            note = st["docs"].get(st.get("active") or "", {}).get("note", "")
            print(f"  synced {time.strftime('%H:%M:%S')} -- "
                  f"{n} change(s) vs baseline{'  ' + note if note else ''}")
            quiet_since = time.time()
        else:
            active = st["docs"].get(st.get("active") or "", {})
            if active.get("hash") != active.get("syncedHash"):
                quiet_since = time.time()      # user is mid-edit: stay fast
        # Back off while nothing is happening so an idle watcher is not
        # serialising the whole document every few seconds all day.
        wait = interval if (time.time() - quiet_since) < 300 else idle
        try:
            time.sleep(wait)
        except KeyboardInterrupt:
            break
    return 0


# ----------------------------------------------------------------- main --

def print_status(st: dict) -> int:
    board = st.get("board") or "-"
    print(f"schwatch state ({st.get('updatedAt') or 'never run'})")
    print(f"  bridge : {st.get('bridge')}"
          + (f"  [{st['error']}]" if st.get("error") else ""))
    if st.get("paused"):
        print("  PAUSED (agent is writing; delete .tmp/schwatch/pause "
              "or run `schwatch resume`)")
    active = st.get("active")
    for uuid, d in st.get("docs", {}).items():
        mark = "*" if uuid == active else " "
        pend = "" if d.get("hash") == d.get("syncedHash") else "  <- UNSYNCED"
        print(f" {mark} {d.get('kind', '?'):9} {d.get('name') or uuid[:8]:28}"
              f" synced {d.get('syncedAt') or 'never'}{pend}")
        if d.get("note"):
            print(f"      note: {d['note']}")
    rec = st.get("boards", {}).get(board, {})
    n = rec.get("changes")
    if n is None:
        print(f"  board {board}: no sync yet")
        return 0
    if n:
        print(f"  board {board}: {n} LOCAL EDIT(S) vs baseline "
              f"({', '.join(rec.get('absorb') or [])}) -- read "
              f"boards/{board}/changes.json before regenerating")
    else:
        print(f"  board {board}: in sync with baseline")
    return 1 if n else 0


def main(argv: list[str]) -> int:
    console_utf8()
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd = argv[1]
    # `rebaseline -h` used to RUN a rebaseline on the remembered board: an unknown flag was
    # ignored and the board defaulted to whichever one state.json last named. On 2026-11-29
    # that silently promoted stratos2-comms' live.json (40 hand-added parts, 818 unabsorbed
    # edits) to its baseline, hiding the edits from the co-editing guard until it was restored
    # from git. Help is help, unknown flags are errors, and a WRITE names its board.
    if cmd in ("-h", "--help", "help") or "-h" in argv[2:] or "--help" in argv[2:]:
        print(__doc__)
        return 0
    known = {"--board", "--panel", "--note", "--samples", "--gap", "--interval", "--settle",
             "--idle", "--min-sync"}
    bad = [a for a in argv[2:] if a.startswith("-") and a not in known]
    if bad:
        print(f"unknown option(s) {bad}; known: {sorted(known)}")
        return 2
    if cmd == "rebaseline" and "--board" not in argv:
        print("rebaseline overwrites a board's baseline: pass --board <b> explicitly")
        return 2

    def opt(flag, dflt):
        return argv[argv.index(flag) + 1] if flag in argv else dflt

    board = opt("--board", load_state().get("board") or "stratos2-avionics")
    panel = opt("--panel", PANEL)

    if cmd == "status":
        return print_status(load_state())

    if cmd == "pause":
        TMP.mkdir(parents=True, exist_ok=True)
        PAUSE.write_text(opt("--note", "agent is writing"), encoding="utf-8")
        print("watcher paused")
        return 0

    if cmd == "resume":
        PAUSE.unlink(missing_ok=True)
        print("watcher resumed")
        return 0

    if cmd == "once":
        st = load_state()
        st["board"] = board
        # A one-shot must not be defeated by its own settle window: the
        # caller is asking "what is there NOW", not watching a stream.
        cycle(st, board, settle=0.0, panel=panel, force=True)
        save_state(st)
        publish(st, panel)
        return print_status(st)

    if cmd == "sync-pages":
        # Mirror EVERY page of the bound schematic in one pass (activate ->
        # sync -> cache, page by page), then restore whatever document was
        # active. Feeds the panel's instant page switcher; the app's tab
        # visibly cycles while this runs -- it is a user-initiated action.
        from edabridge import ex
        cur = ex("const i = await eda.dmt_SelectControl"
                 ".getCurrentDocumentInfo(); return i && i.uuid;", timeout=30)
        bound = load_identity(board).get("schUuid")
        if bound and cur != bound:
            ex(f"return await eda.dmt_EditorControl.openDocument('{bound}');",
               timeout=45)
            time.sleep(2)
        raw = ex("return JSON.stringify(await "
                 "eda.dmt_Schematic.getCurrentSchematicInfo());", timeout=30)
        pages = (json.loads(raw) if raw else {}).get("page") or []
        if not pages:
            print("no pages found -- is the bound schematic open?")
            return 2
        st = load_state()
        st["board"] = board
        for pg in pages:
            ex("return await eda.dmt_EditorControl.openDocument("
               f"'{pg['uuid']}');", timeout=45)
            time.sleep(2.5)
            cycle(st, board, settle=0.0, panel=panel, force=True)
            print(f"  synced page {pg['name']} ({pg['uuid'][:8]})")
        if cur and cur != pages[-1]["uuid"]:
            ex(f"return await eda.dmt_EditorControl.openDocument('{cur}');",
               timeout=45)
        save_state(st)
        publish(st, panel)
        return print_status(st)

    if cmd == "rebaseline":
        # Promote the cached live.json to the baseline. ONLY sound after the
        # plan has been proven to reproduce that sheet exactly -- otherwise
        # this silently forgets edits a regenerate would then revert. The
        # absorb endpoint calls it as the last step, after schlayout's
        # `exact: N/N` gate has passed.
        bd = board_dir(board)
        live_p = bd / "live.json"
        if not live_p.is_file():
            print(f"no live.json for {board} -- run `schwatch once` first")
            return 2
        # multi-page: the baseline belongs to the PAGE live.json mirrors
        _live = json.loads(live_p.read_text(encoding="utf-8"))
        base_p = baseline_path(board, (_live.get("doc") or {}).get("uuid", ""))
        base_p.write_text(live_p.read_text(encoding="utf-8"), encoding="utf-8")
        st = load_state()
        st["board"] = board
        redo_diff(st, board)
        save_state(st)
        publish(st, panel)
        n = st["boards"].get(board, {}).get("changes", 0)
        print(f"baseline <- live.json ({board}); {n} change(s) remaining")
        return 0

    if cmd == "verify":
        return verify(int(opt("--samples", "5")), float(opt("--gap", "3")))

    if cmd == "watch":
        return watch(board, float(opt("--interval", "4")),
                     float(opt("--settle", "6")),
                     float(opt("--idle", "20")), panel,
                     float(opt("--min-sync", "30")))

    print(f"unknown command {cmd!r}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
