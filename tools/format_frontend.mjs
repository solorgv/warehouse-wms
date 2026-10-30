import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const require = createRequire(path.join(root, 'package.json'));
const bin = path.join(path.dirname(require.resolve('prettier/package.json')), 'bin/prettier.cjs');
const args = [
  bin,
  process.argv.includes('--check') ? '--check' : '--write',
  'frontend/src/**/*.{js,ts,tsx,css}',
  'tools/**/*.mjs',
];
const result = spawnSync(process.execPath, args, { cwd: root, stdio: 'inherit' });
process.exit(result.status || 0);
