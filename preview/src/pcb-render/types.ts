/**
 * PCB render data model.
 * Ported from easyeda-copilot (https://github.com/biosshot/easyeda-copilot),
 * MIT License, Copyright (c) 2026 biosshot. Local changes: zod schemas replaced
 * with plain interfaces; PcbLayerName relaxed to string.
 */

export type PcbLayerName = string;

export interface PcbPoint {
    x: number;
    y: number;
}

export interface RawPcbBoard {
    polygon: PcbPoint[];
}

export interface RawPcbBox {
    left: number;
    right: number;
    top: number;
    bottom: number;
}

export interface RawPcbComponent {
    designator: string;
    x: number;
    y: number;
    rotate: number;
    layer: PcbLayerName;
    bbox?: RawPcbBox;
    /** Footprint uuid (cache key into .claude/scripts/cache/footprint-metrics.json). */
    footprint?: string;
}

/**
 * True occupancy outline of one component: the copper-extent UNION measured
 * body box (pcbmetrics outline_local, margin 0), rotated with the FITTED
 * transform. `source` records where the box came from so a fallback renders
 * visibly different from a measured body.
 */
export interface RawPcbOutline {
    designator: string;
    layer: PcbLayerName;
    points: PcbPoint[];           // 4 corners, board frame, mm
    source: 'measured' | 'api-bbox';
}

/** Subsystem block frame: bbox of the members' occupancy outlines, mm. */
export interface RawPcbBlock {
    name: string;
    bbox: [number, number, number, number];   // x0, y0, x1, y1 (y-up)
    members: number;                          // how many members were found
}

export type PadShapeToken = number | string | Array<number | string> | Array<Array<number | string>>;

export interface RawPcbPad {
    x: number;
    y: number;
    net: string;
    padNumber: string;
    layer: PcbLayerName;
    shape?: PadShapeToken[];
    rotation: number;
    hole?: {
        data: Array<string | number>;
        offsetX: number;
        offsetY: number;
        rotation: number;
    };
}

export interface RawPcbTrack {
    x1: number;
    y1: number;
    x2: number;
    y2: number;
    width: number;
    layer: PcbLayerName;
    net: string;
}

export interface RawPcbArc {
    x1: number;
    y1: number;
    x2: number;
    y2: number;
    arcAngle: number;
    width: number;
    layer: PcbLayerName;
    net: string;
}

export interface RawPcbVia {
    net?: string;
    x: number;
    y: number;
    diameter: number;
    drill: number;
}

export type PolygonSource = Array<number | string>;

export interface RawPcbPolygon {
    net: string;
    layer: PcbLayerName;
    fill: boolean;
    lineWidth: number;
    sources: PolygonSource[];
}

export interface RawPcb {
    board?: RawPcbBoard;
    components: RawPcbComponent[];
    pads: RawPcbPad[];
    tracks: RawPcbTrack[];
    arcs: RawPcbArc[];
    vias: RawPcbVia[];
    polygons: RawPcbPolygon[];
    outlines?: RawPcbOutline[];
    blocks?: RawPcbBlock[];
}

export interface BboxMm {
    x: number;
    y: number;
    width: number;
    height: number;
    unit?: 'mm';
}

export interface BboxRel {
    x: number;
    y: number;
    width: number;
    height: number;
    unit: 'rel';
}

export type Bbox = BboxMm | BboxRel;

export type ZoomTarget =
    | { mode: 'full' }
    | { mode: 'net'; net: string }
    | { mode: 'component'; designator: string }
    | { mode: 'bbox'; bbox: Bbox };

export interface PreviewShowOptions {
    tracks?: boolean;
    pads?: boolean;
    vias?: boolean;
    polygons?: boolean;
    components?: boolean;
    netLabels?: boolean;
    outlines?: boolean;
    blocks?: boolean;
}

export interface PreviewOptions {
    layers: (PcbLayerName | 'all')[];
    highlightNets: string[];
    highlightComponents: string[];
    highlightNetColors?: Record<string, string>;
    highlightComponentColors?: Record<string, string>;
    zoom: ZoomTarget;
    paddingMm: number;
    show: PreviewShowOptions;
    widthPx: number;
    polygonLabelStepMm?: number;
    debug?: boolean;
}
