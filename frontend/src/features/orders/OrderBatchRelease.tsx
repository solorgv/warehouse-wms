import { useState } from 'react';
import { Row } from '../../shared/lib/model';
import { useOperationCommand } from '../../shared/hooks/useOperationCommand';

export default function OrderBatchRelease({
  data,
  orders,
  request,
  onChanged,
}: {
  data: Row;
  orders: Row[];
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => Promise<void>;
}) {
  const [selected, setSelected] = useState<Record<string, number>>({}),
    [result, setResult] = useState<Row | null>(null);
  const op = useOperationCommand(data.user.id, 'order-batch-release', request, onChanged);
  const candidates = orders.filter((o) => ['new', 'waiting'].includes(o.status)).slice(0, 50);
  async function submit(retry = false) {
    const value = await (
      retry
        ? op.retry()
        : op.run('orders.bulk.reserve', {
            items: Object.entries(selected).map(([id, version]) => ({ id, version })),
          })
    ).catch(() => null);
    if (value) {
      setResult(value);
      setSelected({});
    }
  }
  return (
    <details className="card operation-workspace">
      <summary>Выпустить несколько заказов в отбор</summary>
      <p>
        Выберите до 50 заказов. Каждый получит отдельный результат: выпущен, ожидает товара или
        требует исправления. Складские сканы и отгрузка остаются отдельными действиями.
      </p>
      {op.error && (
        <div className="error" role="alert">
          {op.error}
        </div>
      )}
      {op.pending ? (
        <button className="button primary" disabled={op.busy} onClick={() => submit(true)}>
          Получить результат сохранённого пакета
        </button>
      ) : (
        <>
          <div className="action-row">
            <button
              className="button"
              onClick={() =>
                setSelected(Object.fromEntries(candidates.map((o) => [o.id, o.version])))
              }
            >
              Выбрать показанные · {candidates.length}
            </button>
            <button className="button" onClick={() => setSelected({})}>
              Снять выбор
            </button>
          </div>
          <div className="batch-selection">
            {candidates.map((o) => (
              <label key={o.id}>
                <input
                  type="checkbox"
                  checked={o.id in selected}
                  onChange={(e) =>
                    setSelected((old) => {
                      const next = { ...old };
                      if (e.target.checked) next[o.id] = o.version;
                      else delete next[o.id];
                      return next;
                    })
                  }
                />
                <b>{o.number}</b>
                <span>{o.body.wait_reason || o.body.reference || 'Готов к проверке наличия'}</span>
              </label>
            ))}
          </div>
          <button
            className="button primary"
            disabled={!Object.keys(selected).length || op.busy}
            onClick={() => submit()}
          >
            Проверить наличие и выпустить · {Object.keys(selected).length}
          </button>
        </>
      )}
      {result && (
        <div role="status">
          <p>
            Выпущено: {result.released}. Ожидают товара: {result.waiting}. Ошибки: {result.failed}.
          </p>
          {result.items.map((r: Row) => (
            <div className="operation-result" key={r.id}>
              <b>{r.number || r.id}</b>
              <span>
                {r.error ||
                  r.message ||
                  (r.status === 'picking' ? 'Выпущен в отбор' : 'Ожидает товара')}
              </span>
            </div>
          ))}
        </div>
      )}
    </details>
  );
}
