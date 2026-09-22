#!/usr/bin/env node
/**
 * Session bootstrap — makes the workspace usable without any manual setup.
 *
 * Runs from two triggers, and is IDEMPOTENT so running it twice is harmless:
 *   - Claude Code SessionStart hook   (.claude/settings.json)
 *   - VS Code folderOpen task         (.vscode/tasks.json)
 *
 * Steps, each skipped when already satisfied:
 *   1. root node_modules          -> npm install          (extension toolchain)
 *   2. preview/node_modules       -> npm install          (preview server + panel)
 *   3. preview/web/dist           -> npm run web:build    (panel bundle)
 *   4. python `fitz` importable   -> pip install -r requirements.txt  (PyMuPDF)
 *   5. preview server on :3737    -> spawn detached, wait for /api/health
 *
 * Steps 2, 3 and 5 are the EasyEDA preview panel. The KiCad fork does not have one BY DESIGN --
 * pcbnew/eeschema are the human's view there, kicadstatus/kicadrender the agent's, git the
 * checkpoint -- so `.claude/bootstrap.config.json` with {"preview": false} turns them off and the
 * session stops paying for a server nothing talks to. Absent config = on, so `main` is unchanged;
 * AGENT_PREVIEW=0/1 overrides either way for one run.
 *
 * Deliberately NEVER exits non-zero: a failed bootstrap must not block the
 * session or the editor. It reports what broke and lets the work continue.
 * Output is kept to one line in the common case, because SessionStart stdout
 * is fed into the agent's context and paying for a banner every session adds up.
 */
