import { useEffect, useRef, useState } from 'react';
import { ArrowLeft, CheckCircle2, Plus, RefreshCw, Truck } from 'lucide-react';
import { Row, date, num } from '../../shared/lib/model';
import { useOperationCommand } from '../../shared/hooks/useOperationCommand';
import '../../styles/workspaces.css';
type Props = {
  data: Row;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => void | Promise<void>;
  onDocument: (id: string) => void;
};
export default function CarrierHandover({ data, request, onChanged, onDocument }: Props) {
  const [view, setView] = useState<Row | null>(null),
    [record, setRecord] = useState<Row | null>(null),
    [selected, setSelected] = useState(''),
    [creating, setCreating] = useState(false),
    [chosen, setChosen] = useState<string[]>([]),
    [carrier, setCarrier] = useState(''),
    [reference, setReference] = useState(''),
    [barcode, setBarcode] = useState(''),
    [decision, setDecision] = useState('accepted'),
    [reason, setReason] = useState(''),
    [physical, setPhysical] = useState(false),
    [secured, setSecured] = useState(false),
    [person, setPerson] = useState(''),
    [refusal, setRefusal] = useState<Row | null>(null);
  const scanRef = useRef<HTMLInputElement>(null);
  async function load() {
    setView(await request('carrier-handovers'));
    if (selected) setRecord(await request('carrier-handovers/' + selected));
  }
  const op = useOperationCommand(data.user.id, 'carrier', request, async () => {
    await load();
    await onChanged();
  });
  useEffect(() => {
    load().catch((e) => op.setError(e.message));
  }, [selected, data.device.server_time, data.user.id]);
  async function run(action: string, payload: Row = {}) {
    try {
      return await op.run(action, {
        ...(record ? { id: record.handover.id, version: record.handover.version } : {}),
        ...payload,
      });
    } catch {
      return undefined;
    }
  }
  function open(id: string) {
    setSelected(id);
    setRecord(null);
    setCreating(false);
    setReason('');
    setBarcode('');
    setPhysical(false);
    setSecured(false);
  }
  const h = record?.handover,
    own = h?.assigned_to === data.user.id,
    write = own && h?.status === 'open',
    blocked = op.busy || !!op.pending,
    ready: Row[] = view?.ready || [],
    first = ready.find((x) => chosen.includes(x.id));
  return (
    <div className="department-workspace">
      <div className="work-welcome">
        <div>
          <span className="work-kicker">ФАКТИЧЕСКАЯ ПЕРЕДАЧА КОРОБОК</span>
          <h2>{h ? h.number : 'Рабочее место отгрузки'}</h2>
          <p>
            Сканируйте каждое место и фиксируйте приём или отказ. Остаток списывается только при
            подтверждённом приёме.
          </p>
        </div>
        <button className="button" onClick={() => load().catch((e) => op.setError(e.message))}>
          <RefreshCw size={17} />
          Обновить
        </button>
      </div>
      {op.error && (
        <div className="error" role="alert">
          {op.error}
        </div>
      )}
      {op.message && <div className="work-success">{op.message}</div>}
      {op.pending && !op.busy && (
        <div className="work-attention">
          Операция сохранена и ждёт ответа.
          <button className="button" onClick={() => op.retry().catch(() => {})}>
            Подтвердить результат
          </button>
        </div>
      )}
      {!selected ? (
        <>
          <div className="work-section-title">
            <h3>Текущие передачи и история</h3>
            <button
              className="button primary"
              onClick={() => {
                setCreating(!creating);
                setChosen([]);
              }}
            >
              <Plus size={17} />
              Подготовить передачу
            </button>
          </div>
          {creating && (
            <form
              className="card work-form"
              onSubmit={async (e) => {
                e.preventDefault();
                const result = await run('shipment.handover.open', {
                  parcel_ids: chosen,
                  carrier,
                  reference,
                });
                if (result?.id) open(result.id);
              }}
            >
              <h3>Выберите готовые места одного клиента и склада</h3>
              <div className="work-field-row">
                <label>
                  Перевозчик
                  <input
                    required
                    minLength={2}
                    value={carrier}
                    onChange={(e) => setCarrier(e.target.value)}
                  />
                </label>
                <label>
                  Рейс / накладная / внешний номер
                  <input value={reference} onChange={(e) => setReference(e.target.value)} />
                </label>
              </div>
              {ready
                .filter((x) => !x.active_handover && !x.refusal)
                .map((parcel) => (
                  <label className="work-checkbox" key={parcel.id}>
                    <input
                      type="checkbox"
                      disabled={
                        blocked ||
                        (!!first &&
                          (first.owner_id !== parcel.owner_id ||
                            first.warehouse_id !== parcel.warehouse_id))
                      }
                      checked={chosen.includes(parcel.id)}
                      onChange={(e) =>
                        setChosen(
                          e.target.checked
                            ? [...chosen, parcel.id]
                            : chosen.filter((x) => x !== parcel.id),
                        )
                      }
                    />
                    {parcel.number} · {parcel.barcode} · {num(parcel.weight_g)} г
                  </label>
                ))}
              <button className="button primary" disabled={blocked || !chosen.length}>
                Начать передачу · {chosen.length} мест
              </button>
              <small>
                Фиксируется работа оператора. Прямое подтверждение API перевозчика не подключено.
              </small>
            </form>
          )}
          <div className="work-job-grid">
            {view?.items.map((row: Row) => (
              <article
                className={
                  'work-job ' +
                  (row.assigned_to === data.user.id && row.status === 'open' ? 'mine' : '')
                }
                key={row.id}
              >
                <span className={'work-status ' + (row.status === 'closed' ? 'green' : 'amber')}>
                  {row.status === 'closed'
                    ? 'Закрыта'
                    : row.assigned_to === data.user.id
                      ? 'Моя передача в работе'
                      : 'В работе у другого сотрудника'}
                </span>
                <h4>
                  {row.number} · {row.carrier}
                </h4>
                <p>
                  {row.reference || 'Без внешнего номера'} · {date(row.created)}
                </p>
                <button className="button primary" onClick={() => open(row.id)}>
                  Открыть
                </button>
              </article>
            ))}
          </div>
          <section className="card work-form">
            <h3>Отказы, требующие разбора</h3>
            {ready
              .filter((x) => x.refusal)
              .map((parcel) => (
                <div className="work-device" key={parcel.id}>
                  <b>
                    {parcel.number} · {parcel.barcode}
                  </b>
                  <p>{parcel.refusal.snapshot.reason}</p>
                  <div className="action-row">
                    <button
                      className="button"
                      onClick={() => {
                        setRefusal(parcel);
                        setReason('');
                        setBarcode('');
                        setSecured(false);
                      }}
                    >
                      Устранение причины и повторная передача
                    </button>
                    <button className="button" onClick={() => onDocument(parcel.order_id)}>
                      Открыть заказ / запросить переупаковку
                    </button>
                  </div>
                </div>
              ))}
            {!ready.some((x) => x.refusal) && <p>Неразобранных отказов нет.</p>}
          </section>
        </>
      ) : !record ? (
        <div className="work-empty">Загружаем передачу…</div>
      ) : (
        <>
          <button
            className="button"
            onClick={() => {
              setSelected('');
              setRecord(null);
            }}
          >
            <ArrowLeft size={17} />К передачам
          </button>
          <div className="work-context-grid">
            <section className="work-context">
              <Truck size={25} />
              <div>
                <b>{h!.carrier}</b>
                <small>
                  {h!.reference || 'Без внешнего номера'} ·{' '}
                  {h!.status === 'open' ? 'Передача открыта' : 'Передача закрыта'}
                </small>
              </div>
            </section>
            <section className="work-context">
              <CheckCircle2 size={25} />
              <div>
                <b>
                  Принято {record.items.filter((x: Row) => x.status === 'accepted').length} /{' '}
                  {record.items.length}
                </b>
                <small>
                  Отказов: {record.items.filter((x: Row) => x.status === 'refused').length} ·
                  ожидают: {record.items.filter((x: Row) => x.status === 'expected').length}
                </small>
              </div>
            </section>
          </div>
          {write && (
            <form
              className="card work-form"
              onSubmit={async (e) => {
                e.preventDefault();
                const result = await run('shipment.handover.scan', {
                  barcode,
                  decision,
                  reason,
                  physical_confirmed: physical,
                });
                if (result) {
                  setBarcode('');
                  setPhysical(false);
                  setReason('');
                  scanRef.current?.focus();
                }
              }}
            >
              <h3>Скан и решение по коробке</h3>
              <label>
                Код места
                <input
                  disabled={blocked}
                  ref={scanRef}
                  aria-label="Код места при передаче перевозчику"
                  required
                  autoComplete="off"
                  value={barcode}
                  onChange={(e) => setBarcode(e.target.value)}
                />
              </label>
              <label>
                Фактическое решение
                <select
                  disabled={blocked}
                  aria-label="Фактическое решение"
                  value={decision}
                  onChange={(e) => {
                    setDecision(e.target.value);
                    setPhysical(false);
                  }}
                >
                  <option value="accepted">Перевозчик принял место</option>
                  <option value="refused">Перевозчик отказал</option>
                </select>
              </label>
              <label>
                {decision === 'accepted' ? 'Основание / подтверждение' : 'Причина отказа'}
                <input
                  required
                  minLength={3}
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                />
              </label>
              <label className="work-checkbox">
                <input
                  type="checkbox"
                  required
                  checked={physical}
                  onChange={(e) => setPhysical(e.target.checked)}
                />
                {decision === 'accepted'
                  ? 'Коробка физически передана перевозчику'
                  : 'Коробка осталась на складе, отказ подтверждён'}
              </label>
              <button className="button primary" disabled={blocked || !physical}>
                {decision === 'accepted'
                  ? 'Подтвердить приём и списать состав места'
                  : 'Зафиксировать отказ без списания'}
              </button>
            </form>
          )}
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Заказ</th>
                  <th>Коробка</th>
                  <th>Масса</th>
                  <th>Результат</th>
                </tr>
              </thead>
              <tbody>
                {record.items.map((item: Row) => (
                  <tr key={item.id}>
                    <td>
                      <button className="text-button" onClick={() => onDocument(item.order_id)}>
                        {item.order_number}
                      </button>
                    </td>
                    <td>
                      <code>{item.barcode}</code>
                    </td>
                    <td>{num(item.weight_g)} г</td>
                    <td>
                      {
                        (
                          {
                            expected: 'Ожидает скана',
                            accepted: 'Перевозчик принял',
                            refused: 'Отказ перевозчика',
                          } as Row
                        )[item.status]
                      }
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {write && (
            <section className="card work-form">
              <h3>Завершение передачи</h3>
              <label>
                Итог / основание
                <input value={reason} onChange={(e) => setReason(e.target.value)} />
              </label>
              <label className="work-checkbox">
                <input
                  type="checkbox"
                  checked={physical}
                  onChange={(e) => setPhysical(e.target.checked)}
                />
                Фактический результат сверён
              </label>
              <button
                className="button primary"
                disabled={
                  blocked ||
                  !physical ||
                  reason.length < 3 ||
                  record.items.some((x: Row) => x.status === 'expected')
                }
                onClick={() =>
                  run('shipment.handover.close', { reason, physical_confirmed: physical })
                }
              >
                Закрыть передачу и оформить акт
              </button>
              {record.items.some((x: Row) => x.status === 'expected') && (
                <>
                  <label className="work-checkbox">
                    <input
                      type="checkbox"
                      checked={secured}
                      onChange={(e) => setSecured(e.target.checked)}
                    />
                    Непереданные коробки сохранены и находятся под контролем склада
                  </label>
                  <button
                    className="button"
                    disabled={blocked || !secured || !physical || reason.length < 3}
                    onClick={() =>
                      run('shipment.handover.cancel', {
                        reason,
                        physical_confirmed: physical,
                        remaining_goods_secured: secured,
                      })
                    }
                  >
                    Завершить неполную передачу с сохранением принятой части
                  </button>
                </>
              )}
            </section>
          )}
          {h!.status === 'open' && (own || data.permissions.includes('tsd.supervise')) && (
            <details className="card work-form">
              <summary>Передать работу другому сотруднику</summary>
              <label>
                Получатель
                <select value={person} onChange={(e) => setPerson(e.target.value)}>
                  <option value="">Выберите сотрудника</option>
                  {record.assignees.map((x: Row) => (
                    <option key={x.id} value={x.id}>
                      {x.name}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Основание
                <input value={reason} onChange={(e) => setReason(e.target.value)} />
              </label>
              <label className="work-checkbox">
                <input
                  type="checkbox"
                  checked={physical}
                  onChange={(e) => setPhysical(e.target.checked)}
                />
                Коробки и документы физически переданы получателю
              </label>
              <button
                className="button"
                disabled={blocked || !person || !physical || reason.length < 3}
                onClick={() =>
                  run('shipment.handover.transfer', {
                    user_id: person,
                    reason,
                    physical_confirmed: physical,
                  })
                }
              >
                Передать работу
              </button>
            </details>
          )}
          {record.act && (
            <section className="card work-form">
              <h3>Акт передачи оформлен</h3>
              <small className="work-hash">SHA-256: {record.act.sha256}</small>
              <a
                className="button"
                href={'/api/carrier-handovers/' + h!.id + '/act/print'}
                target="_blank"
                rel="noreferrer"
              >
                Печатная форма
              </a>
            </section>
          )}
        </>
      )}
      {refusal && (
        <div className="modal-overlay">
          <form
            className="modal work-editor"
            onSubmit={async (e) => {
              e.preventDefault();
              const result = await run('shipment.refusal.resolve', {
                parcel_id: refusal.id,
                barcode,
                reason,
                physical_goods_secured: secured,
              });
              if (result) setRefusal(null);
            }}
          >
            <h2>Разбор отказа · {refusal.number}</h2>
            <p>Коробка остаётся на складе. После разбора потребуется новая фактическая передача.</p>
            <label>
              Скан кода коробки
              <input required value={barcode} onChange={(e) => setBarcode(e.target.value)} />
            </label>
            <label>
              Что исправлено и как повторно передаём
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
              Товар сохранён и причина отказа устранена
            </label>
            <button className="button primary" disabled={blocked || !secured}>
              Разрешить повторную передачу
            </button>
            <button type="button" className="button" onClick={() => setRefusal(null)}>
              Закрыть
            </button>
          </form>
        </div>
      )}
    </div>
  );
}
