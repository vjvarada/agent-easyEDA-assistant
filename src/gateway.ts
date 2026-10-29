/**
 * Bridge gateway — connects this EasyEDA window to the local agent bridge.
 *
 * Replaces the third-party `run-api-gateway` extension. It speaks the same
 * protocol as `~/.claude/skills/easyeda-api/scripts/bridge-server.mjs`:
 *
 *   bridge -> eda   {type:'handshake', service, clientType}
 *                   {type:'execute', id, code}
 *                   {type:'pong', id}
 *   eda -> bridge   {type:'register', windowId}
 *                   {type:'result', id, result}
 *                   {type:'error',  id, error}
 *
 * The extension sandbox exposes NO global `WebSocket` (verified on V3.2.149:
 * `new WebSocket` throws "not a constructor"), so every connection goes through
 * EasyEDA's own `eda.sys_WebSocket` API (register/send/close by string id).
 * Discovery: try each port in range and accept the first one that answers with a
 * handshake carrying the expected service id. There is no HTTP health probe —
 * mixed-content risk in the browser editor.
 *
 * `sys_WebSocket` has no error/close callback, so a dead connection is invisible:
 * `connect()` therefore always tears down and rescans rather than trusting a
 * stale id.
 *
 * NOTE: `console.log` is forbidden in extension code; only warn/error.
 */

const SERVICE_ID = 'easyeda-bridge';
const PORT_START = 49620;
const PORT_END = 49629;
const CONNECT_TIMEOUT_MS = 1500;

/**
 * `127.0.0.1` FIRST, deliberately.
 *
 * The bridge binds IPv4 loopback only (`LISTEN_HOST = '127.0.0.1'`), but browsers
 * resolve `localhost` to IPv6 `::1` ahead of IPv4. Asking for `ws://localhost` in
 * the web editor therefore hits an address nothing is listening on and every port
 * in the range appears dead. `localhost` is kept as a fallback for hosts where
 * `127.0.0.1` is unavailable.
 */
const HOSTS = ['127.0.0.1', 'localhost'];

let connId: string | null = null;
let connectedHost: string | null = null;
let connectedPort: number | null = null;
let connecting = false;

const windowId: string = (() => {
	try {
		if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function')
			return crypto.randomUUID();
	}
	catch {
		// fall through to the manual generator below
	}
	return `eda-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
})();

function errorMessage(err: unknown): string {
	if (err instanceof Error)
		return err.message;
	try {
		return String(err);
	}
	catch {
		return 'Unknown error';
	}
}

/** JSON.stringify that degrades gracefully instead of throwing on circular values. */
function safeEnvelope(id: string, value: unknown): string {
	try {
		return JSON.stringify({ type: 'result', id, result: value ?? null, timestamp: Date.now() });
	}
	catch {
		return JSON.stringify({ type: 'result', id, result: String(value), timestamp: Date.now() });
	}
}

function sendTo(conn: string, data: string): void {
	try {
		eda.sys_WebSocket.send(conn, data);
	}
	catch (err) {
		console.warn(`[gateway] send failed: ${errorMessage(err)}`);
	}
}

function closeConn(conn: string): void {
	try {
		eda.sys_WebSocket.close(conn);
	}
	catch {
		// ignore
	}
}

/** Build an async function from a code string so snippets may `await` and `return`. */
const AsyncFunction = Object.getPrototypeOf(
	async (): Promise<void> => {},
).constructor as new (...args: string[]) => (...a: unknown[]) => Promise<unknown>;

async function onExecute(conn: string, id: string, code: string): Promise<void> {
	let payload: string;
	try {
		// `eda` is injected into the extension's module scope, not the global
		// scope a Function-constructor body runs in, so hand it over explicitly.
		const fn = new AsyncFunction('eda', code);
		payload = safeEnvelope(id, await fn(eda));
	}
	catch (err) {
		payload = JSON.stringify({
			type: 'error',
			id,
			error: errorMessage(err),
			timestamp: Date.now(),
		});
	}
	sendTo(conn, payload);
}

function handleMessage(conn: string, raw: unknown, onHandshake?: () => void): void {
	let msg: Record<string, unknown>;
	try {
		msg = JSON.parse(String(raw)) as Record<string, unknown>;
	}
	catch {
		return;
	}

	if (msg.type === 'handshake') {
		if (msg.service !== SERVICE_ID) {
			// Something else is squatting on this port — do not talk to it.
			closeConn(conn);
			return;
		}
		sendTo(conn, JSON.stringify({ type: 'register', windowId }));
		onHandshake?.();
		return;
	}

	if (msg.type === 'execute' && typeof msg.code === 'string' && typeof msg.id === 'string') {
		void onExecute(conn, msg.id, msg.code);
		return;
	}

	if (msg.type === 'ping')
		sendTo(conn, JSON.stringify({ type: 'pong', id: msg.id, timestamp: Date.now() }));
}

/** Why each attempt on the first port failed — shown by the Connect dialog. */
let diag: string[] = [];

export function diagnostics(): string[] {
	return diag;
}

/** Resolves with the connection id once the bridge's handshake arrives, else null. */
function tryPort(host: string, port: number): Promise<string | null> {
	return new Promise((resolve) => {
		const conn = `aea-bridge-${port}`;
		const note = (why: string): void => {
			if (port === PORT_START)
				diag.push(`${host}:${port} ${why}`);
		};
		let settled = false;
		let opened = false;
		let timer: ReturnType<typeof setTimeout>;
		const finish = (ok: boolean): void => {
			if (settled)
				return;
			settled = true;
			clearTimeout(timer);
			if (!ok)
				closeConn(conn);
			resolve(ok ? conn : null);
		};
		timer = setTimeout(() => {
			note(opened ? 'opened but no handshake' : 'never opened (refused, blocked or unreachable)');
			finish(false);
		}, CONNECT_TIMEOUT_MS);

		try {
			eda.sys_WebSocket.register(
				conn,
				`ws://${host}:${port}/eda`,
				(ev: MessageEvent) => handleMessage(conn, ev.data, () => finish(true)),
				() => {
					opened = true;
				},
			);
		}
		catch (err) {
			note(`sys_WebSocket.register threw: ${errorMessage(err)}`);
			finish(false);
		}
	});
}

/** Scan the port range and keep the first bridge that answers correctly. */
export async function connect(): Promise<boolean> {
	if (connecting)
		return connId !== null;
	connecting = true;
	diag = [];
	try {
		// No close callback exists, so an old id may be dead — always start clean.
		if (connId !== null)
			closeConn(connId);
		connId = null;
		connectedHost = null;
		connectedPort = null;

		for (const host of HOSTS) {
			for (let port = PORT_START; port <= PORT_END; port++) {
				const conn = await tryPort(host, port);
				if (conn) {
					connId = conn;
					connectedHost = host;
					connectedPort = port;
					return true;
				}
			}
		}
		console.warn(
			`[gateway] no bridge on ${HOSTS.join('/')} ports ${PORT_START}-${PORT_END}`,
		);
		return false;
	}
	finally {
		connecting = false;
	}
}

export function disconnect(): void {
	if (connId !== null)
		closeConn(connId);
	connId = null;
	connectedHost = null;
	connectedPort = null;
}

export function status(): {
	connected: boolean;
	host: string | null;
	port: number | null;
	windowId: string;
} {
	return {
		connected: connId !== null,
		host: connectedHost,
		port: connectedPort,
		windowId,
	};
}
