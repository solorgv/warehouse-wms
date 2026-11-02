import { useEffect, useState } from 'react';
import { ArrowRight, Boxes } from 'lucide-react';
import { Row, num, status } from '../../shared/lib/model';
import { useOperationCommand } from '../../shared/hooks/useOperationCommand';

export default function StoragePlanning({
  data,
  owner,
  warehouse,
  request,
  onChanged,
  onTask,
}: {
  data: Row;
  owner: string;
  warehouse: string;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => Promise<void>;
  onTask: (id: string) => Promise<void>;
}) {
  const [stockId, setStock] = useState(''),
    [quantity, setQuantity] = useState('1'),
    [mode, setMode] = useState('putaway'),
    [destination, setDestination] = useState(''),
    [reason, setReason] = useState(''),
    [preview, setPreview] = useState<Row | null>(null),
    [loading, setLoading] = useState(false);
  const [editPlan, setEditPlan] = useState(''),
    [newDestination, setNewDestination] = useState(''),
    [editReason, setEditReason] = useState(''),
    [secured, setSecured] = useState(false);
  const op = useOperationCommand(data.user.id, 'storage-planning', request, onChanged);
  const [lastTask, setLastTask] = useState<Row | null>(null);
  const sources = data.stock
    .filter(
      (s: Row) =>
        (!owner || s.owner_id === owner) &&
        (!warehouse || s.warehouse_id === warehouse) &&
        Number(s.available) > 0 &&
        s.state === 'stock' &&
        s.quality === 'useful',
    )
    .sort((a: Row, b: Row) => (a.expiry || '9999-12-31').localeCompare(b.expiry || '9999-12-31'));
  const product = (id: string) => data.products.find((p: Row) => p.id === id);
  const location = (id: string) => data.locations.find((p: Row) => p.id === id)?.code;
  useEffect(() => {
    setPreview(null);
    setStock('');
    setDestination('');
  }, [owner, warehouse]);
  useEffect(() => {
    setPreview(null);
    setDestination('');
  }, [stockId, quantity]);
  async function inspect() {
    setLoading(true);
    op.setError('');
    setPreview(null);
    try {
      setPreview(
        await request(
          'storage/plan-options?' + new URLSearchParams({ stock_id: stockId, quantity }),
        ),
      );
    } catch (e) {
      op.setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }
  const plans = data.documents.filter(
    (d: Row) =>
      d.kind === 'transfer' &&
      d.body.storage_plan &&
      (!owner || d.owner_id === owner) &&
      (!warehouse || d.warehouse_id === warehouse),
  );
  return (
    <section className="card operation-workspace">
      <h3>
        <Boxes size={20} /> Размещение и пополнение
      </h3>
      <p>
        1. Выберите свободный остаток. 2. Подберите адрес. 3. Создайте задание. Исполнитель
        переместит товар через три скана: источник → товар → назначение.
      </p>
      {op.error && (
        <div className="error" role="alert">
          {op.error}
        </div>
      )}
      {op.message && (
        <div className="notice" role="status">
          {op.message}
        </div>
      )}
      {lastTask && (
        <div className="notice" role="status">
          Создан документ {lastTask.number} · задание {lastTask.task_number}.{' '}
          {data.permissions.includes('task.read') &&
            data.permissions.includes('task.move') &&
            data.permissions.includes('task.execute') &&
            (!data.work?.pages || data.work.pages.includes('tasks')) && (
              <button
                className="button primary"
                onClick={() => onTask(lastTask.task_id).catch((e) => op.setError(e.message))}
              >
                Выполнить созданное задание
              </button>
            )}
        </div>
      )}
      {op.pending && (
        <button
          className="button primary"
          disabled={op.busy}
          onClick={() => op.retry().catch(() => {})}
        >
          Повторить сохранённую операцию
        </button>
      )}
      <div className="form-grid">
        <label>
          Операция
          <select value={mode} onChange={(e) => setMode(e.target.value)}>
            <option value="putaway">Разместить товар</option>
            <option value="replenishment">Пополнить ячейку</option>
          </select>
        </label>
        <label>
          Свободный остаток
          <select
            aria-label="Остаток для размещения"
            value={stockId}
            onChange={(e) => setStock(e.target.value)}
          >
            <option value="">Выберите товар и источник…</option>
            {sources.map((s: Row) => (
              <option key={s.id} value={s.id}>
                {product(s.product_id)?.name} · {location(s.location_id)} · свободно{' '}
                {num(s.available)} {product(s.product_id)?.unit}
                {s.lot ? ' · партия ' + s.lot : ''}
                {s.serial ? ' · ' + s.serial : ''}
              </option>
            ))}
          </select>
        </label>
        <label>
          Количество
          <input
            aria-label="Количество перемещения"
            type="number"
            min="0.000001"
            step="any"
            value={quantity}
            onChange={(e) => setQuantity(e.target.value)}
          />
        </label>
        <label>
          Основание
          <input
            aria-label="Основание перемещения"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="Например: пополнение зоны отбора"
          />
        </label>
      </div>
      <button
        className="button"
        disabled={!stockId || !Number(quantity) || loading || op.busy || !!op.pending}
        onClick={inspect}
      >
        {loading ? 'Подбираем…' : 'Подобрать доступные адреса'}
      </button>
      {preview && preview.stock_id === stockId && Number(preview.quantity) === Number(quantity) && (
        <div className="form-grid">
          <label>
            Назначение
            <select
              aria-label="Адрес назначения перемещения"
              value={destination}
              onChange={(e) => setDestination(e.target.value)}
            >
              <option value="">Выберите проверенный адрес…</option>
              {preview.destinations.map((l: Row) => (
                <option key={l.id} value={l.id}>
                  {l.code} · {l.zone}
                </option>
              ))}
            </select>
            <small>
              Учтены владелец, температура, вместимость и доступ. При выполнении они проверяются
              повторно.
            </small>
          </label>
          <button
            className="button primary"
            disabled={
              !destination || reason.trim().length < 3 || op.busy || !!op.pending || loading
            }
            onClick={async () => {
              const result = await op
                .run('storage.plan', {
                  kind: mode,
                  stock_id: stockId,
                  stock_version: preview.stock_version,
                  quantity,
                  destination_id: destination,
                  reason,
                })
                .catch(() => null);
              if (result) {
                setLastTask(result);
                setPreview(null);
                setStock('');
              }
            }}
          >
            Создать задание <ArrowRight size={17} />
          </button>
          {!preview.destinations.length && (
            <p>Подходящих ячеек нет. Проверьте свободную вместимость, условия и блокировки.</p>
          )}
        </div>
      )}
      {plans.length > 0 && (
        <details>
          <summary>Задания размещения и пополнения · {plans.length}</summary>
          {plans
            .sort((a: Row, b: Row) => b.created.localeCompare(a.created))
            .slice(0, 30)
            .map((d: Row) => (
              <div className="operation-result" key={d.id}>
                <b>{d.number}</b>
                <span>
                  {status[d.status] || d.status} · {d.body.reason}
                </span>
                {d.status === 'planned' && (
                  <button
                    className="button"
                    disabled={op.busy || !!op.pending}
                    onClick={() => {
                      setEditPlan(editPlan === d.id ? '' : d.id);
                      setNewDestination('');
                      setEditReason('');
                      setSecured(false);
                    }}
                  >
                    Изменить назначение
                  </button>
                )}
                {editPlan === d.id && d.status === 'planned' && (
                  <form
                    className="form-grid"
                    onSubmit={async (e) => {
                      e.preventDefault();
                      const task = data.tasks.find(
                        (t: Row) =>
                          t.document_id === d.id && !['completed', 'canceled'].includes(t.status),
                      );
                      if (!task) {
                        op.setError('Обновите данные задания');
                        return;
                      }
                      const result = await op
                        .run('storage.retarget', {
                          id: d.id,
                          task_version: task.version,
                          destination_id: newDestination,
                          reason: editReason,
                          physical_goods_secured: secured,
                        })
                        .catch(() => null);
                      if (result) setEditPlan('');
                    }}
                  >
                    <label>
                      Новый адрес
                      <select
                        aria-label="Новое назначение задания"
                        value={newDestination}
                        onChange={(e) => setNewDestination(e.target.value)}
                        required
                      >
                        <option value="">Выберите ячейку…</option>
                        {data.locations
                          .filter(
                            (l: Row) =>
                              l.warehouse_id === d.warehouse_id &&
                              l.kind === 'storage' &&
                              !l.blocked,
                          )
                          .map((l: Row) => (
                            <option key={l.id} value={l.id}>
                              {l.code} · {l.zone}
                            </option>
                          ))}
                      </select>
                    </label>
                    <label>
                      Основание исправления
                      <input
                        value={editReason}
                        minLength={3}
                        required
                        onChange={(e) => setEditReason(e.target.value)}
                      />
                    </label>
                    <label>
                      <input
                        type="checkbox"
                        checked={secured}
                        onChange={(e) => setSecured(e.target.checked)}
                      />
                      Товар под моим контролем (обязательно после начала сканирования)
                    </label>
                    <button className="button primary" disabled={op.busy || !!op.pending}>
                      Сохранить новое назначение
                    </button>
                  </form>
                )}
                {d.status === 'planned' && (
                  <button
                    className="button"
                    disabled={op.busy || !!op.pending}
                    onClick={() => {
                      const reason = window.prompt('Основание отмены до начала физической работы:');
                      if (reason)
                        op.run('storage.cancel', { id: d.id, version: d.version, reason }).catch(
                          () => {},
                        );
                    }}
                  >
                    Отменить до сканирования
                  </button>
                )}
              </div>
            ))}
        </details>
      )}
    </section>
  );
}
