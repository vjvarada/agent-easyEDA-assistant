"""Minimal client for the EasyEDA Pro bridge (localhost:49620).

Every helper here is deliberately thin: the bridge kills /execute at 30 s, so the
calling script is responsible for chunking its own work into short batches.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

BRIDGE = "http://localhost:49620"

# Document type ids used by dmt_* APIs.
DOC_SCH = 1
DOC_PCB = 3
DOC_FOOTPRINT = 4

MIL_PER_MM = 39.3700787


def mm(mil: float) -> float:
    return mil / MIL_PER_MM


def mil(mm_val: float) -> float:
    return mm_val * MIL_PER_MM


class BridgeError(RuntimeError):
    pass


class BridgeDisconnected(BridgeError):
    """The bridge or the EasyEDA gateway is down -- an ENVIRONMENTAL fault.

    Not a bug in the calling script. The fix is manual: start the bridge
    and/or click reconnect in EasyEDA (its port scan only runs at startup).
    """


_FIX_GATEWAY = (
    "EasyEDA gateway is not connected to the bridge. In EasyEDA Pro click "
    "'Agent Assistant -> Connect Bridge' (this repo's gateway) or "
    "'API Gateway -> Reconnect'. If EasyEDA is not running, start it -- the "
    "gateway auto-connects at startup."
)
_FIX_BRIDGE = (
    "bridge server is not running on localhost:49620. Start it with: "
    "node ~/.claude/skills/easyeda-api/scripts/bridge-server.mjs "
    "then reconnect the gateway inside EasyEDA."
)


def health() -> dict:
    with urllib.request.urlopen(f"{BRIDGE}/health", timeout=10) as r:
        return json.loads(r.read())


def preflight(quiet: bool = False) -> dict:
    """Fail fast, with instructions, if the live path is not fully up.

    Call this BEFORE a multi-call run mutates anything, so a dead gateway
    reads as the environmental blocker it is instead of a mid-run HTTP 500.

    A second connected EasyEDA window is a WARNING, not a failure: the chain
    still works, but every eda.* call lands in the ONE window the gateway
    registered, so a manual Ctrl+S in the other one saves a different document
    instance and the edits read as vanished. Pass quiet=True to suppress.
    """
    try:
        h = health()
    except (urllib.error.URLError, OSError) as e:
        raise BridgeDisconnected(_FIX_BRIDGE) from e
    if not h.get("edaConnected"):
        raise BridgeDisconnected(_FIX_GATEWAY)
    n = h.get("edaWindowCount") or 0
    if n > 1 and not quiet:
        print(f"WARNING: {n} EasyEDA windows are connected to the bridge -- "
              f"close all but one. Writes go to the registered window; a "
              f"Ctrl+S in the other saves a different document instance, so "
              f"edits look like they vanished.", file=sys.stderr)
    return h


def ex(code: str, timeout: int = 30):
    """Run JS in the live editor and return its value.

    `code` is a function body -- it must `return` whatever you want back.
    `timeout` is also forwarded to the bridge as timeoutMs so long-running
    calls (e.g. getNetlistFile on a 75-part sheet) survive past the gateway's
    default 30 s window (server clamps to 1-300 s).
    """
    body = json.dumps({"code": code,
                       "timeoutMs": int(timeout * 1000)}).encode()
    req = urllib.request.Request(
        f"{BRIDGE}/execute", data=body,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            payload = json.loads(r.read())
    except urllib.error.HTTPError as e:
        detail = e.read()[:800].decode(errors="replace")
        if "No EDA window connected" in detail:
            raise BridgeDisconnected(_FIX_GATEWAY) from e
        raise BridgeError(f"HTTP {e.code}: {detail}") from e
    except (urllib.error.URLError, OSError) as e:
        raise BridgeDisconnected(_FIX_BRIDGE) from e
    if payload.get("error"):
        raise BridgeError(str(payload["error"])[:800])
    return payload.get("result")


def exj(code: str, timeout: int = 30):
    """Same as ex(), but the JS is expected to return a JSON string."""
    r = ex(code, timeout=timeout)
    return json.loads(r) if isinstance(r, str) else r


def active_doc() -> dict:
    return ex("return await eda.dmt_SelectControl.getCurrentDocumentInfo();")


def ensure_doc(uuid: str, want_type: int, label: str = "") -> None:
    """Switch the editor to `uuid` if the wrong document is in front.

    pcb_* calls HTTP-500 while a schematic is active and vice versa, so any
    script that touches both sides must call this between phases.
    """
    info = active_doc() or {}
    if info.get("uuid") == uuid:
        return
    ex(f"return await eda.dmt_EditorControl.openDocument({json.dumps(uuid)});")
    info = active_doc() or {}
    if info.get("uuid") != uuid:
        raise BridgeError(
            f"could not switch to {label or uuid} (still on {info.get('uuid')})"
        )


def state_dir() -> Path:
    """Where captures/plans live. $PARTSWAP_DIR, else ./.partswap"""
    return Path(os.environ.get("PARTSWAP_DIR") or (Path.cwd() / ".partswap"))


def project_docs() -> dict:
    """The project's schematic + PCB uuids, written by `partswap.py docs`.

    Every script reads them from here rather than hard-coding, so the same
    tools work on the next board without editing.
    """
    cfg = state_dir() / "docs.json"
    if not cfg.exists():
        raise SystemExit(f"no {cfg}; run `partswap.py docs` first "
                         f"(once with the schematic open, once with the PCB)")
    d = json.loads(cfg.read_text(encoding="utf-8"))
    if not d.get("sch") or not d.get("pcb"):
        raise SystemExit(f"{cfg} needs both 'sch' and 'pcb' uuids")
    return d


def round_trip(sch: str, pcb: str, land_on: str = "pcb") -> None:
    """Force the editor to reload both documents.

    After `pcb_Document.importChanges()` pad nets read empty until the
    document is switched away from and back -- without this you will conclude
    the sync did nothing. See memory easyeda-importchanges-reads-stale.
    """
    ensure_doc(sch, DOC_SCH, "schematic")
    ensure_doc(pcb, DOC_PCB, "PCB")
    if land_on == "sch":
        ensure_doc(sch, DOC_SCH, "schematic")


def out(obj) -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(json.dumps(obj, indent=2, ensure_ascii=False))