import { spawn, spawnSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const PREVIEW = join(ROOT, 'preview');
const HEALTH = 'http://localhost:3737/api/health';
const KHEALTH = 'http://localhost:3838/api/boards';

const did = [];   // work actually performed, reported only if non-empty
const failed = [];

// Whether this checkout wants the EasyEDA preview panel at all.
let wantPreview = true;
// ... and whether it wants the KiCad fork's own live panel (kicadpreview.py on :3838).
// These are different panels: the EasyEDA one is a Node service talking to the bridge,
// this one is stdlib Python watching `boards/<b>/*.kicad_sch|*.kicad_pcb` on disk.
let wantKicadPreview = false;
try {
	const cfg = JSON.parse(readFileSync(join(ROOT, '.claude', 'bootstrap.config.json'), 'utf8'));
	if (cfg.preview === false)
		wantPreview = false;
	if (cfg.kicadPreview === true)
		wantKicadPreview = true;
}
catch { /* no config = the EasyEDA default, panel on */ }
if (process.env.AGENT_PREVIEW === '0')
	wantPreview = false;
else if (process.env.AGENT_PREVIEW === '1')
	wantPreview = true;
if (process.env.AGENT_KICAD_PREVIEW === '0')
	wantKicadPreview = false;
else if (process.env.AGENT_KICAD_PREVIEW === '1')
	wantKicadPreview = true;

/**
 * Runs a shell command line. The command is passed as ONE string rather than
 * (cmd, args[]): npm is a .cmd on Windows, which Node refuses to spawn without
 * shell:true, and shell:true + an args array both warns (DEP0190) and silently
 * drops quoting. Every call site here is a constant literal, so there is
 * nothing to escape.
 */
function run(cmdline, cwd, label) {
	const r = spawnSync(cmdline, { cwd, shell: true, stdio: 'pipe', encoding: 'utf8' });
	if (r.status !== 0) {
		const why = (r.stderr || r.stdout || '').trim().split('\n').slice(-3).join(' ');
		failed.push(`${label}: ${why.slice(0, 300)}`);
		return false;
	}
	did.push(label);
	return true;
}

const sleep = ms => new Promise(r => setTimeout(r, ms));

async function healthy(timeoutMs = 1500, url = HEALTH) {
	try {
		const ac = new AbortController();
		const t = setTimeout(() => ac.abort(), timeoutMs);
		const res = await fetch(url, { signal: ac.signal });
		clearTimeout(t);
		return res.ok;
	}
	catch {
		return false;
	}
}

// ---- 1-3: node dependencies -------------------------------------------------
if (!existsSync(join(ROOT, 'node_modules')))
	run('npm install', ROOT, 'npm install (root)');

if (wantPreview && !existsSync(join(PREVIEW, 'node_modules')))
	run('npm install', PREVIEW, 'npm install (preview)');

// index.html is vite's entry output — its absence means the bundle never built,
// whereas the dist/ directory alone can exist and be empty after a failed build.
if (wantPreview && !existsSync(join(PREVIEW, 'web', 'dist', 'index.html')))
	run('npm run web:build', PREVIEW, 'preview web build');

// ---- 4: python dependencies -------------------------------------------------
// Only datasheet.py needs a third-party package (PyMuPDF, imported as `fitz`);
// everything else in .claude/scripts/ is stdlib. Probe the IMPORT, not the
// package name -- they differ. No shell here: `python -c "import fitz"` under
// shell:true loses its quoting and runs as `python -c import fitz`, which always
// fails and made this reinstall PyMuPDF on every single session.
const hasFitz = spawnSync('python', ['-c', 'import fitz'], { stdio: 'ignore' }).status === 0;
if (!hasFitz)
	run('python -m pip install -q -r requirements.txt', ROOT, 'pip install (PyMuPDF)');

// ---- 5: preview server ------------------------------------------------------
let up = wantPreview ? await healthy() : true;
if (wantPreview && !up) {
	// Detached + unref'd so the server outlives this process and the session that
	// spawned it; VS Code otherwise kills it when the task terminal closes.
	const child = spawn('npm run server', {
		cwd: PREVIEW,
		shell: true,
		detached: true,
		stdio: 'ignore',
	});
	child.unref();
	for (let i = 0; i < 30 && !up; i++) {
		await sleep(500);
		up = await healthy(800);
	}
	if (up)
		did.push('started preview server :3737');
	else
		failed.push('preview server did not come up on :3737 within 15s');
}

// ---- 6: KiCad live panel (schematic + board, :3838) -------------------------
// Files-first, so it needs nothing but python + kicad-cli. Skipped silently when the
// checkout has no KiCad boards, so the EasyEDA branch never pays for it.
if (wantKicadPreview) {
	let kup = await healthy(800, KHEALTH);
	if (!kup) {
		const child = spawn('python .claude/scripts/kicadpreview.py --port 3838', {
			cwd: ROOT,
			shell: true,
			detached: true,
			stdio: 'ignore',
		});
		child.unref();
		for (let i = 0; i < 20 && !kup; i++) {
			await sleep(500);
			kup = await healthy(800, KHEALTH);
		}
		if (kup)
			did.push('started KiCad live panel :3838');
		else
			failed.push('KiCad live panel did not come up on :3838 within 10s');
	}
}

// ---- 7: the EasyEDA change watcher for the board being worked on -------------
// `watchBoard` in bootstrap.config.json names the EasyEDA board whose live documents the
// session mirrors: schwatch polls the bridge's fingerprint of whatever tab is active
// and, when it moves and settles, rewrites live.json (schematic) or the placement
// snapshot (PCB) -- the two files the :3838 hub watches. Without it a hand edit in
// EasyEDA reaches the hub only when someone runs `schwatch once` (user, 2026-09-17).
// The daemon itself survives a closed EasyEDA (it just reports "disconnected").
let watchBoard = null;
try {
	const cfg = JSON.parse(readFileSync(join(ROOT, '.claude', 'bootstrap.config.json'), 'utf8'));
	if (typeof cfg.watchBoard === 'string' && cfg.watchBoard)
		watchBoard = cfg.watchBoard;
}
catch { /* no config, no watcher */ }
if (process.env.AGENT_WATCH_BOARD !== undefined)
	watchBoard = process.env.AGENT_WATCH_BOARD || null;
if (watchBoard) {
	// one daemon per machine: a second one would double every pull. The state file's
	// mtime is the liveness signal (the loop touches it every poll).
	let alive = false;
	try {
		const { statSync } = await import('node:fs');
		const st = statSync(join(ROOT, '.tmp', 'schwatch', 'state.json'));
		alive = (Date.now() - st.mtimeMs) < 30_000;
	}
	catch { /* never ran */ }
	if (!alive) {
		const child = spawn(`python .claude/scripts/schwatch.py watch --board ${watchBoard}`, {
			cwd: ROOT,
			shell: true,
			detached: true,
			stdio: 'ignore',
		});
		child.unref();
		did.push(`started EasyEDA change watcher for ${watchBoard} (schwatch watch)`);
	}
}

// ---- annealing backlog (the loop only works if someone reads the log) ---------
try {
	const { readFileSync } = await import('node:fs');
	const log = readFileSync(new URL('../../skill-observations/log.md', import.meta.url), 'utf8');
	const open = (log.match(/\*\*Status:\*\* OPEN/g) || []).length;
	const stamp = readFileSync(new URL('../../skill-observations/last-review-date.txt', import.meta.url), 'utf8').trim();
	const age = Math.round((Date.now() - Date.parse(stamp)) / 86400000);
	if (open > 10 || !(age <= 30))
		console.log(`annealing log: ${open} OPEN observation(s), last reviewed ${age} d ago -- review skill-observations/log.md`);
}
catch { /* no log, nothing to report */ }

// ---- report -----------------------------------------------------------------
if (!did.length && !failed.length) {
	console.log(wantPreview
		? 'agent bootstrap: ok (deps present, preview server up on :3737)'
		: wantKicadPreview
			? 'agent bootstrap: ok (deps present, KiCad live panel up on :3838 -- schematic + board)'
			: 'agent bootstrap: ok (deps present; preview panel off -- pcbnew/eeschema are the view on this branch)');
}
else {
	if (did.length)
		console.log(`agent bootstrap: ${did.join('; ')}`);
	if (failed.length) {
		console.log(`agent bootstrap PROBLEMS (session continues):\n  - ${failed.join('\n  - ')}`);
		console.log('  fix manually: npm install && cd preview && npm install && npm run web:build && npm run server');
	}
}
