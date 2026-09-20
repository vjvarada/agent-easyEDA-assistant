#!/usr/bin/env python3
"""autoroute.py -- drive EasyEDA Pro's built-in Auto Route dialog from a script.

`pcb_Document.autoRouting()` DOES NOT EXIST on V3.2.149: the router is UI-only.
But the bridge's /execute runs inside the renderer, so the dialog can be driven
through the DOM -- verified 2026-09-18 on stratos2-comms tier 1 (10 nets, 37
pads, 88 segments, 0 vias, DRC clean). That run was ad-hoc; this is the tool.

THE THREE FACTS THAT EACH COST A RUN

1. The dialog RESETS to `All Nets` + all four copper layers on EVERY open.
   Nothing survives a Cancel or a completed run, and it does NOT read the
   ['RULE','AUTO_ROUTER','Common'] document record -- it OVERWRITES that record
   from its own widgets. So `netrules --install` configures the STORED settings
   and is worthless as protection. Every control is set here AFTER opening and
   read back BEFORE Run.
2. `Selected Nets` is the only real protection. A lock stops the router
   DELETING copper; it does not stop it ADDING a second path beside work that
   is already correct (2026-08-25, a complete parallel path on USB_DP/USB_DM,
   nothing deleted). Positive control beats an exclusion list -- the exclusion
   list is precisely the thing the dialog resets.
3. ONE routing layer forbids vias: the router cannot change layer, so it places
   none.

Also: the router refuses a board whose outline is a chain of LINEs ("Please draw
a board outline first!", dialog closes, nothing routed). It wants a closed
pcb_PrimitivePolyline on layer 11. That is checked here BEFORE the dialog opens,
so the failure is named rather than arriving as a mysterious toast.

  python autoroute.py --board B --probe            # open, dump controls, cancel
  python autoroute.py --board B --tier 4           # set up, read back, CANCEL
  python autoroute.py --board B --tier 4 --run     # ... and press Run
  python autoroute.py --board B --nets A,B --layers TOP --run

Default is a DRY RUN: every control is set, the state is read back, the dialog
is cancelled. Nothing moves until --run.
"""
import argparse
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / ".claude" / "skills" / "easyeda-ui-dom" / "scripts"))

LAYER_ROW = {"TOP": "Top Layer", "BOTTOM": "Bottom Layer",
             "INNER1": "Inner1", "INNER2": "Inner2"}

# clickEl on the Route menu THROWS while still opening the menu (one of the
# events it dispatches lands in a handler that raises; measured 2026-09-20, the
# bridge returns HTTP 500 and the dropdown is open anyway). An unguarded throw
# aborts this whole snippet between opening the menu and clicking the item, so
# the menu is left open and the caller sees a bare `None`. Each click is
# therefore wrapped: the exception is noise, the click is not.
OPEN_JS = """
const r = findText('Route', 60);
if (!r) return 'no Route menu';
try { clickEl(r); } catch (e) {}
await sleep(900);
const a = findText('Auto Routing...') || findText('Auto Routing\\u2026')
       || findText('Auto Routing');
if (!a) { try { closeOverlay(); } catch (e) {} return 'no Auto Routing item'; }
try { clickEl(a.parentElement || a); } catch (e) {}
await sleep(2400);
const up = [...document.querySelectorAll('[class*="lc_modal"]')]
    .filter(e => e.getBoundingClientRect().width > 200).length;
return up ? 'opened' : 'dialog did not appear';
"""

DLG = """
function dlg(){
  const c = [...document.querySelectorAll('[class*="lc_modal"]')]
      .filter(e => e.getBoundingClientRect().width > 200);
  return c.length ? c[c.length-1] : null;
}
"""

PROBE_JS = DLG + """
const d = dlg();
if (!d) return {err:'no dialog'};
const out = {radios: [], rows: [], buttons: []};
for (const i of d.querySelectorAll('input[type=radio]')) {
  const r = i.getBoundingClientRect();
  const p = i.closest('label') || i.parentElement;
  out.radios.push({y: Math.round(r.y), value: String(i.value), checked: i.checked,
                   label: p ? (p.textContent||'').trim().slice(0,40) : ''});
}
for (const tr of d.querySelectorAll('tr')) {
  const t = (tr.textContent||'').trim();
  const ic = tr.querySelector('i[class*="checkbox"]');
  if (!t || !ic) continue;
  out.rows.push({text: t.slice(0,30), active: /active/.test(String(ic.className||''))});
}
for (const b of d.querySelectorAll('button')) {
  const t = (b.textContent||'').trim();
  if (t) out.buttons.push(t);
}
return out;
"""

