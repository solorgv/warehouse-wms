import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test from 'node:test';
import vm from 'node:vm';
const require = createRequire(new URL('../../frontend/package.json', import.meta.url));
const ts = require('typescript');
const source = readFileSync(
  new URL('../../frontend/src/features/orders/partialQuantities.ts', import.meta.url),
  'utf8',
);
const context = { exports: {} };
vm.runInNewContext(
  ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText,
  context,
);
const quantities = context.exports.partialQuantities;
test('partial delivery preserves separate piece and weight quantities with frozen units', () => {
  const doc = {
    body: {
      lines: [
        { product_id: 'pieces', quantity: '2', product_snapshot: { name: 'Штучный', unit: 'шт' } },
        {
          product_id: 'weight',
          quantity: '.75',
          product_snapshot: { name: 'Весовой', unit: 'кг' },
        },
      ],
      shipped_lines: [
        { product_id: 'pieces', quantity: '1' },
        { product_id: 'weight', quantity: '.25' },
      ],
    },
  };
  const rows = quantities(doc, [{ id: 'pieces', name: 'Изменённый каталог', unit: 'комплект' }]);
  assert.equal(rows[0].unit, 'шт');
  assert.equal(rows[0].not_shipped, 1);
  assert.equal(rows[1].unit, 'кг');
  assert.equal(rows[1].not_shipped, 0.5);
});
test('multiple rows of a SKU are reconciled against all actual shipments', () => {
  const rows = quantities(
    {
      body: {
        lines: [
          { product_id: 'p', quantity: '2' },
          { product_id: 'p', quantity: '3' },
        ],
        shipped_lines: [
          { product_id: 'p', quantity: '1' },
          { product_id: 'p', quantity: '2' },
        ],
      },
    },
    [{ id: 'p', name: 'Товар', unit: 'шт' }],
  );
  assert.equal(rows.length, 1);
  assert.equal(rows[0].planned, 5);
  assert.equal(rows[0].shipped, 3);
  assert.equal(rows[0].not_shipped, 2);
});
test('unexpected shipped goods remain visible as a discrepancy', () => {
  const rows = quantities(
    { body: { lines: [], shipped_lines: [{ product_id: 'extra', quantity: '1' }] } },
    [{ id: 'extra', name: 'Вне плана', unit: 'шт' }],
  );
  assert.equal(rows[0].shipped, 1);
  assert.equal(rows[0].planned, 0);
  assert.equal(rows[0].over_shipped, true);
});
