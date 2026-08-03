import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));

export default defineConfig({
    root: here,
    plugins: [react()],
    resolve: {
        alias: {
            '@render': resolve(here, '../src/pcb-render'),
        },
    },
    server: {
        fs: { allow: [resolve(here, '..')] },
        proxy: {
            '/api': 'http://localhost:3737',
            '/ws': { target: 'ws://localhost:3737', ws: true },
        },
    },
    build: {
        outDir: resolve(here, 'dist'),
        emptyOutDir: true,
    },
});
