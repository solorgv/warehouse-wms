import { useEffect, useState } from 'react';
import { Row, num } from '../../shared/lib/model';
import { useOperationCommand } from '../../shared/hooks/useOperationCommand';
type Props = {
  data: Row;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged?: () => void | Promise<void>;
};
export default function LaborNormEditor({ data, request, onChanged }: Props) {
  const [view, setView] = useState<Row | null>(null),
    [form, setForm] = useState<Row | null>(null),
    [selected, setSelected] = useState<Row | null>(null);
  async function load() {
    setView(await request('labor-norms'));
  }
  const op = useOperationCommand(data.user.id, 'labor-norms', request, async () => {
    await load();
    await onChanged?.();
  });
  useEffect(() => {
    load().catch((e) => op.setError(e.message));
  }, [data.user.id]);
  function create() {
    setSelected(null);
    setForm({
      code: '',
      name: '',
      owner_id: data.user.owners[0] || '',
      warehouse_id: data.user.warehouses[0] || '',
      operation: 'inbound',
      metric: 'quantity',
      unit: 'шт',
      seconds: '',
      priority: 0,
      active: true,
      factors: {},
      reason: '',
    });
  }
  function edit(row: Row) {
    setSelected(row);
    setForm({ ...row.snapshot, id: row.id, version: row.version, reason: '' });
  }
  const fixed: Row = { parcels: 'короб', acts: 'акт', rounds: 'раунд' };
  return (
    <section className="card work-form">
      <div className="work-section-title">
        <div>
          <h3>Версии нормативов трудоёмкости</h3>
          <small>
            Норматив сохраняется в момент операции. Новая версия не пересчитывает прошлые
            результаты.
          </small>
        </div>
        {view?.can_manage && (
          <button className="button primary" onClick={create}>
            Добавить норматив
          </button>
        )}
      </div>
      {op.error && <div className="error">{op.error}</div>}
      {op.pending && !op.busy && (
        <button className="button" onClick={() => op.retry().catch(() => {})}>
          Подтвердить сохранённую публикацию
        </button>
      )}
      <div className="work-job-grid">
        {view?.items.map((row: Row) => (
          <article className="work-job" key={row.id}>
            <span className={'work-status ' + (row.active ? 'green' : 'amber')}>
              {row.active ? 'Действует' : 'Отключён'} · версия {row.current_revision}
            </span>
            <h4>{row.name}</h4>
            <p>
              {view.operations[row.operation]} · {view.metrics[row.metric]}
            </p>
            <b>
              {num(row.snapshot.seconds)} с / {row.unit}
            </b>
            <small>
              {data.owners.find((x: Row) => x.id === row.owner_id)?.name || 'Все клиенты'} ·{' '}
              {data.warehouses.find((x: Row) => x.id === row.warehouse_id)?.name || 'Все склады'}
            </small>
            {view.can_manage && (
              <button className="button" onClick={() => edit(row)}>
                Выпустить новую версию
              </button>
            )}
          </article>
        ))}
      </div>
      {!view?.items.length && (
        <p>
          Нормативы пока не опубликованы. До настройки подтверждённые операции показываются без
          расчётной трудоёмкости.
        </p>
      )}
      {form && (
        <form
          className="work-form policy-line"
          onSubmit={async (e) => {
            e.preventDefault();
            try {
              const result = await op.run('staff.norm.publish', form);
              if (result) setForm(null);
            } catch {}
          }}
        >
          <h4>{selected ? 'Новая версия норматива' : 'Новый норматив'}</h4>
          <div className="work-field-row">
            <label>
              Код норматива
              <input
                disabled={!!selected}
                required
                pattern="[A-Za-z0-9_-]{2,80}"
                value={form.code}
                onChange={(e) => setForm({ ...form, code: e.target.value })}
              />
            </label>
            <label>
              Название норматива
              <input
                required
                minLength={2}
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
              />
            </label>
          </div>
          <div className="work-field-row">
            <label>
              Клиент
              <select
                aria-label="Клиент норматива"
                disabled={!!selected}
                value={form.owner_id || ''}
                onChange={(e) => setForm({ ...form, owner_id: e.target.value })}
              >
                {!data.user.owners.length && <option value="">Все клиенты</option>}
                {data.owners.map((x: Row) => (
                  <option key={x.id} value={x.id}>
                    {x.name}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Склад
              <select
                aria-label="Склад норматива"
                disabled={!!selected}
                value={form.warehouse_id || ''}
                onChange={(e) => setForm({ ...form, warehouse_id: e.target.value })}
              >
                {!data.user.warehouses.length && <option value="">Все склады</option>}
                {data.warehouses.map((x: Row) => (
                  <option key={x.id} value={x.id}>
                    {x.name}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <div className="work-field-row">
            <label>
              Операция
              <select
                aria-label="Операция норматива"
                disabled={!!selected}
                value={form.operation}
                onChange={(e) => setForm({ ...form, operation: e.target.value })}
              >
                {Object.entries(view?.operations || {}).map(([key, label]) => (
                  <option key={key} value={key}>
                    {String(label)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Законченный результат
              <select
                aria-label="Результат норматива"
                disabled={!!selected}
                value={form.metric}
                onChange={(e) =>
                  setForm({ ...form, metric: e.target.value, unit: fixed[e.target.value] || 'шт' })
                }
              >
                {Object.entries(view?.metrics || {}).map(([key, label]) => (
                  <option key={key} value={key}>
                    {String(label)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Единица
              <input
                required
                disabled={!!selected || !!fixed[form.metric]}
                value={form.unit}
                onChange={(e) => setForm({ ...form, unit: e.target.value })}
              />
            </label>
            <label>
              Секунд на единицу
              <input
                type="number"
                required
                min="0.000001"
                max={86400}
                step="any"
                value={form.seconds}
                onChange={(e) => setForm({ ...form, seconds: e.target.value })}
              />
            </label>
            <label>
              Приоритет
              <input
                type="number"
                min={-100}
                max={100}
                step={1}
                value={form.priority}
                onChange={(e) => setForm({ ...form, priority: Number(e.target.value) })}
              />
            </label>
          </div>
          <details>
            <summary>Коэффициенты сложности по подтверждённым признакам</summary>
            <div className="work-field-row">
              {Object.entries(view?.factors || {}).map(([key, label]) => (
                <label key={key}>
                  {String(label)}
                  <input
                    type="number"
                    min="0.1"
                    max={100}
                    step="any"
                    value={form.factors[key] || ''}
                    onChange={(e) => {
                      const factors = { ...form.factors };
                      if (e.target.value) factors[key] = e.target.value;
                      else delete factors[key];
                      setForm({ ...form, factors });
                    }}
                  />
                </label>
              ))}
            </div>
            <small>
              Коэффициенты применяются к подтверждённым признакам товара или операции. Пустое поле
              не меняет трудоёмкость.
            </small>
          </details>
          <label className="work-checkbox">
            <input
              type="checkbox"
              checked={form.active}
              onChange={(e) => setForm({ ...form, active: e.target.checked })}
            />
            Норматив действует для следующих операций
          </label>
          <label>
            Основание публикации
            <input
              required
              minLength={3}
              value={form.reason}
              onChange={(e) => setForm({ ...form, reason: e.target.value })}
            />
          </label>
          <div className="action-row">
            <button className="button primary" disabled={op.busy || !!op.pending}>
              Опубликовать норматив
            </button>
            <button type="button" className="button" onClick={() => setForm(null)}>
              Закрыть редактор
            </button>
          </div>
          <small>
            Это расчётная трудоёмкость, не автоматический хронометраж и не расчёт оплаты труда.
          </small>
        </form>
      )}
    </section>
  );
}