CANCEL_JS = DLG + """
const d = dlg();
if (!d) return 'no dialog';
const b = [...d.querySelectorAll('button')].find(x => /^Cancel$/i.test((x.textContent||'').trim()));
if (b) { clickEl(b); return 'cancelled'; }
const x = d.querySelector('[class*="header_right_close"], [class*="close"]');
if (x) { clickEl(x); return 'closed-x'; }
return 'no Cancel button';
"""

RUN_JS = DLG + """
const d = dlg();
if (!d) return 'no dialog';
const b = [...d.querySelectorAll('button')].find(x => (x.textContent||'').trim() === 'Run');
if (!b) return 'no Run button';
clickEl(b);
return 'run';
"""

STILL_JS = """
const c = [...document.querySelectorAll('[class*="lc_modal"]')]
    .filter(e => e.getBoundingClientRect().width > 200);
return c.length;
"""


def set_controls_js(layers, keep=True, selected=True, completion=True):
    """Set Routing Nets, Existing tracks/vias and the layer ticks."""
    want = json.dumps([LAYER_ROW[x] for x in layers])
    body = """
const d = dlg();
if (!d) return {err:'no dialog'};
const WANT = new Set(__WANT__);
const radios = [...d.querySelectorAll('input[type=radio]')];
const rows = {};
for (const i of radios) {
  const y = Math.round(i.getBoundingClientRect().y / 6) * 6;
  (rows[y] = rows[y] || []).push(i);
}
const ys = Object.keys(rows).map(Number).sort((a,b)=>a-b);
function pick(rowIdx, value){
  const g = rows[ys[rowIdx]];
  if (!g) return 'no row ' + rowIdx;
  const t = g.find(i => String(i.value) === String(value));
  if (!t) return 'no value ' + value + ' in row ' + rowIdx;
  clickEl(t.closest('label') || t.parentElement || t);
  return 'ok';
}
const res = {rowCount: ys.length};
res.routingNets = pick(0, __SEL__);
res.existing    = pick(2, __KEEP__);
res.strategy    = pick(3, __COMP__);
await sleep(350);

function layerRows(){
  const out = [];
  for (const tr of d.querySelectorAll('tr')) {
    const t = (tr.textContent||'').trim();
    const ic = tr.querySelector('i[class*="checkbox"]');
    if (!t || !ic) continue;
    out.push({t, ic, on: /active/.test(String(ic.className||''))});
  }
  return out;
}

// "All Layers" is a MASTER toggle. Leaving it ON can re-assert every child
// row, which is how a run went out with Inner1 and Inner2 ticked while this
// code believed it had unticked them. Clear the master FIRST, then tick only
// what is wanted, then re-read and repair -- up to three passes.
for (let pass = 0; pass < 3; pass++) {
  const all = layerRows().find(r => r.t === 'All Layers');
  if (all && all.on) { clickEl(all.ic); await sleep(250); }
  for (const r of layerRows()) {
    if (r.t === 'All Layers') continue;
    const should = WANT.has(r.t);
    if (r.on !== should) { clickEl(r.ic); await sleep(180); }
  }
  await sleep(250);
  const wrong = layerRows().filter(r =>
      r.t !== 'All Layers' && r.on !== WANT.has(r.t));
  res.layers = layerRows().map(r => [r.t, r.on]);
  res.passes = pass + 1;
  if (!wrong.length) break;
}
await sleep(350);
return res;
"""
    body = (body.replace("__WANT__", want)
                .replace("__SEL__", "1" if selected else "0")
                .replace("__KEEP__", "1" if keep else "0")
                .replace("__COMP__", "1" if completion else "0"))
    return DLG + body


MENU_CLICK_JS = """
const r = findText('Route', 60);
if (!r) return 'no Route menu';
try { clickEl(r); } catch (e) {}
return 'ok';
"""

ITEM_CLICK_JS = """
const a = findText('Auto Routing...') || findText('Auto Routing\\u2026')
       || findText('Auto Routing');
if (!a) return 'no item';
let n = a;
while (n && !/eda-menu-item_/.test(String(n.className || ''))) n = n.parentElement;
try { clickEl(n || a.parentElement || a); } catch (e) {}
return 'clicked';
"""

