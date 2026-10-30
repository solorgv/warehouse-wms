import { FormEvent, useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { Truck, Plus, ScanLine, Printer, ArrowLeft, Package, RefreshCw, X } from 'lucide-react';
import { Row, num, date } from '../../shared/lib/model';
import { PlaceCode } from '../packing/MultiPlacePacking';
type Props = {
  data: Row;
  owner: string;
  warehouse: string;
  request: (url: string, body?: Row) => Promise<any>;
  onChanged: () => Promise<void>;
  onDocument: (id: string) => void;
};
const states: Record<string, string> = {
  loading: 'Идёт сборка и загрузка',
  dispatched: 'Передан перевозчику',
  canceled: 'Отменён',
  open: 'Сборка паллеты',
  closed: 'Закрыта по описи',
  loaded: 'В машине',
};
export default function ShippingWorkspace({
  data,
  owner,
  warehouse,
  request,
  onChanged,
  onDocument,
}: Props) {
  const [items, setItems] = useState<Row[]>([]),
    [truncated, setTruncated] = useState(false),
    [search, setSearch] = useState(''),
    [filter, setFilter] = useState('loading'),
    [selected, setSelected] = useState(
      () => new URLSearchParams(location.search).get('trip_id') || '',
    ),
    [current, setCurrent] = useState<Row | null>(null),
    [palletId, setPalletId] = useState(''),
    [form, setForm] = useState<Row | null>(null),
    [newPallet, setNewPallet] = useState<Row | null>(null),
    [orderId, setOrderId] = useState(''),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false),
    [pending, setPending] = useState<Row | null>(null),
    [label, setLabel] = useState<Row | null>(null),
    [dispatchCode, setDispatchCode] = useState(''),
    [dispatchReason, setDispatchReason] = useState('');
  const can = (p: string) => data.permissions.includes(p),
    blocked = busy || !!pending,
    t = current?.trip,
    p = current?.pallets.find((x: Row) => x.id === palletId),
    active = t?.status === 'loading';
  async function list() {
    const r = await request(
      'shipping?' +
        new URLSearchParams({ warehouse_id: warehouse, owner_id: owner, status: filter, search }),
    );
    setItems(r.items);
    setTruncated(r.truncated);
  }
  async function load(id = selected) {
    if (id) {
      const r = await request('shipping/trip/' + id);
      setCurrent(r);
      return r;
    }
  }
  useEffect(() => {
    let alive = true;
    const timer = setTimeout(
      () =>
        request(
          'shipping?' +
            new URLSearchParams({
              warehouse_id: warehouse,
              owner_id: owner,
              status: filter,
              search,
            }),
        )
          .then((r) => {
            if (alive) {
              setItems(r.items);
              setTruncated(r.truncated);
            }
          })
          .catch((e) => {
            if (alive) setError(e.message);
          }),
      120,
    );
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [warehouse, owner, filter, search]);
  useEffect(() => {
    let alive = true;
    setCurrent(null);
    setPalletId('');
    setError('');
    if (selected)
      request('shipping/trip/' + selected)
        .then((r) => {
          if (alive) setCurrent(r);
        })
        .catch((e) => {
          if (alive) setError(e.message);
        });
    return () => {
      alive = false;
    };
  }, [selected]);
  useEffect(() => {
    if (!label) return;
    const done = () => setLabel(null);
    window.addEventListener('afterprint', done);
    const timer = setTimeout(() => window.print(), 100);
    return () => {
      clearTimeout(timer);
      window.removeEventListener('afterprint', done);
    };
  }, [label]);
  async function send(command: Row) {
    setBusy(true);
    setError('');
    try {
      const r = await request('command', command);
      setPending(null);
      if (command.action === 'trip.create') {
        setSelected(r.id);
        setForm(null);
      } else if (command.action === 'pallet.create') {
        setPalletId(r.id);
        setNewPallet(null);
        await load();
      } else await load();
      await list();
      await onChanged();
      return r;
    } catch (e) {
      const err = e as Error & { status?: number };
      if (err.status) setPending(null);
      setError(err.message);
      return null;
    } finally {
      setBusy(false);
    }
  }
  async function run(action: string, value: Row = {}) {
    if (blocked) return null;
    const command = { action, command_id: crypto.randomUUID(), ...value };
    setPending(command);
    return send(command);
  }
  async function tripAction(action: string, values: Row = {}) {
    return run(action, { id: t.id, version: t.version, ...values });
  }
  const assigned = new Set(current?.orders.map((o: Row) => o.id) || []),
    eligible = data.documents.filter(
      (o: Row) =>
        o.kind === 'order' &&
        o.status === 'packed' &&
        o.warehouse_id === t?.warehouse_id &&
        t?.body.owner_ids.includes(o.owner_id) &&
        !assigned.has(o.id),
    );
  const expected = current?.orders.reduce((n: number, o: Row) => n + o.places.length, 0) || 0,
    packed = current?.pallets.reduce((n: number, p: Row) => n + p.members.length, 0) || 0,
    loaded =
      current?.pallets
        .filter((p: Row) => p.status === 'loaded' || p.status === 'dispatched')
        .reduce((n: number, p: Row) => n + p.members.length, 0) || 0;
  const print = (barcode: string, title: string) => setLabel({ barcode, title });
  return (
    <div className="shipping-workspace">
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      {pending && !busy && (
        <div className="notice">
          <b>Ответ на команду не получен.</b>
          <p>Повтор отправит ту же команду. Повторное списание или добавление не произойдёт.</p>
          <button className="button primary" onClick={() => send(pending)}>
            Повторить команду рейса
          </button>
        </div>
      )}
      {!selected ? (
        <>
          <div className="storage-intro">
            <Truck size={28} />
            <div>
              <b>От короба до фактической передачи</b>
              <p>
                Рейс → паллеты → проверка всех коробов → загрузка в нужную машину → акт передачи.
              </p>
            </div>
            {can('trip.manage') && (
              <button
                className="button primary"
                onClick={() => {
                  setError('');
                  setForm({
                    warehouse_id: warehouse || data.warehouses[0]?.id,
                    owner_ids: [owner || data.owners[0]?.id].filter(Boolean),
                    carrier: '',
                    route: '',
                    vehicle: '',
                    dock: '',
                    driver: '',
                    window_start: '',
                    window_end: '',
                    allow_mixed_owners: false,
                  });
                }}
              >
                <Plus size={18} />
                Создать рейс
              </button>
            )}
          </div>
          <div className="shipping-filters">
            <input
              aria-label="Поиск рейса"
              placeholder="Номер рейса, перевозчик, машина…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
            <select
              aria-label="Состояние рейсов"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            >
              <option value="loading">Сборка и загрузка</option>
              <option value="dispatched">Переданные</option>
              <option value="canceled">Отменённые</option>
              <option value="">Все состояния</option>
            </select>
            <button className="button" onClick={() => list().catch((e) => setError(e.message))}>
              <RefreshCw size={16} />
              Обновить
            </button>
          </div>
          <div className="shipping-trip-grid">
            {items.map((row) => (
              <button
                className="card shipping-trip"
                key={row.id}
                onClick={() => setSelected(row.id)}
              >
                <span className="eyebrow">{states[row.status]}</span>
                <h3>{row.number}</h3>
                <b>{row.body.route}</b>
                <p>
                  {row.body.carrier} · {row.body.vehicle}
                </p>
                <small>
                  {row.body.dock} · {row.orders} заказов ·{' '}
                  {row.pallets.reduce((n: number, p: Row) => n + p.n, 0)} паллет
                </small>
                <small>{date(row.body.window_start || row.created)}</small>
              </button>
            ))}
          </div>
          {!items.length && (
            <div className="empty">
              <Truck />
              <h3>Рейсов в этом отборе нет</h3>
              <p>Создайте рейс и включите в него упакованные заказы с проверенными ярлыками.</p>
            </div>
          )}
          {truncated && (
            <div className="notice">
              Показаны первые 100 рейсов. Уточните склад, клиента или поиск.
            </div>
          )}
        </>
      ) : !current ? (
        <p>Загружаем рейс…</p>
      ) : (
        <>
          <div className="shipping-title">
            <button className="button" disabled={blocked} onClick={() => setSelected('')}>
              <ArrowLeft size={17} />К рейсам
            </button>
            <div>
              <span className="eyebrow">{states[t.status]}</span>
              <h2>
                {t.number} · {t.body.route}
              </h2>
              <p>
                {t.body.carrier} · {t.body.vehicle} · {t.body.dock}
              </p>
            </div>
            <button
              className="button"
              disabled={busy}
              onClick={() => load().catch((e) => setError(e.message))}
            >
              <RefreshCw size={16} />
              Обновить состав
            </button>
          </div>
          <div className="shipping-metrics">
            <div>
              <strong>{current.orders.length}</strong>
              <span>заказов в плане</span>
            </div>
            <div>
              <strong>{expected}</strong>
              <span>ожидается коробов</span>
            </div>
            <div>
              <strong>{packed}</strong>
              <span>на паллетах</span>
            </div>
            <div>
              <strong>{loaded}</strong>
              <span>в машине / передано</span>
            </div>
          </div>
          <div className="shipping-code card">
            <div>
              <b>Код загрузки машины</b>
              <p>Перед загрузкой сканируйте этот код и ярлык паллеты.</p>
              <small>
                {t.body.driver || 'Водитель не указан'} ·{' '}
                {t.body.window_start
                  ? date(t.body.window_start) + ' — ' + date(t.body.window_end)
                  : 'Окно не задано'}
              </small>
            </div>
            <PlaceCode code={t.body.loading_code} />
            <button
              className="button"
              onClick={() => print(t.body.loading_code, t.number + ' · ' + t.body.vehicle)}
            >
              <Printer size={16} />
              Ярлык машины
            </button>
          </div>
          <section className="card shipping-section">
            <h3>Заказы рейса</h3>
            {can('trip.manage') && active && (
              <div className="shipping-filters">
                <select
                  aria-label="Заказ для включения в рейс"
                  value={orderId}
                  disabled={blocked}
                  onChange={(e) => setOrderId(e.target.value)}
                >
                  <option value="">Выберите готовый заказ</option>
                  {eligible.map((o: Row) => (
                    <option key={o.id} value={o.id}>
                      {o.number} · {data.owners.find((x: Row) => x.id === o.owner_id)?.name}
                    </option>
                  ))}
                </select>
                <button
                  className="button primary"
                  disabled={blocked || !orderId}
                  onClick={async () => {
                    if (await tripAction('trip.assign', { order_id: orderId })) setOrderId('');
                  }}
                >
                  Включить в рейс
                </button>
              </div>
            )}
            <div className="shipping-orders">
              {current.orders.map((o: Row) => (
                <div key={o.id}>
                  <button className="link" onClick={() => onDocument(o.id)}>
                    {o.number}
                  </button>
                  <span>
                    {o.places.length} мест ·{' '}
                    {data.owners.find((x: Row) => x.id === o.owner_id)?.name}
                  </span>
                  <div className="shipping-place-codes">
                    {o.places.map((place: Row) => (
                      <code key={place.id}>{place.barcode}</code>
                    ))}
                  </div>
                  {can('trip.manage') && active && (
                    <button
                      className="button"
                      disabled={
                        blocked ||
                        current.pallets.some((p: Row) =>
                          p.members.some((m: Row) => m.order_id === o.id),
                        )
                      }
                      onClick={() => {
                        const reason = window.prompt(
                          'Основание снятия заказа с рейса после извлечения коробов',
                        );
                        if (reason) tripAction('trip.unassign', { order_id: o.id, reason });
                      }}
                    >
                      Снять с рейса
                    </button>
                  )}
                </div>
              ))}
            </div>
          </section>
          <section className="shipping-section">
            <div className="shipping-title">
              <h3>Паллеты и коробки</h3>
              {can('trip.manage') && active && (
                <button
                  className="button primary"
                  disabled={blocked}
                  onClick={() =>
                    setNewPallet({
                      location_id:
                        data.locations.find(
                          (l: Row) => l.warehouse_id === t.warehouse_id && l.kind === 'packing',
                        )?.id || '',
                      location_barcode: '',
                      max_places: 200,
                      max_weight_g: '1000000',
                      tare_weight_g: '0',
                    })
                  }
                >
                  <Plus size={17} />
                  Создать паллету
                </button>
              )}
            </div>
            <div className="shipping-pallet-grid">
              {current.pallets
                .filter((p: Row) => p.status !== 'canceled')
                .map((p: Row) => (
                  <button
                    className={'card shipping-pallet ' + (p.id === palletId ? 'selected' : '')}
                    key={p.id}
                    onClick={() => setPalletId(p.id)}
                  >
                    <Package size={23} />
                    <b>{p.barcode}</b>
                    <span className="badge">{states[p.status]}</span>
                    <p>
                      {p.members.length} / {p.body.max_places} мест ·{' '}
                      {num(
                        p.members.reduce(
                          (n: number, m: Row) => n + Number(m.weight_g),
                          Number(p.body.tare_weight_g),
                        ) / 1000,
                      )}{' '}
                      кг
                    </p>
                    <small>
                      Адрес:{' '}
                      {data.locations.find((l: Row) => l.id === p.location_id)?.code ||
                        p.location_id}
                    </small>
                  </button>
                ))}
            </div>
            {p && (
              <PalletWork
                key={p.id}
                pallet={p}
                active={active}
                trip={t}
                blocked={blocked}
                can={can}
                run={run}
                onPrint={print}
                onDocument={onDocument}
              />
            )}
          </section>
          {can('trip.dispatch') && active && (
            <section className="card shipping-section">
              <h3>Фактическая передача перевозчику</h3>
              <p>
                Все места всех заказов должны находиться на закрытых паллетах, загруженных в эту
                машину. До подтверждения товары остаются на складе.
              </p>
              <form
                className="shipping-dispatch"
                onSubmit={async (e) => {
                  e.preventDefault();
                  if (
                    await tripAction('trip.dispatch', {
                      loading_code: dispatchCode,
                      reason: dispatchReason,
                    })
                  ) {
                    setDispatchCode('');
                    setDispatchReason('');
                  }
                }}
              >
                <label>
                  Скан кода загрузки
                  <input
                    aria-label="Код загрузки при передаче рейса"
                    required
                    value={dispatchCode}
                    disabled={blocked}
                    onChange={(e) => setDispatchCode(e.target.value)}
                  />
                </label>
                <label>
                  Основание / документ передачи
                  <input
                    aria-label="Основание передачи рейса"
                    required
                    minLength={3}
                    maxLength={1000}
                    disabled={blocked}
                    value={dispatchReason}
                    onChange={(e) => setDispatchReason(e.target.value)}
                  />
                </label>
                <button
                  className="button primary"
                  disabled={blocked || !expected || loaded !== expected}
                >
                  Подтвердить передачу рейса
                </button>
              </form>
            </section>
          )}
          {current.dispatch && (
            <div className="notice">
              <b>Передача зафиксирована · {date(current.dispatch.created)}</b>
              <p>Акт содержит фактические места, состав и версии описей.</p>
              <a
                className="button"
                target="_blank"
                rel="noreferrer"
                href={'/api/shipping/dispatch/' + current.dispatch.id + '/print'}
              >
                Открыть акт передачи
              </a>
              <a className="button" href={'/api/shipping/dispatch/' + current.dispatch.id}>
                Снимок JSON
              </a>
              <small>SHA-256: {current.dispatch.sha256}</small>
            </div>
          )}
          {can('trip.manage') &&
            active &&
            current.orders.length === 0 &&
            current.pallets.every((p: Row) => p.status === 'canceled') && (
              <button
                className="button"
                disabled={blocked}
                onClick={() => {
                  const reason = window.prompt('Основание отмены пустого рейса');
                  if (reason) tripAction('trip.cancel', { reason });
                }}
              >
                Отменить пустой рейс
              </button>
            )}
        </>
      )}
      {form && (
        <div className="modal-overlay">
          <section className="modal wide-modal">
            <div className="modal-head">
              <h2>План нового рейса</h2>
              <button
                className="icon-button"
                aria-label="Закрыть создание рейса"
                disabled={blocked}
                onClick={() => setForm(null)}
              >
                <X />
              </button>
            </div>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                run('trip.create', {
                  ...form,
                  window_start: form.window_start ? new Date(form.window_start).toISOString() : '',
                  window_end: form.window_end ? new Date(form.window_end).toISOString() : '',
                });
              }}
            >
              <fieldset disabled={blocked} className="form-body">
                <div className="form-grid">
                  <label>
                    Склад
                    <select
                      aria-label="Склад рейса"
                      value={form.warehouse_id}
                      onChange={(e) => setForm({ ...form, warehouse_id: e.target.value })}
                    >
                      {data.warehouses.map((w: Row) => (
                        <option key={w.id} value={w.id}>
                          {w.name}
                        </option>
                      ))}
                    </select>
                  </label>
                  {[
                    ['carrier', 'Перевозчик'],
                    ['route', 'Направление'],
                    ['vehicle', 'Машина'],
                    ['dock', 'Ворота'],
                    ['driver', 'Водитель'],
                  ].map(([key, title]) => (
                    <label key={key}>
                      {title}
                      <input
                        aria-label={title + ' рейса'}
                        required={key !== 'driver'}
                        maxLength={200}
                        value={form[key]}
                        onChange={(e) => setForm({ ...form, [key]: e.target.value })}
                      />
                    </label>
                  ))}
                  <label>
                    Начало окна
                    <input
                      aria-label="Начало окна загрузки"
                      type="datetime-local"
                      value={form.window_start}
                      onChange={(e) => setForm({ ...form, window_start: e.target.value })}
                    />
                  </label>
                  <label>
                    Конец окна
                    <input
                      aria-label="Конец окна загрузки"
                      type="datetime-local"
                      value={form.window_end}
                      onChange={(e) => setForm({ ...form, window_end: e.target.value })}
                    />
                  </label>
                  <div className="wide">
                    <b>Клиенты рейса</b>
                    <div className="shipping-clients">
                      {data.owners.map((o: Row) => (
                        <label className="check-label" key={o.id}>
                          <input
                            type="checkbox"
                            checked={form.owner_ids.includes(o.id)}
                            onChange={(e) =>
                              setForm({
                                ...form,
                                owner_ids: e.target.checked
                                  ? [...form.owner_ids, o.id]
                                  : form.owner_ids.filter((id: string) => id !== o.id),
                              })
                            }
                          />
                          {o.name}
                        </label>
                      ))}
                    </div>
                  </div>
                  <label className="wide check-label">
                    <input
                      type="checkbox"
                      checked={form.allow_mixed_owners}
                      onChange={(e) => setForm({ ...form, allow_mixed_owners: e.target.checked })}
                    />
                    Разрешить товары разных клиентов на одной паллете
                  </label>
                </div>
                {error && <div className="error">{error}</div>}
              </fieldset>
              <div className="modal-foot">
                <button
                  type="button"
                  className="button"
                  disabled={blocked}
                  onClick={() => setForm(null)}
                >
                  Отмена
                </button>
                <button className="button primary" disabled={blocked || !form.owner_ids.length}>
                  Создать план рейса
                </button>
              </div>
            </form>
          </section>
        </div>
      )}
      {newPallet && (
        <div className="modal-overlay">
          <section className="modal">
            <div className="modal-head">
              <h2>Новая паллета</h2>
              <button
                className="icon-button"
                disabled={blocked}
                aria-label="Закрыть создание паллеты"
                onClick={() => setNewPallet(null)}
              >
                <X />
              </button>
            </div>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                run('pallet.create', { trip_id: t.id, trip_version: t.version, ...newPallet });
              }}
            >
              <fieldset className="form-body" disabled={blocked}>
                <label>
                  Адрес сборки
                  <select
                    aria-label="Адрес сборки паллеты"
                    required
                    value={newPallet.location_id}
                    onChange={(e) => setNewPallet({ ...newPallet, location_id: e.target.value })}
                  >
                    <option value="">Выберите адрес</option>
                    {data.locations
                      .filter(
                        (l: Row) =>
                          l.warehouse_id === t.warehouse_id && !l.blocked && l.kind !== 'virtual',
                      )
                      .map((l: Row) => (
                        <option key={l.id} value={l.id}>
                          {l.code} · {l.zone}
                        </option>
                      ))}
                  </select>
                </label>
                {[
                  ['location_barcode', 'Скан адреса паллеты'],
                  ['max_places', 'Максимум мест на паллете'],
                  ['max_weight_g', 'Грузоподъёмность паллеты, г'],
                  ['tare_weight_g', 'Масса пустой паллеты, г'],
                ].map(([key, title]) => (
                  <label key={key}>
                    {title}
                    <input
                      aria-label={title}
                      type={key === 'location_barcode' ? 'text' : 'number'}
                      required
                      value={newPallet[key]}
                      onChange={(e) => setNewPallet({ ...newPallet, [key]: e.target.value })}
                    />
                  </label>
                ))}
                {error && <div className="error">{error}</div>}
              </fieldset>
              <div className="modal-foot">
                <button className="button primary" disabled={blocked}>
                  Создать паллету и ярлык
                </button>
              </div>
            </form>
          </section>
        </div>
      )}
      {label &&
        createPortal(
          <div className="place-label-print">
            <b>СкладOS · {label.title}</b>
            <PlaceCode code={label.barcode} />
          </div>,
          document.body,
        )}
    </div>
  );
}

