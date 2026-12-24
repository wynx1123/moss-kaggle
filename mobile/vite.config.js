import { readFileSync } from 'node:fs';
import { defineConfig } from 'vite';

// Capacitor copies dist/ into the Android application assets during sync.
export default defineConfig({
  plugins: [{
    name: 'koma-mobile-licenses',
    generateBundle() {
      for (const [fileName, source] of [
        ['LICENSE.txt', '../LICENSE'],
        ['licenses/capacitor-core.txt', 'node_modules/@capacitor/core/LICENSE'],
        ['licenses/capacitor-android.txt', 'node_modules/@capacitor/android/LICENSE'],
        ['licenses/tslib.txt', 'node_modules/tslib/LICENSE.txt'],
      ]) {
        this.emitFile({ type: 'asset', fileName, source: readFileSync(new URL(source, import.meta.url)) });
      }
    },
  }],
});
