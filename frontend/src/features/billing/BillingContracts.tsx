import { useState } from 'react';
import { Row, money } from '../../shared/lib/model';
import { useOperationCommand } from '../../shared/hooks/useOperationCommand';

export default function BillingContracts({
  data,
  contracts,
  onChanged,
  request,
}: {
  data: Row;
  contracts: Row[];
  onChanged: () => void | Promise<void>;
  request: (p: string, b?: Row) => Promise<any>;
}) {
  const [form, setForm] = useState<Row | null>(null),
    [text, setText] = useState('0;0');
  const op = useOperationCommand(data.user.id, 'billing-contracts', request, onChanged);
  const canWrite = data.permissions.includes('billing.write');
  const edit = (r?: Row) => {
    setForm(
      r
        ? { ...r }
        : {
            name: '',
            tariff_id: data.tariffs[0]?.id || '',
            warehouse_id: '',
            start: new Date().toISOString().slice(0, 10),
            end: '',
            active: true,
          },
    );
    setText(r ? r.bands.map((b: Row) => b.from + ';' + b.rate).join('\n') : '0;0');
  };
  const change = (k: string, v: any) => setForm((r: Row | null) => ({ ...r, [k]: v }));
  return (
    <section className="card work-form">
      <h3>Условия тарифа по датам и объёму операции</h3>
      <p>
        Ступень выбирается по количеству в одной выполненной операции. Ставка применяется ко всему
        её количеству. Условия конкретного склада приоритетнее общих. Прошлые начисления
        сохраняются.
      </p>
      {contracts.map((r) => (
        <div key={r.id} className="operation-result">
          <span>
            <b>{r.name}</b>
            <small>
              {data.tariffs.find((t: Row) => t.id === r.tariff_id)?.name} · {r.start} —{' '}
              {r.end || 'без окончания'} · {r.active ? 'Действуют' : 'Отключены'}
              {' · '}
              {data.warehouses.find((w: Row) => w.id === r.warehouse_id)?.name || 'Все склады'}
            </small>
            {r.bands.map((b: Row) => (
              <small key={b.from}>
                От {b.from}: {money(b.rate)} за единицу
              </small>
            ))}
          </span>
          {canWrite && (
            <button className="button" onClick={() => edit(r)}>
              Изменить условия
            </button>
          )}
        </div>
      ))}
      {canWrite && (
        <button className="button" onClick={() => edit()}>
          Новые условия тарифа
        </button>
      )}
      {op.error && <div className="error">{op.error}</div>}
      {op.message && <p className="notice">{op.message}</p>}
      {op.pending && (
        <button className="button" disabled={op.busy} onClick={() => op.retry().catch(() => {})}>
          Получить результат сохранения условий
        </button>
      )}
      {form && (
        <form
          className="work-form"
          onSubmit={async (e) => {
            e.preventDefault();
            const bands = text
              .split('\n')
              .filter((x) => x.trim())
              .map((x) => {
                const [from, rate] = x.split(';');
                return { from: from?.trim(), rate: rate?.trim()?.replace(',', '.') };
              });
            try {
              await op.run('billing.contract.save', { ...form, bands });
              setForm(null);
            } catch {}
          }}
        >
          <label>
            Название
            <input required value={form.name} onChange={(e) => change('name', e.target.value)} />
          </label>
          <label>
            Тариф
            <select
              required
              disabled={!!form.id}
              value={form.tariff_id}
              onChange={(e) => change('tariff_id', e.target.value)}
            >
              {data.tariffs.map((t: Row) => (
                <option key={t.id} value={t.id}>
                  {t.name} · {data.owners.find((o: Row) => o.id === t.owner_id)?.name || 'Общий'}
                </option>
              ))}
            </select>
          </label>
          <label>
            Склад
            <select
              value={form.warehouse_id}
              onChange={(e) => change('warehouse_id', e.target.value)}
            >
              <option value="">Все склады</option>
              {data.warehouses.map((w: Row) => (
                <option key={w.id} value={w.id}>
                  {w.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            Начало
            <input
              required
              type="date"
              value={form.start}
              onChange={(e) => change('start', e.target.value)}
              onInput={(e) => change('start', e.currentTarget.value)}
            />
          </label>
          <label>
            Окончание (необязательно)
            <input
              type="date"
              value={form.end}
              onChange={(e) => change('end', e.target.value)}
              onInput={(e) => change('end', e.currentTarget.value)}
            />
          </label>
          <label>
            Количество от; ставка за единицу
            <textarea
              required
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder={'0;4\n100;3.5\n1000;3'}
            />
          </label>
          <small>
            Каждая ступень с новой строки. Первая — от 0. Пересекающиеся даты для одного склада
            запрещены.
          </small>
          <label className="work-checkbox">
            <input
              type="checkbox"
              checked={form.active}
              onChange={(e) => change('active', e.target.checked)}
            />
            Условия действуют
          </label>
          <div>
            <button className="button primary" disabled={op.busy || !!op.pending}>
              Сохранить условия
            </button>
            <button type="button" className="button" onClick={() => setForm(null)}>
              Отмена
            </button>
          </div>
        </form>
      )}
    </section>
  );
}
