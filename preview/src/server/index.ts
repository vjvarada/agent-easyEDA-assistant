/**
 * Preview server: serves the React panel, exposes the live RawPcb over HTTP,
 * pushes refresh events over WebSocket, and holds the agent<->user approval
 * gate state.
 *
 *   npx tsx src/server/index.ts [--port 3737] [--poll 0]
 *
 * Endpoints:
 *   GET  /                    panel SPA (web/dist)
 *   GET  /api/health          bridge + document status
 *   GET  /api/raw             cached RawPcb JSON (?refresh=1 re-extracts)
 *   POST /api/refresh         re-extract and broadcast "raw-updated" to panels
 *   GET  /api/state           approval gate state
 *   POST /api/state           set gate state; body: {gate?, status?, note?}
 *   GET  /api/live?board=..   watcher state + that board's changes.json
 *   POST /api/live            schwatch.py pushes its state here each poll
 *   GET  /api/live.svg?board= the live mirror render (schlive.py output)
 *   GET  /live?board=..       standalone auto-refreshing live-mirror page
 *   GET  /api/png?layers=..&net=..&comp=..   server-side PNG render
 *   WS   /ws                  refresh push channel
 *
 * Live mirror (co-editing): EasyEDA is the source of truth. schwatch.py polls
 * a cheap document fingerprint and, when the user edits the sheet, re-pulls
 * and pushes here — so the panel shows "N local edits" instead of the agent
 * silently working from a stale copy.
 *
 * Agent workflow (approval gates):
 *   1. agent POSTs {gate:"mechanical", status:"pending", note:"..."} + /api/refresh
 *   2. user reviews the panel, clicks Approve/Reject (POSTs status)
 *   3. agent polls GET /api/state until status != "pending"
 */
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http';
import { readFile, writeFile, mkdir } from 'node:fs/promises';
import { existsSync, watch, readdirSync } from 'node:fs';
import { join, dirname, extname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { WebSocketServer, WebSocket } from 'ws';
import { ex, health, BridgeDisconnected, listWindows, setTargetWindow, getTargetWindow } from '../bridge.ts';
import { extractRawPcb } from '../extract.ts';
import { captureSchematic } from '../schcapture.ts';
import { renderPcbPreview } from '../pcb-render/index.ts';
import type { PreviewOptions, RawPcb } from '../pcb-render/types.ts';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const WEB_DIST = join(ROOT, 'web', 'dist');
const OUT_DIR = join(ROOT, 'out');
const STATE_PATH = join(OUT_DIR, 'state.json');
const LIVE_PATH = join(OUT_DIR, 'live-state.json');

const argv = process.argv.slice(2);
const argValue = (flag: string, dflt: string) => {
    const i = argv.indexOf(flag);
    return i >= 0 && argv[i + 1] ? argv[i + 1] : dflt;
};
const PORT = Number(argValue('--port', '3737'));
const POLL_SECONDS = Number(argValue('--poll', '0'));

interface GateState {
    gate: 'mechanical' | 'placement' | 'routing' | null;
    status: 'pending' | 'approved' | 'rejected' | 'idle';
    note?: string;
    updatedAt?: string;
}

let cachedRaw: RawPcb | null = null;
let cachedAt = 0;
let extracting: Promise<RawPcb> | null = null;

async function getRaw(forceRefresh = false): Promise<RawPcb> {
    if (!forceRefresh && cachedRaw) return cachedRaw;
    extracting ??= extractRawPcb().finally(() => { extracting = null; });
    cachedRaw = await extracting;
    cachedAt = Date.now();
    return cachedRaw;
}

async function readState(): Promise<GateState> {
    try {
        return JSON.parse(await readFile(STATE_PATH, 'utf8')) as GateState;
    } catch {
        return { gate: null, status: 'idle' };
    }
}

async function writeState(state: GateState): Promise<void> {
    await mkdir(OUT_DIR, { recursive: true });
    await writeFile(STATE_PATH, JSON.stringify({ ...state, updatedAt: new Date().toISOString() }, null, 2));
}

/* ------------------------- live mirror ------------------------- */

/** Last state pushed by schwatch.py (bridge health, per-doc sync, board). */
async function readLiveState(): Promise<Record<string, any>> {
    try {
        return JSON.parse(await readFile(LIVE_PATH, 'utf8'));
    } catch {
        return { bridge: 'unknown', docs: {}, boards: {} };
    }
}

/** boards/<board>/changes.json — the live sheet vs the last baseline. */
async function readChanges(board: string, page = ''): Promise<Record<string, any> | null> {
    const safe = board.replace(/[^a-z0-9_-]/gi, '');
    if (!safe) return null;
    const p = page.replace(/[^a-z0-9]/gi, '').slice(0, 8);
    const name = p ? `changes-${p}.json` : 'changes.json';
    try {
        return JSON.parse(await readFile(join(ROOT, '..', 'boards', safe, name), 'utf8'));
    } catch {
        return null;
    }
}

/**
 * The board whose `artifact` was written most recently — i.e. the one the
 * agent is working on right now. Used as the default everywhere a board was
 * previously hardcoded to "stratos2-avionics", which meant a fresh clone or a
 * new board opened the wrong page.
 */
async function newestBoard(artifact: string): Promise<string> {
    const { readdir, stat } = await import('node:fs/promises');
    const boardsDir = join(ROOT, '..', 'boards');
    if (!existsSync(boardsDir)) return '';
    let best = '';
    let bestMs = -1;
    for (const e of await readdir(boardsDir, { withFileTypes: true })) {
        if (!e.isDirectory() && !e.isSymbolicLink()) continue;
        const p = join(boardsDir, e.name, artifact);
        if (!existsSync(p)) continue;
        try {
            const ms = (await stat(p)).mtimeMs;
            if (ms > bestMs) { bestMs = ms; best = e.name; }
        } catch { /* unreadable — skip */ }
    }
    return best;
}

/**
 * Standalone live-mirror page. Deliberately dependency-free so it works
 * without rebuilding the React panel — the same trick /plan uses.
 */
function livePage(board: string): string {
    return `<!doctype html><title>live: ${board}</title>
<style>body{margin:0;background:#fffdf5;font-family:monospace;color:#222}
#bar{position:fixed;top:0;left:0;right:0;background:#222;color:#eee;padding:6px 10px;font-size:12px;z-index:2}
#bar b{color:#fff} .ok{color:#7fdc9a} .warn{color:#f4c05a} .bad{color:#e58c8c}
#list{position:fixed;top:30px;right:0;width:340px;max-height:calc(100vh - 40px);overflow:auto;background:#fffbe9;border-left:2px solid #e08a00;font-size:11px;padding:6px 8px;z-index:1}
#list div{padding:2px 0;border-bottom:1px solid #f0e2bd;white-space:pre-wrap}
.tag{display:inline-block;min-width:52px;color:#8a6d00}
img{width:100%;margin-top:30px}</style>
<div id="bar">live mirror — <b>${board}</b> <span id="st"></span></div>
<div id="list"></div>
<img id="svg" src="/api/live.svg?board=${board}">
<script>
const board = ${JSON.stringify(board)};
let lastHash = null;
async function tick() {
  try {
    const r = await fetch('/api/live?board=' + board);
    const b = await r.json();
    const st = b.state || {}, ch = (b.changes && b.changes.changes) || [];
    const bridge = st.bridge || 'unknown';
    const cls = bridge === 'ok' ? 'ok' : bridge === 'paused' ? 'warn' : 'bad';
    const n = ch.length;
    document.getElementById('st').innerHTML =
      '· bridge <span class="' + cls + '">' + bridge + '</span> · ' +
      (n ? '<span class="warn">' + n + ' local edit(s)</span>'
         : '<span class="ok">in sync with baseline</span>') +
      ((b.changes && b.changes.at) ? ' · synced ' + b.changes.at.replace('T', ' ') : '');
    document.getElementById('list').innerHTML = n
      ? ch.map(c => '<div><span class="tag">' + c.absorb + '</span>' + c.text + '</div>').join('')
      : '';
    const h = (b.changes && b.changes.hash) || '';
    if (h !== lastHash) { lastHash = h;
      document.getElementById('svg').src = '/api/live.svg?board=' + board + '&ts=' + Date.now(); }
  } catch (e) {}
}
tick(); setInterval(tick, 2000);
</script>`;
}

/* ------------------------- HTTP helpers ------------------------- */

function sendJson(res: ServerResponse, status: number, body: unknown) {
    const payload = JSON.stringify(body);
    res.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
    res.end(payload);
}

async function readBody(req: IncomingMessage): Promise<string> {
    const chunks: Buffer[] = [];
    for await (const chunk of req) chunks.push(chunk as Buffer);
    return Buffer.concat(chunks).toString('utf8');
}

/** Run one of the repo's python scripts, capturing stdout+stderr together. */
async function runPy(cwd: string, argv: string[]): Promise<{ code: number | null; out: string }> {
    const { spawn } = await import('node:child_process');
    return new Promise(resolve => {
        const child = spawn(process.platform === 'win32' ? 'python' : 'python3',
            argv, { cwd, windowsHide: true });
        let out = '';
        child.stdout.on('data', d => { out += d; });
        child.stderr.on('data', d => { out += d; });
        child.on('error', err => resolve({ code: -1, out: String(err) }));
        child.on('close', code => resolve({ code, out }));
    });
}

const MIME: Record<string, string> = {
    '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css',
    '.svg': 'image/svg+xml', '.png': 'image/png', '.json': 'application/json',
    '.woff2': 'font/woff2', '.ico': 'image/x-icon',
};

async function serveStatic(res: ServerResponse, urlPath: string) {
    let filePath = join(WEB_DIST, urlPath === '/' ? 'index.html' : urlPath.replace(/^\/+/, ''));
    if (!filePath.startsWith(WEB_DIST)) { res.writeHead(403); res.end(); return; }
    if (!existsSync(filePath)) filePath = join(WEB_DIST, 'index.html');

    if (!existsSync(filePath)) {
        res.writeHead(200, { 'Content-Type': 'text/html' });
        res.end('<h1>agent-easyeda-preview</h1><p>Panel not built yet. Run: <code>cd preview && npm run web:build</code>. API is live at <a href="/api/health">/api/health</a>.</p>');
        return;
    }

    const data = await readFile(filePath);
    // index.html must never be cached: vite content-hashes the asset
    // filenames, so a stale shell pins the panel to an OLD bundle and new UI
    // (buttons, tabs) silently never appears. Hashed assets are immutable.
    const hashedAsset = /[\\/]assets[\\/].+-[A-Za-z0-9_-]{8}\./.test(filePath);
    res.writeHead(200, {
        'Content-Type': MIME[extname(filePath)] || 'application/octet-stream',
        'Cache-Control': hashedAsset
            ? 'public, max-age=31536000, immutable' : 'no-store',
    });
    res.end(data);
}

/* ------------------------- server ------------------------- */

const wsClients = new Set<WebSocket>();

function broadcast(message: object) {
    const payload = JSON.stringify(message);
    for (const ws of wsClients) {
        if (ws.readyState === WebSocket.OPEN) ws.send(payload);
    }
}

// A silent process death took the panel down mid-session (cause unrecovered —
// the restart truncated the log). Never die silently again: log and keep
// serving; the log is .tmp/preview-server.log.
process.on('unhandledRejection', err => console.error('UNHANDLED REJECTION:', err));
process.on('uncaughtException', err => console.error('UNCAUGHT EXCEPTION:', err));

const server = createServer(async (req, res) => {
    const url = new URL(req.url || '/', `http://localhost:${PORT}`);

    try {
        if (url.pathname === '/api/health') {
            try {
                const h = await health();
                sendJson(res, 200, { server: 'ok', bridge: h, cachedAt });
            } catch (err) {
                sendJson(res, 200, { server: 'ok', bridge: null, error: err instanceof Error ? err.message : String(err) });
            }
            return;
        }

        if (url.pathname === '/api/raw') {
            const raw = await getRaw(url.searchParams.get('refresh') === '1');
            sendJson(res, 200, { cachedAt, raw });
            return;
        }

        // Which BOARDS are open, across every connected EasyEDA window.
        // The PCB view reads the LIVE app, so unlike the schematic tabs (which
        // render files on disk) the set of switchable boards is whatever is
        // actually open -- one window per project, since openDocument does not
        // cross projects in local-projects mode.
        if (url.pathname === '/api/pcb/boards') {
            const wins = await listWindows();
            const out: Array<Record<string, unknown>> = [];
            for (const w of wins) {
                if (w.connected === false) continue;
                try {
                    const info = await ex<string>(
                        'const p = await eda.dmt_Project.getCurrentProjectInfo();'
                        + ' const bs = await eda.dmt_Board.getAllBoardsInfo();'
                        + ' const c = await eda.dmt_SelectControl.getCurrentDocumentInfo();'
                        + ' return JSON.stringify({project: p && p.friendlyName,'
                        + ' boards: (bs||[]).map(function(b){return {name: b.name, pcb: b.pcb && b.pcb.uuid};}),'
                        + ' activeDoc: c && c.uuid, docType: c && c.documentType});',
                        8000, w.windowId);
                    const d = JSON.parse(info) as Record<string, unknown>;
                    out.push({ windowId: w.windowId, ...d });
                } catch {
                    // a window that will not answer is reported, not hidden --
                    // silently dropping it looks identical to "board not open"
                    out.push({ windowId: w.windowId, error: 'no response' });
                }
            }
            // Also list the boards this repo KNOWS about, so the switcher shows
            // the full set before the user has opened them all. A board that is
            // not open is shown disabled rather than hidden -- an absent entry
            // is indistinguishable from "there is no such board".
            const known: Array<Record<string, unknown>> = [];
            try {
                for (const d of readdirSync(join(ROOT, '..', 'boards'), { withFileTypes: true })) {
                    // Board dirs are often JUNCTIONS into the product repo, and
                    // withFileTypes reports a junction as a symlink, not a
                    // directory -- isDirectory() alone hides every junctioned
                    // board and the switcher silently lists only local ones.
                    if (!d.isDirectory() && !d.isSymbolicLink()) continue;
                    const norm = (x: string) => x.toLowerCase().replace(/[^a-z0-9]/g, '');
                    const slug = norm(d.name);
                    const win = out.find(w => {
                        const proj = norm(String(w.project || ''));
                        return proj && (proj.includes(slug) || slug.includes(proj));
                    });
                    known.push({
                        board: d.name,
                        open: !!win,
                        windowId: win ? win.windowId : null,
                        pcb: win ? ((win.boards as Array<{ pcb?: string }> | undefined)?.[0]?.pcb ?? null) : null,
                    });
                }
            } catch { /* no boards dir -> live windows only */ }
            sendJson(res, 200, { windows: out, known, target: getTargetWindow() });
            return;
        }

        // Point the PCB view at one board: target its window, make its PCB the
        // active document there, then re-extract.
        if (url.pathname === '/api/pcb/select' && req.method === 'POST') {
            const body = JSON.parse(await readBody(req) || '{}') as { windowId?: string; pcb?: string };
            const wid = (body.windowId || '').replace(/[^a-z0-9-]/gi, '');
            const pcb = (body.pcb || '').replace(/[^a-z0-9]/gi, '');
            if (!wid) { sendJson(res, 400, { error: 'windowId required' }); return; }
            try {
                if (pcb) {
                    await ex(`const t = await eda.dmt_EditorControl.openDocument('${pcb}');`
                        + ' if (t) await eda.dmt_EditorControl.activateDocument(t);'
                        + ' return true;', 20000, wid);
                }
                setTargetWindow(wid);
                const raw = await getRaw(true);
                broadcast({ type: 'raw-updated', cachedAt });
                sendJson(res, 200, {
                    ok: true, target: wid, cachedAt,
                    summary: { components: raw.components.length, tracks: raw.tracks.length, vias: raw.vias.length },
                });
            } catch (e) {
                sendJson(res, 502, { error: e instanceof Error ? e.message : String(e) });
            }
            return;
        }

        if (url.pathname === '/api/refresh' && req.method === 'POST') {
            const raw = await getRaw(true);
            broadcast({ type: 'raw-updated', cachedAt });
            sendJson(res, 200, {
                ok: true, cachedAt,
                summary: {
                    components: raw.components.length, pads: raw.pads.length,
                    tracks: raw.tracks.length, vias: raw.vias.length,
                    polygons: raw.polygons.length, outline: !!raw.board,
                },
            });
            return;
        }

        if (url.pathname === '/api/state') {
            if (req.method === 'POST') {
                const body = JSON.parse(await readBody(req) || '{}') as Partial<GateState>;
                const prev = await readState();
                const next: GateState = {
                    gate: body.gate !== undefined ? body.gate : prev.gate,
                    status: body.status !== undefined ? body.status! : prev.status,
                    note: body.note !== undefined ? body.note : prev.note,
                };
                await writeState(next);
                broadcast({ type: 'state-updated', state: next });
                sendJson(res, 200, next);
                return;
            }
            sendJson(res, 200, await readState());
            return;
        }

        if (url.pathname === '/api/checkpoint' && req.method === 'POST') {
            const body = JSON.parse(await readBody(req) || '{}') as { note?: string };
            const info = await ex<{ src: string | null; doc: { uuid?: string; documentType?: number } | null; project: string | null }>(
                `const src = await eda.sys_FileManager.getDocumentSource();
                 const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
                 const p = await eda.dmt_Project.getCurrentProjectInfo();
                 return { src: src || null, doc, project: p ? p.friendlyName : null };`, 60000);
            if (!info.src || !info.doc?.uuid) { sendJson(res, 400, { error: 'No document source available — is a document open?' }); return; }
            const id = `${Date.now()}-${info.doc.uuid.slice(0, 8)}`;
            const dir = join(OUT_DIR, 'checkpoints');
            await mkdir(dir, { recursive: true });
            await writeFile(join(dir, `${id}.src`), info.src);
            await writeFile(join(dir, `${id}.json`), JSON.stringify({
                id, note: body.note || '', project: info.project,
                docUuid: info.doc.uuid, documentType: info.doc.documentType,
                savedAt: new Date().toISOString(), bytes: info.src.length,
            }, null, 2));
            sendJson(res, 200, { ok: true, id });
            return;
        }

        if (url.pathname === '/api/checkpoints') {
            const dir = join(OUT_DIR, 'checkpoints');
            const { readdir } = await import('node:fs/promises');
            const files = await readdir(dir).catch(() => [] as string[]);
            const metas = await Promise.all(files.filter(f => f.endsWith('.json')).map(async f =>
                JSON.parse(await readFile(join(dir, f), 'utf8'))));
            metas.sort((a, b) => String(b.savedAt).localeCompare(String(a.savedAt)));
            sendJson(res, 200, metas);
            return;
        }

        if (url.pathname === '/api/checkpoint/restore' && req.method === 'POST') {
            const body = JSON.parse(await readBody(req) || '{}') as { id?: string; force?: boolean };
            if (!body.id || !/^[\w-]+$/.test(body.id)) { sendJson(res, 400, { error: 'id required' }); return; }
            const dir = join(OUT_DIR, 'checkpoints');
            const meta = JSON.parse(await readFile(join(dir, `${body.id}.json`), 'utf8'));
            const src = await readFile(join(dir, `${body.id}.src`), 'utf8');
            const cur = await ex<{ uuid?: string } | null>('return await eda.dmt_SelectControl.getCurrentDocumentInfo();');
            if (!body.force && cur?.uuid !== meta.docUuid) {
                sendJson(res, 409, {
                    error: `Checkpoint is for document ${meta.docUuid} but active document is ${cur?.uuid ?? 'none'}. ` +
                        'Open that document first, or pass force:true.',
                });
                return;
            }
            // Base64 transport: the gateway double-unescapes \n inside string
            // literals (see CLAUDE.md), which would corrupt raw JSON source.
            const b64 = Buffer.from(src, 'utf8').toString('base64');
            const okRestore = await ex<boolean>(
                `const bytes = Uint8Array.from(atob('${b64}'), c => c.charCodeAt(0));
                 const src = new TextDecoder().decode(bytes);
                 return await eda.sys_FileManager.setDocumentSource(src);`, 120000);
            cachedRaw = null;
            broadcast({ type: 'raw-updated', cachedAt: 0 });
            sendJson(res, 200, { ok: okRestore, restored: body.id });
            return;
        }

        // Plan-layout review: serves boards/<board>/layout-preview.svg (the
        // schpreview.py output) into the panel's Plan tab. A file watcher
        // broadcasts "plan-updated" so open panels refresh on regeneration.
        if (url.pathname === '/api/plan/boards') {
            const { readdir, stat } = await import('node:fs/promises');
            const boardsDir = join(ROOT, '..', 'boards');
            let boards: string[] = [];
            let live: string[] = [];
            // mtimes so the panel can FOLLOW the board being worked on. Without
            // them it kept whichever board it selected first and a newly
            // created board never appeared until a manual page reload
            // (user report 2026-08-05: "it was showing the old board").
            const meta: Record<string, { plan: number; live: number }> = {};
            if (existsSync(boardsDir)) {
                // A board may be a directory junction into its product repo
                // (boards/stratos2-avionics); Windows reports junctions as
                // symlinks, not directories. The existsSync below validates.
                const entries = (await readdir(boardsDir, { withFileTypes: true }))
                    .filter(e => e.isDirectory() || e.isSymbolicLink());
                const mtime = async (p: string) => {
                    try { return (await stat(p)).mtimeMs; } catch { return 0; }
                };
                for (const e of entries) {
                    const planSvg = join(boardsDir, e.name, 'layout-preview.svg');
                    const liveSvg = join(boardsDir, e.name, 'live-preview.svg');
                    const hasPlan = existsSync(planSvg);
                    const hasLive = existsSync(liveSvg);
                    if (!hasPlan && !hasLive) continue;
                    meta[e.name] = {
                        plan: hasPlan ? await mtime(planSvg) : 0,
                        live: hasLive ? await mtime(liveSvg) : 0,
                    };
                    if (hasPlan) boards.push(e.name);
                    if (hasLive) live.push(e.name);
                }
                boards.sort();
                live.sort();
            }
            // newest by either artifact — what the agent most recently touched
            const newest = Object.entries(meta)
                .sort((a, b) => Math.max(b[1].plan, b[1].live)
                    - Math.max(a[1].plan, a[1].live))[0]?.[0] || '';
            sendJson(res, 200, { boards, live, meta, newest });
            return;
        }
        if (url.pathname === '/api/plan.svg') {
            const board = (url.searchParams.get('board')
                || await newestBoard('layout-preview.svg')).replace(/[^a-z0-9_-]/gi, '');
            // multi-page plans render one SVG per page: layout-preview.svg is
            // page 1, layout-preview-<key>.svg the rest (schpreview.py)
            const page = (url.searchParams.get('page') || '').replace(/[^a-z0-9_-]/gi, '');
            const name = page ? `layout-preview-${page}.svg` : 'layout-preview.svg';
            const svgPath = join(ROOT, '..', 'boards', board, name);
            if (!existsSync(svgPath)) { sendJson(res, 404, { error: `no ${name} for board "${board}"` }); return; }
            const svg = await readFile(svgPath);
            res.writeHead(200, { 'Content-Type': 'image/svg+xml', 'Cache-Control': 'no-store' });
            res.end(svg);
            return;
        }
        // Schematic pages: the plan's manifest (keys/titles, page 1 first)
        // plus, best-effort, the LIVE page uuids so the panel can flip the
        // app to a page before a capture or a live check.
        if (url.pathname === '/api/sch/pages') {
            const board = (url.searchParams.get('board') || '').replace(/[^a-z0-9_-]/gi, '');
            if (!board) { sendJson(res, 400, { error: 'board required' }); return; }
            const planPath = join(ROOT, '..', 'boards', board, 'plan.json');
            let pages: { key: string; title: string; uuid?: string }[] = [];
            try {
                const plan = JSON.parse(await readFile(planPath, 'utf8'));
                pages = (plan.pages || []).map((p: { key: string; title: string }) =>
                    ({ key: p.key, title: p.title }));
            } catch { /* no plan or no pages -> single-sheet board */ }
            if (pages.length) {
                try {
                    const r = await fetch('http://localhost:49620/execute', {
                        method: 'POST', headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ code: 'return JSON.stringify(await eda.dmt_Schematic.getCurrentSchematicInfo());' }),
                    });
                    const body = await r.json() as { success?: boolean; result?: string };
                    const live = body.success && body.result ? JSON.parse(body.result) : null;
                    (live?.page || []).forEach((lp: { uuid: string }, i: number) => {
                        if (pages[i]) pages[i].uuid = lp.uuid;
                    });
                } catch { /* bridge down -> uuids omitted, plan tab still works */ }
            }
            sendJson(res, 200, { pages });
            return;
        }
        // Flip the live app to a schematic page (user-initiated from the
        // panel; the app's visible tab follows deliberately).
        if (url.pathname === '/api/sch/activate' && req.method === 'POST') {
            const body = JSON.parse(await readBody(req) || '{}') as { uuid?: string };
            const uuid = (body.uuid || '').replace(/[^a-z0-9-]/gi, '');
            if (!uuid) { sendJson(res, 400, { error: 'uuid required' }); return; }
            try {
                const r = await fetch('http://localhost:49620/execute', {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ code: `return await eda.dmt_EditorControl.openDocument('${uuid}');` }),
                });
                const out = await r.json() as { success?: boolean };
                sendJson(res, 200, { ok: !!out.success });
            } catch (e) {
                sendJson(res, 502, { error: String(e) });
            }
            return;
        }
        // Per-subsystem review contact sheet (schreview.py): one cropped,
        // rasterised picture per block next to the rules it breaks. Static
        // files under .tmp/schreview/<board>/ -- the page self-reloads, so
        // re-running schreview updates every open tab.
        if (url.pathname === '/review' || url.pathname.startsWith('/review/')) {
            const board = (url.searchParams.get('board')
                || await newestBoard('ir.json')).replace(/[^a-z0-9_-]/gi, '');
            const base = join(ROOT, '..', '.tmp', 'schreview', board);
            const rel = url.pathname === '/review'
                ? 'index.html'
                : url.pathname.slice('/review/'.length);
            if (rel.includes('..')) { sendJson(res, 400, { error: 'bad path' }); return; }
            const file = join(base, rel);
            if (!existsSync(file)) {
                sendJson(res, 404, {
                    error: `no review for board "${board}" -- run: `
                        + `python .claude/scripts/schreview.py ${board}`,
                });
                return;
            }
            const type = rel.endsWith('.png') ? 'image/png'
                : rel.endsWith('.svg') ? 'image/svg+xml'
                    : rel.endsWith('.json') ? 'application/json' : 'text/html';
            res.writeHead(200, { 'Content-Type': type, 'Cache-Control': 'no-store' });
            res.end(await readFile(file));
            return;
        }
        if (url.pathname === '/plan') {
            const board = (url.searchParams.get('board')
                || await newestBoard('layout-preview.svg')).replace(/[^a-z0-9_-]/gi, '');
            res.writeHead(200, { 'Content-Type': 'text/html' });
            res.end(`<!doctype html><title>plan: ${board}</title>
<style>body{margin:0;background:#fffdf5;font-family:monospace}
#bar{position:fixed;top:0;left:0;right:0;background:#222;color:#eee;padding:4px 10px;font-size:12px;z-index:2}
img{width:100%;margin-top:26px}</style>
<div id="bar">schematic plan preview — <b>${board}</b> — auto-reloads on file change <span id="t"></span></div>
<img id="svg" src="/api/plan.svg?board=${board}">
<script>
let last = null;
setInterval(async () => {
  try {
    const r = await fetch('/api/plan.svg?board=${board}', {method:'HEAD'});
    const el = document.getElementById('svg');
    const probe = await fetch('/api/plan.svg?board=${board}');
    const txt = await probe.text();
    if (txt !== last) { last = txt;
      el.src = '/api/plan.svg?board=${board}&ts=' + Date.now();
      document.getElementById('t').textContent = ' · updated ' + new Date().toLocaleTimeString(); }
  } catch (e) {}
}, 2000);
</script>`);
            return;
        }

        // ---- Live mirror: schwatch.py pushes its state here every poll, so
        // the panel can show "in sync" / "N local edits" without polling the
        // bridge itself. EasyEDA is the source of truth; this is the UI that
        // makes a divergence from it visible instead of silent.
        if (url.pathname === '/api/live') {
            if (req.method === 'POST') {
                const state = JSON.parse(await readBody(req) || '{}');
                await mkdir(OUT_DIR, { recursive: true });
                await writeFile(LIVE_PATH, JSON.stringify(state, null, 2));
                const board = state.board as string | undefined;
                const changes = board ? await readChanges(board) : null;
                broadcast({ type: 'live-updated', state, changes });
                sendJson(res, 200, { ok: true });
                return;
            }
            const state = await readLiveState();
            const board = (url.searchParams.get('board') || state.board || '') as string;
            const page = url.searchParams.get('page') || '';
            sendJson(res, 200, { state, board, changes: board ? await readChanges(board, page) : null });
            return;
        }
        // "Check now" — run one watcher cycle on demand, so the panel is
        // useful even when no `schwatch watch` daemon is running.
        if (url.pathname === '/api/live/check' && req.method === 'POST') {
            const body = JSON.parse(await readBody(req) || '{}') as { board?: string };
            const board = (body.board || '').replace(/[^a-z0-9_-]/gi, '');
            if (!board) { sendJson(res, 400, { error: 'board required' }); return; }
            const { spawn } = await import('node:child_process');
            const repo = join(ROOT, '..');
            const done = await new Promise<{ code: number | null; out: string }>(resolve => {
                const child = spawn(process.platform === 'win32' ? 'python' : 'python3',
                    ['.claude/scripts/schwatch.py', 'once', '--board', board],
                    { cwd: repo, windowsHide: true });
                let out = '';
                child.stdout.on('data', d => { out += d; });
                child.stderr.on('data', d => { out += d; });
                child.on('error', err => resolve({ code: -1, out: String(err) }));
                child.on('close', code => resolve({ code, out }));
            });
            const state = await readLiveState();
            const changes = await readChanges(board);
            broadcast({ type: 'live-updated', state, changes });
            sendJson(res, 200, { ok: done.code === 0 || done.code === 1, log: done.out.trim() });
            return;
        }
        // "Absorb into plan" — fold the user's hand-repack back into plan.json
        // and re-render, so the Plan tab stops disagreeing with EasyEDA and a
        // later regenerate reproduces their layout instead of reverting it.
        // schlayout --absorb exits 1 if the result does NOT reproduce the
        // sheet exactly, so a non-zero code here is a real failure to align.
        if (url.pathname === '/api/live/absorb' && req.method === 'POST') {
            const body = JSON.parse(await readBody(req) || '{}') as { board?: string };
            const board = (body.board || '').replace(/[^a-z0-9_-]/gi, '');
            if (!board) { sendJson(res, 400, { error: 'board required' }); return; }
            const repo = join(ROOT, '..');
            const dir = join(repo, 'boards', board);
            const plan = join('boards', board, 'plan.json');
            const live = join('boards', board, 'live.json');
            const ir = join('boards', board, 'ir.json');
            if (!existsSync(join(repo, live))) {
                sendJson(res, 400, { error: `no live.json for "${board}" — press "Check now" first` });
                return;
            }
            // Boards whose plan uses pin NAMES carry their own resolver; the
            // compiler needs the resolved (pin-number) plan in that case.
            const hasResolver = existsSync(join(dir, 'resolve_pins.py'));
            const planSrc = hasResolver ? join('boards', board, 'plan.resolved.json') : plan;
            const steps: Array<[string, string[]]> = [
                ['absorb', ['.claude/scripts/schlayout.py', plan, '--absorb', live, '--absorb-out', plan]],
                ...(hasResolver ? [['resolve', [join('boards', board, 'resolve_pins.py')]] as [string, string[]]] : []),
                ['compile', ['.claude/scripts/schlayout.py', planSrc, '-o', ir]],
                ['render', ['.claude/scripts/schpreview.py', ir, '-o', join('boards', board, 'layout-preview.svg')]],
                // Absorbing does not touch the sheet, so the document hash
                // never moves and the watcher would keep reporting the same
                // N edits forever. Only safe here: it runs last, and every
                // earlier step is gated on schlayout's `exact: N/N`.
                ['rebaseline', ['.claude/scripts/schwatch.py', 'rebaseline', '--board', board]],
            ];
            let log = '';
            let failed: string | null = null;
            for (const [name, argv] of steps) {
                const done = await runPy(repo, argv);
                log += `$ ${name}\n${done.out.trim()}\n`;
                if (done.code !== 0) { failed = name; break; }
            }
            const state = await readLiveState();
            const changes = await readChanges(board);
            broadcast({ type: 'live-updated', state, changes });
            broadcast({ type: 'plan-updated', board });
            sendJson(res, failed ? 500 : 200,
                { ok: !failed, failed, log: log.trim() });
            return;
        }
        if (url.pathname === '/api/live.svg') {
            const board = (url.searchParams.get('board') || '').replace(/[^a-z0-9_-]/gi, '');
            // page = first 8 chars of the page uuid -> the cached per-page
            // mirror (written by schwatch on every sync of that page)
            const page = (url.searchParams.get('page') || '').replace(/[^a-z0-9]/gi, '').slice(0, 8);
            const name = page ? `live-preview-${page}.svg` : 'live-preview.svg';
            const svgPath = join(ROOT, '..', 'boards', board, name);
            if (!board || !existsSync(svgPath)) {
                sendJson(res, 404, { error: `no ${name} for board "${board}" — run: python .claude/scripts/schwatch.py ${page ? 'sync-pages' : 'once'} --board ${board || '<board>'}` });
                return;
            }
            const svg = await readFile(svgPath);
            res.writeHead(200, { 'Content-Type': 'image/svg+xml', 'Cache-Control': 'no-store' });
            res.end(svg);
            return;
        }
        // Sync every page of the bound schematic into the per-page cache in
        // one pass (the app's tab cycles; user-initiated only).
        if (url.pathname === '/api/live/sync-pages' && req.method === 'POST') {
            const body = JSON.parse(await readBody(req) || '{}') as { board?: string };
            const board = (body.board || '').replace(/[^a-z0-9_-]/gi, '');
            if (!board) { sendJson(res, 400, { error: 'board required' }); return; }
            const { spawn } = await import('node:child_process');
            const repo = join(ROOT, '..');
            const done = await new Promise<{ code: number | null; out: string }>(resolve => {
                const child = spawn(process.platform === 'win32' ? 'python' : 'python3',
                    ['.claude/scripts/schwatch.py', 'sync-pages', '--board', board],
                    { cwd: repo, windowsHide: true });
                let out = '';
                child.stdout.on('data', d => { out += d; });
                child.stderr.on('data', d => { out += d; });
                child.on('error', err => resolve({ code: -1, out: String(err) }));
                child.on('close', code => resolve({ code, out }));
            });
            const state = await readLiveState();
            broadcast({ type: 'live-updated', state, changes: await readChanges(board) });
            sendJson(res, 200, { ok: done.code === 0 || done.code === 1, log: done.out.trim() });
            return;
        }
        if (url.pathname === '/live') {
            const board = (url.searchParams.get('board')
                || await newestBoard('live-preview.svg')).replace(/[^a-z0-9_-]/gi, '');
            res.writeHead(200, { 'Content-Type': 'text/html' });
            res.end(livePage(board));
            return;
        }

        if (url.pathname === '/api/sch.png') {
            const capture = await captureSchematic(Number(url.searchParams.get('page') || 0));
            res.writeHead(200, {
                'Content-Type': 'image/png',
                'Cache-Control': 'no-store',
                'X-Page-Name': encodeURIComponent(capture.pageName),
                'X-Page-Count': String(capture.pageCount),
            });
            res.end(capture.png);
            return;
        }

        if (url.pathname === '/api/png') {
            const raw = await getRaw(false);
            const options: PreviewOptions = {
                layers: (url.searchParams.get('layers') || 'all').split(','),
                highlightNets: url.searchParams.get('net') ? [url.searchParams.get('net')!] : [],
                highlightComponents: url.searchParams.get('comp') ? [url.searchParams.get('comp')!] : [],
                zoom: url.searchParams.get('zoomComp')
                    ? { mode: 'component', designator: url.searchParams.get('zoomComp')! }
                    : url.searchParams.get('zoomNet')
                        ? { mode: 'net', net: url.searchParams.get('zoomNet')! }
                        : { mode: 'full' },
                paddingMm: Number(url.searchParams.get('pad') || 2),
                show: {
                    outlines: url.searchParams.get('outlines') !== '0',
                    blocks: url.searchParams.get('blocks') !== '0',
                },
                widthPx: Number(url.searchParams.get('width') || 1600),
            };
            const { pngBuffer } = await renderPcbPreview(raw, options);
            res.writeHead(200, { 'Content-Type': 'image/png', 'Cache-Control': 'no-store' });
            res.end(pngBuffer);
            return;
        }

        await serveStatic(res, url.pathname);
    } catch (err) {
        const message = err instanceof Error ? err.message : String(err);
        const status = err instanceof BridgeDisconnected ? 503 : 500;
        sendJson(res, status, { error: message });
    }
});

