import { createRequire } from 'node:module';
import { fileURLToPath, pathToFileURL } from 'node:url';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const app = path.join(root, 'frontend'),
  require = createRequire(path.join(app, 'package.json'));
const typecheck = spawnSync(process.execPath, [require.resolve('typescript/bin/tsc'), '-b'], {
  cwd: app,
  stdio: 'inherit',
});
if (typecheck.status !== 0) process.exit(typecheck.status || 1);
if (process.argv.includes('--check-only')) process.exit(0);
const outputFlag = process.argv.indexOf('--out-dir');
const outDir =
  outputFlag >= 0 ? path.resolve(process.argv[outputFlag + 1]) : path.join(root, 'build/web');
const { build } = await import(pathToFileURL(require.resolve('vite')).href);
await build({
  root: app,
  configFile: path.join(app, 'vite.config.ts'),
  build: { outDir, emptyOutDir: false },
});
