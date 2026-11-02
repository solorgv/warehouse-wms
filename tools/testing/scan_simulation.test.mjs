import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test from 'node:test';
import vm from 'node:vm';
const require = createRequire(new URL('../../frontend/package.json', import.meta.url));
const ts = require('typescript');
const source = readFileSync(
  new URL('../../frontend/src/features/devices/scanSimulation.ts', import.meta.url),
  'utf8',
);
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
});
const context = { exports: {} };
vm.runInNewContext(compiled.outputText, context);
const { productCodes, packingCodes, receiptCanScan, clusterCodes } = context.exports;
const plain = (value) => JSON.parse(JSON.stringify(value));
const bulk = {
  id: 'bulk',
  name: 'Товар',
  sku: 'SKU-1',
  tracking: 'bulk',
  barcodes: [{ code: 'BOX-6', factor: '6' }],
};
const serial = { id: 'serial', name: 'Серийный', sku: 'SER', tracking: 'serial' };
const marked = { id: 'marked', name: 'Маркированный', sku: 'MARK', tracking: 'marked' };

test('receiving offers actual catalog codes and preserves package factors', () => {
  assert.deepEqual(plain(productCodes([bulk])), [
    { code: 'SKU-1', label: 'Товар · SKU-1' },
    { code: 'BOX-6', label: 'Товар · BOX-6 · ×6' },
  ]);
});
test('packing offers only this order reservations and actual instance codes', () => {
  const data = {
    products: [bulk, serial, marked],
    stock: [
      { id: 'a', product_id: 'bulk' },
      { id: 'b', product_id: 'serial', serial: 'SN-17' },
      { id: 'c', product_id: 'marked', mark_raw: '010123\u001d21ABC' },
    ],
    reservations: [
      { order_id: 'ours', stock_id: 'b' },
      { order_id: 'ours', stock_id: 'c' },
      { order_id: 'foreign', stock_id: 'a' },
    ],
  };
  assert.deepEqual(plain(packingCodes(data, 'ours').map((c) => c.code)), [
    'SN-17',
    '010123\u001d21ABC',
  ]);
  assert.deepEqual(plain(packingCodes(data, 'none')), []);
});
test('missing marked/serial code is never replaced with a fabricated SKU scan', () => {
  const data = {
    products: [serial, marked],
    stock: [
      { id: 'a', product_id: 'serial' },
      { id: 'b', product_id: 'marked' },
    ],
    reservations: [
      { order_id: 'o', stock_id: 'a' },
      { order_id: 'o', stock_id: 'b' },
    ],
  };
  assert.deepEqual(plain(packingCodes(data, 'o')), []);
});
test('receiving respects arrival, stop, quality and closure-review gates', () => {
  const receipt = (stage, require_arrival = true) => ({
    kind: 'receipt',
    status: 'expected',
    body: { inbound: { stage, require_arrival } },
  });
  for (const stage of [
    'planned',
    'scheduled',
    'arrived',
    'unloading',
    'hold',
    'quality',
    'closure_review',
    'completed',
    'canceled',
  ])
    assert.equal(receiptCanScan(receipt(stage)), false, stage);
  for (const stage of ['receiving', 'identification'])
    assert.equal(receiptCanScan(receipt(stage)), true, stage);
  assert.equal(receiptCanScan(receipt('planned', false)), true);
  assert.equal(receiptCanScan(receipt('hold', false)), false);
  assert.equal(receiptCanScan({ kind: 'order', status: 'picked', body: {} }), false);
});
test('cluster simulator follows current address, item and slot instead of jumping ahead', () => {
  const cur = {
    product: serial,
    stock: { serial: 'SN-17' },
    source_code: 'A-01',
    slot_barcode: 'SLOT-2',
  };
  for (const [step, expected] of [
    ['source', 'A-01'],
    ['item', 'SN-17'],
    ['slot', 'SLOT-2'],
  ])
    assert.equal(clusterCodes({ ...cur, step })[0].code, expected);
  assert.deepEqual(plain(clusterCodes({ ...cur, step: 'offer' })), []);
  assert.deepEqual(plain(clusterCodes({ ...cur, step: 'return_pending' })), []);
});
test('reverse transfer requires source, product, then destination scans', () => {
  const cur = {
    step: 'reverse',
    source_code: 'SLOT-2',
    destination_code: 'A-01',
    product: bulk,
    stock: {},
  };
  assert.equal(clusterCodes({ ...cur, line: { quantity: '2' } })[0].code, 'SLOT-2');
  assert.equal(
    clusterCodes({ ...cur, line: { quantity: '2', source_verified: true, confirmed: '1' } })[0]
      .code,
    'SKU-1',
  );
  assert.equal(
    clusterCodes({ ...cur, line: { quantity: '2', source_verified: true, confirmed: '2' } })[0]
      .code,
    'A-01',
  );
});
