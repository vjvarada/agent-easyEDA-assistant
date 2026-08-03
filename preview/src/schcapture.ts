/**
 * Schematic sheet capture.
 *
 * dmt_EditorControl.getCurrentRenderedAreaImage (BETA) returns a blank canvas
 * on V3.2.149 (WebGL, no preserveDrawingBuffer), so this captures the EasyEDA
 * window at the OS level instead: activate the schematic tab + zoom-to-fit via
 * the bridge, PrintWindow(PW_RENDERFULLCONTENT) via PowerShell (works for
 * background windows), crop to the editor canvas rect reported by the DOM,
 * then restore the previously active document tab.
 */
import { execFile } from 'node:child_process';
import { readFile, mkdir } from 'node:fs/promises';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { ex } from './bridge.ts';

const execFileAsync = promisify(execFile);
const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const PS_SCRIPT = join(ROOT, 'scripts', 'capture-window.ps1');
const OUT_DIR = join(ROOT, 'out');

const PREPARE_JS = `
const prev = await eda.dmt_SelectControl.getCurrentDocumentInfo();
const pages = await eda.dmt_Schematic.getAllSchematicPagesInfo().catch(() => []);
if (!pages || !pages.length) return { error: 'No schematic pages in this project.' };
const page = pages[Math.min(__PAGE_INDEX__, pages.length - 1)];
const uuid = page.schematicPageUuid || page.uuid;
const tab = await eda.dmt_EditorControl.openDocument(uuid);
if (!tab) return { error: 'Could not open schematic page.' };
await eda.dmt_EditorControl.activateDocument(tab).catch(e => null);
await new Promise(r => setTimeout(r, 1200));
await eda.dmt_EditorControl.zoomToAllPrimitives().catch(e => null);
await new Promise(r => setTimeout(r, 800));
const list = [...document.querySelectorAll('canvas')];
const big = list.sort((a, b) => b.width * b.height - a.width * a.height)[0];
const r = big ? big.getBoundingClientRect() : null;
const dpr = window.devicePixelRatio || 1;
return {
  pageName: page.name,
  pageCount: pages.length,
  prevTab: prev && prev.tabId,
  tab,
  rect: r ? { x: Math.round(r.x * dpr), y: Math.round(r.y * dpr), w: Math.round(r.width * dpr), h: Math.round(r.height * dpr) } : null
};`;

const RESTORE_JS = `
await eda.dmt_EditorControl.activateDocument('__TAB__').catch(e => null);
return true;`;

export interface SchCapture {
    pageName: string;
    pageCount: number;
    png: Buffer;
}

async function runPs(args: string[]): Promise<string> {
    const { stdout } = await execFileAsync(
        'powershell.exe',
        ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', PS_SCRIPT, ...args],
        { timeout: 30000 },
    );
    return stdout;
}

export async function captureSchematic(pageIndex = 0): Promise<SchCapture> {
    // 1. If the EasyEDA window is minimized, restore it (no focus steal) so the
    //    WebGL canvas actually paints during the zoom step.
    const restoreOut = await runPs(['-RestoreOnly']);
    const wasMinimized = restoreOut.includes('wasMinimized=1');

    // 2. Activate the schematic tab and zoom-to-fit while the window is visible.
    const prep = await ex<{
        error?: string; pageName?: string; pageCount?: number;
        prevTab?: string; tab?: string;
        rect?: { x: number; y: number; w: number; h: number } | null;
    }>(PREPARE_JS.replace('__PAGE_INDEX__', String(Math.max(0, pageIndex))), 60000);

    if (prep.error) throw new Error(prep.error);

    try {
        // 3. Capture, cropped to the editor canvas; re-minimize if we restored.
        await mkdir(OUT_DIR, { recursive: true });
        const outPath = join(OUT_DIR, 'sch-capture.png');
        const args = ['-Out', outPath];
        if (prep.rect) {
            args.push(
                '-CropX', String(prep.rect.x), '-CropY', String(prep.rect.y),
                '-CropW', String(prep.rect.w), '-CropH', String(prep.rect.h),
            );
        }
        if (wasMinimized) args.push('-MinimizeAfter');
        await runPs(args);
        const png = await readFile(outPath);
        return { pageName: prep.pageName || '', pageCount: prep.pageCount || 1, png };
    } finally {
        // 4. Put the user's document back regardless of capture success.
        if (prep.prevTab && prep.prevTab !== prep.tab) {
            await ex(RESTORE_JS.replace('__TAB__', prep.prevTab), 15000).catch(() => undefined);
        }
    }
}
