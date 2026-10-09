#!/usr/bin/env python3
"""copperrebuild.py -- Tools > Copper Manager > Rebuild All, AND CLOSE IT AGAIN.

`rebuildCopperRegion()` returns some other pour's fills and rebuilds nothing, so
the only real rebuild is the Copper Manager's own "Rebuild All" button, driven
through the DOM. The half that kept being forgotten is the last step: the dialog
is MODAL over drawing, and EasyEDA answers every attempt to draw a track while
it is open with

    "You need to close the copper manager before drawing,
     whether to save and close immediately."

An ad-hoc version of this lived in `.tmp/cmrebuild.py` and left the dialog open
every time, which is how the owner ended up fighting that prompt through a
routing session (2026-09-20). Rebuilding copper is a normal step in the middle
of someone else's work, so it has to put the UI back exactly as it found it.

  python copperrebuild.py [--timeout 180] [--no-wait]
  python copperrebuild.py --close-only     # just clear a dialog that blocks drawing

Exit 0 once every pour reports fills and the dialog is gone.
"""
import argparse
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "skills" / "easyeda-ui-dom" / "scripts"))

OPEN_JS = """
// Every click is DEFERRED (setTimeout 0) and the script waits on its own clock:
// a synchronous clickEl on the menu blocked the bridge reply past its 30 s limit
// on 2026-10-04 (twice, window visible and focused, timers unthrottled), while the
// same click scheduled with setTimeout opened the menu at once.
const tools = findText('Tools', 60);
if (!tools) return 'no Tools menu';
setTimeout(() => clickEl(tools), 0);
await new Promise(r=>setTimeout(r, 900));
const cm = findText('Copper Manager...') || findText('Copper Manager…') || findText('Copper Manager');
if (!cm) { closeOverlay(); return 'no Copper Manager item'; }
setTimeout(() => clickEl(cm.parentElement), 0);
await new Promise(r=>setTimeout(r, 300));
return 'opened';
"""

REBUILD_JS = """
const btn = findText('Rebuild All');
if (!btn) return 'no Rebuild All button';
setTimeout(() => clickEl(btn), 0);
return 'clicked';
"""

# Close the Copper Manager by ITS OWN dialog, not by "the last Confirm button on
# the page". The first version clicked whichever Confirm came last in the DOM,
# which is not necessarily this dialog's, so the manager stayed open while the
# Rebuild All text had already gone -- the check said closed and the owner still
# could not draw (2026-09-20, twice).
CLOSE_JS = """
function boxOf(el) {
  let n = el;
  for (let i = 0; i < 12 && n; i++, n = n.parentElement)
    if (/lc_modal_dialog|lc_modal_dialog_box/.test(String(n.className || ''))) return n;
  return null;
}
let closed = [];
// 1. any Tips modal ("you need to close the copper manager") -- its Confirm IS
//    the save-and-close the app is offering
for (const t of document.querySelectorAll('[class*="lc-tips-modal"]')) {
  const box = boxOf(t);
  if (!box) continue;
  const b = [...box.querySelectorAll('button')].find(x => /Confirm|OK/.test((x.textContent||'').trim()));
  if (b) { clickEl(b); closed.push('tips'); }
}
// 2. the Copper Manager dialog itself, found by the button it contains
const reb = findText('Rebuild All');
if (reb) {
  const box = boxOf(reb);
  if (box) {
    const b = [...box.querySelectorAll('button')].find(x => /Confirm|OK|Close/.test((x.textContent||'').trim()));
    if (b) { clickEl(b); closed.push('manager'); }
    else {
      const x = box.querySelector('[class*="header_right_close"], [class*="close"]');
      if (x) { clickEl(x); closed.push('manager-x'); }
    }
  }
}
return closed.length ? closed.join('+') : 'nothing to close';
"""

