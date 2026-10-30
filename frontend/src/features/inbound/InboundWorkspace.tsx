import { useEffect, useState } from 'react';
import {
  ArrowDownToLine,
  CalendarClock,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Factory,
  Filter,
  PauseCircle,
  Search,
  ShieldCheck,
  Truck,
  Boxes,
} from 'lucide-react';
import { Row, num, date, status } from '../../shared/lib/model';
type Props = {
  data: Row;
  owner: string;
  warehouse: string;
  search: string;
  request: (url: string, body?: Row) => Promise<any>;
  onDocument: (id: string) => void;
  onParties: () => void;
};
const stageOrder = [
  'planned',
  'scheduled',
  'arrived',
  'unloading',
  'receiving',
  'quality',
  'identification',
  'closure_review',
  'hold',
  'completed',
  'canceled',
];
export default function InboundWorkspace({
  data,
  owner,
  warehouse,
  search,
  request,
  onDocument,
  onParties,
}: Props) {
  const [record, setRecord] = useState<Row | null>(null),
    [parties, setParties] = useState<Row[]>([]),
    [filters, setFilters] = useState<Row>({
      stage: '',
      importer_id: '',
      supplier_id: '',
      priority: '',
      date_from: '',
      date_to: '',
      dataset_id: new URLSearchParams(location.search).get('dataset') || '',
    }),
    [before, setBefore] = useState(''),
    [history, setHistory] = useState<string[]>([]),
    [error, setError] = useState('');
  const query = new URLSearchParams({
    owner_id: owner,
    warehouse_id: warehouse,
    search,
    limit: '50',
    ...filters,
    before,
  });
  useEffect(() => {
    let active = true;
    const timer = setTimeout(
      () =>
        request('receipts?' + query)
          .then((r) => {
            if (active) {
              setRecord(r);
              setError('');
            }
          })
          .catch((e) => {
            if (active) setError(e.message);
          }),
      130,
    );
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [query.toString(), data.device.server_time]);
  useEffect(() => {
    let active = true;
    if (data.permissions.includes('party.read'))
      request('counterparties?owner_id=' + encodeURIComponent(owner))
        .then((r) => {
          if (active) setParties(r.items);
        })
        .catch((e) => setError(e.message));
    return () => {
      active = false;
    };
  }, [owner, data.user.id]);
  useEffect(() => {
    setBefore('');
    setHistory([]);
  }, [owner, warehouse, search]);
  function change(key: string, value: string) {
    setFilters((old) => ({ ...old, [key]: value }));
    setBefore('');
    setHistory([]);
  }
  const ownerName = (id: string) => data.owners.find((o: Row) => o.id === id)?.name || id,
    whName = (id: string) => data.warehouses.find((w: Row) => w.id === id)?.name || id;
  const count = (stage: string) => record?.stage_counts[stage] || 0;
  return (
    <div className="inbound-workspace">
      <div className="inbound-intro">
        <ArrowDownToLine size={26} />
        <div>
          <b>От плана поставки до доступного товара</b>
          <p>
            Клиент, импортёр, транспорт, приёмка, карантин и контроль качества в одном процессе.
          </p>
        </div>
        {data.permissions.includes('party.read') && (
          <button className="button" onClick={onParties}>
            <Factory size={16} /> Импортёры и поставщики
          </button>
        )}
      </div>
      <div className="inbound-metrics">
        {[
          ['planned', 'Планируются', count('planned'), CalendarClock],
          ['scheduled', 'Назначено прибытие', count('scheduled'), CalendarClock],
          ['receiving', 'Приёмка', count('receiving'), Truck],
          ['quality', 'Контроль качества', count('quality'), ShieldCheck],
          ['hold', 'Приостановлены', count('hold'), PauseCircle],
          ['completed', 'Завершены', count('completed'), CheckCircle2],
        ].map(([st, label, value, Icon]: any) => (
          <button className="card" key={st} onClick={() => change('stage', String(st))}>
            <Icon size={20} />
            <div>
              <small>{label}</small>
              <strong>{num(value)}</strong>
            </div>
            <ChevronRight size={16} />
          </button>
        ))}
      </div>
      <section className="card inbound-filters">
        <div className="toolbar">
          <h3>
            <Filter size={17} /> Фильтры поставок
          </h3>
          <button
            className="text-button"
            onClick={() => {
              setFilters({
                stage: '',
                importer_id: '',
                supplier_id: '',
                priority: '',
                date_from: '',
                date_to: '',
                dataset_id: '',
              });
              setBefore('');
              setHistory([]);
            }}
          >
            Сбросить
          </button>
        </div>
        <div className="inbound-filter-grid">
          <label>
            Этап
            <select
              aria-label="Этап поставки"
              value={filters.stage}
              onChange={(e) => change('stage', e.target.value)}
            >
              <option value="">Все этапы</option>
              {stageOrder.map((st) => (
                <option key={st} value={st}>
                  {record?.stage_labels[st] || st} · {count(st)}
                </option>
              ))}
            </select>
          </label>
          <label>
            Импортёр
            <select
              aria-label="Импортёр поставки"
              value={filters.importer_id}
              onChange={(e) => change('importer_id', e.target.value)}
            >
              <option value="">Все импортёры</option>
              {parties
                .filter((p) => p.types.includes('importer'))
                .map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
            </select>
          </label>
          <label>
            Поставщик
            <select
              aria-label="Поставщик поставки"
              value={filters.supplier_id}
              onChange={(e) => change('supplier_id', e.target.value)}
            >
              <option value="">Все поставщики</option>
              {parties
                .filter((p) => p.types.includes('supplier'))
                .map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
            </select>
          </label>
          <label>
            Приоритет
            <select
              aria-label="Приоритет поставки"
              value={filters.priority}
              onChange={(e) => change('priority', e.target.value)}
            >
              <option value="">Все</option>
              <option value="0">Обычный</option>
              <option value="1">Высокий</option>
              <option value="2">Срочный</option>
            </select>
          </label>
          <label>
            Плановое прибытие с
            <input
              aria-label="Прибытие с"
              type="date"
              value={filters.date_from}
              onChange={(e) => change('date_from', e.target.value)}
            />
          </label>
          <label>
            По
            <input
              aria-label="Прибытие по"
              type="date"
              value={filters.date_to}
              onChange={(e) => change('date_to', e.target.value)}
            />
          </label>
          {!!record?.datasets.length && (
            <label className="inbound-dataset">
              Набор данных
              <select
                aria-label="Набор поставок"
                value={filters.dataset_id}
                onChange={(e) => change('dataset_id', e.target.value)}
              >
                <option value="">Все поставки</option>
                {record.datasets.map((r: Row) => (
                  <option key={r.dataset_id} value={r.dataset_id}>
                    {r.dataset_id.startsWith('demo-receipts-500')
                      ? 'Учебный набор · 500 поставок'
                      : r.dataset_id}{' '}
                    · доступно {r.count}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
      </section>
      {filters.dataset_id && (
        <div className="notice">
          <Boxes size={18} />
          <span>
            Выбран учебный набор. Товары, реквизиты, маркировка и таможенные коды демонстрационные.
            Документы можно продолжать обычными складскими операциями.
          </span>
        </div>
      )}
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      <div className="toolbar">
        <h3>
          Поставки <span className="pill">{record?.total ?? '…'}</span>
        </h3>
        <small className="muted">
          Поиск сверху: номер, товар, артикул, импортёр, транспорт или документ
        </small>
      </div>
      <div className="card table-wrap inbound-table">
        <table>
          <thead>
            <tr>
              <th>Поставка / клиент</th>
              <th>Контрагенты</th>
              <th>Прибытие / склад</th>
              <th>Состав и выполнение</th>
              <th>Этап</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {record?.items.map((r: Row) => {
              const meta = r.body.inbound || {},
                complete = r.progress.completed_lines,
                total = r.progress.lines,
                late =
                  meta.expected_at &&
                  new Date(meta.expected_at) < new Date() &&
                  ![
                    'arrived',
                    'unloading',
                    'receiving',
                    'quality',
                    'identification',
                    'closure_review',
                    'hold',
                    'completed',
                    'canceled',
                  ].includes(r.stage);
              return (
                <tr key={r.id} className="clickable" onClick={() => onDocument(r.id)}>
                  <td>
                    <b className="mono">{r.number}</b>
                    <small>{r.body.reference || 'Без внешнего номера'}</small>
                    <span className="inbound-client">{ownerName(r.owner_id)}</span>
                  </td>
                  <td>
                    <b>{meta.importer?.name || r.importer_name || 'Импортёр не указан'}</b>
                    <small>{meta.supplier?.name || r.supplier_name || 'Поставщик не указан'}</small>
                    <small>{meta.invoice_reference || ''}</small>
                  </td>
                  <td>
                    <b className={late ? 'inbound-late' : ''}>
                      {meta.expected_at ? date(meta.expected_at) : 'Время не назначено'}
                    </b>
                    <small>{whName(r.warehouse_id)}</small>
                    <small>
                      {meta.dock_code || ''}
                      {meta.priority > 0
                        ? ' · ' + (meta.priority === 2 ? 'Срочно' : 'Высокий приоритет')
                        : ''}
                    </small>
                    {late && <span className="pill">Плановое время прошло</span>}
                  </td>
                  <td>
                    <b>
                      {complete} / {total} SKU принято
                    </b>
                    <progress value={complete} max={Math.max(total, 1)} />
                    <small>
                      {Object.entries(r.progress.by_unit)
                        .map(
                          ([unit, q]: any) => num(q.received) + ' / ' + num(q.planned) + ' ' + unit,
                        )
                        .join(' · ')}
                    </small>
                    <small>
                      {r.body.lines
                        .slice(0, 2)
                        .map(
                          (l: Row) =>
                            data.products.find((p: Row) => p.id === l.product_id)?.name || 'Товар',
                        )
                        .join(' · ')}
                      {total > 2 ? ' · ещё ' + (total - 2) : ''}
                    </small>
                  </td>
                  <td>
                    <span className={'badge inbound-stage ' + r.stage}>
                      {record.stage_labels[r.stage] || status[r.status]}
                    </span>
                    {meta.closure_id && r.stage === 'completed' && (
                      <small>Завершена по акту расхождений</small>
                    )}
                    {meta.hold_reason && <small>{meta.hold_reason}</small>}
                  </td>
                  <td>
                    <ChevronRight size={16} />
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {record && !record.items.length && (
          <div className="empty">
            <Search size={30} />
            <h3>Поставок по этим условиям нет</h3>
            <p>Измените поиск, клиента или этап.</p>
          </div>
        )}
      </div>
      <div className="inbound-pagination">
        <small>
          На странице {record?.items.length || 0} из {record?.total || 0}. Состав и история
          открываются в карточке.
        </small>
        <div>
          <button
            className="button"
            disabled={!history.length}
            onClick={() => {
              setBefore(history[history.length - 1]);
              setHistory((old) => old.slice(0, -1));
            }}
          >
            <ChevronLeft size={16} /> Назад
          </button>
          <button
            className="button"
            disabled={!record?.next}
            onClick={() => {
              setHistory((old) => [...old, before]);
              setBefore(record?.next || '');
            }}
          >
            Далее <ChevronRight size={16} />
          </button>
        </div>
      </div>
    </div>
  );
}
