import type { Row } from '../../shared/lib/model';
export type PartialQuantity = {
  product_id: string;
  name: string;
  unit: string;
  planned: number;
  shipped: number;
  not_shipped: number;
  over_shipped: boolean;
};

/** Never add pieces to kilograms/metres: reconcile each SKU in its own unit. */
export function partialQuantities(doc: Row, products: Row[]): PartialQuantity[] {
  const grouped: Record<string, Omit<PartialQuantity, 'not_shipped' | 'over_shipped'>> = {};
  for (const line of doc.body.lines || []) {
    const product = line.product_snapshot || products.find((p) => p.id === line.product_id) || {};
    const row = (grouped[line.product_id] ||= {
      product_id: line.product_id,
      name: product.name || line.product_id,
      unit: product.unit || 'ед.',
      planned: 0,
      shipped: 0,
    });
    row.planned += Number(line.quantity);
  }
  for (const line of doc.body.shipped_lines || []) {
    const product = line.product_snapshot || products.find((p) => p.id === line.product_id) || {};
    const row = (grouped[line.product_id] ||= {
      product_id: line.product_id,
      name: product.name || line.product_id,
      unit: product.unit || 'ед.',
      planned: 0,
      shipped: 0,
    });
    row.shipped += Number(line.quantity);
  }
  return Object.values(grouped).map((row) => ({
    ...row,
    not_shipped: Math.max(0, row.planned - row.shipped),
    over_shipped: row.shipped > row.planned,
  }));
}
