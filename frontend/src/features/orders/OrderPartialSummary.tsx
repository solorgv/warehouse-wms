import { useState } from 'react';
import { Row, num } from '../../shared/lib/model';
import { useOperationCommand } from '../../shared/hooks/useOperationCommand';
type Props = {
  document: Row;
  data: Row;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => void | Promise<void>;
};
export default function OrderPartialSummary({ document: doc, data, request, onChanged }: Props) {
  const [editing, setEditing] = useState(false),
    [reason, setReason] = useState(''),
    [secured, setSecured] = useState(false),
    op = useOperationCommand(data.user.id, 'partial-order', request, onChanged),
    lines: Row[] = doc.body.shipped_lines || [],
    planned = (doc.body.lines || []).reduce((s: number, x: Row) => s + Number(x.quantity), 0),
    sent = lines.reduce((s: number, x: Row) => s + Number(x.quantity), 0);
  if (!lines.length) return null;
  const remaining = data.reservations.filter((x: Row) => x.order_id === doc.id),
    canCancel =
      !!remaining.length &&
      data.permissions.includes('order.cancel') &&
      !['cancel_requested', 'partially_canceled'].includes(doc.status);
  return (
    <section className="card work-form">
      <h3>Фактически переданная часть заказа</h3>
      <b>
        Передано {num(sent)} из {num(planned)} единиц · {doc.body.shipped_parcels?.length || 0}{' '}
        коробок
      </b>
      <p>
        Переданные места сохраняют ярлыки и историю. Оставшиеся товары проходят упаковку, повторную
        передачу или обратное размещение отдельно.
      </p>
      {op.error && <div className="error">{op.error}</div>}
      {op.pending && !op.busy && (
        <button className="button" onClick={() => op.retry().catch(() => {})}>
          Подтвердить сохранённую отмену остатка
        </button>
      )}
      {canCancel && (
        <button className="button" onClick={() => setEditing(!editing)}>
          Отменить только неотгруженный остаток
        </button>
      )}
      {editing && (
        <form
          className="work-form"
          onSubmit={async (e) => {
            e.preventDefault();
            try {
              const result = await op.run('order.cancel', {
                id: doc.id,
                version: doc.version,
                reason,
                physical_goods_secured: secured,
              });
              if (result) setEditing(false);
            } catch {}
          }}
        >
          <label>
            Основание отмены оставшейся части
            <textarea
              required
              minLength={10}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
          </label>
          <label className="work-checkbox">
            <input
              type="checkbox"
              required
              checked={secured}
              onChange={(e) => setSecured(e.target.checked)}
            />
            Оставшиеся товары сохранены и будут возвращены на адреса по заданию обратного размещения
          </label>
          <button className="button primary" disabled={op.busy || !!op.pending || !secured}>
            Создать обратное размещение остатка
          </button>
        </form>
      )}
    </section>
  );
}