# What the checks are actually looking at, measured 2026-09-20 rather than
# assumed twice:
#   * the Copper Manager is a PANEL, not a masked modal -- with it open the
#     modal mask is absent and only its own buttons are on screen
#     (Rebuild Selected / Rebuild All / Rule / Apply / Confirm / Cancel).
#     So "is the mask up" can never see it, and a check built on the mask
#     reports closed while the panel is open.
#   * the Tips prompt ("you need to close the copper manager before drawing")
#     IS a masked modal, and is a different thing.
# Both block drawing, so both are tested -- but the panel is found by its own
# button, which was right the first time.
STILL_OPEN_JS = """
const reb = findText('Rebuild All');
const panelUp = !!(reb && reb.getBoundingClientRect().width > 2);
const tips = [...document.querySelectorAll('[class*="lc-tips-modal"]')]
  .filter(e => e.getBoundingClientRect().width > 2).length;
return panelUp || tips > 0;
"""



# --------------------------------------------------------------- real clicks
# EasyEDA is React and IGNORES synthetic events on some widgets -- the skill doc
# says so, and this dialog is one of them. A synthetic Confirm tore the panel's
# DOM down while the app went on believing the Copper Manager was open, so every
# attempt to draw got "You need to close the copper manager before drawing" and
# every DOM check said closed. Three rounds of that (2026-09-20) before the cause
# was measured rather than guessed.
#
# So the close is driven by the OS: SetCursorPos + mouse_event on the button's
# real screen point. Page coordinates scale by devicePixelRatio, verified on this
# machine (dpr 2.25: screen 300,300 -> page 133,133), and the target is confirmed
# with elementFromPoint before the click so a bad mapping cannot land on the board.
PS_CLICK = (
    "Add-Type -Namespace W -Name U -MemberDefinition '"
    "[DllImport(\"user32.dll\")] public static extern bool SetCursorPos(int X, int Y);"
    "[DllImport(\"user32.dll\")] public static extern void mouse_event(uint f, uint dx, uint dy, uint d, System.IntPtr e);"
    "[DllImport(\"user32.dll\")] public static extern bool SetProcessDPIAware();"
    "'; [W.U]::SetProcessDPIAware() | Out-Null; [W.U]::SetCursorPos({x}, {y}) | Out-Null;"
    " Start-Sleep -Milliseconds 220;"
    " [W.U]::mouse_event(0x0002,0,0,0,[System.IntPtr]::Zero); Start-Sleep -Milliseconds 60;"
    " [W.U]::mouse_event(0x0004,0,0,0,[System.IntPtr]::Zero)"
)


def real_click(sx, sy):
    """One OS-level left click at a SCREEN point. Returns True if it ran."""
    import subprocess                                       # noqa: PLC0415
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                            "-Command", PS_CLICK.format(x=int(sx), y=int(sy))],
                           capture_output=True, text=True, timeout=30)
        return r.returncode == 0
    except Exception:                                        # noqa: BLE001
        return False


# Where the panel's own Confirm is, in SCREEN pixels, and whether that point
# really lands on it.
FIND_CONFIRM_JS = """
const reb = findText('Rebuild All');
if (!reb || reb.getBoundingClientRect().width < 2) return null;
let n = reb, box = null;
for (let i = 0; i < 14 && n; i++, n = n.parentElement)
  if (/lc_modal_dialog/.test(String(n.className || ''))) { box = n; break; }
if (!box) return null;
const b = [...box.querySelectorAll('button')].find(x => (x.textContent||'').trim() === 'Confirm');
if (!b) return null;
const q = b.getBoundingClientRect();
const cx = Math.round(q.x + q.width / 2), cy = Math.round(q.y + q.height / 2);
const hit = document.elementFromPoint(cx, cy);
const on = hit === b || b.contains(hit);
const d = window.devicePixelRatio || 1;
return {on: on, screen: [Math.round(cx * d), Math.round(cy * d)]};
"""


# The Copper Manager's own Confirm, found by the dialog that CONTAINS the text
# "Copper Manager" rather than by walking up from a button. Verified 2026-09-20:
# a synthetic click on THIS element closes the panel.
CM_CONFIRM_JS = """
let box = null;
for (const e of document.querySelectorAll('[class*="lc_modal_dialog_"]')) {
  if ((e.textContent || '').indexOf('Copper Manager') >= 0
      && e.getBoundingClientRect().width > 300) { box = e; break; }
}
if (!box) return 'no copper manager';
const b = [...box.querySelectorAll('button')]
    .find(x => (x.textContent || '').trim() === 'Confirm');
if (!b) return 'no Confirm';
clickEl(b);
return 'clicked';
"""