CLEAR_MENU_JS = """
try { closeOverlay(); } catch (e) {}
for (const t of ['keydown', 'keyup'])
  document.dispatchEvent(new KeyboardEvent(t, {key:'Escape', keyCode:27,
                                               which:27, bubbles:true}));
return [...document.querySelectorAll('[class*=eda-menu_]')]
    .filter(e => e.getBoundingClientRect().width > 50).length;
"""

MODAL_COUNT_JS = """
return [...document.querySelectorAll('[class*="lc_modal"]')]
    .filter(e => e.getBoundingClientRect().width > 200).length;
"""


def open_dialog(ex, tries=3):
    """Open Route > Auto Routing..., in SEPARATE bridge calls.

    Issued as one snippet, `clickEl` on the Route menu can HANG the renderer:
    the gateway then answers HTTP 500 and the caller sees a bare `None`, with
    the menu left open and the item never clicked. Split into one call per
    click the same sequence goes through -- so the hang is in holding the
    renderer across the menu transition, not in the click itself.

    The item must also be clicked on its `eda-menu-item_` ancestor. The text
    node findText returns is two levels below it, and clicking the text (or its
    immediate parent, which is `eda-menu-item-text_`) does nothing at all --
    silently, with the menu still open and no dialog.
    """
    import time as _t                                        # noqa: PLC0415
    for _ in range(tries):
        ex(CLEAR_MENU_JS)
        _t.sleep(0.4)
        ex(MENU_CLICK_JS)
        _t.sleep(1.4)
        r = (ex(ITEM_CLICK_JS) or {}).get("result")
        if r != "clicked":
            continue
        for _ in range(8):
            _t.sleep(0.8)
            if (ex(MODAL_COUNT_JS) or {}).get("result"):
                return "opened"
    return "dialog did not appear"


def select_nets(exj, nets):
    """Select the nets, and report how many primitives that actually got.

    THIS MUST RUN AFTER THE DIALOG IS OPEN. Opening it goes through a menu, and
    the menu-clearing step sends Escape -- which clears the CANVAS SELECTION.
    With `Selected Nets` chosen and nothing selected the router routes nothing
    and reports success: two runs came back +0 segments with every control read
    back correct, and the layers were blamed before the selection was measured.

    `pcb_Net.selectNet` also REPLACES rather than adds, so 28 nets in a loop
    leave one net selected; doCrossProbeSelect takes the whole list.
    """
    js = ("const N=%s; await eda.pcb_SelectControl.clearSelected();"
          "await eda.pcb_Net.unselectAllNets();"
          "const ok = await eda.pcb_SelectControl.doCrossProbeSelect("
          "  undefined, undefined, N, true, true);"
          "return {ok: !!ok, picked:(await eda.pcb_SelectControl."
          "getAllSelectedPrimitives_PrimitiveId()).length};" % json.dumps(nets))
    return exj(js, timeout=300)


def counts(exj):
    return exj("return {lines:(await eda.pcb_PrimitiveLine.getAllPrimitiveId()).length,"
               "vias:(await eda.pcb_PrimitiveVia.getAllPrimitiveId()).length};",
               timeout=300)


def tier_nets(board, tier):
    f = ROOT / "boards" / board / "routing-order.json"
    ro = json.loads(f.read_text(encoding="utf-8"))
    rows = ro["nets"]
    if not isinstance(rows, list):
        rows = [dict(net=k, **v) for k, v in rows.items()]
    return sorted(r["net"] for r in rows if str(r.get("tier")) == str(tier))


