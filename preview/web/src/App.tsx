import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { renderPcbToSvg } from '@render/renderer.ts';
import type { PreviewOptions, RawPcb } from '@render/types.ts';
import { LAYER_COLORS, LAYER_ORDER } from '@render/colors.ts';

interface GateState {
    gate: 'mechanical' | 'placement' | 'routing' | 'schematic-plan' | null;
    status: 'pending' | 'approved' | 'rejected' | 'idle';
    note?: string;
    updatedAt?: string;
}

type Tab = 'pcb' | 'sch' | 'plan' | 'live';

/** One difference between the live EasyEDA sheet and the last baseline. */
interface LiveChange { kind: string; text: string; absorb: 'plan' | 'solver' | 'derived'; des?: string }
interface LiveChanges {
    board: string; at: string; hash: string; baseline: boolean;
    counts?: { parts: number; markers: number; wires: number; nets: number };
    changes: LiveChange[];
}
interface LiveState {
    bridge?: string; paused?: boolean; board?: string; active?: string | null;
    error?: string;
    docs?: Record<string, { kind?: string; name?: string; syncedAt?: string; hash?: string; syncedHash?: string; note?: string }>;
}

// How an edit gets folded back in. Colour-coded because the distinction is
// the whole co-editing contract: "plan" edits are absorbed into plan.json,
// but a MOVE is a solver signal — the layout rule was wrong, and copying the
// coordinate would defeat a deliberately coordinate-free plan.
const ABSORB_STYLE: Record<string, { bg: string; label: string; hint: string }> = {
    plan: { bg: '#2e6bb8', label: 'plan', hint: 'absorbed into plan.json, then regenerate' },
    solver: { bg: '#9a6b12', label: 'solver', hint: 'layout rule was wrong — fix the template, do not copy the x/y' },
    derived: { bg: '#4a5560', label: 'derived', hint: 'solver output; regenerating reproduces it' },
};

interface ViewState { scale: number; tx: number; ty: number }
const VIEW0: ViewState = { scale: 1, tx: 0, ty: 0 };

const LAYER_PRESETS: Array<{ label: string; layers: string[] }> = [
    { label: 'All', layers: ['all'] },
    { label: 'Top', layers: ['TOP', 'TOP_SILKSCREEN', 'MULTI'] },
    { label: 'Bottom', layers: ['BOTTOM', 'BOTTOM_SILKSCREEN', 'MULTI'] },
    { label: 'Inner 1', layers: ['INNER_1', 'MULTI'] },
    { label: 'Inner 2', layers: ['INNER_2', 'MULTI'] },
    { label: 'Copper', layers: ['TOP', 'INNER_1', 'INNER_2', 'BOTTOM', 'MULTI'] },
];

/** Layers actually present on this board, in physical paint order, with a
 *  count of the objects on each. A layer list built from the render palette
 *  alone would offer 60 rows on a 4-layer board; a list built from the board
 *  shows what is really there and is the thing worth toggling. */
function layersPresent(raw: RawPcb | null): Array<{ layer: string; n: number }> {
    if (!raw) return [];
    const n = new Map<string, number>();
    const bump = (l?: string) => { if (l) n.set(l, (n.get(l) || 0) + 1); };
    raw.tracks?.forEach(t => bump(t.layer));
    raw.arcs?.forEach(a => bump(a.layer));
    raw.polygons?.forEach(g => bump(g.layer));
    raw.pads?.forEach(q => bump(q.layer));
    raw.outlines?.forEach(o => bump(o.layer));
    raw.vias?.forEach(() => bump('MULTI'));
    const order = (l: string) => {
        const i = LAYER_ORDER.indexOf(l);
        return i < 0 ? 999 : LAYER_ORDER.length - i;   // topmost first, as a stack reads
    };
    return [...n.entries()]
        .map(([layer, count]) => ({ layer, n: count }))
        .sort((a, b) => order(a.layer) - order(b.layer));
}

