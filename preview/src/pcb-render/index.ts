/**
 * SVG/PNG output helpers.
 * Ported from easyeda-copilot (MIT, Copyright (c) 2026 biosshot).
 */
import { writeFile } from 'node:fs/promises';
import sharp from 'sharp';
import { renderPcbToSvg } from './renderer.ts';
import type { PreviewOptions, RawPcb } from './types.ts';

export * from './types.ts';
export { renderPcbToSvg } from './renderer.ts';

export async function renderPcbPreview(data: RawPcb, options: PreviewOptions) {
    const svg = renderPcbToSvg(data, options);
    const pngBuffer = await sharp(Buffer.from(svg.svg))
        .resize({ width: options.widthPx, height: 1600, fit: 'inside' })
        .png()
        .toBuffer();

    return { svg: svg.svg, pngBuffer, diagnostics: svg.diagnostics };
}

export async function savePcbPreview(
    data: RawPcb,
    options: PreviewOptions,
    fileBase: string,
): Promise<{ svgPath: string; pngPath: string }> {
    const { svg, pngBuffer } = await renderPcbPreview(data, options);

    const svgPath = `${fileBase}.svg`;
    const pngPath = `${fileBase}.png`;

    await Promise.all([
        writeFile(svgPath, svg, 'utf8'),
        writeFile(pngPath, pngBuffer),
    ]);

    return { svgPath, pngPath };
}
