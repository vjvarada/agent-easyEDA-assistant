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

/** Execute JS in the live EasyEDA app and return the parsed result. */
export async function ex<T = unknown>(code: string, timeoutMs = 35000): Promise<T> {
    let res: Response;
    try {
        res = await fetch(`${BRIDGE}/execute`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ code }),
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
