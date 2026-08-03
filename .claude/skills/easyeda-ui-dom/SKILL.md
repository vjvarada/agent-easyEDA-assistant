---
name: easyeda-ui-dom
description: >-
  Read and drive the EasyEDA Pro UI directly through the bridge's DOM access -- no CDP,
  no debug port, no app restart. Use when an eda.* API is missing, dead or permission-gated
  and you need to find the real menu path, read a dialog, inspect a panel/grid, or discover
  what a UI control is actually called. Also use to answer "what is the exact menu path
  for X in EasyEDA", to verify a UI-only operation landed, or when the user asks how to
  drive the UI for something the API cannot do (footprint replacement, device
  standardization, rule presets, ERC).
compatibility: Requires the easyeda-api bridge on localhost:49620 with edaConnected true
---

# Reading the EasyEDA Pro UI through the bridge

`POST /execute` runs its code **inside the Electron renderer**, so `document`,
`window` and the entire DOM are in scope right next to `eda.*`:

```bash
curl -s -X POST http://localhost:49620/execute -H "Content-Type: application/json" \
  -d '{"code":"return document.title;"}'
# -> "TD Toolboard V2.1 | JLCEDA Pro - V2.2.47.7"
```

This supersedes the CDP route in `knowledge/ui-automation-workflow.md` for
anything read-only: no `eda-launch.ps1 -Force`, no closing the user's app, no
lost work. Reach for CDP only when you need **real OS-level input events**.

```bash
S=.claude/skills/easyeda-ui-dom/scripts

python $S/eda_ui.py menus                    # top menu bar + coordinates
python $S/eda_ui.py menu Tools               # open a menu, list its items
python $S/eda_ui.py inputs                   # every field: placeholder + current value
python $S/eda_ui.py find "Footprint Manager"
python $S/eda_ui.py click "Device Standardization"
python $S/eda_ui.py rows 1400                # group labels into table rows
python $S/eda_ui.py close                    # dismiss a dialog/menu
```

Import `eda_ui` and call `ex(js)` for scripted flows; `HELPERS` is injected
before your snippet, and the body runs in an async context so `await` works.

| Helper | Purpose |
|---|---|
| `findText(t, maxTop)` | leaf element whose exact text is `t` |
| `clickEl(el)` | full pointer+mouse event sequence (see caveat) |
| `setInput(el, v)` | set a **React** input via the native value setter |
| `key(el, k, code)` | keydown/keypress/keyup |
| `visibleLabels(minTop, maxTop)` | every visible short label + centre xy |
| `tableRows(minTop, minX, maxX)` | group labels into grid rows — essential for EasyEDA tables |
| `closeOverlay()` | click `div[class*=header_right_close]`, else Escape |

## ⚠️ Verify, don't assume

Reading is reliable. **Driving is not.** EasyEDA is React; some widgets ignore
synthetic events entirely, and `element.click()` never works on the menu widgets
(they listen for pointer/mouse events, which is why `clickEl` fires the whole
sequence).

Observed failure mode worth internalising: `setInput()` on a search box makes
the field *visibly* show the new text, but the app's search never re-runs — so
the results pane still shows the **previous** query's output. Anything you
conclude from it is wrong. `eda_ui.py click` prints a warning when the visible
label count doesn't change, which is a cheap "did anything happen" signal.

So: after any drive attempt, confirm through an independent channel — re-read
the DOM, or better, check an `eda.*` value (`getCurrentDocumentInfo()`,
`getAllLayers()`, a primitive count). Never report a UI action as done on the
strength of the dispatch returning.

## Leave the UI as you found it

You are driving the user's live application. Opening menus, panels and dialogs
is fine; **close them again**. Switching document tabs changes what the `eda.*`
APIs can see, so switch back. Never click anything that mutates the design
without being asked — surfacing the path is the job, taking the action is the
user's call.

## Tab context governs the API

`pcb_*` calls fail with `Cannot read properties of null` when the schematic tab
is active; `sch_*` fails on the PCB. `pcb_Layer.getAllLayers()` 500s. If APIs
suddenly break, check `dmt_SelectControl.getCurrentDocumentInfo().documentType`
(1 = SCH, 3 = PCB, 4 = FOOTPRINT) before assuming a regression — the user may
simply have clicked another tab.

## Verified map — v2.2.47.7

Top menus: `File Edit View Place Design Layout Tools Export Order Settings Help`
(no `Route`; menu contents change with the active document).

| Where | Contents |
|---|---|
| **Tools** | `Footprint Manager...` (Alt+F), `Device Manager...`, `IPC/DAC-2552 Properties...`, `Netlist Comparison...` |
| **Design** (PCB) | `Update PCB to Schematic`, `Design Rule...`, `Check DRC`, `Check DRC(Custom)...`, `Clear Errors`, `Real-Time DRC`, `Check DFM...`, `Annotate Designator...`, `Cross Probe...` (Shift+X), `Net Class Manager...`, `Differential Pair Manager...`, `Equal Length Group Manager...`, `Pad Pair Group Manager...`, `Update Project Library...`, `Reset Component Unique ID...`, `Draw Partition`, `Partition Manager...` |
| **Design** (SCH) | `JLCPCB Layout Service`, `Import Changes from PCB`, `Generate/Update Block Symbol`, `Design Rule...`, `Check DRC`, `Annotate Designator...`, `Cross Probe...`, `Placement Transfer...`, `Update Project Library...`, `Reset Component Unique ID...`, `Drawing Presetting...` |
| **Bottom dock** (SCH) | `Library`, `Log`, `Device Standardization`, `DRC`, `Find Result` |
| **Properties panel** | `Device` and `Footprint` rows each carry a `...` button (x≈2510) — per-component replace |
| **Layer brightness** | toolbar dropdown: `Normal Brightness` / `Inactive Layer Turns Grey` / `Inactive Layer Hiding` |

Note the schematic→PCB sync lives on the **PCB** side as
`Design → Update PCB to Schematic`; the schematic only offers the reverse
(`Import Changes from PCB`).

**Device Standardization** is the bulk EAGLE-library fix: tabs
`All / Undetermined / Allocation number / Exact Match / Not Check`, columns
`Designator | Operation | Supplier Part | Supplier | LCSC Stock/SMT Stock |
Unit Price | Comment | Footprint | Count | Manufacturer Part | Manufacturer`,
with a per-row `Assign LCSC Part` button plus `Show Recommendations`.

## Related

- `knowledge/ui-automation-workflow.md` — CDP route (only needed for real input events)
- `.claude/skills/pcb-bulk-select/` — attribute/layer/net tooling over `eda.*`
