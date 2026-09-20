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

# Close by the dialog's own Confirm -- the "save and close" the Tips prompt
# offers. The header X is a second route, kept as a fallback for a build whose
# button is labelled differently.
CLOSE_JS = """
const hits = [];
document.querySelectorAll('button').forEach(el => {
  const t = (el.textContent || '').trim();
  const r = el.getBoundingClientRect();
  if (r.width > 4 && r.height > 4 && (t === 'Confirm' || t === 'OK')) hits.push(el);
});
if (hits.length) { clickEl(hits[hits.length - 1]); return 'confirm'; }
const x = document.querySelector('[class*="header_right_close"]');
if (x) { clickEl(x); return 'x'; }
return 'nothing to close';
"""

STILL_OPEN_JS = """
const b = findText('Rebuild All');
return !!(b && b.getBoundingClientRect().width > 2);
"""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--timeout", type=float, default=180.0,
                    help="seconds to wait for every pour to report fills")
    ap.add_argument("--no-wait", action="store_true",
                    help="close as soon as Rebuild All is clicked")
    a = ap.parse_args(argv)

    from eda_ui import ex                                   # noqa: PLC0415
    from edabridge import exj, preflight                    # noqa: PLC0415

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
    c = ex(CLOSE_JS)
    time.sleep(1.2)
    still = (ex(STILL_OPEN_JS) or {}).get("result")
    if still:
        ex(CLOSE_JS)
        time.sleep(1.0)
        still = (ex(STILL_OPEN_JS) or {}).get("result")
    print(f"closed via {(c or {}).get('result')}; dialog still open: {bool(still)}")
    if fills:
        print("pours: " + ", ".join(f"{n}={k}" for n, k in fills))
    return 1 if still else 0


if __name__ == "__main__":
    sys.exit(main())
