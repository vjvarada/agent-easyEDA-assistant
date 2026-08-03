# preview/ — Live PCB preview panel

A local viewer for the PCB document currently open in EasyEDA Pro, shown inside
VS Code via **Simple Browser**. The render engine (RawPcb → SVG) is ported from
[easyeda-copilot](https://github.com/biosshot/easyeda-copilot) (MIT, © 2026
biosshot); extraction runs over this repo's bridge (`localhost:49620`) instead
of their extension WebSocket.

```
EasyEDA Pro ⇄ gateway ⇄ bridge :49620 ⇄ preview server :3737 ⇄ React panel (Simple Browser)
```

## Start

```bash
cd preview
npm install          # first time
npm run web:build    # first time and after editing web/
npm run server       # http://localhost:3737   (add -- --poll 5 for auto-refresh)
```

In VS Code: `Ctrl+Shift+P` → **Simple Browser: Show** → `http://localhost:3737`.

The PCB document must be the **active tab** in EasyEDA. From the bridge:
`eda.dmt_EditorControl.openDocument(pcbUuid)` then `activateDocument(tabId)`.

## Panel features

- Layer presets (All / Top / Bottom / Inner / Copper), net + designator
  highlight with autocomplete, pan (drag) and zoom (wheel), live counts.
- Auto-refreshes when the agent POSTs `/api/refresh` (WebSocket push).
- Approval bar appears when a gate is pending (see below).

## Plan preview (pre-generation review)

**`GET /plan?board=<name>`** shows `boards/<name>/layout-preview.svg` (default
`stratos2-avionics`) and auto-reloads within 2 s of the file changing — the
review loop for `schpreview.py` output BEFORE anything is drawn in EasyEDA:

```
edit plan.json -> schlayout compile -> schpreview.py -> /plan updates -> approve -> schgen
```

Raw SVG at `GET /api/plan.svg?board=<name>`.

## Schematic view

The panel's **Schematic** tab shows the live sheet, captured from EasyEDA's own
renderer. Because `getCurrentRenderedAreaImage` (BETA) returns a blank canvas on
V3.2.149 (WebGL, no preserveDrawingBuffer), the capture is OS-level:
`scripts/capture-window.ps1` restores the EasyEDA window if minimized (without
stealing focus), the bridge activates the schematic tab and calls
`zoomToAllPrimitives()` — **no tabId: the call silently no-ops on background
tabs** — then PrintWindow(PW_RENDERFULLCONTENT) grabs the window and crops to
the editor canvas rect reported by the DOM. The previously active document tab
is re-activated afterwards. Cost: the EasyEDA document tab visibly flips for
~3 s during a capture. It's a bitmap — no net highlighting, unlike the PCB view.

## HTTP API (for the agent)

| Endpoint | Purpose |
|---|---|
| `GET /api/health` | server + bridge + EasyEDA connectivity |
| `GET /api/raw[?refresh=1]` | RawPcb JSON (cached / re-extracted) |
| `POST /api/refresh` | re-extract live doc, push update to open panels |
| `GET /api/png?layers=TOP,MULTI&net=GND&comp=U2&zoomComp=U2&width=1600` | server-side PNG render |
| `GET /api/sch.png[?page=N]` | schematic sheet capture (see above) |
| `GET/POST /api/state` | approval gate: `{gate, status, note}` |
| `POST /api/checkpoint {note?}` | snapshot active document source (out/checkpoints/) |
| `GET /api/checkpoints` | list snapshots (newest first) |
| `POST /api/checkpoint/restore {id, force?}` | write snapshot back via `setDocumentSource` — one-call rollback; 409 on doc-uuid mismatch unless `force` |
| `GET /api/live[?board=]` | watcher state + the change list vs `baseline.json` |
| `POST /api/live/check {board}` | **"Check now"** — one `schwatch once` cycle, so the Live tab works with no daemon |
| `POST /api/live/absorb {board}` | **"Absorb into plan"** — see below |

Checkpoint transport is base64 through the bridge (raw JSON would hit the
gateway's `\n` double-unescape bug). Take a checkpoint before every mutation
run; restore leaves the document dirty (unsaved) in EasyEDA.

### "Absorb into plan"

The button on the **Live** tab (and in the amber "N local edit(s)" banner)
folds the sheet's real positions back into `plan.json`, then re-resolves,
re-compiles `ir.json` and re-renders `layout-preview.svg` — so the Plan tab
stops disagreeing with EasyEDA and a later regenerate **reproduces** the
user's layout instead of reverting it. Read-only with respect to EasyEDA: it
touches repo files only, never the live document.

Its last step is `schwatch rebaseline`, which promotes `live.json` to
`baseline.json` and re-diffs off-bridge. Without it the button appears to do
nothing: absorbing never touches the sheet, so the document hash does not move
and the watcher keeps reporting the same "N local edit(s)" forever, even though
the plan already reproduces them. Re-baselining is only sound *because* it runs
last, behind the `exact: N/N` gate — promoting a baseline the plan cannot
reproduce would silently forget edits that a later regenerate then reverts.

It is **self-verifying**. `schlayout --absorb` exits non-zero unless the
absorbed plan compiles back to the sheet exactly, and the endpoint surfaces
that as a failed step — so a green result really does mean
`exact: N/N parts reproduce the live sheet`. Two traps it handles, both of
which previously produced a plan that looked absorbed and was not: one pass is
only an estimate (nudges move the bbox that `at` is measured against), and the
refinement must run against `plan.resolved.json` on boards that have a
`resolve_pins.py`, because resolution changes the layout inputs.

## Approval-gate contract

The agent asks the user to approve mechanical/placement/routing milestones in
the panel instead of typing "yes" in chat:

```bash
# 1. agent: request approval and refresh the view
curl -s -X POST localhost:3737/api/state -H "Content-Type: application/json" \
  -d '{"gate":"placement","status":"pending","note":"MCU block re-placed; check USB edge"}'
curl -s -X POST localhost:3737/api/refresh

# 2. user clicks Approve / Reject in the panel

# 3. agent: poll until decided
curl -s localhost:3737/api/state    # → {"gate":"placement","status":"approved",...}
```

Gates: `mechanical` | `placement` | `routing`. Status: `pending` →
`approved`/`rejected` (panel buttons), `idle` when cleared.

## One-shot render (no server)

```bash
npm run render -- --layers TOP,MULTI --net GND --comp U1 --out check
# writes out/check.svg + out/check.png + out/raw.json
```

## Layout

- `src/pcb-render/` — ported render engine (types, colors, geometry, parser,
  renderer, sharp PNG wrapper). Browser-safe except `index.ts` (imports sharp);
  the React app imports `renderer.ts` directly.
- `src/bridge.ts` — Node client for the bridge (`/health`, `/execute`).
- `src/extract.ts` — live RawPcb extraction: several small `/execute` calls
  return raw mil-unit data; all unit conversion happens in Node. Embeds its own
  layer-id→name map (the gateway context has no `EPCB_LayerId` global).
- `src/server/index.ts` — HTTP + WS server, approval state (`out/state.json`).
- `web/` — Vite + React panel (`web/dist` is served by the server).
- `scripts/render-once.ts` — extraction + render validation CLI.

## Known limits

- Extraction requires EasyEDA **v3** (`getPcbRaw` API surface) and the active
  document must be the PCB (`documentType 3`).
- Pour fills can be large; the poured-copper call has a 120 s budget.
- `dmt_Project.openProject()` returns `false` for local-mode projects — switching
  projects needs a UI click; switching documents within the open project works.
