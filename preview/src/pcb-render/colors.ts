/**
 * Layer palette and physical render order.
 * Ported from easyeda-copilot (MIT, Copyright (c) 2026 biosshot).
 */

const makePalette = (
    count: number,
    startHue: number,
    step: number,
    saturation: number,
    lightness: number,
): string[] =>
    Array.from(
        { length: count },
        (_, i) => `hsl(${(startHue + i * step) % 360} ${saturation}% ${lightness}%)`,
    );

const INNER_COLORS = makePalette(30, 120, 11, 55, 48);
const CUSTOM_COLORS = makePalette(30, 280, 9, 35, 58);

/** Physical bottom-to-top paint order for "all" layer rendering. */
export const LAYER_ORDER: string[] = [
    'BOTTOM',
    'BOTTOM_SOLDER_MASK',
    'BOTTOM_PASTE_MASK',
    'BOTTOM_SILKSCREEN',
    'BOTTOM_ASSEMBLY',
    'BOTTOM_STIFFENER',
    ...Array.from({ length: 30 }, (_, i) => `INNER_${30 - i}`),
    'TOP',
    'TOP_SOLDER_MASK',
    'TOP_PASTE_MASK',
    'TOP_SILKSCREEN',
    'TOP_ASSEMBLY',
    'TOP_STIFFENER',
    'MULTI',
    'BOARD_OUTLINE',
    'RATLINE',
    'HOLE',
    'DRILL_DRAWING',
    'COMPONENT_SHAPE',
    'COMPONENT_MARKING',
    'PIN_SOLDERING',
    'PIN_FLOATING',
    'COMPONENT_MODEL',
    'SHELL_3D_OUTLINE',
    'SHELL_3D_TOP',
    'SHELL_3D_BOTTOM',
    'SUBSTRATE_1',
    'MECHANICAL',
    'DOCUMENT',
    ...Array.from({ length: 30 }, (_, i) => `CUSTOM_${i + 1}`),
];

export const LAYER_COLORS: Record<string, string> = {
    TOP: '#ffab91',
    TOP_SILKSCREEN: '#ffffff',
    TOP_SOLDER_MASK: '#2e7d32',
    TOP_PASTE_MASK: '#cfd8dc',
    TOP_ASSEMBLY: '#ffcc80',
    TOP_STIFFENER: '#a1887f',

    BOTTOM: '#82b1ff',
    BOTTOM_SILKSCREEN: '#ffffff',
    BOTTOM_SOLDER_MASK: '#2e7d32',
    BOTTOM_PASTE_MASK: '#cfd8dc',
    BOTTOM_ASSEMBLY: '#90caf9',
    BOTTOM_STIFFENER: '#a1887f',

    BOARD_OUTLINE: '#ff7fff',
    MULTI: '#ffab91',
    DOCUMENT: '#e0e0e0',
    MECHANICAL: '#9e9e9e',
    RATLINE: '#ffeb3b',

    ...Object.fromEntries(
        Array.from({ length: 30 }, (_, i) => [`INNER_${i + 1}`, INNER_COLORS[i]]),
    ),
    ...Object.fromEntries(
        Array.from({ length: 30 }, (_, i) => [`CUSTOM_${i + 1}`, CUSTOM_COLORS[i]]),
    ),

    SUBSTRATE_1: '#8d6e63',
    HOLE: '#000000',
    COMPONENT_SHAPE: '#ffffff',
    COMPONENT_MARKING: '#eeeeee',
    PIN_SOLDERING: '#ffab91',
    PIN_FLOATING: '#82b1ff',
    COMPONENT_MODEL: '#bdbdbd',
    SHELL_3D_OUTLINE: '#ffffff',
    SHELL_3D_TOP: '#d7ccc8',
    SHELL_3D_BOTTOM: '#bcaaa4',
    DRILL_DRAWING: '#000000',

    highlight: '#ffeb3b',
    netLabel: '#000000',
};
