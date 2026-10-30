import { useEffect, useState } from 'react';
import { Row, num, date } from '../../shared/lib/model';
import LaborNormEditor from './LaborNormEditor';
type Props = {
  data: Row;
  request: (path: string, body?: Row) => Promise<any>;
  people?: Row[];
  shifts?: Row[];
  personal?: boolean;
};
const localDate = (offset = 0) => {
  const d = new Date(Date.now() + offset);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
};
export default function StaffPerformance({
  data,
  request,
  people = [],
  shifts = [],
  personal = false,
}: Props) {
  const [view, setView] = useState<Row | null>(null),
    [error, setError] = useState(''),
    [since, setSince] = useState(localDate(-6 * 86400000)),
    [until, setUntil] = useState(localDate()),
    [employee, setEmployee] = useState(''),
    [owner, setOwner] = useState(''),
    [warehouse, setWarehouse] = useState(''),
    [zone, setZone] = useState(''),
    [operation, setOperation] = useState(''),
    [shift, setShift] = useState('');
  const query = new URLSearchParams();
  if (since) query.set('since', new Date(since + 'T00:00:00').toISOString());
  if (until) {
    const end = new Date(until + 'T00:00:00');
    end.setDate(end.getDate() + 1);
    query.set('until', end.toISOString());
  }
  for (const [key, value] of [
    ['user_id', personal ? data.user.id : employee],
    ['owner_id', owner],
    ['warehouse_id', warehouse],
    ['zone', zone],
    ['operation', operation],
    ['shift_id', shift],
  ])
    if (value) query.set(key, value);
  const url = 'performance?' + query;
  useEffect(() => {
    let alive = true;
    setView(null);
    setError('');
    request(url)
      .then((value) => {
        if (alive) setView(value);
      })
      .catch((e) => {
        if (alive) setError(e.message);
      });
    return () => {
      alive = false;
    };
  }, [url, data.user.id, data.permissions.join('|'), data.device.server_time]);
  const zones = [
      ...new Set<string>(
        data.locations
          .filter((x: Row) => !warehouse || x.warehouse_id === warehouse)
          .map((x: Row) => x.zone),
      ),
    ],
    operations: Row = {
      inbound: 'Приёмка',
      picking: 'Комплектация',
      putaway: 'Размещение и перемещение',
      packing: 'Упаковка',
      shipping: 'Отгрузка',
      quality: 'Контроль качества',
      returns: 'Возвраты',
      inventory: 'Пересчёт адресов',
      unit_inventory: 'Пересчёт тары',
    };
  return (
    <div className="work-form">
      <section className="card work-form">
        <h3>{personal ? 'Мои показатели' : 'Фактические показатели команды'}</h3>
        <p>
          Подтверждённые сканы показаны отдельно от законченных результатов. Переделки и исправления
          не прибавляются к первому проходу. Товары с разными единицами не суммируются в одно
          количество.
        </p>
        <details className="labor-filters" open={!personal}>
          <summary>Период, смена и участок</summary>
          <div className="work-field-row">
            <label>
              С даты
              <input
                aria-label="Начало периода показателей"
                type="date"
                value={since}
                onChange={(e) => setSince(e.target.value)}
              />
            </label>
            <label>
              По дату
              <input
                aria-label="Конец периода показателей"
                type="date"
                value={until}
                onChange={(e) => setUntil(e.target.value)}
              />
            </label>
            {!personal && (
              <label>
                Сотрудник
                <select
                  aria-label="Сотрудник показателей"
                  value={employee}
                  onChange={(e) => setEmployee(e.target.value)}
                >
                  <option value="">Вся разрешённая команда</option>
                  {people.map((x) => (
                    <option key={x.id} value={x.id}>
                      {x.name}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <label>
              Смена
              <select
                aria-label="Смена показателей"
                value={shift}
                onChange={(e) => setShift(e.target.value)}
              >
                <option value="">Все смены</option>
                {shifts.map((x) => (
                  <option key={x.id} value={x.id}>
                    {x.name}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <div className="work-field-row">
            <label>
              Клиент
              <select
                aria-label="Клиент показателей"
                value={owner}
                onChange={(e) => setOwner(e.target.value)}
              >
                <option value="">Все разрешённые клиенты</option>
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
                aria-label="Склад показателей"
                value={warehouse}
                onChange={(e) => {
                  setWarehouse(e.target.value);
                  setZone('');
                }}
              >
                <option value="">Все разрешённые склады</option>
                {data.warehouses.map((x: Row) => (
                  <option key={x.id} value={x.id}>
                    {x.name}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Зона
              <select
                aria-label="Зона показателей"
                value={zone}
                onChange={(e) => setZone(e.target.value)}
              >
                <option value="">Все зоны</option>
                {zones.map((x) => (
                  <option key={x}>{x}</option>
                ))}
              </select>
            </label>
            <label>
              Операция
              <select
                aria-label="Операция показателей"
                value={operation}
                onChange={(e) => setOperation(e.target.value)}
              >
                <option value="">Все операции</option>
                {Object.entries(operations).map(([key, label]) => (
                  <option key={key} value={key}>
                    {String(label)}
                  </option>
                ))}
              </select>
            </label>
          </div>
        </details>
        {error && (
          <div className="error" role="alert">
            {error}
          </div>
        )}
        {!view && !error && <p>Собираем подтверждённые результаты…</p>}
        {view && (
          <>
            <div className="work-metrics">
              <span>
                <b>{num(Number(view.norm_seconds) / 60)} мин</b>Нормативная трудоёмкость первого
                прохода
              </span>
              <span>
                <b>
                  {view.norm_covered_outputs} /{' '}
                  {view.norm_covered_outputs + view.norm_uncovered_outputs}
                </b>
                Результатов с назначенным нормативом
              </span>
              <span>
                <b>
                  {view.actual_time
                    ? num(view.actual_time.working / 60) + ' мин'
                    : 'Не распределено'}
                </b>
                Фактически отмеченное рабочее время
              </span>
            </div>
            {view.actual_time && (
              <small>
                Перерывы: {num(view.actual_time.pause / 60)} мин · ожидание:{' '}
                {num(view.actual_time.waiting / 60)} мин. Они исключены из рабочего времени.
              </small>
            )}
            <small>{view.time_basis}</small>
            <p className="muted">
              Наблюдение операций началось:{' '}
              {view.capture_started
                ? date(view.capture_started)
                : 'после первой новой подтверждённой операции'}
              . Исторические операции не достраиваются предположением.
            </p>
            {view.period_has_uncaptured_history && (
              <div className="work-attention">
                Часть выбранного периода предшествует началу учёта операций. Это ограничивает
                сравнение с рабочим временем за весь период.
              </div>
            )}
            {view.truncated && (
              <div className="work-attention">
                Показаны первые 10000 наблюдений. Итоги неполные: сократите период или уточните
                сотрудника и участок.
              </div>
            )}
            <div className="table-wrap labor-table">
              <table>
                <thead>
                  <tr>
                    <th>Сотрудник / смена</th>
                    <th>Участок</th>
                    <th>Операция / результат</th>
                    <th>Первый проход</th>
                    <th>Переделка</th>
                    <th>Исправлено / черновик</th>
                    <th>Норматив, мин</th>
                  </tr>
                </thead>
                <tbody>
                  {view.items.map((x: Row, i: number) => (
                    <tr key={i}>
                      <td>
                        <b>{x.user_name}</b>
                        <small>
                          {shifts.find((s) => s.id === x.shift_id)?.name || 'Без плановой смены'}
                        </small>
                      </td>
                      <td>
                        {data.owners.find((o: Row) => o.id === x.owner_id)?.name || '—'}
                        <small>
                          {data.warehouses.find((w: Row) => w.id === x.warehouse_id)?.name || '—'} ·{' '}
                          {x.zone || 'Зона не определена'}
                        </small>
                      </td>
                      <td>
                        {view.operations[x.operation]}
                        <small>
                          {view.metrics[x.metric]} · {x.unit}
                        </small>
                      </td>
                      <td>{num(x.confirmed_quantity)}</td>
                      <td>{num(x.rework_quantity)}</td>
                      <td>{num(x.other_quantity)}</td>
                      <td>{num(Number(x.norm_seconds) / 60)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="labor-mobile">
              {view.items.map((x: Row, i: number) => (
                <article className="work-job" key={i}>
                  <b>{x.user_name}</b>
                  <small>
                    {view.operations[x.operation]} · {view.metrics[x.metric]}
                  </small>
                  <p>
                    {data.owners.find((o: Row) => o.id === x.owner_id)?.name || '—'} ·{' '}
                    {x.zone || 'Зона не определена'}
                  </p>
                  <div className="work-metrics">
                    <span>
                      <b>
                        {num(x.confirmed_quantity)} {x.unit}
                      </b>
                      Первый проход
                    </span>
                    <span>
                      <b>
                        {num(x.rework_quantity)} {x.unit}
                      </b>
                      Переделка
                    </span>
                    <span>
                      <b>
                        {num(x.other_quantity)} {x.unit}
                      </b>
                      Исправлено / черновик
                    </span>
                    <span>
                      <b>{num(Number(x.norm_seconds) / 60)} мин</b>Норматив
                    </span>
                  </div>
                </article>
              ))}
            </div>
            {!view.items.length && <p>За выбранный период подтверждённых наблюдений нет.</p>}
            <details>
              <summary>
                Источники и версии нормативов · первые{' '}
                {Math.min(view.facts.length, view.facts_details_limit)}
              </summary>
              {view.facts.map((x: Row) => (
                <div className="work-device" key={x.id}>
                  <b>
                    {view.operations[x.operation]} · {view.metrics[x.metric]} · {num(x.quantity)}{' '}
                    {x.unit}
                  </b>
                  <small>
                    {date(x.created)} ·{' '}
                    {
                      (
                        {
                          confirmed: 'Подтверждено',
                          rework: 'Переделка',
                          corrected: 'Исправлено',
                          canceled: 'Отменено',
                          provisional: 'Черновик',
                        } as Row
                      )[x.status]
                    }
                  </small>
                  <small>
                    {x.snapshot.norm?.code
                      ? 'Норматив ' +
                        x.snapshot.norm.code +
                        ' · версия ' +
                        x.snapshot.norm.revision +
                        ' · ' +
                        x.snapshot.norm.seconds_per_unit +
                        ' с/ед.'
                      : 'Норматив не назначен'}{' '}
                    · событие {x.event_id}
                  </small>
                </div>
              ))}
            </details>
          </>
        )}
      </section>
      {!personal &&
        (data.permissions.includes('staff.read') ||
          data.permissions.includes('labor.norm.manage')) && (
          <LaborNormEditor data={data} request={request} />
        )}
    </div>
  );
}