def close_it(ex):
    """Close whatever is blocking drawing, and VERIFY it closed after every try.

    History, because it cost the owner a whole routing session: the first
    version clicked "the last Confirm on the page" (not necessarily this
    dialog's), the second tested the modal MASK (the Copper Manager is a PANEL
    and has none), and the third preferred an OS-level real click on the
    grounds that "EasyEDA is React and ignores synthetic events".

    That third conclusion was WRONG, and measuring it rather than believing it
    is what finally closed the panel. On 2026-09-20 the cursor was proved to
    land exactly on Confirm (SetCursorPos -> GetCursorPos returns the same
    point, window at screen origin, dpr 2.25) and four real clicks changed
    nothing, while ONE synthetic click on the same button closed the panel.

    The defect was never which kind of click: it was that `real_click` reports
    success when the PowerShell exits 0, which says the click was SENT, not that
    it did anything -- and the loop therefore re-chose the real click every
    round and never fell through. A dispatch is not an outcome.

    So: synthetic first, real click only as a fallback, and the state is re-read
    after each attempt.
    """
    how = []
    for _ in range(5):
        if not (ex(STILL_OPEN_JS) or {}).get("result"):
            break
        r = (ex(CM_CONFIRM_JS) or {}).get("result")
        if r == "clicked":
            how.append("synthetic-cm")
            time.sleep(1.4)
            if not (ex(STILL_OPEN_JS) or {}).get("result"):
                break
        ex(CLOSE_JS)                       # Tips prompt, or another dialog
        how.append("synthetic")
        time.sleep(1.2)
        if not (ex(STILL_OPEN_JS) or {}).get("result"):
            break
        pt = (ex(FIND_CONFIRM_JS) or {}).get("result")
        if pt and pt.get("on") and real_click(*pt["screen"]):
            how.append("real-click")
            time.sleep(1.4)
    return "+".join(how) or "nothing to close"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--timeout", type=float, default=180.0,
                    help="seconds to wait for every pour to report fills")
    ap.add_argument("--no-wait", action="store_true",
                    help="close as soon as Rebuild All is clicked")
    ap.add_argument("--close-only", action="store_true",
                    help="do not rebuild: just clear a Copper Manager or Tips modal "
                         "that is blocking drawing")
    a = ap.parse_args(argv)

    from eda_ui import ex                                   # noqa: PLC0415
    from edabridge import exj, preflight                    # noqa: PLC0415

    if a.close_only:
        how = close_it(ex)
        still = bool((ex(STILL_OPEN_JS) or {}).get("result"))
        print(f"closed via {how}; blocking dialog still up: {still}")
        return 1 if still else 0

    r = ex(OPEN_JS)
    if (r or {}).get("result") != "opened":
        print(f"could not open the Copper Manager: {(r or {}).get('result')}")
        return 2
    time.sleep(3)
    r = ex(REBUILD_JS)
    if (r or {}).get("result") != "clicked":
        ex(CLOSE_JS)
        print(f"could not click Rebuild All: {(r or {}).get('result')}")
        return 2
    print("Rebuild All clicked")

    fills = None
    if not a.no_wait:
        preflight()
        js = ("const out=[]; for (const p of await eda.pcb_PrimitivePour.getAll()) { let n=0; "
              "try { const cr=await p.getCopperRegion(); const fl=cr?(cr.getState_PourFills?"
              "cr.getState_PourFills():cr.pourFills):null; n=fl?fl.length:0; } catch(e){ n=-1; } "
              "out.push([p.getState_Net(), n]); } return out;")
        deadline = time.time() + a.timeout
        while time.time() < deadline:
            rows = exj(js, timeout=300)
            if rows and all(n > 0 for _, n in rows):
                fills = rows
                break
            time.sleep(6)
        if fills is None:
            print("WARNING: not every pour reports fills within the timeout")

    # ALWAYS close, even if the wait timed out: a dialog left open blocks the
    # owner from drawing and the message does not say which tool left it there.
    how, still = close_it(ex), True
    still = bool((ex(STILL_OPEN_JS) or {}).get("result"))
    print(f"closed via {how}; blocking dialog still up: {still}")
    if fills:
        print("pours: " + ", ".join(f"{n}={k}" for n, k in fills))
    return 1 if still else 0


if __name__ == "__main__":
    sys.exit(main())