const styles: Record<string, React.CSSProperties> = {
    shell: { display: 'flex', flexDirection: 'column', height: '100%' },
    toolbar: {
        display: 'flex', alignItems: 'center', gap: 8, padding: '8px 12px',
        background: '#1f232b', borderBottom: '1px solid #333a45', flexWrap: 'wrap',
    },
    chip: {
        padding: '4px 10px', borderRadius: 14, border: '1px solid #3c4552',
        background: 'transparent', color: '#aeb4bf', cursor: 'pointer', fontSize: 12,
    },
    chipActive: { background: '#2d6cdf', borderColor: '#2d6cdf', color: '#fff' },
    layerBar: {
        display: 'flex', alignItems: 'center', gap: 6, padding: '6px 12px',
        background: '#181c22', borderBottom: '1px solid #333a45', flexWrap: 'wrap',
    },
    layerChip: {
        display: 'inline-flex', alignItems: 'center', gap: 6,
        padding: '3px 9px 3px 5px', borderRadius: 13, border: '1px solid #3c4552',
        background: 'transparent', color: '#aeb4bf', cursor: 'pointer', fontSize: 11,
    },
    layerChipOff: { opacity: 0.38, textDecoration: 'line-through' },
    swatch: {
        width: 11, height: 11, borderRadius: 3, border: '1px solid #00000066',
        display: 'inline-block', flex: '0 0 auto',
    },
    layerCount: { color: '#767d8a', fontSize: 10 },
    tab: {
        padding: '5px 14px', borderRadius: 6, border: '1px solid transparent',
        background: 'transparent', color: '#aeb4bf', cursor: 'pointer', fontSize: 13,
        fontWeight: 600,
    },
    tabActive: { background: '#2d6cdf', color: '#fff' },
    input: {
        background: '#14161b', border: '1px solid #3c4552', borderRadius: 6,
        color: '#d6d8de', padding: '4px 8px', fontSize: 12, width: 110,
    },
    select: {
        background: '#14161b', border: '1px solid #3c4552', borderRadius: 6,
        color: '#d6d8de', padding: '4px 8px', fontSize: 12,
    },
    viewport: { flex: 1, overflow: 'hidden', position: 'relative', cursor: 'grab' },
    status: {
        padding: '4px 12px', fontSize: 11, color: '#8a919e',
        background: '#1a1d24', borderTop: '1px solid #333a45',
        display: 'flex', gap: 16, alignItems: 'center',
    },
    gateBar: {
        display: 'flex', alignItems: 'center', gap: 12, padding: '10px 14px',
        background: '#3c2e10', borderBottom: '1px solid #6b5518', color: '#f4d47c', fontSize: 13,
    },
    gateBtn: {
        padding: '6px 16px', borderRadius: 6, border: 'none',
        cursor: 'pointer', fontWeight: 600, fontSize: 13,
    },
    liveBar: {
        // wrap: in a narrow Simple Browser panel a nowrap flex row pushes the
        // action buttons off the right edge, so the banner reads as an alert
        // with no way to act on it -- which is exactly how it was reported.
        display: 'flex', alignItems: 'center', flexWrap: 'wrap',
        gap: 12, padding: '8px 14px',
        background: '#3a2a0c', borderBottom: '1px solid #7a5c12', color: '#f0c46a', fontSize: 13,
    },
    changeList: {
        width: 340, flexShrink: 0, overflow: 'auto', background: '#171a20',
        borderLeft: '1px solid #333a45', fontSize: 11, color: '#c9ced8',
    },
    changeRow: {
        display: 'flex', gap: 8, padding: '5px 8px',
        borderBottom: '1px solid #23272f', alignItems: 'baseline',
    },
    absorbTag: {
        flexShrink: 0, borderRadius: 4, padding: '1px 6px', fontSize: 10,
        fontWeight: 700, color: '#fff',
    },
    badge: {
        marginLeft: 6, background: '#e08a00', color: '#1a1d24', borderRadius: 9,
        padding: '0 6px', fontSize: 11, fontWeight: 700,
    },
    zoomBtn: {
        width: 26, height: 26, borderRadius: 6, border: '1px solid #3c4552',
        background: 'transparent', color: '#aeb4bf', cursor: 'pointer', fontSize: 14,
        lineHeight: '1', padding: 0,
    },
};

const GATE_LABEL: Record<string, string> = {
    'mechanical': 'Mechanical preview',
    'placement': 'Placement',
    'routing': 'Routing',
    'schematic-plan': 'Schematic plan',
};

/**
 * Shows whether the panel is auto-following the board the agent is writing, or
 * pinned to one the user chose. Clicking it toggles. Without this the follow
 * behaviour is invisible: the board silently changing under you is confusing,
 * and so is it NOT changing when you expected it to.
 */
function FollowChip({ pinned, onToggle }: { pinned: boolean; onToggle: (on: boolean) => void }) {
    return (
        <button
            onClick={() => onToggle(!pinned)}
            title={pinned
                ? 'Pinned to this board — click to follow the board being generated'
                : 'Following the most recently generated board — click to pin this one'}
            style={{
                background: pinned ? '#3a3f4b' : '#1f6f43',
                color: pinned ? '#c8cdd8' : '#d6ffe6',
                border: '1px solid ' + (pinned ? '#4a5060' : '#2c8f59'),
                borderRadius: 4, fontSize: 11, padding: '3px 8px',
                cursor: 'pointer', whiteSpace: 'nowrap',
            }}
        >{pinned ? '📌 pinned' : '⟳ following'}</button>
    );
}