const wss = new WebSocketServer({ server, path: '/ws' });
wss.on('connection', ws => {
    wsClients.add(ws);
    ws.on('close', () => wsClients.delete(ws));
});

if (POLL_SECONDS > 0) {
    setInterval(async () => {
        try {
            await getRaw(true);
            broadcast({ type: 'raw-updated', cachedAt });
        } catch {
            // bridge down or non-PCB doc active; skip this cycle
        }
    }, POLL_SECONDS * 1000);
}

// Watch boards/*/layout-preview.svg and push "plan-updated" to open panels
// so the Plan tab refreshes the moment schpreview.py rewrites the file.
// Debounced: editors/scripts fire multiple fs events per write.
{
    const boardsDir = join(ROOT, '..', 'boards');
    if (existsSync(boardsDir)) {
        let timer: NodeJS.Timeout | null = null;
        try {
            let liveTimer: NodeJS.Timeout | null = null;
            // recursive watch reports "<board>/layout-preview.svg" — carry the
            // board through so the panel can switch to it instead of merely
            // re-fetching whatever board it already had selected.
            const boardOf = (p: string) => {
                const parts = p.split(/[\\/]/);
                return parts.length > 1 ? parts[parts.length - 2] : '';
            };
            const onBoardsEvent = (_event: string, filename: string | Buffer | null) => {
                const name = filename?.toString() ?? '';
                if (name.endsWith('layout-preview.svg')) {
                    if (timer) clearTimeout(timer);
                    const board = boardOf(name);
                    timer = setTimeout(
                        () => broadcast({ type: 'plan-updated', board }), 300);
                }
                // The live mirror is normally announced by schwatch's POST,
                // but watching the file too means a hand-run schlive.py (or a
                // watcher pointed at a different panel) still refreshes tabs.
                if (name.endsWith('live-preview.svg') || name.endsWith('changes.json')) {
                    if (liveTimer) clearTimeout(liveTimer);
                    liveTimer = setTimeout(async () => {
                        const state = await readLiveState();
                        const board = (state.board as string) || '';
                        broadcast({ type: 'live-updated', state, changes: board ? await readChanges(board) : null });
                    }, 300);
                }
            };
            watch(boardsDir, { recursive: true }, onBoardsEvent)
                .on('error', err => console.error('boards watcher error:', err));
            // Windows recursive watch stops at reparse points, so a board
            // that is a junction (stratos2-avionics) needs its own watcher.
            // FSWatcher 'error' is an async event: unhandled it KILLS the
            // process, and try/catch around watch() cannot see it.
            for (const e of readdirSync(boardsDir, { withFileTypes: true })) {
                if (e.isSymbolicLink()) {
                    // this watcher reports a BARE filename, so prefix the board
                    // ourselves or boardOf() would return '' for junctions
                    watch(join(boardsDir, e.name),
                        (ev, fn) => onBoardsEvent(
                            ev, `${e.name}/${fn?.toString() ?? ''}`))
                        .on('error', err => console.error(`watcher error (${e.name}):`, err));
                }
            }
            console.log(`Watching ${boardsDir} for plan previews`);
            // A long-lived panel tab runs whatever bundle it loaded at open
            // time, so a `npm run web:build` never reaches it and new UI looks
            // "not done". Announce a rebuild and let the client reload itself.
            if (existsSync(WEB_DIST)) {
                let uiTimer: NodeJS.Timeout | null = null;
                watch(WEB_DIST, { recursive: true }, (_e, filename) => {
                    if (!filename?.toString().endsWith('index.html')) return;
                    if (uiTimer) clearTimeout(uiTimer);
                    uiTimer = setTimeout(
                        () => broadcast({ type: 'ui-updated' }), 400);
                }).on('error', err => console.error('ui watcher error:', err));
                console.log(`Watching ${WEB_DIST} for UI rebuilds`);
            }
        } catch { /* recursive watch unsupported; Plan tab falls back to manual Refresh */ }
    }
}

server.listen(PORT, () => {
    console.log(`agent-easyeda-preview on http://localhost:${PORT}  (VS Code: "Simple Browser: Show" -> this URL)`);
    if (POLL_SECONDS > 0) console.log(`Polling the live document every ${POLL_SECONDS}s`);
});
