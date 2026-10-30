import { useEffect, useRef, useState } from 'react';
import {
  ArrowRight,
  CheckCircle2,
  ClipboardCheck,
  Factory,
  Package,
  PauseCircle,
  Play,
  ScanLine,
  Truck,
  X,
} from 'lucide-react';
import ReceiptSerialPool from './ReceiptSerialPool';
import { Row, num, date } from '../../shared/lib/model';
import ReceiptForm from './ReceiptForm';
import ReceiptClosure from './ReceiptClosure';
import { useOperationCommand } from '../../shared/hooks/useOperationCommand';
type Props = {
  document: Row;
  data: Row;
  request: (url: string, body?: Row) => Promise<any>;
  onChanged: () => Promise<void>;
  onProduct: (id: string) => void;
};
const next: Record<string, [string, string][]> = {
  planned: [
    ['scheduled', 'Назначить прибытие'],
    ['arrived', 'Подтвердить прибытие'],
  ],
  scheduled: [['arrived', 'Подтвердить прибытие']],
  arrived: [
    ['unloading', 'Начать разгрузку'],
    ['receiving', 'Начать приёмку'],
  ],
  unloading: [['receiving', 'Начать приёмку']],
};
const labels: Record<string, string> = {
  planned: 'План',
  scheduled: 'Назначено',
  arrived: 'Прибытие',
  unloading: 'Разгрузка',
  receiving: 'Приёмка',
  quality: 'Контроль',
  closure_review: 'Согласование',
  completed: 'Завершено',
};
export default function ReceiptDetails({
  document: doc,
  data,
  request,
  onChanged,
  onProduct,
}: Props) {
  const [record, setRecord] = useState<Row | null>(null),
    [operation, setOperation] = useState<Row | null>(null),
    [reason, setReason] = useState(''),
    [decisions, setDecisions] = useState<Row>({}),
    [error, setError] = useState(''),
    [running, setBusy] = useState(false),
    [physicalStart, setPhysicalStart] = useState(false),
    [editing, setEditing] = useState(false);
  const commandId = useRef(crypto.randomUUID()),
    can = (p: string) => data.permissions.includes(p);
  async function refresh() {
    const r = await request('receipt/' + doc.id);
    setRecord(r);
    return r;
  }
  const startOp = useOperationCommand(
    data.user.id,
    'receipt-start:' + doc.id,
    request,
    async () => {
      setOperation(null);
      await onChanged();
      await refresh();
    },
  );
  const busy = running || startOp.busy;
  useEffect(() => {
    let active = true;
    request('receipt/' + doc.id)
      .then((r) => {
        if (active) {
          setRecord(r);
          setError('');
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [doc.id, doc.version, data.permissions.join('|')]);
  function open(action: string, title: string, stage?: string) {
    commandId.current = crypto.randomUUID();
    setOperation({ action, title, stage });
    setReason('');
    setError('');
    setPhysicalStart(false);
    startOp.setError('');
  }
  async function run(action: string, payload: Row) {
    setBusy(true);
    setError('');
    try {
      await request('command', {
        action,
        command_id: commandId.current,
        id: doc.id,
        version: record?.version || doc.version,
        ...payload,
      });
      setOperation(null);
      setDecisions({});
      await onChanged();
      await refresh();
      commandId.current = crypto.randomUUID();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  if (!record) return <div className="notice">{error || 'Загружаем этапы поставки…'}</div>;
  const meta = record.inbound,
    st = record.stage,
    qc = record.qc_items.filter((r: Row) => ['pending', 'partial'].includes(r.status)),
    timeline = [
      'planned',
      'scheduled',
      'arrived',
      'unloading',
      'receiving',
      ...(meta.quality_required ? ['quality'] : []),
      ...(meta.closure_id ? ['closure_review'] : []),
      'completed',
    ],
    current = timeline.indexOf(st === 'hold' ? meta.previous_stage : st);
  const lineTotals: Row = {};
  for (const line of record.lines) {
    if (!lineTotals[line.product_id])
      lineTotals[line.product_id] = { product_id: line.product_id, quantity: 0 };
    lineTotals[line.product_id].quantity += Number(line.quantity);
  }
  return (
    <section className="receipt-details">
      <div className="receipt-stage-title">
        <Truck size={24} />
        <div>
          <span className="eyebrow">ЭТАП ПОСТАВКИ</span>
          <h3>{record.stage_labels[st]}</h3>
        </div>
        <span className="pill">Версия {record.version}</span>
      </div>
      {st === 'hold' && (
        <div className="notice receipt-hold">
          <PauseCircle size={20} />
          <span>
            <b>Поставка приостановлена</b>
            <br />
            {meta.hold_reason}
          </span>
        </div>
      )}
      <div className="receipt-timeline">
        {timeline.map((value, index) => (
          <span
            className={(index < current ? 'done ' : '') + (value === st ? 'current' : '')}
            key={value}
          >
            <b>{index < current ? <CheckCircle2 size={14} /> : index + 1}</b>
            {labels[value]}
          </span>
        ))}
      </div>
      <div className="receipt-flow-actions">
        {can('receipt.manage') &&
          (next[st] || [])
            .filter(([target]) => target !== 'receiving' || !can('receipt.post'))
            .map(([target, label]) => (
              <button
                className="button"
                disabled={busy || (target === 'scheduled' && !meta.expected_at)}
                title={
                  target === 'scheduled' && !meta.expected_at
                    ? 'Укажите время в плане поставки'
                    : ''
                }
                key={target}
                onClick={() => open('receipt.stage', label, target)}
              >
                {label}
                <ArrowRight size={15} />
              </button>
            ))}
        {can('receipt.post') && ['arrived', 'unloading'].includes(st) && (
          <button
            className="button primary"
            disabled={busy || !!startOp.pending}
            onClick={() => open('receipt.start', 'Начать приёмку')}
          >
            <Play size={16} /> Начать приёмку
          </button>
        )}
        {can('receipt.write') && ['planned', 'scheduled'].includes(st) && (
          <button className="button" onClick={() => setEditing(true)}>
            Изменить план и реквизиты
          </button>
        )}
        {can('receipt.manage') &&
          !['completed', 'canceled', 'hold', 'closure_review'].includes(st) && (
            <button
              className="button"
              onClick={() => open('receipt.hold', 'Приостановить поставку')}
            >
              <PauseCircle size={15} /> Приостановить
            </button>
          )}
        {can('receipt.manage') && st === 'hold' && (
          <button
            className="button primary"
            onClick={() => open('receipt.resume', 'Возобновить поставку')}
          >
            <Play size={15} /> Возобновить
          </button>
        )}
        {can('receipt.cancel') && ['planned', 'scheduled'].includes(st) && (
          <button
            className="button"
            onClick={() => open('receipt.cancel', 'Отменить поставку до прибытия')}
          >
            Отменить поставку
          </button>
        )}
        {can('tsd.use') &&
          can('receipt.post') &&
          !startOp.pending &&
          ['receiving', 'identification'].includes(st) && (
            <a className="button primary" href={'/tsd?receipt_id=' + encodeURIComponent(doc.id)}>
              <ScanLine size={16} /> Принимать на ТСД
            </a>
          )}
      </div>
      {startOp.pending && !startOp.busy && (
        <div className="notice" role="status">
          <b>Начало приёмки пока не подтверждено</b>
          <p>
            Команда сохранена на этом устройстве. Проверьте её результат: повтор отправит тот же
            запрос без второго запуска.
          </p>
          <button className="button primary" onClick={() => startOp.retry().catch(() => {})}>
            Проверить начало приёмки
          </button>
        </div>
      )}
      {startOp.error && !operation && (
        <div className="error" role="alert">
          {startOp.error}
        </div>
      )}
      {can('receipt.post') && !can('receipt.manage') && ['planned', 'scheduled'].includes(st) && (
        <div className="notice">
          Поставка ожидает подтверждения прибытия оператором склада. После прибытия вы сможете
          нажать «Начать приёмку» самостоятельно.
        </div>
      )}
      {can('receipt.post') &&
        ['hold', 'quality', 'closure_review', 'completed', 'canceled'].includes(st) && (
          <div className="notice">
            Приёмка сейчас недоступна: {record.stage_labels[st]}. Проверьте этап и основание в
            истории; при необходимости обратитесь к начальнику смены.
          </div>
        )}
      <ReceiptSerialPool
        key={data.user.id + doc.id}
        document={doc}
        data={data}
        request={request}
        onChanged={onChanged}
      />
      <ReceiptClosure
        record={record}
        data={data}
        request={request}
        onChanged={async () => {
          await onChanged();
          await refresh();
        }}
      />
      <div className="receipt-parties">
        {[
          ['importer', 'Импортёр'],
          ['supplier', 'Поставщик'],
        ].map(([key, label]) => (
          <div key={key}>
            <Factory size={19} />
            <div>
              <small>{label}</small>
              <b>{meta[key]?.name || 'Не указан'}</b>
              <span>{meta[key]?.legal_name || ''}</span>
              <small>
                {meta[key]?.country}
                {meta[key]?.details?.tax_id ? ' · ' + meta[key].details.tax_id : ''}
              </small>
            </div>
          </div>
        ))}
      </div>
      <dl className="dossier-grid receipt-meta">
        {[
          ['expected_at', 'Плановое прибытие'],
          ['arrival_at', 'Фактическое прибытие'],
          ['receiving_at', 'Начало приёмки'],
          ['completed_at', 'Завершено'],
          ['dock_code', 'Ворота / док'],
          ['transport_reference', 'Транспорт / накладная'],
          ['invoice_reference', 'Инвойс / УПД'],
          ['customs_reference', 'Таможенный документ'],
          ['origin_country', 'Страна поставки'],
          ['notes', 'Примечание'],
        ].map(([key, label]) => (
          <div key={key}>
            <dt>{label}</dt>
            <dd>{key.endsWith('_at') ? date(meta[key]) : meta[key] || '—'}</dd>
          </div>
        ))}
      </dl>
      <div className="toolbar">
        <h3>
          <Package size={17} /> Состав и фактическая приёмка
        </h3>
        <span className="pill">{Object.keys(lineTotals).length} SKU</span>
      </div>
      <div className="receipt-product-lines">
        {Object.values(lineTotals).map((line: any) => {
          const p = data.products.find((p: Row) => p.id === line.product_id),
            received = record.posted[line.product_id] || '0';
          return (
            <button key={line.product_id} onClick={() => onProduct(line.product_id)}>
              <Package size={22} />
              <div>
                <b>{p?.name || 'Товар'}</b>
                <small>{p?.sku}</small>
                <progress value={Math.min(Number(received), line.quantity)} max={line.quantity} />
              </div>
              <span>
                <b>
                  {num(received)} / {num(line.quantity)}
                </b>
                <small>{p?.unit || 'ед.'}</small>
              </span>
              <ArrowRight size={16} />
            </button>
          );
        })}
      </div>
      {!!record.actual.length && (
        <details className="receipt-actual">
          <summary>
            Фактические партии, серии, коды и адреса · {record.actual.length}
            {record.actual_truncated ? '+' : ''}
          </summary>
          {record.actual.map((line: Row, index: number) => (
            <div key={index}>
              <b>
                {line.name} · {num(line.received_quantity)} {line.unit}
              </b>
              <span>
                {line.location_code} ·{' '}
                {line.lot
                  ? 'партия ' + line.lot
                  : line.serial
                    ? 'серия ' + line.serial
                    : 'Количественный учёт'}
                {line.expiry ? ' · до ' + line.expiry : ''}
                {line.lpn ? ' · ' + line.lpn : ''}
              </span>
              {line.mark_raw && <code>{line.mark_raw}</code>}
            </div>
          ))}
        </details>
      )}
      {!!record.unknown.length && (
        <div className="receipt-unknown notice">
          <SearchIcon />
          <div>
            <b>Поступления на идентификации</b>
            {record.unknown.map((item: Row) => (
              <p key={item.id}>
                {item.number} · {num(item.quantity)} {item.unit} · {item.description}
              </p>
            ))}
            <a href="/#unknown">Открыть идентификацию →</a>
          </div>
        </div>
      )}
      {!!qc.length && (
        <section className="receipt-qc">
          <div className="toolbar">
            <h3>
              <ClipboardCheck size={18} /> Решение по качеству этой поставки
            </h3>
            <span className="pill">{qc.length} строк</span>
          </div>
          <p>
            До решения количество находится в карантине. Проверка одной поставки не выпускает товар
            других поставок.
          </p>
          {qc.map((item: Row) => {
            const value = decisions[item.id] || { quantity: '', quality: 'useful', state: 'stock' },
              remaining = Number(item.quantity) - Number(item.reviewed);
            const update = (key: string, val: any) =>
              setDecisions((old) => ({ ...old, [item.id]: { ...value, [key]: val } }));
            return (
              <div className="receipt-qc-row" key={item.id}>
                <div>
                  <b>{item.name}</b>
                  <small>
                    {item.sku} · {item.location_code} · {item.serial || item.lot || 'Без партии'}
                    {item.expiry ? ' · до ' + item.expiry : ''}
                  </small>
                  <small>
                    Ожидает проверки {num(remaining)} {item.unit} · уже проверено{' '}
                    {num(item.reviewed)}
                  </small>
                </div>
                {can('quality.write') && st !== 'hold' && (
                  <div className="receipt-qc-inputs">
                    <label>
                      Количество
                      <input
                        aria-label={'Количество контроля ' + item.id}
                        type="number"
                        min="0.000001"
                        max={remaining}
                        step="any"
                        value={value.quantity}
                        onChange={(e) => update('quantity', e.target.value)}
                      />
                    </label>
                    <label>
                      Качество
                      <select
                        aria-label={'Качество контроля ' + item.id}
                        value={value.quality}
                        onChange={(e) => update('quality', e.target.value)}
                      >
                        <option value="useful">Годный</option>
                        <option value="defective">Брак</option>
                      </select>
                    </label>
                    <label>
                      Фонд
                      <select
                        aria-label={'Фонд контроля ' + item.id}
                        value={value.state}
                        onChange={(e) => update('state', e.target.value)}
                      >
                        <option value="stock">Основной</option>
                        <option value="quarantine">Карантин</option>
                        <option value="long_storage">Длительное хранение</option>
                      </select>
                    </label>
                    <button
                      className="button small"
                      onClick={() => update('quantity', String(remaining))}
                    >
                      Всё количество
                    </button>
                  </div>
                )}
              </div>
            );
          })}
          {can('quality.write') && st !== 'hold' && (
            <button
              className="button primary"
              disabled={!Object.values(decisions).some((v: any) => Number(v.quantity) > 0)}
              onClick={() => open('receipt.qc', 'Применить решения товароведа')}
            >
              <CheckCircle2 size={17} /> Применить решения
            </button>
          )}
          {record.qc_truncated && (
            <div className="notice">
              Показаны первые 500 строк контроля. Для больших поставок требуется отдельная выгрузка
              и работа частями.
            </div>
          )}
        </section>
      )}
      <details className="receipt-history">
        <summary>История этапов и операций · {record.history.length}</summary>
        {record.history.map((event: Row) => (
          <div key={event.id}>
            <b>
              {event.action === 'receipt.stage'
                ? record.stage_labels[event.details.after?.stage] || 'Смена этапа'
                : (
                    {
                      'receipt.create': 'Поставка создана',
                      'receipt.post': 'Товар оприходован',
                      'receipt.hold': 'Поставка приостановлена',
                      'receipt.resume': 'Поставка возобновлена',
                      'receipt.cancel': 'Поставка отменена',
                      'receipt.plan': 'План изменён',
                      'receipt.qc': 'Контроль качества',
                    } as Row
                  )[event.action] || event.action}
            </b>
            <small>{date(event.created)}</small>
            {event.details.reason && <p>{event.details.reason}</p>}
          </div>
        ))}
      </details>
      {error && !operation && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      {operation && (
        <div className="modal-overlay receipt-operation-overlay">
          <section className="modal">
            <div className="modal-head">
              <h2>{operation.title}</h2>
              <button
                className="icon-button"
                aria-label="Закрыть этап поставки"
                onClick={() => setOperation(null)}
              >
                <X />
              </button>
            </div>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                if (operation.action === 'receipt.start') {
                  startOp
                    .run('receipt.start', {
                      id: doc.id,
                      version: record.version,
                      reason,
                      physical_confirmed: physicalStart,
                    })
                    .catch(() => {});
                  return;
                }
                const items = Object.entries(decisions)
                  .filter(([, value]: any) => Number(value.quantity) > 0)
                  .map(([id, value]) => ({ id, ...value }));
                run(operation.action, {
                  reason,
                  ...(operation.stage ? { stage: operation.stage } : {}),
                  ...(operation.action === 'receipt.qc' ? { decisions: items } : {}),
                });
              }}
            >
              <div className="form-body">
                {operation.action === 'receipt.start' && (
                  <>
                    <p>
                      Груз уже отмечен прибывшим. Вы начинаете физическую приёмку этой поставки;
                      количество будет записано отдельно сканами на ТСД.
                    </p>
                    <label>
                      <input
                        type="checkbox"
                        required
                        checked={physicalStart}
                        onChange={(e) => setPhysicalStart(e.target.checked)}
                      />
                      Подтверждаю фактическое начало приёмки прибывшего груза
                    </label>
                  </>
                )}
                <label>
                  Основание
                  <input
                    aria-label="Основание этапа поставки"
                    required
                    minLength={3}
                    maxLength={1000}
                    value={reason}
                    onChange={(e) => setReason(e.target.value)}
                  />
                </label>
                {(error || startOp.error) && (
                  <div className="error" role="alert">
                    {error || startOp.error}
                  </div>
                )}
              </div>
              <div className="modal-foot">
                <button type="button" className="button" onClick={() => setOperation(null)}>
                  Отмена
                </button>
                <button
                  className="button primary"
                  disabled={
                    busy ||
                    (operation.action === 'receipt.start' && (!!startOp.pending || !physicalStart))
                  }
                >
                  {busy ? 'Сохраняем…' : 'Подтвердить этап'}
                </button>
              </div>
            </form>
          </section>
        </div>
      )}
      {editing && (
        <ReceiptForm
          data={data}
          initial={doc}
          request={request}
          onClose={() => setEditing(false)}
          onSaved={async () => {
            setEditing(false);
            await onChanged();
            await refresh();
          }}
        />
      )}
    </section>
  );
}
function SearchIcon() {
  return <Package size={20} />;
}
