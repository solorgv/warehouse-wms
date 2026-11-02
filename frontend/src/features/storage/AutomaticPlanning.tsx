import { useEffect, useState } from 'react';
import { Row, num } from '../../shared/lib/model';
import { useOperationCommand } from '../../shared/hooks/useOperationCommand';

export default function AutomaticPlanning({
  data,
  owner,
  warehouse,
  request,
  onChanged,
}: {
  data: Row;
  owner: string;
  warehouse: string;
  request: (p: string, b?: Row) => Promise<any>;
  onChanged: () => Promise<void>;
}) {
  const [rules, setRules] = useState<Row[]>([]),
    [form, setForm] = useState<Row | null>(null),
    [preview, setPreview] = useState<Row | null>(null),
    [error, setError] = useState('');
  const op = useOperationCommand(data.user.id, 'automatic-planning', request, onChanged);
  useEffect(() => {
    let live = true;
    request('storage/automatic')
      .then((r) => {
        if (live) setRules(r.rules);
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [data.device.server_time]);
  useEffect(() => {
    setPreview(null);
    setForm(null);
  }, [owner, warehouse]);
  const locs = data.locations.filter((l: Row) => l.warehouse_id === warehouse),
    zones = [...new Set(locs.map((l: Row) => l.zone))] as string[];
  const change = (k: string, v: any) => setForm((x: Row | null) => ({ ...x, [k]: v }));
  const location = (id: string) => data.locations.find((x: Row) => x.id === id)?.code || id;
  return (
    <section className="card operation-workspace">
      <h3>Автоматическое планирование</h3>
      <p>
        Размещение из зоны приёмки или пополнение адреса до максимума при достижении минимума.
        Система создаёт задания и удерживает вместимость; товар перемещается после сканирования
        сотрудником.
      </p>
      {error || op.error ? <div className="error">{error || op.error}</div> : null}
      {op.message && <div className="notice">{op.message}</div>}
      {op.pending && (
        <button className="button" disabled={op.busy} onClick={() => op.retry().catch(() => {})}>
          Получить сохранённый результат
        </button>
      )}
      {!owner || !warehouse ? (
        <p className="notice">Выберите клиента и склад сверху, чтобы настроить правило.</p>
      ) : (
        <button
          className="button"
          onClick={() => {
            setPreview(null);
            setForm({
              name: '',
              mode: 'putaway',
              source_zone: '',
              target_zone: '',
              target_id: '',
              product_id: '',
              minimum: '0',
              maximum: '10',
              active: true,
              automatic: false,
            });
          }}
        >
          Новое правило
        </button>
      )}
      {form && (
        <form
          className="work-form"
          onSubmit={async (e) => {
            e.preventDefault();
            try {
              await op.run('storage.rule.save', {
                ...form,
                owner_id: owner,
                warehouse_id: warehouse,
              });
              setForm(null);
              const r = await request('storage/automatic');
              setRules(r.rules);
            } catch {}
          }}
        >
          <label>
            Название
            <input
              required
              maxLength={120}
              value={form.name}
              onChange={(e) => change('name', e.target.value)}
            />
          </label>
          <label>
            Операция
            <select value={form.mode} onChange={(e) => change('mode', e.target.value)}>
              <option value="putaway">Размещение</option>
              <option value="replenishment">Пополнение минимум / максимум</option>
            </select>
          </label>
          <label>
            Откуда: зона
            <select
              required
              value={form.source_zone}
              onChange={(e) => change('source_zone', e.target.value)}
            >
              <option value="">Выберите…</option>
              {zones.map((z) => (
                <option key={z}>{z}</option>
              ))}
            </select>
          </label>
          <label>
            Товар
            <select
              required={form.mode === 'replenishment'}
              value={form.product_id}
              onChange={(e) => change('product_id', e.target.value)}
            >
              <option value="">Все товары клиента</option>
              {data.products
                .filter((p: Row) => p.owner_id === owner && p.active && p.type !== 'service')
                .map((p: Row) => (
                  <option key={p.id} value={p.id}>
                    {p.sku} · {p.name}
                  </option>
                ))}
            </select>
          </label>
          {form.mode === 'putaway' ? (
            <label>
              Куда: зона хранения
              <select
                required
                value={form.target_zone}
                onChange={(e) => change('target_zone', e.target.value)}
              >
                <option value="">Выберите…</option>
                {zones
                  .filter(
                    (z) =>
                      z !== form.source_zone &&
                      locs.some((l: Row) => l.zone === z && l.kind === 'storage'),
                  )
                  .map((z) => (
                    <option key={z}>{z}</option>
                  ))}
              </select>
            </label>
          ) : (
            <>
              <label>
                Пополняемая ячейка
                <select
                  required
                  value={form.target_id}
                  onChange={(e) => change('target_id', e.target.value)}
                >
                  <option value="">Выберите…</option>
                  {locs
                    .filter((l: Row) => l.kind === 'storage')
                    .map((l: Row) => (
                      <option key={l.id} value={l.id}>
                        {l.code}
                      </option>
                    ))}
                </select>
              </label>
              <label>
                Минимум
                <input
                  required
                  type="number"
                  min="0"
                  step="any"
                  value={form.minimum}
                  onChange={(e) => change('minimum', e.target.value)}
                />
              </label>
              <label>
                Пополнять до
                <input
                  required
                  type="number"
                  min="0.001"
                  step="any"
                  value={form.maximum}
                  onChange={(e) => change('maximum', e.target.value)}
                />
              </label>
            </>
          )}
          <label className="work-checkbox">
            <input
              type="checkbox"
              checked={form.active}
              onChange={(e) => change('active', e.target.checked)}
            />
            Правило действует
          </label>
          <label className="work-checkbox">
            <input
              type="checkbox"
              checked={form.automatic}
              onChange={(e) => change('automatic', e.target.checked)}
            />
            Автоматически создавать задания раз в минуту
          </label>
          <small>
            Не более 20 заданий за запуск. Автозапуск действует с актуальными правами автора
            правила.
          </small>
          <div>
            <button className="button primary" disabled={op.busy || !!op.pending}>
              Сохранить правило
            </button>
            <button type="button" className="button" onClick={() => setForm(null)}>
              Отмена
            </button>
          </div>
        </form>
      )}
      {rules
        .filter(
          (r) => (!owner || r.owner_id === owner) && (!warehouse || r.warehouse_id === warehouse),
        )
        .map((r) => (
          <div className="work-panel" key={r.id}>
            <b>{r.name}</b>
            <p>
              {r.mode === 'putaway' ? 'Размещение' : 'Пополнение'} · {r.source_zone} →{' '}
              {r.mode === 'putaway' ? r.target_zone : location(r.target_id)} ·{' '}
              {r.active ? (r.automatic ? 'Автоматически' : 'По запуску') : 'Отключено'}
            </p>
            {r.last_run && (
              <small>
                Последний запуск: {new Date(r.last_run).toLocaleString('ru')} · заданий:{' '}
                {r.last_created}
              </small>
            )}
            <div>
              <button
                className="button"
                disabled={op.busy || !owner || !warehouse}
                onClick={() => {
                  setPreview(null);
                  setForm({ ...r });
                }}
              >
                Изменить
              </button>
              <button
                className="button"
                disabled={op.busy || !r.active}
                onClick={async () => {
                  try {
                    setError('');
                    const p = await request('storage/automatic?id=' + encodeURIComponent(r.id));
                    setPreview({ ...p, rule: r });
                  } catch (e) {
                    setError((e as Error).message);
                  }
                }}
              >
                Рассчитать задания
              </button>
            </div>
          </div>
        ))}
      {preview && (
        <div className="work-panel">
          <h4>Расчёт: {preview.rule.name}</h4>
          <p>
            Будет заданий: {preview.items.length}. При создании сервер заново проверит остатки и
            вместимость.
          </p>
          {preview.items.map((x: Row) => (
            <p key={x.task_id}>
              {x.product_name}: {num(x.quantity)} {x.unit} · {location(x.source_id)} →{' '}
              {location(x.destination_id)}
            </p>
          ))}
          {preview.issues.map((x: Row, i: number) => (
            <p key={i} className="notice">
              {x.message}
            </p>
          ))}
          {!preview.items.length && <p>Потребности или подходящего свободного остатка нет.</p>}
          <button
            className="button primary"
            disabled={op.busy || !!op.pending || !preview.items.length}
            onClick={async () => {
              try {
                const r = await op.run('storage.auto.run', {
                  id: preview.rule.id,
                  version: preview.rule_version,
                });
                if (r) {
                  setPreview(null);
                  op.setMessage('Создано заданий: ' + r.items.length);
                }
              } catch {}
            }}
          >
            Создать рассчитанные задания
          </button>
        </div>
      )}
    </section>
  );
}
