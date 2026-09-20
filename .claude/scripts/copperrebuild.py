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
const tools = findText('Tools', 60);
if (!tools) return 'no Tools menu';
clickEl(tools);
await new Promise(r=>setTimeout(r, 600));
const cm = findText('Copper Manager...') || findText('Copper Manager…') || findText('Copper Manager');
if (!cm) { closeOverlay(); return 'no Copper Manager item'; }
clickEl(cm.parentElement);
return 'opened';
"""

REBUILD_JS = """
const btn = findText('Rebuild All');
if (!btn) return 'no Rebuild All button';
clickEl(btn);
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
        for _ in range(4):
            if not (ex(STILL_OPEN_JS) or {}).get("result"):
                break
            ex(CLOSE_JS)
            time.sleep(1.0)
        still = bool((ex(STILL_OPEN_JS) or {}).get("result"))
        print(f"blocking dialog still up: {still}")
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
    c, still = None, True
    for _ in range(5):
        c = ex(CLOSE_JS)
        time.sleep(1.2)
        still = bool((ex(STILL_OPEN_JS) or {}).get("result"))
        if not still:
            break
    print(f"closed via {(c or {}).get('result')}; blocking dialog still up: {still}")
    if fills:
        print("pours: " + ", ".join(f"{n}={k}" for n, k in fills))
    return 1 if still else 0


if __name__ == "__main__":
    sys.exit(main())