def unfinished(exj):
    """Nets the app itself still reports a disconnected pad on.

    A TIER is not a work list. On stratos2-comms tier 2 holds 12 nets and 11 of
    them are finished, so `--tier 2` would hand the router 11 completed nets --
    the exact thing `Selected Nets` exists to prevent, arriving through the
    option meant to enforce it. The router's own failure mode is ADDING a second
    path beside correct copper, and it does not need permission to do that to a
    net you selected.

    So the tier is intersected with the live Connection Error list, which is the
    app's own answer to "what is still open" rather than ours.
    """
    js = """
function flat(n, out){
  if (Array.isArray(n)) { for (const x of n) flat(x, out); return out; }
  if (n && n.list) { flat(n.list, out); return out; }
  if (n && n.errorType === 'Connection Error' && n.net) out.push(n.net);
  return out;
}
return [...new Set(flat(await eda.pcb_Drc.check(false, false, true), []))];
"""
    return set(exj(js, timeout=540) or [])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--board", required=True)
    ap.add_argument("--tier", help="route this tier of routing-order.json")
    ap.add_argument("--nets", help="comma list, instead of --tier")
    ap.add_argument("--layers", default="TOP,BOTTOM",
                    help="TOP,BOTTOM,INNER1,INNER2 -- ONE layer forbids vias")
    ap.add_argument("--all-in-tier", action="store_true",
                    help="with --tier: select the WHOLE tier, including nets "
                         "already complete. Almost never right -- the router's "
                         "failure mode is adding a second path beside correct "
                         "copper, and selecting a finished net invites exactly "
                         "that.")
    ap.add_argument("--run", action="store_true", help="press Run (default: cancel)")
    ap.add_argument("--probe", action="store_true", help="just dump the dialog")
    ap.add_argument("--dialog-open", action="store_true",
                    help="the Auto Route dialog is ALREADY open (you opened it "
                         "by hand): skip the menu drive and set the controls")
    ap.add_argument("--speed-first", action="store_true",
                    help="strategy = Speed first instead of Completion first. "
                         "Completion first appears to be ALL-OR-NOTHING: on "
                         "stratos2-comms it built 27 segments for 12 nets and "
                         "then rolled the whole batch back to the byte.")
    ap.add_argument("--timeout", type=float, default=600.0)
    a = ap.parse_args(argv)

    from eda_ui import ex                                     # noqa: PLC0415
    from edabridge import exj, preflight, DOC_PCB             # noqa: PLC0415
    preflight(DOC_PCB)

    layers = [x.strip().upper() for x in a.layers.split(",") if x.strip()]
    for x in layers:
        if x not in LAYER_ROW:
            print(f"unknown layer {x}; use {','.join(LAYER_ROW)}")
            return 2

    n = exj("const p = await eda.pcb_PrimitivePolyline.getAll();"
            "return (p||[]).filter(x=>x.getState_Layer()===11).length;", timeout=120)
    if not n:
        print("the board outline is not a closed polyline on layer 11 -- the router "
              "answers 'Please draw a board outline first!' and routes nothing.")
        return 2

    nets = []
    if a.nets:
        nets = [x.strip() for x in a.nets.split(",") if x.strip()]
    elif a.tier:
        nets = tier_nets(a.board, a.tier)
        if not a.all_in_tier:
            open_nets = unfinished(exj)
            done = [n for n in nets if n not in open_nets]
            nets = [n for n in nets if n in open_nets]
            print(f"tier {a.tier}: {len(nets)} net(s) still open, "
                  f"{len(done)} already complete and NOT selected")
            if done:
                print("  complete: " + ", ".join(done))
            if not nets:
                print("nothing to route in this tier.")
                return 0
    before = counts(exj)
    got = "opened" if a.dialog_open and (ex(MODAL_COUNT_JS) or {}).get("result")         else open_dialog(ex)
    if got != "opened":
        print(f"could not open the dialog: {got}")
        print("  Open Route > Auto Routing... by hand and re-run with "
              "--dialog-open; everything after the open is scripted.")
        return 2

    rc = 0
    try:
        if nets:
            sel = select_nets(exj, nets)
            print(f"selected {len(nets)} net(s) -> {sel['picked']} primitive(s)")
            if not sel.get("ok") or not sel["picked"]:
                print("  !! nothing selected -- Selected Nets would route nothing")
                return 2
            if sel["picked"] < 2 * len(nets):
                print(f"  !! only {sel['picked']} primitive(s) for {len(nets)} "
                      f"net(s); the selection is incomplete. Refusing.")
                return 2
        if a.probe:
            print(json.dumps((ex(PROBE_JS) or {}).get("result"), indent=1))
            return 0
        raw = ex(set_controls_js(layers,
                                 completion=not a.speed_first)) or {}
        st = raw.get("result")
        print("controls set:", json.dumps(st))
        # A bridge-level failure here used to arrive as a bare `null` and the
        # run limped on to the gate, which then blamed the DIALOG for settings
        # this code never managed to send. Say which it was.
        if st is None:
            print("  !! the control snippet did not complete:",
                  raw.get("error") or raw)
        back = (ex(PROBE_JS) or {}).get("result") or {}
        print("\nREAD BACK")
        for rr in back.get("radios", []):
            if rr.get("checked"):
                print(f"  radio y={rr['y']:<5} value={rr['value']:<3} {rr['label']}")
        for rr in back.get("rows", []):
            print(f"  layer {rr['text']:<14} {'ON' if rr['active'] else 'off'}")
        # GATE on the read-back. Printing it is not enough: on 2026-09-20 a run
        # against a dialog the owner had opened by hand read back All Layers /
        # Inner1 / Inner2 all ON, this code printed that faithfully, pressed Run
        # anyway, and EasyEDA put 27 signal segments across 10 nets into the
        # solid GND reference and the power planes. The read-back existed
        # precisely to catch that and was wired to nothing.
        want_rows = {LAYER_ROW[x] for x in layers}
        bad = []
        for rr in back.get("rows", []):
            t = rr["text"]
            if t == "All Layers":
                continue
            if rr["active"] != (t in want_rows):
                bad.append(f"{t} is {'ON' if rr['active'] else 'off'}, "
                           f"wanted {'ON' if t in want_rows else 'off'}")
        checked = {rr["y"]: rr["value"] for rr in back.get("radios", [])
                   if rr.get("checked")}
        ys = sorted(checked)
        if len(ys) >= 3:
            if checked[ys[0]] != "1":
                bad.append("Routing Nets is not 'Selected Nets'")
            if checked[ys[2]] != "1":
                bad.append("Existing tracks/vias is not 'Keep'")
        if len(ys) >= 4:
            want_s = "0" if a.speed_first else "1"
            if checked[ys[3]] != want_s:
                bad.append("Strategy is not '%s'"
                           % ("Speed first" if a.speed_first
                              else "Completion first"))
        if bad:
            print("\n!! THE DIALOG DID NOT TAKE THE SETTINGS -- refusing to Run:")
            for b in bad:
                print(f"     {b}")
            print("   Set them by hand in the open dialog and re-run with "
                  "--dialog-open, or re-open the dialog and try again.")
            return 2

        if not a.run:
            print("\nDRY RUN -- cancelling. Re-run with --run to route.")
            return 0
        # The selection is what `Selected Nets` acts on, and setting the
        # controls happens BETWEEN selecting and pressing Run. Measure it here,
        # at the moment it is consumed -- a count taken any earlier is a claim
        # about a different instant.
        if nets:
            live = exj("return (await eda.pcb_SelectControl."
                       "getAllSelectedPrimitives_PrimitiveId()).length;",
                       timeout=120)
            print(f"selection at Run: {live} primitive(s)")
            if not live:
                print("  !! the selection was lost between select and Run")
                return 2
        got = (ex(RUN_JS) or {}).get("result")
        if got != "run":
            print(f"could not press Run: {got}")
            return 2
        print("\nRun clicked; polling...")
        deadline = time.time() + a.timeout
        last, quiet = None, 0
        while time.time() < deadline:
            time.sleep(5)
            busy = (ex("const p=document.querySelector('[class*=progress]');"
                       "return p?(p.textContent||'').trim().slice(0,40):'';")
                    or {}).get("result")
            now = counts(exj)
            if busy != last:
                print(f"  {busy or '(idle)'}   lines {now['lines']} vias {now['vias']}")
                last = busy
            if not busy:
                quiet += 1
                # break on a settled idle even when NOTHING changed: a router
                # that finds no route adds no copper, and waiting for a delta
                # that will never come burned a full 600 s timeout.
                if quiet >= 3:
                    break
            else:
                quiet = 0
        after = counts(exj)
        print(f"\nlines {before['lines']} -> {after['lines']} "
              f"({after['lines']-before['lines']:+d})")
        print(f"vias  {before['vias']} -> {after['vias']} "
              f"({after['vias']-before['vias']:+d})")
        if after["lines"] < before["lines"] or after["vias"] < before["vias"]:
            print("  !! COPPER WAS DELETED -- 'Existing tracks/vias' was not Keep. "
                  "Roll back to the pre-run checkpoint.")
            rc = 1
        return rc
    finally:
        # NEVER leave a modal open. That is exactly how the Copper Manager
        # blocked the owner's drawing for a whole session (2026-09-20).
        out = (ex(CANCEL_JS) or {}).get("result")
        still = (ex(STILL_JS) or {}).get("result")
        print(f"dialog: {out}; modals still up: {still}")


if __name__ == "__main__":
    sys.exit(main())
