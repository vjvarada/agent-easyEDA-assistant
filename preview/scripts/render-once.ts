/**
 * One-shot validation: extract the live PCB over the bridge, render SVG+PNG.
 *
 *   npx tsx scripts/render-once.ts [--layers TOP,BOTTOM|all] [--net NET] [--comp U1] [--out name]
 */
import { mkdir, writeFile } from 'node:fs/promises';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { health } from '../src/bridge.ts';
import { extractRawPcb } from '../src/extract.ts';
import { savePcbPreview, type PreviewOptions } from '../src/pcb-render/index.ts';

const argv = process.argv.slice(2);
const argValue = (flag: string) => {
    const i = argv.indexOf(flag);
    return i >= 0 && argv[i + 1] ? argv[i + 1] : undefined;
};

const OUT_DIR = join(dirname(fileURLToPath(import.meta.url)), '..', 'out');

async function main() {
    await health();
    console.log('Bridge OK, extracting raw PCB...');

    const t0 = Date.now();
    const raw = await extractRawPcb();
    console.log(`Extracted in ${((Date.now() - t0) / 1000).toFixed(1)}s: ` +
        `${raw.components.length} components, ${raw.pads.length} pads, ${raw.tracks.length} tracks, ` +
        `${raw.arcs.length} arcs, ${raw.vias.length} vias, ${raw.polygons.length} polygons, ` +
        `outline=${raw.board ? raw.board.polygon.length + ' pts' : 'MISSING'}`);

    await mkdir(OUT_DIR, { recursive: true });
    await writeFile(join(OUT_DIR, 'raw.json'), JSON.stringify(raw, null, 1));

    const layersArg = argValue('--layers');
    const options: PreviewOptions = {
        layers: layersArg ? layersArg.split(',') : ['all'],
        highlightNets: argValue('--net') ? [argValue('--net')!] : [],
        highlightComponents: argValue('--comp') ? [argValue('--comp')!] : [],
        zoom: { mode: 'full' },
        paddingMm: 2,
        show: {},
        widthPx: 1600,
        debug: true,
    };

    const name = argValue('--out') || 'board';
    const { svgPath, pngPath } = await savePcbPreview(raw, options, join(OUT_DIR, name));
    console.log(`SVG: ${svgPath}`);
    console.log(`PNG: ${pngPath}`);
}

main().catch(err => {
    console.error(err instanceof Error ? err.message : err);
    process.exit(1);
});
