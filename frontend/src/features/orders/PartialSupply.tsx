import { useState } from 'react';
import { Row, num } from '../../shared/lib/model';
import { partialQuantities } from './partialQuantities';
import { useOperationCommand } from '../../shared/hooks/useOperationCommand';

export default function PartialSupply({
  document: doc,
  data,
  request,
  onChanged,
}: {
  document: Row;
  data: Row;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => void | Promise<void>;
}) {
  const [reason, setReason] = useState(''),
    [editing, setEditing] = useState(false);
  const op = useOperationCommand(data.user.id, 'partial-supply:' + doc.id, request, onChanged);
  const ready =
    ['new', 'waiting'].includes(doc.status) ||
    (doc.status === 'partially_shipped' && doc.body.partial_supply);
  if (!doc.body.partial_supply && !(ready && data.permissions.includes('order.reserve')))
    return null;
  const held = data.reservations.some((r: Row) => r.order_id === doc.id);
  const amounts = partialQuantities(doc, data.products).map((row) => {
    const allocated = data.reservations
      .filter(
        (r: Row) =>
          r.order_id === doc.id &&
          data.stock.find((s: Row) => s.id === r.stock_id)?.product_id === row.product_id,
      )
      .reduce((sum: number, r: Row) => sum + Number(r.quantity), 0);
    return { ...row, allocated, unprovided: Math.max(0, row.not_shipped - allocated) };
  });
  return (
    <section className="card work-form">
      <h3>Обеспечение частями</h3>
      <p>
        Доступная часть проходит склад сейчас. Недостающее количество остаётся в этом же заказе.
        Каждая новая часть выпускается после передачи предыдущей. Упаковка — по точному составу
        коробок, затем передача перевозчику.
      </p>
      {doc.body.partial_supply && (
        <div className="notice">
          Режим включён. План заказа сохранён; уже переданное количество повторно не резервируется.
        </div>
      )}
      {doc.body.partial_supply && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Товар</th>
                <th>План</th>
                <th>Передано</th>
                <th>В текущей части</th>
                <th>Ещё не обеспечено</th>
              </tr>
            </thead>
            <tbody>
              {amounts.map((row) => (
                <tr key={row.product_id}>
                  <td>{row.name}</td>
                  <td>
                    {num(row.planned)} {row.unit}
                  </td>
                  <td>
                    {num(row.shipped)} {row.unit}
                  </td>
                  <td>
                    {num(row.allocated)} {row.unit}
                  </td>
                  <td>
                    {num(row.unprovided)} {row.unit}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {op.error && <div className="error">{op.error}</div>}
      {op.message && <div className="notice">{op.message}</div>}
      {op.pending && (
        <button className="button" disabled={op.busy} onClick={() => op.retry().catch(() => {})}>
          Получить результат выпуска
        </button>
      )}
      {ready && !held && data.permissions.includes('order.reserve') && (
        <button className="button" onClick={() => setEditing(!editing)}>
          {doc.body.partial_supply ? 'Обеспечить следующую часть' : 'Выпустить доступную часть'}
        </button>
      )}
      {editing && (
        <form
          className="work-form"
          onSubmit={async (e) => {
            e.preventDefault();
            try {
              const r = await op.run('order.reserve.partial', {
                id: doc.id,
                version: doc.version,
                reason,
              });
              if (r) {
                setEditing(false);
                if (!r.task_id) op.setMessage(r.message || 'Доступного товара пока нет');
              }
            } catch {}
          }}
        >
          <label>
            Основание
            <textarea
              required
              minLength={5}
              maxLength={1000}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
          </label>
          <button className="button primary" disabled={op.busy || !!op.pending}>
            Проверить наличие и создать отбор
          </button>
        </form>
      )}
    </section>
  );
}
