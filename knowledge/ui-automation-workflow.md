# UI automation for EasyEDA Pro (when the API can't do it)

The `eda.*` API is the first choice — it is precise and fast. But on
**v2.2.47.7** entire classes are dead (see `eagle-import-defects.md` §5), and
some tasks have no API at all. This is the fallback that always works, because
it drives the app exactly the way a person does.

```
Claude Code ──CDP──► Electron renderer ──► real clicks / keystrokes / screenshots
```

It is independent of the bridge + Run API Gateway path, and unaffected by
whichever API class is broken this week.

> **Try the DOM route first.** The bridge's `/execute` runs *inside* the
> renderer, so `document` and the whole DOM are already reachable — no debug
> port, no `-Force` relaunch, no lost work. It covers every read-only need
> (menu paths, dialog contents, panel/grid scraping) and many clicks. See
> `.claude/skills/easyeda-ui-dom/`. Fall back to CDP below only when you need
> **real OS-level input events** that synthetic DOM events can't fake.

---

## When to use which

| Task | Use |
|---|---|
| Read anything (nets, pads, components, DRC) | `eda.*` API — reliable |
| Read text objects when their API hangs | `sys_FileManager.getDocumentSource()` |
| Write pads / lines / components / vias | `eda.*` API — these writes work |
| **Write silkscreen text, run ERC, apply rule presets** | **CDP UI automation** |

Reach for CDP only after the API route is confirmed broken — it is slower and
more brittle (selectors shift between versions).

---

## Setup

The normal shortcut does **not** open the debug port. Launch with:

```powershell
./scripts/eda-launch.ps1            # reports if an instance is already running
./scripts/eda-launch.ps1 -Force     # closes it and relaunches with the port
```

`-Force` closes running instances — **save first**. The script is idempotent: if
the port is already open it exits immediately.

Verify: `curl http://127.0.0.1:9224/json/version`

---

## Driver

`scripts/eda-cdp.mjs` — Node 22+, no npm install (uses the built-in
`WebSocket`).

```js
import { connect } from './scripts/eda-cdp.mjs'

const eda = await connect()
await eda.menu('Tools', 'Layer Manager...')   // walk a menu path
await eda.clickText('Top Silkscreen')         // click by visible text
await eda.type('40mil')
await eda.key('Enter')
await eda.shot('after.png')                   // screenshot to disk
console.log(await eda.labels())               // every visible short label
await eda.close()
```

| Method | Purpose |
|---|---|
| `evaluate(js)` | run JS in the renderer, return a value |
| `findText(t)` | bounding box of the element with that exact text |
| `clickAt(x,y)` / `clickText(t)` | real mouse events |
| `menu(...path)` | walk a top-menu path |
| `type(s)` / `key(name)` | keyboard input |
| `shot(path)` | PNG screenshot |
| `labels()` | all visible short text — cheap way to inspect a dialog |

---

## Two gotchas that cost real time

**1. `.click()` does not work on the menu widgets.** They listen for real mouse
events. Use `clickAt`/`clickText` (which dispatch via `Input.dispatchMouseEvent`),
not `element.click()` inside `evaluate`.

**2. The menu layout differs from v3.** There is no `Advanced` menu on v2.2.47.7;
Extensions live under **`Settings → Extensions`**. This is why the
`import_plugin` MCP tool fails on this build — it looks for the v3 menu. Verify
the menu path with `labels()` before automating against it.

Top menus on v2.2.47.7:
`File, Edit, View, Place, Design, Route, Layout, Tools, Export, Order, Settings, Help`

---

## Screenshots close the loop

`shot()` is the part that makes unattended runs trustworthy — an agent can look
at the board and judge whether the change landed, instead of inferring it from
a return value. Take one before and one after any bulk visual edit.
