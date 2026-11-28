"""Minimal client for the EasyEDA Pro bridge (localhost:49620).

Canonical copy. New scripts should import this rather than re-deriving the
bridge contract:

    import sys, pathlib
    sys.path.insert(0, str(pathlib.Path(__file__).parents[2] / "scripts"))
    from edabridge import ex, exj, ensure_doc, DOC_PCB

Known duplicates, kept working and vendored in place -- if you change the
protocol here, change them too:
  .claude/skills/pcb-part-swap/scripts/edabridge.py   (identical fork)
  .claude/skills/pcb-bulk-select/scripts/pcb_layers.py    (own ex(), 120 s)
  .claude/skills/pcb-bulk-select/scripts/pcb_netcheck.py  (own ex(), 300 s)
  .claude/skills/pcb-bulk-select/scripts/pcb_attr.py      (inline urlopen)
  .claude/skills/easyeda-ui-dom/scripts/eda_ui.py         (inline urlopen)
Drift check: python .claude/scripts/edabridge.py --check

Every helper here is deliberately thin: the bridge kills /execute at 30 s, so the
calling script is responsible for chunking its own work into short batches.
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BRIDGE = "http://localhost:49620"

# Document type ids used by dmt_* APIs.
DOC_SCH = 1
DOC_PCB = 3
DOC_FOOTPRINT = 4

MIL_PER_MM = 39.3700787

# EasyEDA's "Found this device have been updated ... Update / Place / Cancel" modal.
# Any sch_PrimitiveComponent.create() of a device whose library version is newer
# than the project's copy opens it and WAITS; unanswered, the call hangs until the
# HTTP timeout, which ex() reports as "bridge not running" (2026-11-28/29: it stalled
# a schgen redraw AND a schlayout --measure). Wrap any JS that creates components:
#     code = UPDATE_PROMPT_WATCH_START + body + UPDATE_PROMPT_WATCH_STOP
# where body must not `return` directly -- set `__result` instead. The watcher clicks
# PLACE (keep the project's version: updating a device is a deliberate decision,
# never a side effect) and leaves the user's "Don't show again" setting alone.
UPDATE_PROMPT_WATCH_START = (
    "const __D = window.top.document; let __answered = 0, __result;"
    "const __watch = setInterval(() => {"
    "  const m = __D.querySelector('[class*=lc_modal_dialog_box]');"
    "  if (!m || !/device have been updated/i.test(m.innerText || '')) return;"
    "  const b = [...m.querySelectorAll('button, [role=button]')]"
    "    .find(x => (x.innerText || '').trim() === 'Place');"
    "  if (b) { b.click(); __answered++; }"
    "}, 250);"
    "try {"
)
UPDATE_PROMPT_WATCH_STOP = "} finally { clearInterval(__watch); } return __result;"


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


def out(obj) -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(json.dumps(obj, indent=2, ensure_ascii=False))


# Vendored forks that must stay protocol-compatible with this file.
_FORKS = ("skills/pcb-part-swap/scripts/edabridge.py",)


def _defs(src: str) -> dict:
    """Top-level function name -> source text, for drift comparison."""
    import ast

    tree = ast.parse(src)
    return {
        n.name: ast.unparse(n)
        for n in tree.body
        if isinstance(n, ast.FunctionDef) and not n.name.startswith("_")
    }


def _check() -> int:
    """Report forks whose shared helpers have drifted from this file.

    Only functions present in BOTH files are compared -- a fork is allowed to
    omit helpers it does not need, and this file is allowed to grow new ones.
    """
    import pathlib

    here = pathlib.Path(__file__).resolve()
    root = here.parent.parent  # .claude/
    mine = _defs(here.read_text(encoding="utf-8"))
    bad = 0

    for rel in _FORKS:
        p = root / rel
        if not p.is_file():
            print(f"MISSING {rel}")
            bad += 1
            continue
        theirs = _defs(p.read_text(encoding="utf-8"))
        shared = sorted(set(mine) & set(theirs))
        drifted = [n for n in shared if mine[n] != theirs[n]]
        if drifted:
            print(f"DRIFT {rel}: {', '.join(drifted)}")
            bad += 1
        else:
            print(f"ok    {rel} ({len(shared)} shared helpers match)")

    print("drift check: clean" if not bad else f"drift check: {bad} issue(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    if "--check" in sys.argv:
        raise SystemExit(_check())
    out(health())
