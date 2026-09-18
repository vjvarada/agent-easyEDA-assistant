/**
 * Live RawPcb extraction over the bridge.
 *
 * Mirrors easyeda-copilot's extension-side getPcbRaw() (MIT, (c) 2026 biosshot),
 * but split into several small /execute calls (30s gateway budget each) that
 * return raw mil-unit getState_* data; all unit conversion happens here in Node.
 *
 * Units: getState_* coordinates are mil -> mm via *0.0254. Poured copper fill
 * sources are in 10-mil copper-grid units -> mm via *0.254. Pad/hole rotations
 * stay in radians (the renderer converts). Component bboxes come from
 * getPrimitivesBBox (mil). Local fixes vs upstream: bbox right=maxX (upstream
 * had maxY), hole offsets converted to mm.
 */
import { readFileSync, statSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { ex, ensurePcbDoc } from './bridge.ts';
import { parsePolygonSource } from './pcb-render/parser.ts';
import { polygonArea } from './pcb-render/geometry.ts';
import type {
    PcbPoint, PolygonSource, RawPcb, RawPcbArc, RawPcbBlock, RawPcbComponent,
    RawPcbOutline, RawPcbPad, RawPcbPolygon, RawPcbTrack, RawPcbVia,
} from './pcb-render/types.ts';

const round = (v: number, d = 10000) => Math.round(v * d) / d;
const milToMm = (v: number) => round(v * 0.0254);
const copperGridToMm = (v: number) => round(v * 0.254);

/* ------------------------------------------------------------------ */
/* Component occupancy outlines (port of pcbmetrics outline_local)     */
/* ------------------------------------------------------------------ */

// The same boxes pcblayout/placescore enforce: copper extent UNION the
// measured layer-48 body, rotated with the FITTED transform
// (mirror-y-before/math_ccw -- probed at 0.0029 mm residual; the hand-written
// coppergen convention disagrees at 90/270 and once scored a 3.9 mm2 phantom
// overlap). Cache files are produced by `pcbmetrics.py measure/bodies/probe`.
const SCRIPTS_CACHE = join(
    dirname(fileURLToPath(import.meta.url)), '..', '..',
    '.claude', 'scripts', 'cache');

interface FpEntry {
    pad_extent_mm: [number, number, number, number];
    api_bbox_mm?: [number, number, number, number];
    body_mm?: [number, number, number, number];
    /** the layer-48 outline itself, not merely its bounding box */
    body_poly_mm?: number[][][];
    body_source?: string;
}

let fpCache: { at: number; entries: Record<string, FpEntry> } | null = null;

function footprintEntries(): Record<string, FpEntry> {
    const file = join(SCRIPTS_CACHE, 'footprint-metrics.json');
    try {
        const mtime = statSync(file).mtimeMs;
        if (!fpCache || fpCache.at !== mtime) {
            fpCache = {
                at: mtime,
                entries: JSON.parse(readFileSync(file, 'utf-8')).footprints ?? {},
            };
        }
        return fpCache.entries;
    } catch {
        return {};
    }
}

/** outline_local(entry, 0): copper UNION body; api_bbox only when it dwarfs
 *  the copper (>1.5x area -- silk is not a keep-out, TH bodies are). */
function outlineLocal(e: FpEntry): { box: [number, number, number, number]; source: RawPcbOutline['source'] } {
    const cu = e.pad_extent_mm;
    let box: [number, number, number, number] = [...cu];
    let body = e.body_mm ?? null;
    let source: RawPcbOutline['source'] = 'measured';
    if (!body && e.api_bbox_mm) {
        const aBox = (box[2] - box[0]) * (box[3] - box[1]);
        const cand = e.api_bbox_mm;
        const aCand = (cand[2] - cand[0]) * (cand[3] - cand[1]);
        if (aBox > 0 && aCand / aBox > 1.5) {
            body = cand;
            source = 'api-bbox';
        }
    }
    if (body) {
        box = [Math.min(box[0], body[0]), Math.min(box[1], body[1]),
               Math.max(box[2], body[2]), Math.max(box[3], body[3])];
    }
    return { box, source };
}

/** Fitted transform: BOTTOM mirrors local y BEFORE a standard-CCW rotation. */
function applyFitted(lx: number, ly: number, rotDeg: number, mirrored: boolean): [number, number] {
    if (mirrored) ly = -ly;
    const th = rotDeg * Math.PI / 180;
    const c = Math.cos(th), s = Math.sin(th);
    return [lx * c - ly * s, lx * s + ly * c];
}

/* ------------------------------------------------------------------ */
/* Subsystem block frames                                              */
/* ------------------------------------------------------------------ */

// Block MEMBERSHIP comes from .tmp/pcb-blocks.json (written by pcbfloor.py on
// every run); the frame GEOMETRY is recomputed here from the members' live
// outlines, so frames track the board as parts move and never go stale with
// the plan file. Missing file = no frames, never an error.
const REPO_TMP = join(
    dirname(fileURLToPath(import.meta.url)), '..', '..', '.tmp');

const BLOCK_FRAME_MARGIN_MM = 0.7;

function computeBlockFrames(
    components: RawPcbComponent[], outlines: RawPcbOutline[],
): RawPcbBlock[] {
    let plan: { blocks?: Array<{ name: string; members: string[] }> };
    try {
        plan = JSON.parse(readFileSync(join(REPO_TMP, 'pcb-blocks.json'), 'utf-8'));
    } catch {
        return [];
    }
    const byDes = new Map(outlines.map(o => [o.designator, o]));
    const compByDes = new Map(components.map(c => [c.designator, c]));
    const frames: RawPcbBlock[] = [];
    for (const b of plan.blocks ?? []) {
        let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
        let found = 0;
        for (const des of b.members ?? []) {
            const pts = byDes.get(des)?.points
                ?? (compByDes.has(des)
                    ? [{ x: compByDes.get(des)!.x, y: compByDes.get(des)!.y }]
                    : null);
            if (!pts) continue;
            found++;
            for (const p of pts) {
                if (p.x < minX) minX = p.x;
                if (p.x > maxX) maxX = p.x;
                if (p.y < minY) minY = p.y;
                if (p.y > maxY) maxY = p.y;
            }
        }
        if (found < 1) continue;
        frames.push({
            name: b.name,
            members: found,
            bbox: [round(minX - BLOCK_FRAME_MARGIN_MM), round(minY - BLOCK_FRAME_MARGIN_MM),
                   round(maxX + BLOCK_FRAME_MARGIN_MM), round(maxY + BLOCK_FRAME_MARGIN_MM)],
        });
    }
    return frames;
}

/** Andrew monotone chain -- CCW hull of a point set. */
function convexHull(pts: Array<[number, number]>): Array<[number, number]> {
    if (pts.length < 3) return pts;
    const p = [...pts].sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    const cross = (o: [number, number], a: [number, number], b: [number, number]) =>
        (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
    const lo: Array<[number, number]> = [];
    for (const q of p) {
        while (lo.length >= 2 && cross(lo[lo.length - 2], lo[lo.length - 1], q) <= 0) lo.pop();
        lo.push(q);
    }
    const up: Array<[number, number]> = [];
    for (let i = p.length - 1; i >= 0; i--) {
        const q = p[i];
        while (up.length >= 2 && cross(up[up.length - 2], up[up.length - 1], q) <= 0) up.pop();
        up.push(q);
    }
    return [...lo.slice(0, -1), ...up.slice(0, -1)];
}

/** The local occupancy POLYGON: the hull of the copper extent and the real
 *  layer-48 outline, rather than the bounding box of the two.
 *
 *  A bbox is only the truth for a rectangular package. BT1's CR2032 holder is
 *  a 22.17 mm disc plus a 3.3 mm tab -- 425 mm2 of plastic inside a 572 mm2
 *  box -- so the box claimed ~2.5 mm of keep-out in each corner that is not
 *  there, and the panel drew a red CLASH ring around every part legitimately
 *  placed in that free corner. The hull is conservative (it never reports
 *  less occupancy than the part has) and is exactly the bbox again for any
 *  rectangular body, so nothing that was right before changes. */
function occupancyPoly(e: FpEntry): Array<[number, number]> | null {
    if (!e.body_poly_mm?.length || e.body_source !== 'shape') return null;
    const cu = e.pad_extent_mm;
    const pts: Array<[number, number]> = [
        [cu[0], cu[1]], [cu[2], cu[1]], [cu[2], cu[3]], [cu[0], cu[3]],
    ];
    for (const ring of e.body_poly_mm) for (const q of ring) pts.push([q[0], q[1]]);
    const hull = convexHull(pts);
    return hull.length >= 3 ? hull : null;
}

function computeOutlines(components: RawPcbComponent[]): RawPcbOutline[] {
    const entries = footprintEntries();
    const out: RawPcbOutline[] = [];
    for (const comp of components) {
        const e = comp.footprint ? entries[comp.footprint] : undefined;
        if (!e) continue;
        const { box, source } = outlineLocal(e);
        const mirrored = comp.layer === 'BOTTOM';
        const local = occupancyPoly(e) ?? ([
            [box[0], box[1]], [box[2], box[1]], [box[2], box[3]], [box[0], box[3]],
        ] as Array<[number, number]>);
        out.push({
            designator: comp.designator,
            layer: comp.layer,
            source,
            points: local.map(([lx, ly]) => {
                const [rx, ry] = applyFitted(lx, ly, comp.rotate, mirrored);
                return { x: round(comp.x + rx), y: round(comp.y + ry) };
            }),
        });
    }
    return out;
}

/* ------------------------------------------------------------------ */
/* Source-array unit conversion (port of upstream convertSourceArray)  */
/* ------------------------------------------------------------------ */

function convertSourceArray(source: PolygonSource, conv: (v: number) => number): PolygonSource {
    const out: PolygonSource = [];
    let i = 0;

    if (typeof source[0] === 'number' && typeof source[1] === 'number') {
        out.push(conv(source[0] as number), conv(source[1] as number));
        i = 2;
    }

    while (i < source.length) {
        const token = source[i];
        if (typeof token !== 'string') {
            out.push(token);
            i++;
            continue;
        }

        const cmd = token;
        out.push(cmd);
        i++;

        if (cmd === 'M') {
            if (i + 1 < source.length && typeof source[i] === 'number') {
                out.push(conv(source[i] as number), conv(source[i + 1] as number));
                i += 2;
            }
        } else if (cmd === 'L' || cmd === 'C' || cmd === 'Q') {
            while (i + 1 < source.length && typeof source[i] === 'number') {
                out.push(conv(source[i] as number), conv(source[i + 1] as number));
                i += 2;
            }
        } else if (cmd === 'Z') {
            // no args
        } else if (cmd === 'R') {
            const [x, y, w, h, rot, rnd] = [source[i], source[i + 1], source[i + 2], source[i + 3], source[i + 4], source[i + 5]];
            out.push(
                typeof x === 'number' ? conv(x) : x as string,
                typeof y === 'number' ? conv(y) : y as string,
                typeof w === 'number' ? conv(w) : w as string,
                typeof h === 'number' ? conv(h) : h as string,
                rot as number | string,
                typeof rnd === 'number' ? conv(rnd) : rnd as string,
            );
            i += 6;
        } else if (cmd === 'CIRCLE') {
            const [cx, cy, r] = [source[i], source[i + 1], source[i + 2]];
            out.push(
                typeof cx === 'number' ? conv(cx) : cx as string,
                typeof cy === 'number' ? conv(cy) : cy as string,
                typeof r === 'number' ? conv(r) : r as string,
            );
            i += 3;
        } else if (cmd === 'ARC' || cmd === 'CARC') {
            const [angle, ex2, ey2] = [source[i], source[i + 1], source[i + 2]];
            out.push(
                angle as number | string,
                typeof ex2 === 'number' ? conv(ex2) : ex2 as string,
                typeof ey2 === 'number' ? conv(ey2) : ey2 as string,
            );
            i += 3;
        } else {
            while (i < source.length && typeof source[i] === 'number') {
                out.push(source[i]);
                i++;
            }
        }
    }

    return out;
}

function sourcesFromComplex(complex: unknown, conv: (v: number) => number): PolygonSource[] {
    if (!complex || !Array.isArray(complex)) return [];
    if (Array.isArray(complex[0])) {
        return (complex as PolygonSource[]).map(src => convertSourceArray(src, conv));
    }
    return [convertSourceArray(complex as PolygonSource, conv)];
}

/** Convert a pad shape token array: numbers are mil sizes, nested arrays are polygon sources. */
function convertPadShape(shape: unknown): RawPcbPad['shape'] | undefined {
    if (!Array.isArray(shape)) return undefined;
    return shape.map(v => {
        if (typeof v === 'number') return milToMm(v);
        if (Array.isArray(v)) return sourcesFromComplex(v, milToMm) as never;
        return v;
    });
}

/* ------------------------------------------------------------------ */
/* Bridge extraction calls (raw mil data, minimal in-app JS)          */
/* ------------------------------------------------------------------ */

/**
 * The gateway execution context exposes `eda` but not the EPCB_LayerId enum
 * global, so each snippet embeds its own numeric->name layer map
 * (values from edaapi.py -e EPCB_LayerId; INNER_n = 14+n, CUSTOM_n = 70+n).
 */
const LAYER_MAP_JS = `
const LN = {1:'TOP',2:'BOTTOM',3:'TOP_SILKSCREEN',4:'BOTTOM_SILKSCREEN',5:'TOP_SOLDER_MASK',6:'BOTTOM_SOLDER_MASK',7:'TOP_PASTE_MASK',8:'BOTTOM_PASTE_MASK',9:'TOP_ASSEMBLY',10:'BOTTOM_ASSEMBLY',11:'BOARD_OUTLINE',12:'MULTI',13:'DOCUMENT',14:'MECHANICAL',47:'HOLE',48:'COMPONENT_SHAPE',49:'COMPONENT_MARKING',50:'PIN_SOLDERING',51:'PIN_FLOATING',52:'COMPONENT_MODEL',53:'SHELL_3D_OUTLINE',54:'SHELL_3D_TOP',55:'SHELL_3D_BOTTOM',56:'DRILL_DRAWING',57:'RATLINE',58:'TOP_STIFFENER',59:'BOTTOM_STIFFENER',101:'SUBSTRATE_1'};
for (let i = 1; i <= 30; i++) { LN[14 + i] = 'INNER_' + i; LN[70 + i] = 'CUSTOM_' + i; }
const LNAME = v => typeof v === 'string' ? v : (LN[v] || String(v));`;

const COMPONENTS_JS = `${LAYER_MAP_JS}
const out = [];
const comps = await eda.pcb_PrimitiveComponent.getAll().catch(() => []);
for (const c of comps) {
  let bbox = null;
  let fp = null;
  try {
    const b = await eda.pcb_Primitive.getPrimitivesBBox([c.getState_PrimitiveId()]);
    if (b) bbox = [b.minX, b.minY, b.maxX, b.maxY];
  } catch (e) {}
  try {
    // footprint uuid keys the metrics cache the body outlines come from
    const g = await eda.pcb_PrimitiveComponent.get(c.getState_PrimitiveId());
    if (g && g.footprint) fp = g.footprint.uuid || g.footprint.name || null;
  } catch (e) {}
  out.push({
    d: c.getState_Designator() || '',
    x: c.getState_X(), y: c.getState_Y(),
    r: c.getState_Rotation(),
    l: LNAME(c.getState_Layer()),
    b: bbox,
    fp: fp
  });
}
return out;`;

const PADS_JS = `${LAYER_MAP_JS}
const out = [];
const pads = await eda.pcb_PrimitivePad.getAll().catch(() => []);
for (const p of pads) {
  let hole = null;
  try {
    const h = p.getState_Hole();
    if (h) hole = { d: h, ox: p.getState_HoleOffsetX(), oy: p.getState_HoleOffsetY(), hr: p.getState_HoleRotation() };
  } catch (e) {}
  out.push({
    x: p.getState_X(), y: p.getState_Y(),
    n: p.getState_Net() || '',
    pn: String(p.getState_PadNumber() ?? ''),
    l: LNAME(p.getState_Layer()),
    s: p.getState_Pad(),
    r: p.getState_Rotation(),
    h: hole
  });
}
return out;`;

const TRACKS_ARCS_JS = `${LAYER_MAP_JS}
const t = [], a = [];
for (const l of await eda.pcb_PrimitiveLine.getAll().catch(() => [])) {
  t.push([l.getState_StartX(), l.getState_StartY(), l.getState_EndX(), l.getState_EndY(), l.getState_LineWidth(), LNAME(l.getState_Layer()), l.getState_Net() || '']);
}
for (const c of await eda.pcb_PrimitiveArc.getAll().catch(() => [])) {
  a.push([c.getState_StartX(), c.getState_StartY(), c.getState_EndX(), c.getState_EndY(), c.getState_ArcAngle(), c.getState_LineWidth(), LNAME(c.getState_Layer()), c.getState_Net() || '']);
}
return { t, a };`;

const VIAS_JS = `
const out = [];
for (const v of await eda.pcb_PrimitiveVia.getAll().catch(() => [])) {
  out.push([v.getState_X(), v.getState_Y(), v.getState_Diameter(), v.getState_HoleDiameter(), v.getState_Net() || '']);
}
return out;`;

const OUTLINE_JS = `${LAYER_MAP_JS}
const out = [];
for (const p of await eda.pcb_PrimitivePolyline.getAll().catch(() => [])) {
  try {
    if (LNAME(p.getState_Layer()) !== 'BOARD_OUTLINE') continue;
    out.push(p.getState_Polygon().getSource());
  } catch (e) {}
}
return out;`;

const POURED_JS = `${LAYER_MAP_JS}
const out = [];
const pours = await eda.pcb_PrimitivePour.getAll().catch(() => []);
const byId = {};
for (const p of pours) byId[p.getState_PrimitiveId()] = p;
for (const pd of await eda.pcb_PrimitivePoured.getAll().catch(() => [])) {
  const pour = byId[pd.getState_PourPrimitiveId()];
  const net = pour ? (pour.getState_Net() || '') : '';
  const layer = pour ? LNAME(pour.getState_Layer()) : 'TOP';
  for (const f of pd.getState_PourFills()) {
    try {
      const src = typeof f.path.getSourceStrictComplex === 'function' ? f.path.getSourceStrictComplex() : f.path.getSource();
      if (src) out.push({ n: net, l: layer, f: f.fill, w: f.lineWidth, s: src });
    } catch (e) {}
  }
}
return out;`;

const FILLS_JS = `${LAYER_MAP_JS}
const out = [];
for (const f of await eda.pcb_PrimitiveFill.getAll().catch(() => [])) {
  try {
    const src = f.getState_ComplexPolygon().getSource();
    if (src) out.push({ n: f.getState_Net() || '', l: LNAME(f.getState_Layer()), s: src });
  } catch (e) {}
}
return out;`;

/* ------------------------------------------------------------------ */
/* Board outline resolution                                            */
/* ------------------------------------------------------------------ */

/**
 * Chain outline fragments into closed loops and pick the ring that actually
 * surrounds the design. EAGLE-imported boards split the outline across many
 * open polylines/lines/arcs, so no single source ring is the outline; and
 * small BOARD_OUTLINE decorations (corner arcs, logos) must not win. The
 * winner must contain most pads — otherwise we return undefined and the
 * renderer draws without a board clip.
 */
export function resolveOutline(
    sources: PolygonSource[],
    tracks: RawPcbTrack[],
    arcs: RawPcbArc[],
    pads: RawPcbPad[],
): PcbPoint[] | undefined {
    const TOL = 0.05;
    const same = (p: PcbPoint, q: PcbPoint) => Math.abs(p.x - q.x) < TOL && Math.abs(p.y - q.y) < TOL;

    interface Chain { pts: PcbPoint[]; used: boolean }
    const chains: Chain[] = [];
    const candidates: PcbPoint[][] = [];

    // Polyline sources (mil -> mm). A chain that already closes on itself is a
    // direct candidate; open chains go to the chainer.
    // parsePolygonSource TRIMS a ring's closing point (trimClosingPoint), so a
    // closed polyline -- the form outlinegen draws and the Auto Router demands
    // -- came back here with first != last and fell through to the chainer,
    // which had nothing to chain it to: 'outline: false' on a board whose
    // outline was one perfect ring (2026-09-19). Closure is judged on the
    // SOURCE: its first and last numeric pair.
    const sourceClosed = (src: PolygonSource): boolean => {
        const nums: number[] = [];
        for (const v of src) if (typeof v === 'number') nums.push(v);
        if (nums.length < 8) return false;
        const [x0, y0] = [nums[0], nums[1]];
        const [xn, yn] = [nums[nums.length - 2], nums[nums.length - 1]];
        return Math.abs(x0 - xn) < 1 && Math.abs(y0 - yn) < 1; // mil
    };
    for (const src of sources) {
        const closedSrc = sourceClosed(src);
        for (const ring of parsePolygonSource(src)) {
            const pts = ring.map(p => ({ x: milToMm(p.x), y: milToMm(p.y) }));
            if (pts.length >= 3 && same(pts[0], pts[pts.length - 1])) {
                candidates.push(pts.slice(0, -1));
            } else if (pts.length >= 3 && closedSrc) {
                candidates.push(pts);
            } else if (pts.length >= 3 && Math.hypot(pts[0].x - pts[pts.length - 1].x, pts[0].y - pts[pts.length - 1].y) < 0.5) {
                candidates.push(pts);
            } else if (pts.length >= 2) {
                chains.push({ pts, used: false });
            }
        }
    }

    // BOARD_OUTLINE line/arc segments (already mm).
    for (const t of tracks) {
        if (t.layer !== 'BOARD_OUTLINE') continue;
        chains.push({ pts: [{ x: t.x1, y: t.y1 }, { x: t.x2, y: t.y2 }], used: false });
    }
    for (const a of arcs) {
        if (a.layer !== 'BOARD_OUTLINE') continue;
        const pts = parsePolygonSource([a.x1, a.y1, 'ARC', a.arcAngle, a.x2, a.y2]);
        if (pts[0] && pts[0].length >= 2) chains.push({ pts: pts[0], used: false });
    }

    // Greedy endpoint chaining of open fragments into loops.
    for (const start of chains) {
        if (start.used) continue;
        start.used = true;
        const ring = [...start.pts];

        let extended = true;
        while (extended) {
            extended = false;
            const tail = ring[ring.length - 1];
            for (const c of chains) {
                if (c.used) continue;
                const head = c.pts[0];
                const end = c.pts[c.pts.length - 1];
                if (same(tail, head)) {
                    ring.push(...c.pts.slice(1));
                    c.used = true;
                    extended = true;
                    break;
                }
                if (same(tail, end)) {
                    ring.push(...[...c.pts].reverse().slice(1));
                    c.used = true;
                    extended = true;
                    break;
                }
            }
            if (same(ring[0], ring[ring.length - 1]) && ring.length > 3) break;
        }

        if (ring.length >= 3 && same(ring[0], ring[ring.length - 1])) {
            ring.pop();
            candidates.push(ring);
        }
    }

    // Winner: largest area whose bbox contains >= 70% of pads. Fallback:
    // during the collaborative flow the outline is drawn BEFORE the parts
    // move in, so a freshly drawn board legitimately contains almost no
    // pads -- take the largest closed ring rather than pretending there is
    // no outline at all (rejecting it also un-clips the render and hides
    // the board from pcbfloor's envelope detection).
    candidates.sort((a, b) => polygonArea(b) - polygonArea(a));
    for (const ring of candidates) {
        if (!pads.length) return ring;
        let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
        for (const p of ring) {
            if (p.x < minX) minX = p.x;
            if (p.y < minY) minY = p.y;
            if (p.x > maxX) maxX = p.x;
            if (p.y > maxY) maxY = p.y;
        }
        const inside = pads.filter(p => p.x >= minX && p.x <= maxX && p.y >= minY && p.y <= maxY).length;
        if (inside / pads.length >= 0.7) return ring;
    }
    return candidates[0];
}

/* ------------------------------------------------------------------ */
/* Main extraction                                                     */
/* ------------------------------------------------------------------ */

export async function extractRawPcb(): Promise<RawPcb> {
    await ensurePcbDoc();

    type RawComp = { d: string; x: number; y: number; r: number; l: string; b: number[] | null; fp: string | null };
    type RawPad = {
        x: number; y: number; n: string; pn: string; l: string;
        s: unknown; r: number;
        h: { d: Array<string | number>; ox: number; oy: number; hr: number } | null;
    };
    type RawPoured = { n: string; l: string; f: boolean; w: number; s: unknown };
    type RawFill = { n: string; l: string; s: unknown };

    const [comps, padsRaw, ta, viasRaw, outlineSources, poured, fills] = [
        await ex<RawComp[]>(COMPONENTS_JS, 60000),
        await ex<RawPad[]>(PADS_JS, 60000),
        await ex<{ t: Array<[number, number, number, number, number, string, string]>; a: Array<[number, number, number, number, number, number, string, string]> }>(TRACKS_ARCS_JS, 60000),
        await ex<Array<[number, number, number, number, string]>>(VIAS_JS, 60000),
        await ex<PolygonSource[]>(OUTLINE_JS, 60000),
        await ex<RawPoured[]>(POURED_JS, 120000),
        await ex<RawFill[]>(FILLS_JS, 60000),
    ];

    const components: RawPcbComponent[] = comps.map(c => ({
        designator: c.d,
        x: milToMm(c.x),
        y: milToMm(c.y),
        rotate: c.r,
        layer: c.l || 'TOP',
        bbox: c.b ? {
            left: milToMm(c.b[0]),
            bottom: milToMm(c.b[1]),
            right: milToMm(c.b[2]),
            top: milToMm(c.b[3]),
        } : undefined,
        footprint: c.fp ?? undefined,
    }));

    const pads: RawPcbPad[] = padsRaw.map(p => ({
        x: milToMm(p.x),
        y: milToMm(p.y),
        net: p.n,
        padNumber: p.pn,
        layer: p.l || 'MULTI',
        shape: convertPadShape(p.s),
        rotation: p.r,
        hole: p.h ? {
            data: p.h.d.map(v => (typeof v === 'number' ? milToMm(v) : v)),
            offsetX: milToMm(p.h.ox || 0),
            offsetY: milToMm(p.h.oy || 0),
            rotation: p.h.hr || 0,
        } : undefined,
    }));

    const tracks: RawPcbTrack[] = ta.t.map(([x1, y1, x2, y2, w, l, n]) => ({
        x1: milToMm(x1), y1: milToMm(y1), x2: milToMm(x2), y2: milToMm(y2),
        width: milToMm(w), layer: l, net: n,
    }));

    const arcs: RawPcbArc[] = ta.a.map(([x1, y1, x2, y2, ang, w, l, n]) => ({
        x1: milToMm(x1), y1: milToMm(y1), x2: milToMm(x2), y2: milToMm(y2),
        arcAngle: ang, width: milToMm(w), layer: l, net: n,
    }));

    const vias: RawPcbVia[] = viasRaw.map(([x, y, dia, drill, n]) => ({
        x: milToMm(x), y: milToMm(y),
        diameter: milToMm(dia), drill: milToMm(drill),
        net: n || undefined,
    }));

    const polygons: RawPcbPolygon[] = [];
    for (const p of poured) {
        const sources = sourcesFromComplex(p.s, copperGridToMm);
        if (sources.length) {
            polygons.push({ net: p.n, layer: p.l || 'TOP', fill: p.f, lineWidth: copperGridToMm(p.w || 0), sources });
        }
    }
    for (const f of fills) {
        const sources = sourcesFromComplex(f.s, milToMm);
        if (sources.length) {
            polygons.push({ net: f.n, layer: f.l || 'TOP', fill: true, lineWidth: 0, sources });
        }
    }

    const outline = resolveOutline(outlineSources, tracks, arcs, pads);
    const occupancy = computeOutlines(components);

    return {
        board: outline ? { polygon: outline } : undefined,
        components,
        pads,
        tracks: tracks.filter(t => t.layer !== 'BOARD_OUTLINE'),
        arcs: arcs.filter(a => a.layer !== 'BOARD_OUTLINE'),
        vias,
        polygons,
        outlines: occupancy,
        blocks: computeBlockFrames(components, occupancy),
    };
}
