/**
 * Node client for the local EasyEDA bridge server (same protocol as
 * .claude/scripts/edabridge.py). Executes JS inside the running EasyEDA Pro
 * via POST /execute. Keep code strings free of "\n" escapes inside JS string
 * literals — the gateway double-unescapes them (see CLAUDE.md).
 */

const BRIDGE = process.env.EASYEDA_BRIDGE_URL || 'http://localhost:49620';

export class BridgeDisconnected extends Error { }

export interface BridgeHealth {
    status: string;
    edaConnected: boolean;
    [key: string]: unknown;
}

export async function health(): Promise<BridgeHealth> {
    let res: Response;
    try {
        res = await fetch(`${BRIDGE}/health`, { signal: AbortSignal.timeout(3000) });
    } catch {
        throw new BridgeDisconnected(
            `Bridge server not reachable at ${BRIDGE}. Start it with: node ~/.claude/skills/easyeda-api/scripts/bridge-server.mjs, ` +
            'then click API Gateway -> Reconnect in EasyEDA.',
        );
    }
    const body = await res.json() as BridgeHealth;
    if (!body.edaConnected) {
        throw new BridgeDisconnected(
            'Bridge is up but EasyEDA is not connected. In EasyEDA click API Gateway -> Reconnect (or launch the app).',
        );
    }
    return body;
}

/**
 * Which EasyEDA window /execute targets. null = whichever the bridge has
 * active. The bridge accepts an optional windowId per call, so several boards
 * can be open at once and each read names its own window -- without this every
 * call lands on the bridge's active window, which is how a read meant for one
 * board silently answers about another.
 */
let targetWindowId: string | null = null;

export function setTargetWindow(id: string | null): void { targetWindowId = id; }
export function getTargetWindow(): string | null { return targetWindowId; }

export interface EdaWindow { windowId: string; connected?: boolean; active?: boolean }

/** Every window currently registered with the bridge. */
export async function listWindows(): Promise<EdaWindow[]> {
    try {
        const r = await fetch(`${BRIDGE}/eda-windows`, { signal: AbortSignal.timeout(3000) });
        const b = await r.json() as { windows?: EdaWindow[] };
        return b.windows || [];
    } catch {
        return [];
    }
}

/** Execute JS in the live EasyEDA app and return the parsed result. */
export async function ex<T = unknown>(code: string, timeoutMs = 35000, windowId?: string | null): Promise<T> {
    let res: Response;
    const wid = windowId === undefined ? targetWindowId : windowId;
    try {
        res = await fetch(`${BRIDGE}/execute`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(wid ? { code, windowId: wid } : { code }),
            signal: AbortSignal.timeout(timeoutMs),
        });
    } catch (err) {
        throw new BridgeDisconnected(`Bridge /execute failed: ${err instanceof Error ? err.message : String(err)}`);
    }

    const body = await res.json() as { success?: boolean; result?: T; error?: string };
    if (body.success === false || body.error) {
        throw new Error(`EasyEDA execute error: ${body.error || 'unknown'}`);
    }
    return body.result as T;
}

/** Document types per CLAUDE.md: SCH=1, PCB=3, FOOTPRINT=4. */
export async function currentDocInfo(): Promise<{ documentType?: number; [key: string]: unknown } | null> {
    return ex('return await eda.dmt_SelectControl.getCurrentDocumentInfo();');
}

export async function ensurePcbDoc(): Promise<void> {
    const info = await currentDocInfo();
    if (!info || info.documentType !== 3) {
        throw new Error(
            `Active document is not a PCB (documentType=${info?.documentType ?? 'none'}). ` +
            'Open the PCB document in EasyEDA first.',
        );
    }
}
