/**
 * Unified frontend build:
 * 1) esbuild minify/hash for CSS (build.mjs)
 * 2) Vite IIFE bundles for TypeScript entries (build-vite.mjs)
 * 3) Merge vite-manifest.json over legacy manifest (TS wins on same key)
 */
import { spawnSync } from 'node:child_process';
import { existsSync, readFileSync, writeFileSync, unlinkSync, rmSync, readdirSync, renameSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = dirname(fileURLToPath(import.meta.url));
const UI_ROOT = resolve(__dirname, '..');
const OUT_DIR = join(UI_ROOT, 'static/dist');
const MANIFEST = join(OUT_DIR, 'manifest.json');
const VITE_MANIFEST = join(OUT_DIR, 'vite-manifest.json');

function run(command, args) {
  const result = spawnSync(command, args, {
    cwd: UI_ROOT,
    stdio: 'inherit',
    shell: false,
  });
  if (result.status !== 0) {
    throw new Error(`Build step failed (${command} ${args.join(' ')}): exit ${result.status ?? 1}`);
  }
}

// 0) Stash the previous build so a mid-build failure can restore it —
// deleting dist up front would leave the manifest pointing at 404s.
const BACKUP = {
  js: join(OUT_DIR, '.backup-js'),
  css: join(OUT_DIR, '.backup-css'),
  manifest: join(OUT_DIR, '.backup-manifest.json'),
};
for (const b of Object.values(BACKUP)) rmSync(b, { recursive: true, force: true });
if (existsSync(join(OUT_DIR, 'js'))) renameSync(join(OUT_DIR, 'js'), BACKUP.js);
if (existsSync(join(OUT_DIR, 'css'))) renameSync(join(OUT_DIR, 'css'), BACKUP.css);
if (existsSync(MANIFEST)) renameSync(MANIFEST, BACKUP.manifest);

function restoreBackup() {
  rmSync(join(OUT_DIR, 'js'), { recursive: true, force: true });
  rmSync(join(OUT_DIR, 'css'), { recursive: true, force: true });
  rmSync(MANIFEST, { force: true });
  if (existsSync(BACKUP.js)) renameSync(BACKUP.js, join(OUT_DIR, 'js'));
  if (existsSync(BACKUP.css)) renameSync(BACKUP.css, join(OUT_DIR, 'css'));
  if (existsSync(BACKUP.manifest)) renameSync(BACKUP.manifest, MANIFEST);
}

try {
  // 1) CSS pipeline (legacy esbuild)
  run(process.execPath, ['build.mjs']);

  // 2) Vite TS entries
  run(process.execPath, ['scripts/build-vite.mjs']);

  // 2b) Drop sourcemaps: Vite emits them hidden (no sourceMappingURL), so
  // browsers never fetch them; shipping them only bloats dist/wheel/image.
  for (const file of readdirSync(join(OUT_DIR, 'js'))) {
    if (file.endsWith('.map')) unlinkSync(join(OUT_DIR, 'js', file));
  }
} catch (err) {
  console.error(`✗ ${err.message}\n  Restoring previous dist so the app keeps serving.`);
  restoreBackup();
  process.exit(1);
}

// Build succeeded — drop the stashed previous outputs (stale hashed files).
for (const b of Object.values(BACKUP)) rmSync(b, { recursive: true, force: true });

function readJsonOrEmpty(filePath) {
  try {
    return JSON.parse(readFileSync(filePath, 'utf8'));
  } catch {
    return {};
  }
}

// 3) Merge manifests — Vite overrides legacy for the same key
const legacy = readJsonOrEmpty(MANIFEST);
const vite = readJsonOrEmpty(VITE_MANIFEST);

const viteKeys = new Set(Object.keys(vite));
const merged = { ...legacy, ...vite };

// Drop stale legacy hashed files from manifest awareness is enough;
// leftover files in dist are harmless. Optionally we could delete legacy
// outputs for overridden keys — do that to avoid confusion.
for (const key of viteKeys) {
  const legacyRel = legacy[key];
  if (legacyRel && legacyRel !== vite[key]) {
    const legacyPath = join(OUT_DIR, legacyRel);
    try { unlinkSync(legacyPath); } catch { /* ignore missing */ }
  }
}

writeFileSync(MANIFEST, JSON.stringify(merged, null, 2));
console.log(
  `✓ Merged manifest: ${Object.keys(merged).length} entries`
  + ` (${viteKeys.size} from Vite)`,
);
