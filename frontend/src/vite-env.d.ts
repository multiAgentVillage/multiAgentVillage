/// <reference types="vite/client" />
import type { ExternalSkinManifest } from './features/workbench/map/asset-registry';

declare global {
  // Statically injected at Vite dev/build time when gitignored public/skins/hana/skin.json exists.
  const __HANA_SKIN_MANIFEST__: ExternalSkinManifest | null | undefined;
}
