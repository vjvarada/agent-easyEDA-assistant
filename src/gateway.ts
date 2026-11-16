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
 *                   {type:'ping', id}
 *
 * Transport is `eda.sys_WebSocket`, not the global `WebSocket`. On the macOS
 * desktop client (EasyEDA Pro 3.x) a global `new WebSocket('ws://127.0.0.1...')`
 * from extension code never reaches the bridge — no connection is logged at all —
 * while the host-provided API is the supported path for extensions that hold the
 * "Allow interactive with external" permission (it throws without it).
 *
 * `sys_WebSocket` exposes no error/close callbacks, so:
 *   - a port is "dead" when no valid handshake arrives within CONNECT_TIMEOUT_MS;
 *   - a live link is "dropped" when no pong arrives for HEARTBEAT_TIMEOUT_MS,
 *     after which we close it and rescan.
 *
 * Discovery tries each port in range and accepts the first that answers with a
 * handshake carrying the expected service id.
 *
 * NOTE: `console.log` is forbidden in extension code; only warn/error.
 */

const SERVICE_ID = 'easyeda-bridge';
const PORT_START = 49620;
const PORT_END = 49629;
const CONNECT_TIMEOUT_MS = 1500;
const RECONNECT_DELAY_MS = 4000;
const HEARTBEAT_INTERVAL_MS = 10000;
const HEARTBEAT_TIMEOUT_MS = 25000;

/**
 * `127.0.0.1` FIRST, deliberately: the bridge binds IPv4 loopback only, and
 * `localhost` may resolve to IPv6 `::1` first. `localhost` stays as a fallback.
 */
const HOSTS = ['127.0.0.1', 'localhost'];

/** Build an async function from a code string so snippets may `await` and `return`. */
const AsyncFunction = Object.getPrototypeOf(
	async (): Promise<void> => {},
).constructor as new (...args: string[]) => (...args: unknown[]) => Promise<unknown>;

interface Link {
	id: string;
	host: string;
	port: number;
}

let link: Link | null = null;
let lastPong = 0;
let seq = 0;
let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
let heartbeatTimer: ReturnType<typeof setInterval> | null = null;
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

function send(id: string, payload: string): boolean {
	try {
		eda.sys_WebSocket.send(id, payload);
		return true;
	}
	catch (err) {
		console.warn(`[gateway] send failed on ${id}: ${errorMessage(err)}`);
		return false;
	}
}

function closeId(id: string): void {
	try {
		eda.sys_WebSocket.close(id);
	}
	catch {
		// already closed or never opened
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

async function onExecute(socketId: string, id: string, code: string): Promise<void> {
	let payload: string;
	try {
		// `new AsyncFunction` compiles in GLOBAL scope, where the host does not define
		// `eda` (it is only in this module's scope), so hand it in as a parameter.
		const fn = new AsyncFunction('eda', code) as (api: typeof eda) => Promise<unknown>;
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
	send(socketId, payload);
}

function handleMessage(socketId: string, raw: unknown, onHandshake?: () => void): void {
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
			closeId(socketId);
			return;
		}
		if (send(socketId, JSON.stringify({ type: 'register', windowId })))
			onHandshake?.();
		return;
	}

	// Ignore traffic from sockets we have already abandoned.
	if (link === null || link.id !== socketId)
		return;

	if (msg.type === 'execute' && typeof msg.code === 'string' && typeof msg.id === 'string') {
		void onExecute(socketId, msg.id, msg.code);
		return;
	}

	if (msg.type === 'pong') {
		lastPong = Date.now();
		return;
	}

	if (msg.type === 'ping')
		send(socketId, JSON.stringify({ type: 'pong', id: msg.id, timestamp: Date.now() }));
}

function tryPort(host: string, port: number): Promise<string | null> {
	return new Promise((resolve) => {
		const id = `aea-bridge-${++seq}`;
		let settled = false;
		let timer: ReturnType<typeof setTimeout> | undefined;
		const finish = (value: string | null): void => {
			if (settled)
				return;
			settled = true;
			clearTimeout(timer);
			if (value === null)
				closeId(id);
			resolve(value);
		};
		timer = setTimeout(() => finish(null), CONNECT_TIMEOUT_MS);

		try {
			eda.sys_WebSocket.register(
				id,
				`ws://${host}:${port}/eda`,
				(ev: MessageEvent) => handleMessage(id, ev.data, () => finish(id)),
			);
		}
		catch (err) {
			// Throws when the extension lacks "Allow interactive with external".
			console.warn(`[gateway] sys_WebSocket.register failed: ${errorMessage(err)}`);
			finish(null);
		}
	});
}

function stopHeartbeat(): void {
	if (heartbeatTimer !== null) {
		clearInterval(heartbeatTimer);
		heartbeatTimer = null;
	}
}

function dropLink(): void {
	stopHeartbeat();
	if (link)
		closeId(link.id);
	link = null;
}

function startHeartbeat(): void {
	stopHeartbeat();
	lastPong = Date.now();
	heartbeatTimer = setInterval(() => {
		if (link === null)
			return;
		const alive = Date.now() - lastPong < HEARTBEAT_TIMEOUT_MS
			&& send(link.id, JSON.stringify({ type: 'ping', id: `hb-${Date.now()}`, timestamp: Date.now() }));
		if (!alive) {
			console.warn('[gateway] bridge stopped answering; reconnecting');
			dropLink();
			scheduleReconnect();
		}
	}, HEARTBEAT_INTERVAL_MS);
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
		return link !== null;
	if (link !== null)
		return true;

	connecting = true;
	stopped = false;
	try {
		for (const host of HOSTS) {
			for (let port = PORT_START; port <= PORT_END; port++) {
				const id = await tryPort(host, port);
				if (id) {
					link = { id, host, port };
					startHeartbeat();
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
	dropLink();
}

export function status(): {
	connected: boolean;
	host: string | null;
	port: number | null;
	windowId: string;
} {
	return {
		connected: link !== null,
		host: link?.host ?? null,
		port: link?.port ?? null,
		windowId,
	};
}
