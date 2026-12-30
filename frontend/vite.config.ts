import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import react from '@vitejs/plugin-react';
import { defineConfig, loadEnv } from 'vite';

const __dirname = path.dirname(fileURLToPath(import.meta.url));

function loadExternalHanaSkinManifest(): unknown {
  const manifestPath = path.resolve(__dirname, 'public/skins/hana/skin.json');
  if (!fs.existsSync(manifestPath)) {
    return null;
  }
  try {
    return JSON.parse(fs.readFileSync(manifestPath, 'utf-8'));
  } catch {
    return null;
  }
}

export default defineConfig(({ mode }) => {
  // Read VITE_* only. Backend credentials from the root .env stay server-side.
  const env = loadEnv(mode, '..', 'VITE_');
  const target = env.VITE_PROXY_TARGET || 'http://localhost:8000';
  const hanaSkinManifest = loadExternalHanaSkinManifest();

  return {
    plugins: [react()],
    envDir: '..',
    define: {
      __HANA_SKIN_MANIFEST__: JSON.stringify(hanaSkinManifest),
    },
    server: {
      port: 5173,
      strictPort: true,
      proxy: {
        '/access-mode.json': {
          target,
          changeOrigin: false,
          rewrite: () => '/auth/me',
        },
        '/api': {
          target,
          changeOrigin: false,
          headers: { 'X-Campus-Service': '' },
          bypass(req) {
            if (req.url?.startsWith('/api/_internal/')) return false;
          },
          rewrite: (path) => path.replace(/^\/api(?=\/|$)/, ''),
        },
        '/ws': {
          target,
          changeOrigin: true,
          ws: true,
          rewrite: (path) => path.replace(/^\/ws(?=\/|$)/, ''),
        },
      },
    },
    preview: {
      port: 4173,
      strictPort: true,
    },
    build: {
      outDir: 'dist',
      emptyOutDir: true,
    },
  };
});
