/**
 * RawPcb -> SVG renderer with layer selection, net/component highlighting and zoom.
 * Ported from easyeda-copilot (MIT, Copyright (c) 2026 biosshot).
 * Local fixes vs upstream:
 *  - pad drill holes render even when centered (upstream skipped offset-less holes)
 *  - MULTI-layer pads are not double-rendered by the generic per-layer loop
 */
import { LAYER_COLORS, LAYER_ORDER } from './colors.ts';
import { boxFromPoints, cleanPolygonRings, expandBox, pointInRing, ringBounds, svgY, type Box, type Island } from './geometry.ts';
import { polygonRings, type PolygonDiagnostics } from './parser.ts';
import type {
    PcbLayerName, PcbPoint, PreviewOptions, RawPcb, RawPcbArc, RawPcbComponent,
    RawPcbOutline, RawPcbPad, RawPcbPolygon, RawPcbTrack, RawPcbVia, ZoomTarget,
} from './types.ts';

export { LAYER_ORDER };

function escapeXml(str: string): string {
    return String(str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
}

function pointsToPath(points: PcbPoint[]): string {
    if (!points || points.length < 2) return '';
    return `M ${points.map(p => `${p.x.toFixed(4)} ${svgY(p.y).toFixed(4)}`).join(' L ')} Z`;
}

function pointsToOpenPath(points: Array<[number, number]>): string {
    if (!points || points.length < 2) return '';
    return `M ${points.map(p => `${p[0].toFixed(4)} ${svgY(p[1]).toFixed(4)}`).join(' L ')}`;
}

function isLayerSelected(layer: PcbLayerName, selected: string[]): boolean {
    if (!selected || selected.includes('all')) return true;
    return selected.includes(layer);
}

function isCopperLayer(layer: PcbLayerName | 'all'): boolean {
    return layer === 'TOP' || layer === 'BOTTOM' || layer === 'MULTI' || layer.startsWith('INNER_');
}

function normalizeRenderOrder(options: PreviewOptions): PcbLayerName[] {
    const selected = options.layers;
    let ordered: PcbLayerName[];

    if (selected.includes('all')) {
        ordered = [...LAYER_ORDER];
    } else {
        // User-facing order: first layer is topmost. SVG paints in document order.
        ordered = [...new Set(selected)].reverse() as PcbLayerName[];
    }

    if (!ordered.includes('MULTI') && (shouldRenderMultiPads(options) || shouldRenderVias(options))) {
        ordered.push('MULTI');
    }

    return ordered;
}

function shouldRenderVias(options: PreviewOptions): boolean {
    if (options.show.vias === false) return false;
    return options.layers.includes('all') || options.layers.some(isCopperLayer);
}

function shouldRenderMultiPads(options: PreviewOptions): boolean {
    if (options.show.pads === false) return false;
    return options.layers.includes('all') || options.layers.some(isCopperLayer);
}

function netHighlightColor(net: string | undefined, options: PreviewOptions): string | undefined {
    if (!net) return undefined;
    const custom = options.highlightNetColors?.[net];
    if (custom) return custom;
    if (options.highlightNets.includes(net)) return LAYER_COLORS.highlight;
    return undefined;
}

function componentHighlightColor(designator: string | undefined, options: PreviewOptions): string | undefined {
    if (!designator) return undefined;
    const custom = options.highlightComponentColors?.[designator];
    if (custom) return custom;
    if (options.highlightComponents.includes(designator)) return LAYER_COLORS.highlight;
    return undefined;
}

const LABEL_MIN_FONT_MM = 0.1;
const TRACK_LABEL_FONT_RATIO = 0.8;
const TRACK_LABEL_CHAR_RATIO = 0.6;
const POLYGON_LABEL_FONT_RATIO = 0.15;

const COMPONENT_LABEL_MIN_FONT_MM = 0.5;
const COMPONENT_LABEL_MAX_FONT_MM = 1.5;
const COMPONENT_LABEL_WIDTH_RATIO = 0.35;
const COMPONENT_LABEL_HEIGHT_RATIO = 0.6;
const COMPONENT_CROSS_SIZE_MM = 0.15;

function netLabelsEnabled(options: PreviewOptions): boolean {
    return options.show.netLabels !== false;
}

function renderTrackLabel(track: RawPcbTrack, options: PreviewOptions): string {
    if (!netLabelsEnabled(options)) return '';
    if (!track.net) return '';
    if (options.show.tracks === false) return '';
    if (!isLayerSelected(track.layer, options.layers)) return '';

    const fontSize = track.width * TRACK_LABEL_FONT_RATIO;
    if (fontSize < LABEL_MIN_FONT_MM) return '';

    const dx = track.x2 - track.x1;
    const dy = track.y2 - track.y1;
    const length = Math.hypot(dx, dy);
    const textWidth = track.net.length * fontSize * TRACK_LABEL_CHAR_RATIO;
    if (length < textWidth * 1.1) return '';

    const midX = (track.x1 + track.x2) / 2;
    const midY = (track.y1 + track.y2) / 2;
    const svgMidY = svgY(midY);
    let angle = Math.atan2(-dy, dx) * (180 / Math.PI);
    if (angle > 90) angle -= 180;
    else if (angle < -90) angle += 180;

    const strokeWidth = fontSize * 0.08;
    return `<text x="${midX.toFixed(4)}" y="${svgMidY.toFixed(4)}" font-size="${fontSize.toFixed(3)}" font-family="sans-serif" font-weight="bold" fill="${LAYER_COLORS.netLabel}" stroke="#ffffff" stroke-width="${strokeWidth.toFixed(4)}" stroke-opacity="0.8" paint-order="stroke" text-anchor="middle" dominant-baseline="middle" transform="rotate(${angle.toFixed(2)} ${midX.toFixed(4)} ${svgMidY.toFixed(4)})">${escapeXml(track.net)}</text>`;
}

function polygonContainsPoint(pt: PcbPoint, island: Island): boolean {
    if (!pointInRing(pt, island.outer)) return false;
    for (const cutout of island.cutouts) {
        if (pointInRing(pt, cutout)) return false;
    }
    return true;
}

function polygonContainsRect(x: number, y: number, halfW: number, halfH: number, island: Island): boolean {
    const corners: Array<[number, number]> = [
        [x - halfW, y - halfH],
        [x + halfW, y - halfH],
        [x + halfW, y + halfH],
        [x - halfW, y + halfH],
    ];
    for (const c of corners) {
        if (!polygonContainsPoint({ x: c[0], y: c[1] }, island)) return false;
    }
    return true;
}

function renderPolygonLabels(poly: RawPcbPolygon, options: PreviewOptions): string {
    if (!netLabelsEnabled(options)) return '';
    if (!poly.net) return '';
    if (options.show.polygons === false) return '';
    if (!isLayerSelected(poly.layer, options.layers)) return '';
    if (poly.layer.endsWith('_SOLDER_MASK') || poly.layer.endsWith('_PASTE_MASK')) return '';

    const step = options.polygonLabelStepMm ?? 6;
    if (step <= 0) return '';

    const rings = polygonRings(poly);
    if (!rings.length) return '';

    const islands = cleanPolygonRings(rings);
    if (!islands.length) return '';

    const fontSize = step * POLYGON_LABEL_FONT_RATIO;
    const textWidth = poly.net.length * fontSize * TRACK_LABEL_CHAR_RATIO;
    const halfW = textWidth / 2;
    const halfH = fontSize / 2;

    let svg = '';
    for (const island of islands) {
        const bbox = ringBounds(island.outer);
        const startX = Math.floor(bbox.minX / step) * step;
        const startY = Math.floor(bbox.minY / step) * step;
        for (let x = startX; x <= bbox.maxX; x += step) {
            for (let y = startY; y <= bbox.maxY; y += step) {
                if (!polygonContainsRect(x, y, halfW, halfH, island)) continue;
                svg += `<text x="${x.toFixed(4)}" y="${svgY(y).toFixed(4)}" font-size="${fontSize.toFixed(3)}" font-family="sans-serif" fill="${LAYER_COLORS.netLabel}" fill-opacity="0.45" text-anchor="middle" dominant-baseline="middle">${escapeXml(poly.net)}</text>`;
            }
        }
    }
    return svg;
}

function renderPolygon(poly: RawPcbPolygon, options: PreviewOptions, diagnostics?: { polygons: PolygonDiagnostics[] }): string {
    if (!isLayerSelected(poly.layer, options.layers)) return '';
    if (options.show.polygons === false) return '';
    if (poly.layer.endsWith('_SOLDER_MASK')) return '';

    const polyDiag: PolygonDiagnostics = { net: poly.net, layer: poly.layer };
    const rings = polygonRings(poly, polyDiag);
    if (!rings.length) return '';

    if (diagnostics) {
        if (polyDiag.commandsSeen) polyDiag.commandsSeen = [...new Set(polyDiag.commandsSeen)];
        diagnostics.polygons.push(polyDiag);
    }

    const closedRings = rings.filter(r => r.length >= 3);
    const openSegments = rings.filter(r => r.length === 2);

    const baseColor = LAYER_COLORS[poly.layer] || '#cccccc';
    const highlightColor = netHighlightColor(poly.net, options);
    const highlighted = !!highlightColor;
    const color = highlightColor || baseColor;
    const strokeWidth = poly.lineWidth > 0 ? poly.lineWidth : 0;

    let svg = '';

    if (closedRings.length) {
        const islands = cleanPolygonRings(closedRings);
        const d = islands
            .map((island: Island) => [island.outer, ...island.cutouts].map(pointsToPath).join(' '))
            .join(' ');
        if (d) {
            const fill = poly.fill ? color : 'none';
            const fillOpacity = poly.fill ? (highlighted ? 0.6 : 0.7) : 0;
            const stroke = poly.lineWidth > 0 ? color : 'none';
            svg += `<path d="${d}" fill="${fill}" fill-opacity="${fillOpacity}" fill-rule="evenodd" stroke="${stroke}" stroke-width="${strokeWidth}" />`;
        }
    }

    if (openSegments.length && strokeWidth > 0) {
        for (const seg of openSegments) {
            const [a, b] = seg;
            svg += `<line x1="${a.x}" y1="${svgY(a.y)}" x2="${b.x}" y2="${svgY(b.y)}" stroke="${color}" stroke-width="${strokeWidth}" stroke-linecap="round" />`;
        }
    }

    return svg;
}

function renderTrack(track: RawPcbTrack, options: PreviewOptions): string {
    if (!isLayerSelected(track.layer, options.layers)) return '';
    if (options.show.tracks === false) return '';

    const highlightColor = netHighlightColor(track.net, options);
    const highlighted = !!highlightColor;
    const color = highlightColor || (LAYER_COLORS[track.layer] || '#cccccc');
    const width = highlighted ? Math.max(track.width * 1.5, track.width + 0.1) : track.width;
    const opacity = highlighted ? 1 : 0.95;

    return `<line x1="${track.x1}" y1="${svgY(track.y1)}" x2="${track.x2}" y2="${svgY(track.y2)}" stroke="${color}" stroke-width="${width}" stroke-linecap="round" opacity="${opacity}" />`;
}

function renderArc(arc: RawPcbArc, options: PreviewOptions): string {
    if (!isLayerSelected(arc.layer, options.layers)) return '';
    if (options.show.tracks === false) return '';

    const highlightColor = netHighlightColor(arc.net, options);
    const highlighted = !!highlightColor;
    const color = highlightColor || (LAYER_COLORS[arc.layer] || '#cccccc');
    const width = highlighted ? Math.max(arc.width * 1.5, arc.width + 0.1) : arc.width;

    const pts = arcPointsFromArc(arc);
    if (pts.length < 2) return '';
    const d = pointsToOpenPath(pts);
    return `<path d="${d}" fill="none" stroke="${color}" stroke-width="${width}" stroke-linecap="round" stroke-linejoin="round" />`;
}

function arcPointsFromArc(arc: RawPcbArc): Array<[number, number]> {
    const start: [number, number] = [arc.x1, arc.y1];
    const end: [number, number] = [arc.x2, arc.y2];
    const angleDeg = arc.arcAngle;
    const angleRad = angleDeg * Math.PI / 180;
    const absAngle = Math.abs(angleRad);

    if (absAngle < 1e-9 || (Math.abs(start[0] - end[0]) < 1e-9 && Math.abs(start[1] - end[1]) < 1e-9)) {
        return [start, end];
    }

    const dx = end[0] - start[0];
    const dy = end[1] - start[1];
    const chord = Math.hypot(dx, dy);
    const radius = chord / (2 * Math.sin(absAngle / 2));
    const h = radius * Math.cos(absAngle / 2);

    const mx = (start[0] + end[0]) / 2;
    const my = (start[1] + end[1]) / 2;

    const nx = -dy / chord;
    const ny = dx / chord;

    const sign = angleRad >= 0 ? 1 : -1;
    const cx = mx + sign * nx * h;
    const cy = my + sign * ny * h;

    const startAngle = Math.atan2(start[1] - cy, start[0] - cx);
    const endAngle = startAngle + angleRad;

    const pts: Array<[number, number]> = [];
    const count = Math.max(4, Math.min(64, Math.ceil(Math.abs(angleDeg) / 3)));
    for (let i = 0; i <= count; i++) {
        const t = i / count;
        const a = startAngle + (endAngle - startAngle) * t;
        pts.push([cx + Math.cos(a) * radius, cy + Math.sin(a) * radius]);
    }
    return pts;
}

function renderVia(via: RawPcbVia, options: PreviewOptions): string {
    if (options.show.vias === false) return '';
    const highlightColor = netHighlightColor(via.net, options);
    const highlighted = !!highlightColor;
    const color = highlightColor || LAYER_COLORS.MULTI;
    const r = via.diameter / 2;
    const holeR = via.drill / 2;
    const strokeWidth = highlighted ? 0.15 : 0.08;

    return [
        `<circle cx="${via.x}" cy="${svgY(via.y)}" r="${r}" fill="${color}" stroke="${LAYER_COLORS.DRILL_DRAWING}" stroke-width="${strokeWidth}" />`,
        `<circle cx="${via.x}" cy="${svgY(via.y)}" r="${holeR}" fill="${LAYER_COLORS.DRILL_DRAWING}" />`,
    ].join('');
}

function renderPad(pad: RawPcbPad, options: PreviewOptions): string {
    if (options.show.pads === false) return '';
    if (!pad.shape) return '';

    const highlightColor = netHighlightColor(pad.net, options);
    const color = highlightColor || (LAYER_COLORS[pad.layer] || LAYER_COLORS.MULTI);

    // EasyEDA pad rotation is stored in radians; convert to degrees for SVG.
    let rot = -(pad.rotation || 0) * (180 / Math.PI);
    const shapeType = pad.shape[0];
    const w = Number(pad.shape[1]);
    const h = Number(pad.shape[2]);

    let x = pad.x;
    let y = pad.y;

    const stroke = `stroke="${LAYER_COLORS.DRILL_DRAWING}" stroke-width="0.05"`;
    let shapeSvg = '';

    if (shapeType === 'OVAL') {
        const r = Math.min(w, h) / 2;
        shapeSvg = `<rect x="${-w / 2}" y="${-h / 2}" width="${w}" height="${h}" rx="${r}" ry="${r}" fill="${color}" ${stroke} />`;
    } else if (shapeType === 'RECT') {
        shapeSvg = `<rect x="${-w / 2}" y="${-h / 2}" width="${w}" height="${h}" fill="${color}" ${stroke} />`;
    } else if (shapeType === 'ELLIPSE') {
        shapeSvg = `<ellipse cx="0" cy="0" rx="${w / 2}" ry="${h / 2}" fill="${color}" ${stroke} />`;
    } else if (shapeType === 'POLYGON' && Array.isArray(pad.shape[1])) {
        const poly = pad.shape[1];
        const sources = Array.isArray(poly[0]) ? poly : [poly];
        shapeSvg = renderPolygon({
            fill: true,
            layer: pad.layer,
            lineWidth: 0.127,
            net: pad.net,
            sources: sources as RawPcbPolygon['sources'],
        }, options);

        rot = 0;
        x = 0;
        y = 0;
    } else {
        shapeSvg = `<ellipse cx="0" cy="0" rx="${w / 2}" ry="${h / 2}" fill="${color}" ${stroke} />`;
    }

    let holeSvg = '';
    if (pad.hole) {
        const holeType = pad.hole.data[0];
        const ox = pad.hole.offsetX || 0;
        const oy = pad.hole.offsetY || 0;
        const holeRot = -(pad.hole.rotation || 0) * (180 / Math.PI);
        const holeFill = LAYER_COLORS.DRILL_DRAWING;
        let holeShape = '';

        if (holeType === 'ROUND') {
            const d = Number(pad.hole.data[1]) || 0;
            if (d > 0) holeShape = `<circle cx="0" cy="0" r="${d / 2}" fill="${holeFill}" />`;
        } else if (holeType === 'SLOT') {
            const d = Number(pad.hole.data[1]) || 0;
            let l = Number(pad.hole.data[2]) || d;
            if (l < d) l = d;
            const r = d / 2;
            if (d > 0) holeShape = `<rect x="${-l / 2}" y="${-d / 2}" width="${l}" height="${d}" rx="${r}" ry="${r}" fill="${holeFill}" />`;
        }

        if (holeShape) {
            holeSvg = (ox || oy || holeRot)
                ? `<g transform="translate(${ox} ${-oy}) rotate(${holeRot})">${holeShape}</g>`
                : holeShape;
        }
    }

    return `<g transform="translate(${x} ${svgY(y)}) rotate(${rot})">${shapeSvg}${holeSvg}</g>`;
}

/* ------------------------------------------------------------------ */
/* Component occupancy outlines (computed server-side in extract.ts)   */
/* ------------------------------------------------------------------ */

/** Convex polygon intersection via separating-axis test (outlines are quads). */
function polysIntersect(a: PcbPoint[], b: PcbPoint[]): boolean {
    for (const poly of [a, b]) {
        for (let i = 0; i < poly.length; i++) {
            const p = poly[i];
            const q = poly[(i + 1) % poly.length];
            const nx = q.y - p.y;
            const ny = p.x - q.x;
            let aMin = Infinity, aMax = -Infinity, bMin = Infinity, bMax = -Infinity;
            for (const v of a) {
                const d = v.x * nx + v.y * ny;
                if (d < aMin) aMin = d;
                if (d > aMax) aMax = d;
            }
            for (const v of b) {
                const d = v.x * nx + v.y * ny;
                if (d < bMin) bMin = d;
                if (d > bMax) bMax = d;
            }
            // strict separation with a hair of tolerance: block-gap layouts
            // legitimately place outlines edge-to-edge on the same grid line
            if (aMax <= bMin + 1e-6 || bMax <= aMin + 1e-6) return false;
        }
    }
    return true;
}

const OUTLINE_COLORS: Record<string, string> = { TOP: '#9ad1ff', BOTTOM: '#66aaff' };
const OUTLINE_CLASH_COLOR = '#ff3b30';

function renderOutlines(data: RawPcb, options: PreviewOptions): string {
    if (options.show.outlines === false) return '';
    const outlines = (data.outlines || []).filter(
        o => o.points?.length >= 3 && isLayerSelected(o.layer, options.layers));
    if (!outlines.length) return '';

    // A clash is only real on the same side of the board.
    const clashing = new Set<number>();
    for (let i = 0; i < outlines.length; i++) {
        for (let j = i + 1; j < outlines.length; j++) {
            if (outlines[i].layer !== outlines[j].layer) continue;
            if (polysIntersect(outlines[i].points, outlines[j].points)) {
                clashing.add(i);
                clashing.add(j);
            }
        }
    }

    const parts: string[] = [];
    outlines.forEach((o, i) => {
        const clash = clashing.has(i);
        const color = clash
            ? OUTLINE_CLASH_COLOR
            : (OUTLINE_COLORS[o.layer] || '#9ad1ff');
        // measured body = dashed; api-bbox fallback = dotted (silk-inflated,
        // trust it less)
        const dash = o.source === 'measured' ? '0.5 0.3' : '0.12 0.2';
        const width = clash ? 0.16 : 0.08;
        const d = pointsToPath(o.points);
        parts.push(`<path d="${d}" fill="${clash ? color : 'none'}" fill-opacity="${clash ? 0.12 : 0}" stroke="${color}" stroke-width="${width}" stroke-dasharray="${dash}" stroke-opacity="${clash ? 0.95 : 0.55}"><title>${escapeXml(o.designator)} (${o.source}${clash ? ', CLASH' : ''})</title></path>`);
    });
    return `<g data-layer="outlines">${parts.join('')}</g>`;
}

const BLOCK_FRAME_COLOR = '#ffd166';

function renderBlockFrames(data: RawPcb, options: PreviewOptions): string {
    if (options.show.blocks === false) return '';
    const blocks = data.blocks || [];
    if (!blocks.length) return '';
    const parts: string[] = [];
    for (const b of blocks) {
        const [x0, y0, x1, y1] = b.bbox;
        const w = x1 - x0;
        const h = y1 - y0;
        if (w <= 0 || h <= 0) continue;
        const fontSize = Math.max(0.9, Math.min(1.6, w * 0.08));
        parts.push(
            `<rect x="${x0.toFixed(4)}" y="${svgY(y1).toFixed(4)}" width="${w.toFixed(4)}" height="${h.toFixed(4)}" rx="0.4" fill="none" stroke="${BLOCK_FRAME_COLOR}" stroke-width="0.12" stroke-dasharray="1.2 0.6" stroke-opacity="0.65" />`,
            `<text x="${(x0 + 0.5).toFixed(4)}" y="${(svgY(y1) - 0.35).toFixed(4)}" font-size="${fontSize.toFixed(2)}" font-family="sans-serif" font-weight="bold" fill="${BLOCK_FRAME_COLOR}" fill-opacity="0.85">${escapeXml(b.name)}</text>`,
        );
    }
    return `<g data-layer="block-frames">${parts.join('')}</g>`;
}

function renderComponent(comp: RawPcbComponent, options: PreviewOptions, data: RawPcb): string {
    if (options.show.components === false) return '';
    const highlightColor = componentHighlightColor(comp.designator, options);
    const color = highlightColor || LAYER_COLORS.COMPONENT_SHAPE;
    const y = svgY(comp.y);

    const box = componentBox(data, comp.designator);
    const boxW = box ? Math.max(0.1, box.maxX - box.minX) : 1;
    const boxH = box ? Math.max(0.1, box.maxY - box.minY) : 1;

    const fontSize = Math.max(
        COMPONENT_LABEL_MIN_FONT_MM,
        Math.min(
            COMPONENT_LABEL_MAX_FONT_MM,
            Math.min(boxW * COMPONENT_LABEL_WIDTH_RATIO, boxH * COMPONENT_LABEL_HEIGHT_RATIO),
        ),
    );
    const textStrokeWidth = fontSize * 0.06;

    return [
        `<g transform="translate(${comp.x} ${y})">`,
        `<line x1="${-COMPONENT_CROSS_SIZE_MM}" y1="0" x2="${COMPONENT_CROSS_SIZE_MM}" y2="0" stroke="${color}" stroke-width="0.04" opacity="0.6" />`,
        `<line x1="0" y1="${-COMPONENT_CROSS_SIZE_MM}" x2="0" y2="${COMPONENT_CROSS_SIZE_MM}" stroke="${color}" stroke-width="0.04" opacity="0.6" />`,
        `<text x="0" y="0" fill="${color}" stroke="#000000" stroke-width="${textStrokeWidth.toFixed(4)}" stroke-opacity="0.5" paint-order="stroke" font-size="${fontSize.toFixed(3)}" font-family="sans-serif" font-weight="bold" text-anchor="middle" dominant-baseline="middle">${escapeXml(comp.designator)}</text>`,
        '</g>',
    ].join('');
}

function collectAllPoints(data: RawPcb): PcbPoint[] {
    const points: PcbPoint[] = [];
    if (data.board?.polygon) points.push(...data.board.polygon);
    data.components?.forEach(c => points.push({ x: c.x, y: c.y }));
    data.pads?.forEach(p => points.push({ x: p.x, y: p.y }));
    data.vias?.forEach(v => points.push({ x: v.x, y: v.y }));
    data.tracks?.forEach(t => points.push({ x: t.x1, y: t.y1 }, { x: t.x2, y: t.y2 }));
    data.arcs?.forEach(a => points.push({ x: a.x1, y: a.y1 }, { x: a.x2, y: a.y2 }));
    data.polygons?.forEach(p => polygonRings(p).forEach(r => points.push(...r)));
    return points;
}

function boardBox(data: RawPcb): Box {
    if (data.board?.polygon && data.board.polygon.length) {
        return boxFromPoints(data.board.polygon);
    }
    return boxFromPoints(collectAllPoints(data));
}

function componentBox(data: RawPcb, designator: string): Box | undefined {
    const component = data.components?.find(c => c.designator === designator);
    if (!component) return undefined;

    if (component.bbox) return {
        minX: component.bbox.left,
        maxX: component.bbox.right,
        minY: component.bbox.bottom,
        maxY: component.bbox.top,
    };

    return expandBox(boxFromPoints([{ x: component.x, y: component.y }]), 0.5);
}

function netBox(data: RawPcb, net: string): Box | undefined {
    const points: PcbPoint[] = [];
    data.tracks?.forEach(t => {
        if (t.net === net) points.push({ x: t.x1, y: t.y1 }, { x: t.x2, y: t.y2 });
    });
    data.arcs?.forEach(a => {
        if (a.net === net) points.push({ x: a.x1, y: a.y1 }, { x: a.x2, y: a.y2 });
    });
    data.pads?.forEach(p => {
        if (p.net === net) points.push({ x: p.x, y: p.y });
    });
    data.vias?.forEach(v => {
        if (v.net === net) points.push({ x: v.x, y: v.y });
    });
    data.polygons?.forEach(p => {
        if (p.net === net) {
            polygonRings(p).forEach(r => points.push(...r));
        }
    });

    if (!points.length) return undefined;
    return boxFromPoints(points);
}

function resolveRelativeBbox(data: RawPcb, bbox: { x: number; y: number; width: number; height: number }): Box {
    const base = boardBox(data);
    const baseW = base.maxX - base.minX;
    const baseH = base.maxY - base.minY;
    const x = base.minX + bbox.x * baseW;
    const y = base.minY + bbox.y * baseH;
    return {
        minX: x,
        minY: y,
        maxX: x + bbox.width * baseW,
        maxY: y + bbox.height * baseH,
    };
}

function resolveZoomBox(data: RawPcb, zoom: ZoomTarget): Box {
    if (zoom.mode === 'bbox') {
        if (zoom.bbox.unit === 'rel') {
            return resolveRelativeBbox(data, zoom.bbox);
        }
        return {
            minX: zoom.bbox.x,
            minY: zoom.bbox.y,
            maxX: zoom.bbox.x + zoom.bbox.width,
            maxY: zoom.bbox.y + zoom.bbox.height,
        };
    }

    if (zoom.mode === 'net') {
        const box = netBox(data, zoom.net);
        if (box) return box;
    }

    if (zoom.mode === 'component') {
        const box = componentBox(data, zoom.designator);
        if (box) return box;
    }

    return boardBox(data);
}

function computeViewBox(data: RawPcb, options: PreviewOptions): Box {
    const rawBox = expandBox(resolveZoomBox(data, options.zoom), options.paddingMm);
    return {
        minX: rawBox.minX,
        minY: -rawBox.maxY,
        maxX: rawBox.maxX,
        maxY: -rawBox.minY,
    };
}

export function renderPcbToSvg(data: RawPcb, options: PreviewOptions) {
    const viewBox = computeViewBox(data, options);
    const vbWidth = viewBox.maxX - viewBox.minX;
    const vbHeight = viewBox.maxY - viewBox.minY;

    const diagnostics = options.debug ? { polygons: [] as PolygonDiagnostics[] } : undefined;

    const boardClipId = 'board-clip';
    const boardPath = data.board?.polygon && data.board.polygon.length
        ? pointsToPath(data.board.polygon)
        : '';

    const parts: string[] = [];

    if (boardPath) {
        parts.push(`<defs><clipPath id="${boardClipId}"><path d="${boardPath}" /></clipPath></defs>`);
        parts.push(`<rect x="${viewBox.minX}" y="${viewBox.minY}" width="${vbWidth}" height="${vbHeight}" fill="#1a1a1a" />`);
        parts.push(`<g clip-path="url(#${boardClipId})">`);
        parts.push(`<path d="${boardPath}" fill="#26323a" />`);
    } else {
        parts.push(`<rect x="${viewBox.minX}" y="${viewBox.minY}" width="${vbWidth}" height="${vbHeight}" fill="#222" />`);
        parts.push('<g>');
    }

    const orderedLayers = normalizeRenderOrder(options);

    for (const layer of orderedLayers) {
        const layerGroup: string[] = [];

        for (const poly of data.polygons || []) {
            if (poly.layer === layer) {
                layerGroup.push(renderPolygon({ ...poly, lineWidth: 0.254 }, options, diagnostics));
                layerGroup.push(renderPolygonLabels(poly, options));
            }
        }

        for (const track of data.tracks || []) {
            if (track.layer === layer) {
                layerGroup.push(renderTrack(track, options));
                layerGroup.push(renderTrackLabel(track, options));
            }
        }
        for (const arc of data.arcs || []) {
            if (arc.layer === layer) layerGroup.push(renderArc(arc, options));
        }

        for (const pad of data.pads || []) {
            if (pad.layer === layer && layer !== 'MULTI') {
                layerGroup.push(renderPad(pad, options));
            }
        }

        if (layer === 'MULTI') {
            if (shouldRenderMultiPads(options)) {
                for (const pad of data.pads || []) {
                    if (pad.layer === 'MULTI') {
                        layerGroup.push(renderPad(pad, options));
                    }
                }
            }
            if (shouldRenderVias(options)) {
                for (const via of data.vias || []) {
                    layerGroup.push(renderVia(via, options));
                }
            }
        }

        for (const comp of data.components || []) {
            if (comp.layer === layer) {
                layerGroup.push(renderComponent(comp, options, data));
            }
        }

        if (layerGroup.length) {
            parts.push(`<g data-layer="${layer}">${layerGroup.join('')}</g>`);
        }
    }

    if (boardPath) {
        parts.push('</g>');
        parts.push(`<path d="${boardPath}" fill="none" stroke="${LAYER_COLORS.BOARD_OUTLINE}" stroke-width="0.254" />`);
    } else {
        parts.push('</g>');
    }

    // outside the board clip on purpose: an occupancy box hanging past the
    // outline is a clash the user must SEE, not have clipped away
    parts.push(renderBlockFrames(data, options));
    parts.push(renderOutlines(data, options));

    const heightPx = Math.round(options.widthPx * (vbHeight / vbWidth));

    return {
        vbWidth,
        vbHeight,
        viewBox,
        heightPx,
        diagnostics,
        svg: [
            '<?xml version="1.0" encoding="UTF-8"?>',
            `<svg xmlns="http://www.w3.org/2000/svg" viewBox="${viewBox.minX.toFixed(4)} ${viewBox.minY.toFixed(4)} ${vbWidth.toFixed(4)} ${vbHeight.toFixed(4)}" width="${options.widthPx}" height="${heightPx}">`,
            parts.join('\n'),
            '</svg>',
        ].join('\n'),
    };
}
