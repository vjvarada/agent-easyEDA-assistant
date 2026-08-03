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
 * Discovery is pure WebSocket: we try each port in range and accept the first
 * one that answers with a handshake carrying the expected service id. There is
 * deliberately no HTTP health probe — in the browser editor an `http://`
 * subresource from an `https://` page is a mixed-content risk, whereas the
 * `ws://localhost` connection is exempt because loopback counts as a
 * potentially-trustworthy origin.
 *
 * NOTE: `console.log` is forbidden in extension code; only warn/error.
 */

const SERVICE_ID = 'easyeda-bridge';
const PORT_START = 49620;
const PORT_END = 49629;
const CONNECT_TIMEOUT_MS = 1500;
const RECONNECT_DELAY_MS = 4000;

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

/** Build an async function from a code string so snippets may `await` and `return`. */
const AsyncFunction = Object.getPrototypeOf(
	async (): Promise<void> => {},
).constructor as new (...args: string[]) => () => Promise<unknown>;

let socket: WebSocket | null = null;
let connectedHost: string | null = null;
let connectedPort: number | null = null;
let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
let connecting = false;
let stopped = false;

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

async function onExecute(ws: WebSocket, id: string, code: string): Promise<void> {
	let payload: string;
	try {
		const fn = new AsyncFunction(code);
		payload = safeEnvelope(id, await fn());
	}
	catch (err) {
		payload = JSON.stringify({
			type: 'error',
			id,
			error: errorMessage(err),
			timestamp: Date.now(),
		});
	}
	if (ws.readyState === WebSocket.OPEN)
		ws.send(payload);
}

function handleMessage(ws: WebSocket, raw: unknown, onHandshake?: () => void): void {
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
			try {
				ws.close();
			}
			catch {
				// ignore
			}
			return;
		}
		ws.send(JSON.stringify({ type: 'register', windowId }));
		onHandshake?.();
		return;
	}

	if (msg.type === 'execute' && typeof msg.code === 'string' && typeof msg.id === 'string') {
		void onExecute(ws, msg.id, msg.code);
		return;
	}

	if (msg.type === 'ping' && ws.readyState === WebSocket.OPEN)
		ws.send(JSON.stringify({ type: 'pong', id: msg.id, timestamp: Date.now() }));
}

function tryPort(host: string, port: number): Promise<WebSocket | null> {
	return new Promise((resolve) => {
		let ws: WebSocket;
		try {
			ws = new WebSocket(`ws://${host}:${port}/eda`);
		}
		catch {
			resolve(null);
			return;
		}

		let settled = false;
		let timer: ReturnType<typeof setTimeout>;
		const finish = (value: WebSocket | null): void => {
			if (settled)
				return;
			settled = true;
			clearTimeout(timer);
			resolve(value);
		};
		timer = setTimeout(() => {
			try {
				ws.close();
			}
			catch {
				// ignore
			}
			finish(null);
		}, CONNECT_TIMEOUT_MS);

		ws.addEventListener('message', (ev: MessageEvent) => {
			handleMessage(ws, ev.data, () => finish(ws));
		});
		ws.addEventListener('error', () => finish(null));
		ws.addEventListener('close', () => {
			finish(null);
			if (socket === ws) {
				socket = null;
				connectedHost = null;
				connectedPort = null;
				scheduleReconnect();
			}
		});
	});
}

function scheduleReconnect(): void {
	if (stopped || reconnectTimer !== null)
		return;
	reconnectTimer = setTimeout(() => {
		reconnectTimer = null;
		void connect();
	}, RECONNECT_DELAY_MS);
}

/** Scan the port range and keep the first bridge that answers correctly. */
export async function connect(): Promise<boolean> {
	if (connecting)
		return socket !== null;
	if (socket !== null && socket.readyState === WebSocket.OPEN)
		return true;

	connecting = true;
	stopped = false;
	try {
		for (const host of HOSTS) {
			for (let port = PORT_START; port <= PORT_END; port++) {
				const ws = await tryPort(host, port);
				if (ws) {
					socket = ws;
					connectedHost = host;
					connectedPort = port;
					return true;
				}
			}
		}
		console.warn(
			`[gateway] no bridge on ${HOSTS.join('/')} ports ${PORT_START}-${PORT_END}`,
		);
		scheduleReconnect();
		return false;
	}
	finally {
		connecting = false;
	}
}

export function disconnect(): void {
	stopped = true;
	if (reconnectTimer !== null) {
		clearTimeout(reconnectTimer);
		reconnectTimer = null;
	}
	if (socket) {
		try {
			socket.close();
		}
		catch {
			// ignore
		}
	}
	socket = null;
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
		connected: socket !== null && socket.readyState === WebSocket.OPEN,
		host: connectedHost,
		port: connectedPort,
		windowId,
	};
}
