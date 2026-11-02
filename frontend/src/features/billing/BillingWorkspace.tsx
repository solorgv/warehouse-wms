import { useEffect, useState, useRef } from 'react';
import { Row, money, num } from '../../shared/lib/model';
import BillingContracts from './BillingContracts';

export default function BillingWorkspace({
  data,
  owner,
  warehouse,
  search,
  request,
  open,
}: {
  data: Row;
  owner: string;
  warehouse: string;
  search: string;
  request: (path: string, body?: Row) => Promise<any>;
  open: (kind: string, initial?: Row) => void;
}) {
  const [period, setPeriod] = useState(new Date().toISOString().slice(0, 7)),
    [record, setRecord] = useState<Row | null>(null),
    [error, setError] = useState('');
  const can = (p: string) => data.permissions.includes(p);
  const lastScope = useRef('');
  useEffect(() => {
    let live = true;
    const currentScope = [data.user.id, owner, warehouse, period].join('|');
    if (lastScope.current !== currentScope) {
      setRecord(null);
      lastScope.current = currentScope;
    }
    request(
      'billing/statement?' +
        new URLSearchParams({ period, owner_id: owner, warehouse_id: warehouse }),
    )
      .then((r) => {
        if (live) {
          setRecord(r);
          setError('');
        }
      })
      .catch((e) => {
        if (live) {
          setRecord(null);
          setError(e.message);
        }
      });
    return () => {
      live = false;
    };
  }, [period, owner, warehouse, data.device.server_time]);
  const tariffs = data.tariffs.filter(
    (t: Row) =>
      (!owner || !t.owner_id || t.owner_id === owner) &&
      (!search ||
        (t.name + ' ' + t.service).toLocaleLowerCase().includes(search.toLocaleLowerCase())),
  );
  const ownerName = (id: string) =>
    data.owners.find((o: Row) => o.id === id)?.name || 'Все клиенты';
  const names: Record<string, string> = {
    receipt: 'Приёмка',
    pick: 'Отбор',
    pack: 'Упаковка',
    ship: 'Передача перевозчику',
    return: 'Возврат',
    service: 'Дополнительная услуга',
    adjustment: 'Корректировка',
  };
  const label = (code: string) =>
    names[code] || data.tariffs.find((t: Row) => t.service === code)?.name || code;
  const charges = (record?.charges || []).filter(
    (c: Row) =>
      !search ||
      [label(c.service), c.source_number, c.note, c.period, ownerName(c.owner_id)]
        .join(' ')
        .toLocaleLowerCase()
        .includes(search.toLocaleLowerCase()),
  );
  return (
    <div className="operation-workspace">
      <section className="card">
        <div className="toolbar">
          <div>
            <h3>Начисления склада и сверка</h3>
            <p>
              Выберите месяц. Ставка фиксируется в начислении при выполнении услуги; изменение
              тарифа не пересчитывает прошлые операции.
            </p>
          </div>
          <label>
            Расчётный период
            <input
              aria-label="Расчётный период"
              type="month"
              value={period}
              onChange={(e) => setPeriod(e.target.value)}
              onInput={(e) => setPeriod(e.currentTarget.value)}
            />
          </label>
        </div>
        {error && (
          <div className="error" role="alert">
            {error}
          </div>
        )}
        <div className="metrics three">
          {[
            ['Начислено', record?.total],
            ['Открыто для сверки', record?.open],
            ['Закрыто', record?.closed],
          ].map(([label, amount]) => (
            <div className="metric" key={label}>
              <span>{label}</span>
              <strong>{record ? money(amount) : '…'}</strong>
            </div>
          ))}
        </div>
        <div className="action-row">
          {can('billing.close') && (
            <button
              className="button"
              onClick={() =>
                open('billing_close', { period, owner_id: owner, warehouse_id: warehouse })
              }
            >
              Сверить и закрыть период
            </button>
          )}
          {can('billing.write') && (
            <>
              <button
                className="button"
                onClick={() =>
                  open('adjustment', { period, owner_id: owner, warehouse_id: warehouse })
                }
              >
                Оформить корректировку
              </button>
            </>
          )}
        </div>
        <p className="muted">
          После закрытия новые начисления и корректировки попадут в следующий открытый период.
          Закрытая история сохраняется. Основания корректировок фиксируются в журнале.
        </p>
      </section>
      {record && (
        <>
          <section className="card">
            <h3>Сводка по услугам</h3>
            {record.groups.length ? (
              record.groups.map((g: Row) => (
                <div className="operation-result" key={g.service}>
                  <b>{label(g.service)}</b>
                  <span>
                    {num(g.quantity)} · операций: {g.count}
                  </span>
                  <strong>{money(g.amount)}</strong>
                </div>
              ))
            ) : (
              <p>В этом месяце начислений нет.</p>
            )}
          </section>
          <section className="card">
            <h3>
              Расшифровка начислений · {charges.length} из {record.charges.length}
            </h3>
            {charges.map((c: Row) => (
              <div className="operation-result" key={c.id}>
                <span>
                  <b>{label(c.service)}</b>
                  {c.source_number && <small>Документ: {c.source_number}</small>}
                  {c.pricing && (
                    <small>
                      {c.pricing.name} · версия {c.pricing.version} · от {c.pricing.threshold}
                    </small>
                  )}
                  {c.note && (
                    <small>
                      {c.note}
                      {c.reference_period ? ' · исходный период ' + c.reference_period : ''}
                    </small>
                  )}
                  <small>
                    {ownerName(c.owner_id)} · {c.status === 'closed' ? 'Закрыто' : 'Открыто'}
                  </small>
                </span>
                <span>
                  {num(c.quantity)} × {money(c.rate)}
                </span>
                <strong>{money(c.amount)}</strong>
              </div>
            ))}
          </section>
        </>
      )}
      {record && (
        <BillingContracts
          data={data}
          contracts={record.contracts || []}
          request={request}
          onChanged={async () => {
            const r = await request(
              'billing/statement?' +
                new URLSearchParams({ period, owner_id: owner, warehouse_id: warehouse }),
            );
            setRecord(r);
          }}
        />
      )}
      <section className="card">
        <h3>Тарифы · {tariffs.length}</h3>
        {tariffs.map((t: Row) => (
          <div className="operation-result" key={t.id}>
            <span>
              <b>{t.name}</b>
              <small>
                {t.service} · {t.owner_id ? ownerName(t.owner_id) : 'Общий тариф'} ·{' '}
                {t.active ? 'Действует' : 'Отключён'}
              </small>
            </span>
            <strong>
              {money(t.rate)} / {t.unit}
            </strong>
            {can('billing.write') && (
              <button className="button" onClick={() => open('tariff', t)}>
                Изменить
              </button>
            )}
          </div>
        ))}
      </section>
    </div>
  );
}