function PalletWork({
  pallet: p,
  trip,
  active,
  blocked,
  can,
  run,
  onPrint,
  onDocument,
}: {
  pallet: Row;
  trip: Row;
  active: boolean;
  blocked: boolean;
  can: (p: string) => boolean;
  run: (action: string, value: Row) => Promise<any>;
  onPrint: (barcode: string, title: string) => void;
  onDocument: (id: string) => void;
}) {
  const [palletCode, setPalletCode] = useState(''),
    [code, setCode] = useState(''),
    [mode, setMode] = useState('add'),
    [reason, setReason] = useState(''),
    [loadingCode, setLoadingCode] = useState('');
  useEffect(() => {
    setCode('');
    setReason('');
  }, [p.version]);
  const execute = (action: string, value: Row = {}) =>
    run(action, { id: p.id, version: p.version, pallet_barcode: palletCode, ...value });
  async function scan(e: FormEvent) {
    e.preventDefault();
    if (
      await execute(
        mode === 'verify'
          ? 'pallet.close_scan'
          : mode === 'remove'
            ? 'pallet.remove'
            : 'pallet.add',
        { barcode: code, reason },
      )
    ) {
      setCode('');
      setReason('');
    }
  }
  return (
    <section className="card pallet-work">
      <div className="shipping-title">
        <div>
          <span className="eyebrow">Работа со сканером / ТСД</span>
          <h3>{p.barcode}</h3>
          <p>
            {states[p.status]} · проверено {p.body.close_scans.length} из {p.members.length} мест
          </p>
        </div>
        <button className="button" onClick={() => onPrint(p.barcode, 'Паллета · ' + trip.number)}>
          <Printer size={16} />
          Ярлык паллеты
        </button>
      </div>
      <PlaceCode code={p.barcode} />
      {active && (
        <fieldset disabled={blocked}>
          <label>
            Сначала сканируйте паллету
            <input
              aria-label="Скан выбранной паллеты"
              autoComplete="off"
              value={palletCode}
              onChange={(e) => setPalletCode(e.target.value)}
            />
          </label>
          {p.status === 'open' && can('pallet.pack') && (
            <>
              <div className="shipping-modes">
                {[
                  ['add', '1. Добавить короб'],
                  ['verify', '2. Проверить перед закрытием'],
                  ['remove', 'Извлечь короб'],
                ].map(([key, title]) => (
                  <button
                    type="button"
                    key={key}
                    className={'button ' + (mode === key ? 'primary' : '')}
                    onClick={() => {
                      setMode(key);
                      setCode('');
                    }}
                  >
                    {title}
                  </button>
                ))}
              </div>
              <form className="shipping-scan" onSubmit={scan}>
                <label>
                  {mode === 'verify'
                    ? 'Повторно сканируйте каждый короб паллеты'
                    : mode === 'remove'
                      ? 'Скан извлекаемого короба'
                      : 'Скан короба для добавления'}
                  <input
                    aria-label="Короб паллеты"
                    autoComplete="off"
                    required
                    value={code}
                    onChange={(e) => setCode(e.target.value)}
                  />
                </label>
                {mode === 'remove' && (
                  <label>
                    Основание физического извлечения
                    <input
                      aria-label="Причина извлечения короба"
                      minLength={3}
                      maxLength={1000}
                      required
                      value={reason}
                      onChange={(e) => setReason(e.target.value)}
                    />
                  </label>
                )}
                <button className="button primary" disabled={!palletCode}>
                  <ScanLine size={17} />
                  {mode === 'verify'
                    ? 'Подтвердить короб'
                    : mode === 'remove'
                      ? 'Подтвердить извлечение'
                      : 'Добавить короб на паллету'}
                </button>
              </form>
              {mode === 'verify' && (
                <p>
                  Повторный скан уже проверенного короба не засчитывается. После изменения состава
                  проверка начинается заново.
                </p>
              )}
              <button
                className="button"
                disabled={
                  !palletCode || !p.members.length || p.body.close_scans.length !== p.members.length
                }
                onClick={() => execute('pallet.close')}
              >
                Закрыть паллету по проверенному составу
              </button>
            </>
          )}
          {p.status === 'closed' && can('pallet.reopen') && (
            <label>
              Основание вскрытия
              <input
                aria-label="Основание вскрытия паллеты"
                value={reason}
                maxLength={1000}
                onChange={(e) => setReason(e.target.value)}
              />
              <button
                className="button"
                disabled={!palletCode || reason.trim().length < 3}
                onClick={() => execute('pallet.reopen', { reason })}
              >
                Вскрыть паллету и отменить опись
              </button>
            </label>
          )}
          {['closed', 'loaded'].includes(p.status) && can('pallet.load') && (
            <form
              className="shipping-scan"
              onSubmit={(e) => {
                e.preventDefault();
                execute(p.status === 'loaded' ? 'pallet.unload' : 'pallet.load', {
                  loading_code: loadingCode,
                  reason,
                });
              }}
            >
              <label>
                Код загрузки машины
                <input
                  aria-label="Код машины для паллеты"
                  required
                  value={loadingCode}
                  onChange={(e) => setLoadingCode(e.target.value)}
                />
              </label>
              {p.status === 'loaded' && (
                <label>
                  Основание возврата из машины
                  <input
                    aria-label="Причина разгрузки паллеты"
                    required
                    minLength={3}
                    maxLength={1000}
                    value={reason}
                    onChange={(e) => setReason(e.target.value)}
                  />
                </label>
              )}
              <button className="button primary" disabled={!palletCode}>
                {p.status === 'loaded'
                  ? 'Подтвердить разгрузку паллеты'
                  : 'Подтвердить загрузку паллеты'}
              </button>
            </form>
          )}
          {p.status === 'open' && !p.members.length && can('trip.manage') && (
            <button
              className="button"
              disabled={!palletCode}
              onClick={() => {
                const reason = window.prompt('Основание отмены пустой паллеты');
                if (reason) execute('pallet.cancel', { reason });
              }}
            >
              Отменить пустую паллету
            </button>
          )}
        </fieldset>
      )}
      <div className="pallet-members">
        {p.members.map((m: Row) => (
          <div key={m.id}>
            <ScanLine size={17} />
            <div>
              <b className="mono">{m.barcode}</b>
              <button className="link" onClick={() => onDocument(m.order_id)}>
                {m.order_number}
              </button>
            </div>
            <span>{num(m.weight_g)} г</span>
            <span className="badge">
              {p.body.close_scans.includes(m.barcode) ? 'Проверен' : 'Нужен контроль'}
            </span>
          </div>
        ))}
      </div>
      {!p.members.length && (
        <p className="muted">Паллета пуста. Добавьте короба заказов этого рейса.</p>
      )}
      <div className="pallet-manifests">
        {p.manifests.map((m: Row) => (
          <div key={m.id}>
            <b>
              {m.status === 'valid' ? 'Актуальная опись' : 'Опись неактуальна'} · состав №{' '}
              {m.composition_version}
            </b>
            <small>
              {date(m.created)} {m.reason && ' · ' + m.reason}
            </small>
            <a
              className="link"
              target="_blank"
              rel="noreferrer"
              href={'/api/shipping/manifest/' + m.id + '/print'}
            >
              Открыть опись
            </a>
            <small className="mono">{m.sha256}</small>
          </div>
        ))}
      </div>
    </section>
  );
}
