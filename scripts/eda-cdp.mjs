/**
 * Reusable Chrome DevTools Protocol driver for EasyEDA Pro.
 *
 * Why this exists: on v2.2.47.7 whole API classes are dead (every
 * pcb_PrimitiveAttribute and pcb_PrimitiveString method, setDocumentSource,
 * sch_Drc.check). CDP drives the UI the way a person does, so it keeps working
 * when the API does not.
 *
 * Requires the app launched via scripts/eda-launch.ps1 (opens port 9224).
 * Node 22+ only - uses the built-in global WebSocket, no npm install.
 *
 *   import { connect } from './eda-cdp.mjs'
 *   const eda = await connect()
 *   await eda.menu('Settings')
 *   await eda.shot('before.png')
 *   await eda.close()
 */

const DEFAULT_PORT = 9224;

export async function connect({ port = DEFAULT_PORT, timeout = 15000 } = {}) {
  let targets;
  try {
    targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  } catch {
    throw new Error(
      `No debug port on ${port}. Run: ./scripts/eda-launch.ps1 -Force`
    );
  }
  const page = targets.find(
    (t) => t.type === 'page' && /client\/editor/.test(t.url || '')
  ) || targets.find((t) => t.type === 'page');
  if (!page) throw new Error('No editor page found - open a project first.');

  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((res, rej) => {
    ws.onopen = res;
    ws.onerror = () => rej(new Error('WebSocket failed'));
    setTimeout(() => rej(new Error('WebSocket timeout')), timeout);
  });

  let id = 0;
  const pending = new Map();
  ws.onmessage = (m) => {
    const msg = JSON.parse(m.data);
    if (pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id);
      pending.delete(msg.id);
      msg.error ? reject(new Error(JSON.stringify(msg.error))) : resolve(msg.result);
    }
  };

  const send = (method, params = {}) =>
    new Promise((resolve, reject) => {
      const i = ++id;
      pending.set(i, { resolve, reject });
      ws.send(JSON.stringify({ id: i, method, params }));
      setTimeout(() => {
        if (pending.has(i)) {
          pending.delete(i);
          reject(new Error(`${method} timed out`));
        }
      }, timeout);
    });

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  /** Evaluate JS in the renderer and return the value. */
  const evaluate = async (expression) => {
    const r = await send('Runtime.evaluate', {
      expression,
      returnByValue: true,
      awaitPromise: true,
    });
    if (r.exceptionDetails) {
      throw new Error(r.exceptionDetails.text || 'evaluate threw');
    }
    return r.result?.value;
  };

  /** Bounding box {x,y,w,h} of the first element whose trimmed text matches. */
  const findText = (text, selector = '*') =>
    evaluate(`(() => {
      const want = ${JSON.stringify(text)};
      const els = [...document.querySelectorAll(${JSON.stringify(selector)})]
        .filter(e => e.childElementCount === 0 && e.textContent.trim() === want);
      for (const e of els) {
        const r = e.getBoundingClientRect();
        if (r.width > 0 && r.height > 0)
          return JSON.stringify({x:Math.round(r.x+r.width/2), y:Math.round(r.y+r.height/2),
                                 w:Math.round(r.width), h:Math.round(r.height)});
      }
      return null;
    })()`).then((v) => (v ? JSON.parse(v) : null));

  /** Real mouse click at viewport coords - menu widgets ignore .click(). */
  const clickAt = async (x, y) => {
    await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y });
    await send('Input.dispatchMouseEvent', {
      type: 'mousePressed', x, y, button: 'left', clickCount: 1,
    });
    await send('Input.dispatchMouseEvent', {
      type: 'mouseReleased', x, y, button: 'left', clickCount: 1,
    });
    await sleep(150);
  };

  const clickText = async (text, selector = '*') => {
    const box = await findText(text, selector);
    if (!box) throw new Error(`No clickable element with text "${text}"`);
    await clickAt(box.x, box.y);
    return box;
  };

  /** Walk a top menu path, e.g. menu('Tools', 'Layer Manager...') */
  const menu = async (...path) => {
    for (const label of path) {
      await clickText(label);
      await sleep(400);
    }
  };

  const type = async (text) => {
    for (const ch of text) {
      await send('Input.dispatchKeyEvent', { type: 'keyDown', text: ch });
      await send('Input.dispatchKeyEvent', { type: 'keyUp', text: ch });
    }
  };

  const key = async (name, code = name) => {
    const codes = { Escape: 27, Enter: 13, Tab: 9, Delete: 46, Backspace: 8 };
    const p = { key: name, code, windowsVirtualKeyCode: codes[name] };
    await send('Input.dispatchKeyEvent', { type: 'keyDown', ...p });
    await send('Input.dispatchKeyEvent', { type: 'keyUp', ...p });
    await sleep(120);
  };

  /** Screenshot to disk - lets an agent visually verify its own work. */
  const shot = async (path) => {
    const { data } = await send('Page.captureScreenshot', { format: 'png' });
    const { writeFile } = await import('node:fs/promises');
    await writeFile(path, Buffer.from(data, 'base64'));
    return path;
  };

  /** Every visible short text label - cheap way to see what a dialog offers. */
  const labels = (max = 80) =>
    evaluate(`(() => {
      const seen = new Set();
      for (const e of document.querySelectorAll('span,div,button,a,label')) {
        if (e.childElementCount) continue;
        const t = e.textContent.trim();
        if (t && t.length < 30) seen.add(t);
      }
      return JSON.stringify([...seen].slice(0, ${max}));
    })()`).then(JSON.parse);

  return {
    send, evaluate, findText, clickAt, clickText, menu, type, key, shot,
    labels, sleep,
    title: () => evaluate('document.title'),
    close: () => ws.close(),
  };
}
