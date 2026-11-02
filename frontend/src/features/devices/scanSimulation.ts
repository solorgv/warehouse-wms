import type { Row } from '../../shared/lib/model';

export type ScanChoice = { code: string; label: string };

export function uniqueCodes(choices: ScanChoice[]): ScanChoice[] {
  return choices.filter(
    (choice, index) =>
      !!choice.code && choices.findIndex((other) => other.code === choice.code) === index,
  );
}

/** Catalog codes only. Instance codes must come from the actual reserved stock. */
export function productCodes(products: Row[]): ScanChoice[] {
  return uniqueCodes(
    products.flatMap((p) => [
      { code: p.sku, label: `${p.name} · ${p.sku}` },
      ...(p.barcodes || []).map((b: Row) => ({
        code: b.code,
        label: `${p.name} · ${b.code} · ×${b.factor || 1}`,
      })),
    ]),
  );
}

export function packingCodes(data: Row, documentId: string): ScanChoice[] {
  return uniqueCodes(
    (data.reservations || [])
      .filter((r: Row) => r.order_id === documentId)
      .flatMap((r: Row) => {
        const stock = data.stock.find((s: Row) => s.id === r.stock_id);
        const p = data.products.find((p: Row) => p.id === stock?.product_id);
        if (!stock || !p) return [];
        if (p.tracking === 'marked')
          return stock.mark_raw ? [{ code: stock.mark_raw, label: `${p.name} · маркировка` }] : [];
        if (p.tracking === 'serial')
          return stock.serial ? [{ code: stock.serial, label: `${p.name} · ${stock.serial}` }] : [];
        return productCodes([p]);
      }),
  );
}

export function clusterCodes(cursor: Row): ScanChoice[] {
  if (cursor.step === 'verify_empty_slots')
    return cursor.remaining.map((s: Row) => ({ code: s.barcode, label: s.barcode }));
  let address =
    cursor.step === 'source'
      ? cursor.source_code
      : cursor.step === 'slot'
        ? cursor.slot_barcode
        : '';
  if (cursor.step === 'reverse') {
    if (!cursor.line.source_verified) address = cursor.source_code;
    else if (Number(cursor.line.confirmed || 0) >= Number(cursor.line.quantity))
      address = cursor.destination_code;
  }
  if (address) return [{ code: address, label: address }];
  if (!['item', 'reverse'].includes(cursor.step) || !cursor.product || !cursor.stock) return [];
  if (cursor.product.tracking === 'marked')
    return cursor.stock.mark_raw
      ? [{ code: cursor.stock.mark_raw, label: cursor.product.name + ' · маркировка' }]
      : [];
  if (cursor.product.tracking === 'serial')
    return cursor.stock.serial ? [{ code: cursor.stock.serial, label: cursor.stock.serial }] : [];
  return productCodes([cursor.product]);
}

/** Mirrors the public document-stage preconditions; the server remains authoritative. */
export function receiptCanScan(doc: Row): boolean {
  if (doc.kind !== 'receipt' || !['expected', 'receiving', 'partial'].includes(doc.status))
    return false;
  const inbound = doc.body.inbound || {};
  const stage = inbound.stage || (doc.status === 'expected' ? 'planned' : 'receiving');
  if (['hold', 'canceled', 'completed', 'quality', 'closure_review'].includes(stage)) return false;
  return !inbound.require_arrival || ['receiving', 'identification'].includes(stage);
}