export function App() {
    const [raw, setRaw] = useState<RawPcb | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [cachedAt, setCachedAt] = useState<number>(0);
    const [tab, setTab] = useState<Tab>('pcb');
    // Boards the PCB view can switch between. Unlike Plan/Live -- which render
    // files on disk -- the PCB view reads the LIVE app, so the switchable set is
    // whatever is actually OPEN. One window per project, because openDocument
    // does not cross projects in local-projects mode.
    const [pcbTargets, setPcbTargets] = useState<Array<{ windowId: string; project?: string;
        docType?: number; boards?: Array<{ name: string; pcb?: string }>; error?: string }>>([]);
    const [pcbKnown, setPcbKnown] = useState<Array<{ board: string; open: boolean;
        windowId?: string | null; pcb?: string | null }>>([]);
    const [pcbTarget, setPcbTarget] = useState<string>('');
    const [pcbBusy, setPcbBusy] = useState(false);
    const loadPcbTargets = async () => {
        try {
            const r = await fetch('/api/pcb/boards');
            const d = await r.json();
            setPcbTargets(d.windows || []);
            setPcbKnown(d.known || []);
            if (d.target) setPcbTarget(d.target);
        } catch { /* bridge down -- selector stays empty */ }
    };
    const selectPcb = async (windowId: string, pcb?: string) => {
        setPcbBusy(true);
        try {
            await fetch('/api/pcb/select', {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ windowId, pcb }),
            });
            setPcbTarget(windowId);
        } finally { setPcbBusy(false); }
    };
    const [schTs, setSchTs] = useState(() => Date.now());
    const [schState, setSchState] = useState<'loading' | 'ok' | 'error'>('loading');
    const [planTs, setPlanTs] = useState(() => Date.now());
    const [planBoards, setPlanBoards] = useState<string[]>([]);
    const [planBoard, setPlanBoard] = useState<string>('');
    const [planUpdatedAt, setPlanUpdatedAt] = useState<number>(0);
    const [preset, setPreset] = useState(0);
    const [hidden, setHidden] = useState<string[]>([]);
    const [showLayers, setShowLayers] = useState(true);
    const [netFilter, setNetFilter] = useState('');
    const [compFilter, setCompFilter] = useState('');
    const [gate, setGate] = useState<GateState>({ gate: null, status: 'idle' });
    const [loading, setLoading] = useState(false);
    const [liveState, setLiveState] = useState<LiveState>({});
    const [liveChanges, setLiveChanges] = useState<LiveChanges | null>(null);
    const [liveBoards, setLiveBoards] = useState<string[]>([]);
    const [liveBoard, setLiveBoard] = useState<string>('');
    const [liveTs, setLiveTs] = useState(() => Date.now());
    // schematic pages (multi-page plans): keys/titles from plan.json, live
    // uuids best-effort from the bridge. '' = page 1 (plain layout-preview).
    const [schPages, setSchPages] = useState<{ key: string; title: string; uuid?: string }[]>([]);
    const [planPage, setPlanPage] = useState('');
    const [schPage, setSchPage] = useState(0);   // index into schPages
    const [livePage, setLivePage] = useState('');  // '' = bound page 1, else uuid8
    const [absorbMsg, setAbsorbMsg] = useState<string>('');
    // "pinned" = the user picked a board by hand, so stop auto-following the
    // most recently written one. A ref as well as state because the fetch
    // callbacks are memoised and must read the CURRENT value, not a closure.
    const [pinned, setPinned] = useState(false);
    const pinnedRef = useRef(false);
    const pinBoard = useCallback((on: boolean) => {
        pinnedRef.current = on;
        setPinned(on);
    }, []);

    const viewportRef = useRef<HTMLDivElement>(null);
    // per-tab pan/zoom so switching tabs never loses your place
    const [views, setViews] = useState<Record<Tab, ViewState>>({
        pcb: VIEW0, sch: VIEW0, plan: VIEW0, live: VIEW0,
    });
    const view = views[tab];
    const setView = useCallback((updater: (v: ViewState) => ViewState) => {
        setViews(vs => ({ ...vs, [tab]: updater(vs[tab]) }));
    }, [tab]);
    const dragRef = useRef<{ x: number; y: number; tx: number; ty: number } | null>(null);
    const tabRef = useRef(tab);
    tabRef.current = tab;

    const fetchRaw = useCallback(async (refresh = false) => {
        setLoading(true);
        try {
            const res = await fetch(`/api/raw${refresh ? '?refresh=1' : ''}`);
            const body = await res.json();
            if (body.error) throw new Error(body.error);
            setRaw(body.raw);
            setCachedAt(body.cachedAt);
            setError(null);
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        } finally {
            setLoading(false);
        }
    }, []);

    const fetchGate = useCallback(async () => {
        try {
            const res = await fetch('/api/state');
            setGate(await res.json());
        } catch { /* server down; leave stale */ }
    }, []);

    const fetchPlanBoards = useCallback(async () => {
        try {
            const res = await fetch('/api/plan/boards');
            const body = await res.json() as {
                boards: string[]; live?: string[];
                meta?: Record<string, { plan: number; live: number }>;
                newest?: string;
            };
            setPlanBoards(body.boards);
            setLiveBoards(body.live || []);
            // FOLLOW the board being worked on. The old code was
            // `setPlanBoard(b => b || body.boards[0])`, and that `b ||` pinned
            // whichever board was selected first — so a board created later in
            // the session never showed up and the panel sat on stale content
            // until a manual reload (user report 2026-08-05).
            const freshest = (list: string[], key: 'plan' | 'live') => {
                const m = body.meta || {};
                return [...list].sort((a, b) => (m[b]?.[key] || 0) - (m[a]?.[key] || 0))[0] || '';
            };
            if (!pinnedRef.current) {
                setPlanBoard(freshest(body.boards, 'plan') || body.boards[0] || '');
                setLiveBoard(freshest(body.live || [], 'live') || (body.live || [])[0] || '');
            } else {
                // still recover if the pinned board disappeared
                setPlanBoard(b => (b && body.boards.includes(b)) ? b : (body.boards[0] || ''));
                setLiveBoard(b => (b && (body.live || []).includes(b)) ? b : ((body.live || [])[0] || ''));
            }
        } catch { /* no boards yet */ }
    }, []);

    const fetchLive = useCallback(async (board?: string, page?: string) => {
        try {
            const q = board ? `?board=${board}${page ? `&page=${page}` : ''}` : '';
            const res = await fetch(`/api/live${q}`);
            const body = await res.json() as { state: LiveState; board: string; changes: LiveChanges | null };
            setLiveState(body.state || {});
            setLiveChanges(body.changes);
            if (body.board) setLiveBoard(b => b || body.board);
        } catch { /* server down; leave stale */ }
    }, []);

    // Fold the live sheet's positions back into plan.json and re-render, so a
    // later regenerate reproduces the user's layout instead of reverting it.
    // The server fails the call if the absorbed plan does not reproduce the
    // sheet exactly, so a silent "done" here really does mean aligned.
    const absorbIntoPlan = useCallback(async (board: string) => {
        if (!board) return;
        setLoading(true);
        setAbsorbMsg('absorbing…');
        try {
            const res = await fetch('/api/live/absorb', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ board }),
            });
            const body = await res.json() as { ok?: boolean; failed?: string; log?: string; error?: string };
            const exact = /exact: \d+\/\d+ parts/.test(body.log || '');
            setAbsorbMsg(body.ok
                ? (exact ? 'absorbed — plan now matches the sheet exactly'
                    : 'absorbed, but NOT exact — see log')
                : `failed at ${body.failed || '?'}: ${body.error || ''}`);
            await fetchLive(board);
            setLiveTs(Date.now());
            setPlanTs(Date.now());
        } catch (e) {
            setAbsorbMsg(`failed: ${e}`);
        } finally { setLoading(false); }
    }, [fetchLive]);

    // schematic page manifest for the Plan/Live/Schematic page switcher
    useEffect(() => {
        const b = planBoard || liveBoard;
        if (!b) { setSchPages([]); return; }
        fetch(`/api/sch/pages?board=${b}`).then(r => r.json())
            .then(body => setSchPages((body as { pages?: { key: string; title: string; uuid?: string }[] }).pages || []))
            .catch(() => setSchPages([]));
    }, [planBoard, liveBoard]);

    useEffect(() => {
        fetchRaw();
        fetchGate();
        fetchPlanBoards();
        fetchLive();

        let ws: WebSocket | null = null;
        let closed = false;
        const connect = () => {
            ws = new WebSocket(`ws://${location.host}/ws`);
            ws.onmessage = event => {
                try {
                    const msg = JSON.parse(event.data);
                    // The panel was rebuilt underneath us — this tab is still
                    // running the old bundle, so reload to pick up new UI.
                    if (msg.type === 'ui-updated') { location.reload(); return; }
                    if (msg.type === 'raw-updated') fetchRaw();
                    if (msg.type === 'state-updated') setGate(msg.state);
                    if (msg.type === 'plan-updated') {
                        // jump to the board that actually changed — a generic
                        // "something updated" only re-fetched the board already
                        // selected, which is why a new board never appeared
                        if (msg.board && !pinnedRef.current) setPlanBoard(msg.board);
                        setPlanTs(Date.now());
                        setPlanUpdatedAt(Date.now());
                        fetchPlanBoards();
                    }
                    if (msg.type === 'live-updated') {
                        setLiveState(msg.state || {});
                        if (msg.changes !== undefined) setLiveChanges(msg.changes);
                        const b = msg.board || (msg.state && msg.state.board);
                        if (b && !pinnedRef.current) setLiveBoard(b);
                        setLiveTs(Date.now());
                        fetchPlanBoards();
                    }
                } catch { /* ignore malformed */ }
            };
            ws.onclose = () => { if (!closed) setTimeout(connect, 2000); };
        };
        connect();
        // The watcher pushes over WS, but a panel opened while the watcher is
        // idle would show nothing until the user's next edit — so poll slowly
        // as a floor. Cheap: this reads a JSON file, never the bridge.
        const slow = setInterval(() => fetchLive(), 10000);
        return () => { closed = true; clearInterval(slow); ws?.close(); };
    }, [fetchRaw, fetchGate, fetchPlanBoards, fetchLive]);

    // Wheel zoom MUST be a native non-passive listener: React attaches onWheel
    // passively, so preventDefault() is ignored and the page scrolls instead
    // of zooming (user report 2026-08-02: "not able to zoom the schematic").
    useEffect(() => {
        const el = viewportRef.current;
        if (!el) return;
        const onWheel = (event: WheelEvent) => {
            event.preventDefault();
            const rect = el.getBoundingClientRect();
            const mx = event.clientX - rect.left;
            const my = event.clientY - rect.top;
            const t = tabRef.current;
            setViews(vs => {
                const v = vs[t];
                const factor = event.deltaY < 0 ? 1.15 : 1 / 1.15;
                const scale = Math.min(60, Math.max(0.1, v.scale * factor));
                const k = scale / v.scale;
                return { ...vs, [t]: { scale, tx: mx - k * (mx - v.tx), ty: my - k * (my - v.ty) } };
            });
        };
        el.addEventListener('wheel', onWheel, { passive: false });
        return () => el.removeEventListener('wheel', onWheel);
    }, []);

    const zoomBy = useCallback((factor: number) => {
        const el = viewportRef.current;
        const rect = el?.getBoundingClientRect();
        const mx = rect ? rect.width / 2 : 0;
        const my = rect ? rect.height / 2 : 0;
        setView(v => {
            const scale = Math.min(60, Math.max(0.1, v.scale * factor));
            const k = scale / v.scale;
            return { scale, tx: mx - k * (mx - v.tx), ty: my - k * (my - v.ty) };
        });
    }, [setView]);

    const nets = useMemo(() => {
        if (!raw) return [];
        const set = new Set<string>();
        raw.pads.forEach(p => p.net && set.add(p.net));
        raw.tracks.forEach(t => t.net && set.add(t.net));
        return [...set].sort();
    }, [raw]);

    const designators = useMemo(
        () => raw ? raw.components.map(c => c.designator).sort() : [],
        [raw],
    );

    const boardLayers = useMemo(() => layersPresent(raw), [raw]);

    // What the renderer is handed. With nothing hidden this stays 'all', which
    // is the renderer's fast path; hide anything and it becomes the explicit
    // list of what is left, BOARD_OUTLINE included -- drop that and the board
    // loses its edge.
    const activeLayers = useMemo(() => {
        if (!hidden.length) return ['all'];
        const live = boardLayers.map(l => l.layer).filter(l => !hidden.includes(l));
        return live.length ? live : ['__none__'];
    }, [hidden, boardLayers]);

    const svgMarkup = useMemo(() => {
        if (!raw) return '';
        const options: PreviewOptions = {
            layers: activeLayers,
            highlightNets: netFilter ? [netFilter] : [],
            highlightComponents: compFilter ? [compFilter] : [],
            zoom: { mode: 'full' },
            paddingMm: 2,
            show: {},
            widthPx: 1200,
        };
        return renderPcbToSvg(raw, options).svg;
    }, [raw, activeLayers, netFilter, compFilter]);

    const onPointerDown = useCallback((event: React.PointerEvent) => {
        (event.target as Element).setPointerCapture?.(event.pointerId);
        dragRef.current = { x: event.clientX, y: event.clientY, tx: view.tx, ty: view.ty };
    }, [view]);

    const onPointerMove = useCallback((event: React.PointerEvent) => {
        const d = dragRef.current;
        if (!d) return;
        setView(v => ({ ...v, tx: d.tx + event.clientX - d.x, ty: d.ty + event.clientY - d.y }));
    }, [setView]);

    const onPointerUp = useCallback(() => { dragRef.current = null; }, []);

    const setGateStatus = useCallback(async (status: 'approved' | 'rejected') => {
        const res = await fetch('/api/state', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ status }),
        });
        setGate(await res.json());
    }, []);

    const transformStyle: React.CSSProperties = {
        transform: `translate(${view.tx}px, ${view.ty}px) scale(${view.scale})`,
        transformOrigin: '0 0',
        width: '100%',
        height: '100%',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
    };

    const liveEdits = liveChanges?.changes ?? [];
    const bridgeLabel = liveState.paused ? 'paused (agent writing)'
        : liveState.bridge === 'ok' ? 'watching'
            : liveState.bridge === 'disconnected' ? 'EasyEDA not connected'
                : liveState.bridge || 'watcher not running';
    const bridgeColour = liveState.bridge === 'ok' ? '#7fdc9a'
        : liveState.paused ? '#f0c46a' : '#e58c8c';

    return (
        <div style={styles.shell}>
            {liveEdits.length > 0 && (
                <div style={styles.liveBar}>
                    <strong>{liveEdits.length} local edit(s) in EasyEDA</strong>
                    <span style={{ flex: '1 1 240px', minWidth: 0 }}>
                        not in the plan — regenerating would revert them. EasyEDA is the source of truth.
                    </span>
                    {absorbMsg && <span style={{ opacity: 0.85 }}>{absorbMsg}</span>}
                    <button
                        style={{ ...styles.gateBtn, background: '#8a6d1a', color: '#fff' }}
                        onClick={() => { setTab('live'); setLiveTs(Date.now()); }}
                    >Review</button>
                    <button
                        style={{ ...styles.gateBtn, background: '#2e7d9e', color: '#fff', ...(loading ? { opacity: 0.5 } : {}) }}
                        disabled={loading}
                        title="Fold these positions into plan.json so a regenerate reproduces them"
                        onClick={() => absorbIntoPlan(liveBoard)}
                    >{loading ? 'Absorbing…' : 'Absorb into plan'}</button>
                </div>
            )}

            {gate.status === 'pending' && (
                <div style={styles.gateBar}>
                    <strong>{GATE_LABEL[gate.gate || ''] || gate.gate} awaiting approval</strong>
                    <span style={{ flex: 1 }}>{gate.note || ''}</span>
                    <button style={{ ...styles.gateBtn, background: '#2e9e44', color: '#fff' }} onClick={() => setGateStatus('approved')}>Approve</button>
                    <button style={{ ...styles.gateBtn, background: '#c23c3c', color: '#fff' }} onClick={() => setGateStatus('rejected')}>Reject</button>
                </div>
            )}

            <div style={styles.toolbar}>
                <button style={{ ...styles.tab, ...(tab === 'pcb' ? styles.tabActive : {}) }} onClick={() => { setTab('pcb'); loadPcbTargets(); }}>PCB</button>
                <button
                    style={{ ...styles.tab, ...(tab === 'sch' ? styles.tabActive : {}) }}
                    onClick={() => { setTab('sch'); setSchState('loading'); setSchTs(Date.now()); }}
                >Schematic</button>
                <button style={{ ...styles.tab, ...(tab === 'plan' ? styles.tabActive : {}) }} onClick={() => setTab('plan')}>Plan</button>
                <button
                    style={{ ...styles.tab, ...(tab === 'live' ? styles.tabActive : {}) }}
                    onClick={() => { setTab('live'); setLiveTs(Date.now()); fetchLive(liveBoard); }}
                    title="Local mirror of the live EasyEDA sheet"
                >
                    Live
                    {liveEdits.length > 0 && <span style={styles.badge}>{liveEdits.length}</span>}
                </button>
                <span style={{ width: 12 }} />

                {tab === 'pcb' && LAYER_PRESETS.map((p, i) => (
                    <button
                        key={p.label}
                        style={{ ...styles.chip, ...(i === preset ? styles.chipActive : {}) }}
                        onClick={() => {
                            setPreset(i);
                            // a preset is just a bulk set of the same visibility
                            // state the checkboxes write, or the two disagree
                            setHidden(p.layers.includes('all') ? []
                                : boardLayers.map(l => l.layer)
                                    .filter(l => !p.layers.includes(l)));
                        }}
                    >{p.label}</button>
                ))}
                {tab === 'pcb' && (
                    <button
                        style={{ ...styles.chip, ...(showLayers ? styles.chipActive : {}) }}
                        title="per-layer visibility"
                        onClick={() => setShowLayers(v => !v)}
                    >Layers{hidden.length ? ` (${hidden.length} hidden)` : ''}</button>
                )}
                {tab === 'pcb' && <>
                    <span style={{ width: 12 }} />
                    <input
                        style={styles.input} list="nets" placeholder="highlight net"
                        value={netFilter} onChange={e => setNetFilter(e.target.value)}
                    />
                    <datalist id="nets">{nets.map(n => <option key={n} value={n} />)}</datalist>
                    <input
                        style={styles.input} list="comps" placeholder="highlight comp"
                        value={compFilter} onChange={e => setCompFilter(e.target.value)}
                    />
                    <datalist id="comps">{designators.map(d => <option key={d} value={d} />)}</datalist>
                </>}
                {tab === 'pcb' && (() => {
                    const opts: Array<{ key: string; label: string; win: string;
                                        pcb?: string; open: boolean }> = [];
                    for (const k of pcbKnown) {
                        opts.push({
                            key: k.open && k.windowId ? k.windowId : 'closed:' + k.board,
                            label: k.board + (k.open ? '' : '  (not open)'),
                            win: k.windowId || '', pcb: k.pcb || undefined, open: k.open,
                        });
                    }
                    // any open window the boards/ scan did not match by name
                    for (const w of pcbTargets) {
                        if (w.error || opts.some(o => o.win === w.windowId)) continue;
                        for (const b of (w.boards || [])) {
                            opts.push({
                                key: w.windowId, label: (w.project || 'project') + ' / ' + b.name,
                                win: w.windowId, pcb: b.pcb, open: true,
                            });
                        }
                    }
                    if (!opts.length) return null;
                    const cur = opts.find(o => o.open && o.win === pcbTarget)
                        || opts.find(o => o.open) || opts[0];
                    return (
                        <select
                            style={styles.select} value={cur.key} disabled={pcbBusy}
                            title="Switch which open board the PCB view reads"
                            onChange={e => {
                                const o = opts.find(x => x.key === e.target.value);
                                if (o && o.open && o.win) selectPcb(o.win, o.pcb);
                            }}
                        >
                            {opts.map(o => (
                                <option key={o.key} value={o.key} disabled={!o.open}>{o.label}</option>
                            ))}
                        </select>
                    );
                })()}
                {tab === 'pcb' && (
                    <button
                        style={styles.tab} disabled={pcbBusy} onClick={loadPcbTargets}
                        title="Re-scan EasyEDA for open boards (use after opening a project or reconnecting the bridge)"
                    >{pcbBusy ? '...' : 'Rescan'}</button>
                )}
                {tab === 'live' && (<>
                    {liveBoards.length > 1 && (
                        <select
                            style={styles.select} value={liveBoard}
                            onChange={e => { pinBoard(true); setLiveBoard(e.target.value); fetchLive(e.target.value); setLiveTs(Date.now()); }}
                        >
                            {liveBoards.map(b => <option key={b} value={b}>{b}</option>)}
                        </select>
                    )}
                    {liveBoards.length > 1 && <FollowChip pinned={pinned} onToggle={pinBoard} />}
                    <span style={{ color: bridgeColour, fontSize: 12 }}>● {bridgeLabel}</span>
                </>)}
                {tab === 'plan' && planBoards.length > 1 && (<>
                    <select
                        style={styles.select} value={planBoard}
                        onChange={e => { pinBoard(true); setPlanBoard(e.target.value); setPlanTs(Date.now()); }}
                    >
                        {planBoards.map(b => <option key={b} value={b}>{b}</option>)}
                    </select>
                    <FollowChip pinned={pinned} onToggle={pinBoard} />
                </>)}

                {(tab === 'plan' || tab === 'live' || tab === 'sch') && schPages.length > 1 && (
                    <span style={{ display: 'inline-flex', gap: 4 }}>
                        {schPages.map((pg, i) => {
                            const active = tab === 'plan'
                                ? (planPage === (i === 0 ? '' : pg.key))
                                : schPage === i;
                            return (
                                <button
                                    key={pg.key}
                                    style={{ ...styles.chip, ...(active ? { background: '#2e6bb8', color: '#fff' } : {}), ...(loading ? { opacity: 0.5 } : {}) }}
                                    disabled={loading}
                                    title={pg.title}
                                    onClick={async () => {
                                        if (tab === 'plan') { setPlanPage(i === 0 ? '' : pg.key); setPlanTs(Date.now()); return; }
                                        if (tab === 'live') {
                                            // instant: serve the cached per-page mirror; "Sync pages"
                                            // refreshes the cache when it goes stale
                                            const p = i === 0 ? '' : (pg.uuid || '').slice(0, 8);
                                            setLivePage(p);
                                            setSchPage(i);
                                            await fetchLive(liveBoard, p);
                                            setLiveTs(Date.now());
                                            return;
                                        }
                                        // sch: flip the app to that page (deliberate, user-initiated
                                        // -- the EasyEDA tab follows), then re-capture.
                                        if (!pg.uuid) return;
                                        setLoading(true);
                                        try {
                                            await fetch('/api/sch/activate', {
                                                method: 'POST', headers: { 'Content-Type': 'application/json' },
                                                body: JSON.stringify({ uuid: pg.uuid }),
                                            });
                                            setSchPage(i);
                                            setSchState('loading'); setSchTs(Date.now());
                                        } finally { setLoading(false); }
                                    }}
                                >{i + 1}</button>
                            );
                        })}
                    </span>
                )}
                <span style={{ flex: 1 }} />
                <button style={styles.zoomBtn} title="zoom out" onClick={() => zoomBy(1 / 1.3)}>−</button>
                <span style={{ color: '#8a919e', fontSize: 11, minWidth: 42, textAlign: 'center' }}>{Math.round(view.scale * 100)}%</span>
                <button style={styles.zoomBtn} title="zoom in" onClick={() => zoomBy(1.3)}>+</button>
                <button style={styles.chip} onClick={() => setView(() => VIEW0)}>Fit</button>
                <button
                    style={{ ...styles.chip, ...(loading ? { opacity: 0.5 } : {}) }}
                    disabled={loading}
                    onClick={async () => {
                        if (tab === 'sch') { setSchState('loading'); setSchTs(Date.now()); return; }
                        if (tab === 'plan') { setPlanTs(Date.now()); return; }
                        if (tab === 'live') {
                            setLoading(true);
                            try {
                                // refresh the SELECTED page: flip the app to it
                                // first so `schwatch once` mirrors that page
                                const sel = schPages[schPage];
                                if (livePage && sel?.uuid) {
                                    await fetch('/api/sch/activate', {
                                        method: 'POST', headers: { 'Content-Type': 'application/json' },
                                        body: JSON.stringify({ uuid: sel.uuid }),
                                    });
                                }
                                await fetch('/api/live/check', {
                                    method: 'POST',
                                    headers: { 'Content-Type': 'application/json' },
                                    body: JSON.stringify({ board: liveBoard }),
                                });
                                await fetchLive(liveBoard, livePage);
                                setLiveTs(Date.now());
                            } finally { setLoading(false); }
                            return;
                        }
                        await fetch('/api/refresh', { method: 'POST' }).catch(() => fetchRaw(true));
                    }}
                >{loading ? 'Loading…' : tab === 'live' ? 'Check now' : 'Refresh'}</button>
                {tab === 'live' && (
                    <button
                        style={{ ...styles.chip, ...(loading || !liveBoard ? { opacity: 0.5 } : {}) }}
                        disabled={loading || !liveBoard}
                        title="Fold the live positions into plan.json and re-render the Plan tab"
                        onClick={() => absorbIntoPlan(liveBoard)}
                    >Absorb into plan</button>
                )}
                {tab === 'live' && schPages.length > 1 && (
                    <button
                        style={{ ...styles.chip, ...(loading || !liveBoard ? { opacity: 0.5 } : {}) }}
                        disabled={loading || !liveBoard}
                        title="Mirror every page into the cache (the EasyEDA tab cycles once); page buttons then switch instantly"
                        onClick={async () => {
                            setLoading(true);
                            try {
                                await fetch('/api/live/sync-pages', {
                                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                                    body: JSON.stringify({ board: liveBoard }),
                                });
                                await fetchLive(liveBoard, livePage);
                                setLiveTs(Date.now());
                            } finally { setLoading(false); }
                        }}
                    >Sync pages</button>
                )}
                {tab === 'live' && absorbMsg && (
                    <span style={{ fontSize: 11, opacity: 0.8, marginLeft: 6 }}>{absorbMsg}</span>
                )}
            </div>

            {tab === 'pcb' && showLayers && boardLayers.length > 0 && (
                <div style={styles.layerBar}>
                    <span style={{ color: '#767d8a', fontSize: 11, marginRight: 2 }}>
                        layers on this board
                    </span>
                    {boardLayers.map(({ layer, n }) => {
                        const off = hidden.includes(layer);
                        return (
                            <button
                                key={layer}
                                style={{ ...styles.layerChip, ...(off ? styles.layerChipOff : {}) }}
                                title={off ? `show ${layer}` : `hide ${layer}`}
                                onClick={() => setHidden(h => h.includes(layer)
                                    ? h.filter(x => x !== layer) : [...h, layer])}
                            >
                                <span style={{
                                    ...styles.swatch,
                                    background: LAYER_COLORS[layer] || '#cccccc',
                                }} />
                                {layer}
                                <span style={styles.layerCount}>{n}</span>
                            </button>
                        );
                    })}
                    <span style={{ flex: 1 }} />
                    <button style={styles.chip} onClick={() => setHidden([])}>Show all</button>
                    <button
                        style={styles.chip}
                        onClick={() => setHidden(boardLayers.map(l => l.layer)
                            .filter(l => l !== 'BOARD_OUTLINE'))}
                    >Hide all</button>
                    <button
                        style={styles.chip}
                        title="everything except copper and the outline"
                        onClick={() => setHidden(boardLayers.map(l => l.layer).filter(l =>
                            l !== 'BOARD_OUTLINE' && l !== 'MULTI'
                            && l !== 'TOP' && l !== 'BOTTOM' && !l.startsWith('INNER_')))}
                    >Copper only</button>
                </div>
            )}

            <div
                ref={viewportRef}
                style={{ ...styles.viewport, background: tab === 'plan' ? '#fffdf5' : undefined }}
                onPointerDown={onPointerDown}
                onPointerMove={onPointerMove}
                onPointerUp={onPointerUp}
            >
                {error && tab === 'pcb' && (
                    <div style={{ padding: 24, color: '#e58c8c', maxWidth: 640 }}>
                        <h3>Cannot load board</h3>
                        <p style={{ marginTop: 8, lineHeight: 1.5 }}>{error}</p>
                    </div>
                )}
                {!error && tab === 'pcb' && raw && (
                    <div
                        style={transformStyle}
                        // Renderer output is locally generated SVG, not user content.
                        dangerouslySetInnerHTML={{ __html: svgMarkup.replace(/width="\d+" height="\d+"/, 'style="max-width:100%;max-height:100%"') }}
                    />
                )}
                {tab === 'sch' && (
                    <>
                        {schState !== 'ok' && (
                            <div style={{ position: 'absolute', inset: 0, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 12, zIndex: 1 }}>
                                {schState === 'loading' && <span style={{ color: '#8a919e' }}>Capturing schematic from EasyEDA… (~5 s, the EasyEDA tab flips briefly)</span>}
                                {schState === 'error' && <>
                                    <span style={{ color: '#e58c8c' }}>Schematic capture failed — is EasyEDA running with this project open?</span>
                                    <button style={{ ...styles.chip }} onClick={() => { setSchState('loading'); setSchTs(Date.now()); }}>Retry</button>
                                </>}
                            </div>
                        )}
                        <div style={{ ...transformStyle, visibility: schState === 'ok' ? 'visible' : 'hidden' }}>
                            <img
                                src={`/api/sch.png?page=0&t=${schTs}`}
                                style={{ maxWidth: '100%', maxHeight: '100%' }}
                                alt="Schematic sheet (captured from EasyEDA)"
                                onLoad={() => setSchState('ok')}
                                onError={() => setSchState('error')}
                            />
                        </div>
                    </>
                )}
                {tab === 'live' && (
                    liveBoard ? (<>
                        <div style={transformStyle}>
                            <img
                                src={`/api/live.svg?board=${liveBoard}&page=${livePage}&t=${liveTs}`}
                                style={{ maxWidth: '100%', maxHeight: '100%' }}
                                alt={`Live mirror of the EasyEDA sheet: ${liveBoard}`}
                            />
                        </div>
                        {liveEdits.length > 0 && (
                            <div
                                style={{ ...styles.changeList, position: 'absolute', top: 0, right: 0, bottom: 0 }}
                                // the viewport pans on pointer-down; the list must not drag the sheet
                                onPointerDown={e => e.stopPropagation()}
                            >
                                <div style={{ padding: '6px 8px', color: '#f0c46a', borderBottom: '1px solid #333a45' }}>
                                    changes vs baseline · {liveChanges?.at?.replace('T', ' ')}
                                </div>
                                {liveEdits.map((c, i) => {
                                    const s = ABSORB_STYLE[c.absorb] || ABSORB_STYLE.derived;
                                    return (
                                        <div key={i} style={styles.changeRow} title={s.hint}>
                                            <span style={{ ...styles.absorbTag, background: s.bg }}>{s.label}</span>
                                            <span style={{ wordBreak: 'break-word' }}>{c.text}</span>
                                        </div>
                                    );
                                })}
                            </div>
                        )}
                    </>) : (
                        <div style={{ padding: 24, color: '#8a919e', lineHeight: 1.6 }}>
                            No live mirror yet. Start the watcher so EasyEDA edits are noticed:<br />
                            <code>python .claude/scripts/schwatch.py watch --board &lt;board&gt;</code><br />
                            or take a one-off snapshot:<br />
                            <code>python .claude/scripts/schwatch.py once --board &lt;board&gt;</code>
                        </div>
                    )
                )}
                {tab === 'plan' && (
                    planBoard ? (
                        <div style={transformStyle}>
                            <img
                                src={`/api/plan.svg?board=${planBoard}&page=${planPage}&t=${planTs}`}
                                style={{ maxWidth: '100%', maxHeight: '100%' }}
                                alt={`Planned schematic layout: ${planBoard}`}
                            />
                        </div>
                    ) : (
                        <div style={{ padding: 24, color: '#8a919e' }}>
                            No plan previews found. Generate one with:<br />
                            <code>python .claude/scripts/schpreview.py boards/&lt;board&gt;/ir.json</code>
                        </div>
                    )
                )}
            </div>

            <div style={styles.status}>
                {tab === 'pcb' && raw && <span>{raw.components.length} components · {raw.pads.length} pads · {raw.tracks.length} tracks · {raw.vias.length} vias · {raw.polygons.length} polygons</span>}
                {tab === 'pcb' && cachedAt > 0 && <span>extracted {new Date(cachedAt).toLocaleTimeString()}</span>}
                {tab === 'pcb' && !raw && !error && <span>loading…</span>}
                {tab === 'sch' && <span>live capture from EasyEDA (Refresh re-captures; the EasyEDA tab flips for ~3 s)</span>}
                {tab === 'plan' && <span>
                    planned layout (schpreview.py) — updates automatically when the agent regenerates
                    {planUpdatedAt > 0 && ` · last update ${new Date(planUpdatedAt).toLocaleTimeString()}`}
                </span>}
                {tab === 'live' && <span>
                    live mirror of the EasyEDA sheet (schwatch.py) · <span style={{ color: bridgeColour }}>{bridgeLabel}</span>
                    {liveChanges && ` · ${liveEdits.length ? `${liveEdits.length} edit(s) vs baseline` : 'in sync with baseline'}`}
                    {liveChanges?.counts && ` · ${liveChanges.counts.parts} parts, ${liveChanges.counts.wires} wires`}
                    {liveState.error && ` · ${liveState.error}`}
                </span>}
                <span style={{ flex: 1 }} />
                <span>wheel = zoom · drag = pan · Fit = reset</span>
            </div>
        </div>
    );
}
