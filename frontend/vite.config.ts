import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import path from 'path';
import { defineConfig } from 'vitest/config';
import { precacheManifest } from './scripts/precache-plugin.mjs';

const apiTarget = process.env.WORKGRAPH_API_TARGET || 'http://127.0.0.1:8000';

// Keep each startup transfer small on routes where larger downloads stall.
function smallChunks(id: string) {
  if (/\/node_modules\/(react|react-dom|scheduler)\//.test(id)) return 'react-runtime';
  if (id.includes('/node_modules/@tanstack/')) return 'query';
  if (id.includes('/node_modules/lucide-react/')) return 'interface';
}

export default defineConfig({
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.ts", "src/**/*.test.tsx"],
  },
  plugins: [react(), tailwindcss(), precacheManifest()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, '.'),
    },
  },
  server: {
    port: 3000,
    host: '127.0.0.1',
    proxy: {
      '/api': {
        target: apiTarget,
        changeOrigin: true,
      },
      '/admin': {
        target: apiTarget,
        changeOrigin: true,
      },
    },
  },
  preview: {
    port: 3000,
    host: '127.0.0.1',
  },
  build: {
    outDir: 'dist',
    rollupOptions: { output: { manualChunks: smallChunks } },
  },
});
