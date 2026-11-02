import { FormEvent, useEffect, useRef, useState } from 'react';
import { Row, num } from '../../shared/lib/model';
import JsBarcode from 'jsbarcode';
import PickIncidents from './PickIncidents';
import ScanSimulator from '../devices/ScanSimulator';
import { clusterCodes } from '../devices/scanSimulation';
import '../../styles/cluster.css';
type Props = {
  data: Row;
  owner: string;
  warehouse: string;
  search: string;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => void;
  onDocument: (id: string) => void;
};
const phases: Record<string, string> = {
  queued: 'Ожидает комплектовщика',
  preparing: 'Проверка пустых карманов',
  picking: 'Отбор по карманам',
  shortage: 'Ожидает пересчёта и добора',
  ready_handoff: 'Доставьте на упаковку',
  offered: 'Передано к получению',
  at_station: 'Упаковка и отгрузка',
  completed: 'Тележка освобождена',
};
const stages: Record<string, string> = {
  reserved: 'В маршруте',
  picking: 'В отборе',
  cart_ready: 'Собрано в карман',
  offered: 'Ожидает упаковщика',
  receiving: 'Проверка состава',
  accepted: 'Получено упаковщиком',
  awaiting_pending_return: 'Вернуть единицу из рук',
  returning: 'Возврат при отмене',
  canceled: 'Отменён',
  released: 'Карман освобождён',
};
function Text({
  name,
  label,
  type = 'text',
  required = true,
  form,
  field,
}: {
  name: string;
  label: string;
  type?: string;
  required?: boolean;
  form: Row;
  field: (name: string, value: any) => void;
}) {
  return (
    <label>
      {label}
      <input
        type={type}
        value={form[name] || ''}
        onChange={(e) => field(name, e.target.value)}
        required={required}
        step={type === 'number' ? 'any' : undefined}
      />
    </label>
  );
}
function Check({
  name,
  label,
  form,
  field,
}: {
  name: string;
  label: string;
  form: Row;
  field: (name: string, value: any) => void;
}) {
  return (
    <label className="cluster-check">
      <input
        type="checkbox"
        checked={!!form[name]}
        onChange={(e) => field(name, e.target.checked)}
        required
      />
      {label}
    </label>
  );
}
export default function ClusterWorkspace({
  data,
  owner,
  warehouse,
  search,
  request,
  onChanged,
  onDocument,
}: Props) {
  const can = (p: string) => data.permissions.includes(p),
    uid = data.user.id,
    store = 'wos.cluster.pending.' + uid;
  const [listing, setListing] = useState<Row>({ items: [], carts: [] }),
    [selected, setSelected] = useState(() => {
      try {
        return (
          JSON.parse(localStorage.getItem(store) || 'null')?.id ||
          new URLSearchParams(location.search).get('cluster_id') ||
          ''
        );
      } catch {
        return '';
      }
    }),
    [detail, setDetail] = useState<Row | null>(null),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false),
    [pending, setPending] = useState<Row | null>(() => {
      try {
        return JSON.parse(localStorage.getItem(store) || 'null');
      } catch {
        return null;
      }
    }),
    [form, setForm] = useState<Row>({ quantity: '1' }),
    [orders, setOrders] = useState<string[]>([]),
    [cartId, setCartId] = useState(''),
    [mode, setMode] = useState('by_location'),
    [zone, setZone] = useState(''),
    [cartCode, setCartCode] = useState(''),
    [slotCodes, setSlotCodes] = useState(''),
    [cartTemp, setCartTemp] = useState('ambient'),
    [weight, setWeight] = useState('0'),
    [volume, setVolume] = useState('0');
  const [memberId, setMemberId] = useState('');
  const sequence = useRef(0),
    locked = useRef(false),
    input = useRef<HTMLInputElement>(null),
    selection = useRef(selected);
  selection.current = selected;
  const field = (name: string, value: any) => setForm((v) => ({ ...v, [name]: value }));
  async function refresh(id = selection.current) {
    const epoch = ++sequence.current;
    const [list, row] = await Promise.all([
      request('clusters'),
      id ? request('clusters/' + encodeURIComponent(id)) : Promise.resolve(null),
    ]);
    if (epoch !== sequence.current) return;
    setListing(list);
    setDetail(row);
  }
  useEffect(() => {
    refresh().catch((e) => setError(e.message));
  }, [selected, data.device.server_time]);
  useEffect(() => {
    setForm({ quantity: '1' });
    setMemberId('');
  }, [selected]);
  const executeAction = async (action: string, values: Row = {}, retry?: Row) => {
    if (locked.current || (!retry && pending)) return;
    locked.current = true;
    setBusy(true);
    setError('');
    const body = retry || {
      action: 'cluster.' + action,
      command_id: crypto.randomUUID(),
      ...(detail
        ? { id: selected, version: detail.document.version, lease: detail.run.lease }
        : {}),
      ...values,
    };
    try {
      localStorage.setItem(store, JSON.stringify(body));
    } catch {
      locked.current = false;
      setBusy(false);
      setError('Браузер не сохранил команду. Операция не отправлена; освободите хранилище.');
      return;
    }
    setPending(body);
    let accepted = false;
    try {
      const result = await request('command', body);
      accepted = true;
      localStorage.removeItem(store);
      setPending(null);
      setForm({ quantity: '1' });
      if (['cluster.create', 'cluster.claim'].includes(body.action) && result.id) {
        selection.current = result.id;
        setSelected(result.id);
      }
      await refresh(selection.current);
      onChanged();
      input.current?.focus();
      return result;
    } catch (e) {
      const failure = e as Error & { status?: number };
      if (accepted || (failure.status && failure.status < 500)) {
        localStorage.removeItem(store);
        setPending(null);
      }
      setError((accepted ? 'Операция сохранена; обновите сведения. ' : '') + failure.message);
      await refresh().catch(() => {});
    } finally {
      locked.current = false;
      setBusy(false);
    }
  };
  const act = async (action: string, values: Row = {}, retry?: Row) => {
    const perform = async () => {
      let saved: Row | null = null;
      try {
        saved = JSON.parse(localStorage.getItem(store) || 'null');
      } catch {
        setError('Не удалось прочитать незавершённую команду. Восстановите сохранение браузера.');
        return;
      }
      if (!retry && saved) {
        setPending(saved);
        setError('Сначала восстановите результат незавершённой команды.');
        return;
      }
      return executeAction(action, values, retry);
    };
    if (navigator.locks)
      return navigator.locks.request(store, { ifAvailable: true }, async (lock) => {
        if (!lock) {
          setError('Команда уже выполняется в другой вкладке. Дождитесь результата.');
          return;
        }
        return perform();
      });
    return perform();
  };
  useEffect(() => {
    const sync = (event: StorageEvent) => {
      if (event.key !== store) return;
      try {
        setPending(JSON.parse(event.newValue || 'null'));
        if (!event.newValue) refresh().catch(() => {});
      } catch {
        setError('Незавершённая команда в другой вкладке повреждена.');
      }
    };
    window.addEventListener('storage', sync);
    return () => window.removeEventListener('storage', sync);
  }, [store]);
  const active = detail?.run.active,
    doc = detail?.document,
    cur = detail?.cursor,
    cart = detail?.cart,
    mine = detail?.run.assignee === uid,
    member = detail?.members.find((m: Row) => m.id === memberId),
    station = data.locations.find((x: Row) => x.id === detail?.run.station_id),
    disabled = busy || !!pending;
  const query = search.trim().toLocaleLowerCase();
  const people: Row[] = detail?.participants || data.users.filter((u: Row) => u.active),
    wh = warehouse || data.warehouses[0]?.id,
    eligible = data.documents.filter(
      (d: Row) =>
        d.kind === 'order' &&
        ['new', 'waiting', 'picking'].includes(d.status) &&
        !d.body.cluster &&
        (!query || JSON.stringify(d).toLocaleLowerCase().includes(query)) &&
        (!owner || d.owner_id === owner) &&
        (!warehouse || d.warehouse_id === warehouse),
    ),
    jobs = listing.items.filter(
      (d: Row) =>
        (!owner || d.owner_id === owner) &&
        (!warehouse || d.warehouse_id === warehouse) &&
        (!query ||
          [
            d.number,
            JSON.stringify(listing.carts.find((c: Row) => c.id === d.cart_id)),
            ...data.documents
              .filter((o: Row) => o.body?.cluster?.id === d.id)
              .map((o: Row) => JSON.stringify(o)),
          ]
            .join(' ')
            .toLocaleLowerCase()
            .includes(query)),
    );
  function labelDownload(code: string) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    JsBarcode(svg, code, { format: 'CODE128', height: 65, displayValue: true });
    const blob = new Blob([new XMLSerializer().serializeToString(svg)], { type: 'image/svg+xml' }),
      url = URL.createObjectURL(blob),
      a = document.createElement('a');
    a.href = url;
    a.download = code + '.svg';
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  function submit(e: FormEvent, action: string, values: Row = {}) {
    e.preventDefault();
    act(action, { ...form, ...values });
  }
  const receiverValues = () => ({ member_id: member.id, receipt_lease: member.receipt_lease });
  return (
    <div className="cluster-workspace">
      <div className="cluster-intro">
        <div>
          <h2>Тележки и отбор по карманам</h2>
          <p>
            Источник → товар → карман заказа → проверка упаковщиком → отгрузка → пустая тележка.
          </p>
        </div>
        <a className="button" href="/help/cluster-picking.html" target="_blank">
          Как пройти маршрут
        </a>
        <button
          className="button"
          disabled={busy}
          onClick={() => refresh().catch((e) => setError(e.message))}
        >
          Обновить
        </button>
      </div>
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      {pending && (
        <div className="notice cluster-pending">
          <b>Ответ не подтверждён</b>
          <p>
            Повторите тот же запрос. Исходный номер команды сохранён; повтор не добавит ещё одну
            единицу.
          </p>
          <button className="button primary" disabled={busy} onClick={() => act('', {}, pending)}>
            Восстановить результат команды
          </button>
        </div>
      )}
      <label className="cluster-mobile-route">
        Маршрут
        <select value={selected} disabled={!!pending} onChange={(e) => setSelected(e.target.value)}>
          <option value="">Планирование и оборудование</option>
          {jobs.map((j: Row) => (
            <option key={j.id} value={j.id}>
              {j.number} · {phases[j.status]}
            </option>
          ))}
        </select>
      </label>
      <div className="cluster-layout">
        <aside className="cluster-sidebar card">
          <h3>Маршруты · {jobs.length}</h3>
          {jobs.map((job: Row) => (
            <button
              className={'cluster-job ' + (selected === job.id ? 'selected' : '')}
              key={job.id}
              disabled={!!pending}
              onClick={() => setSelected(job.id)}
            >
              <b>{job.number}</b>
              <span>{phases[job.status] || job.status}</span>
              <small>
                {listing.carts.find((x: Row) => x.id === job.cart_id)?.name} ·{' '}
                {data.owners.find((x: Row) => x.id === job.owner_id)?.name}
              </small>
            </button>
          ))}
          {!jobs.length && <p>В этой области маршрутов нет.</p>}
          <button
            className="button"
            disabled={!!pending}
            onClick={() => {
              setSelected('');
              setDetail(null);
            }}
          >
            Планирование и оборудование
          </button>
        </aside>
        <div className="cluster-main">
          {!selected ? (
            <>
              {can('cluster.plan') && (
                <form
                  className="card cluster-panel"
                  onSubmit={(e) => {
                    e.preventDefault();
                    act('create', { cart_id: cartId, order_ids: orders, mode, zone });
                  }}
                >
                  <h3>Выпустить маршрут</h3>
                  <div className="form-grid">
                    <label>
                      Свободная тележка
                      <select value={cartId} onChange={(e) => setCartId(e.target.value)} required>
                        <option value="">Выберите тележку</option>
                        {listing.carts
                          .filter(
                            (x: Row) => !x.busy && (!warehouse || x.warehouse_id === warehouse),
                          )
                          .map((x: Row) => (
                            <option key={x.id} value={x.id}>
                              {x.name} · {x.slots.length} карманов
                            </option>
                          ))}
                      </select>
                    </label>
                    <label>
                      Порядок маршрута
                      <select value={mode} onChange={(e) => setMode(e.target.value)}>
                        <option value="by_location">По адресам хранения</option>
                        <option value="by_order">По заказам</option>
                      </select>
                    </label>
                    <label>
                      Зона источников (необязательно)
                      <input value={zone} onChange={(e) => setZone(e.target.value)} />
                    </label>
                  </div>
                  <p>
                    Выберите заказы одного клиента и склада. Неначатые задания можно включить в
                    маршрут. Частичный выпуск при нехватке товара запрещён.
                  </p>
                  <div className="cluster-order-choices">
                    {eligible.map((o: Row) => (
                      <label className="cluster-check" key={o.id}>
                        <input
                          type="checkbox"
                          checked={orders.includes(o.id)}
                          onChange={(e) =>
                            setOrders((v) =>
                              e.target.checked ? [...v, o.id] : v.filter((id) => id !== o.id),
                            )
                          }
                        />
                        {o.number} · {data.owners.find((x: Row) => x.id === o.owner_id)?.name} ·{' '}
                        {o.body.lines?.length} строк
                      </label>
                    ))}
                  </div>
                  <button
                    className="button primary"
                    disabled={disabled || !orders.length || !cartId}
                  >
                    Выпустить {orders.length} заказов на тележку
                  </button>
                </form>
              )}
              {can('cluster.manage') && (
                <form
                  className="card cluster-panel"
                  onSubmit={(e) => {
                    e.preventDefault();
                    act('cart.register', {
                      warehouse_id: wh,
                      barcode: cartCode,
                      name: cartCode,
                      slots: slotCodes
                        .split(/[\n,;]+/)
                        .map((x) => x.trim())
                        .filter(Boolean),
                      temperature: cartTemp,
                      max_weight: weight,
                      max_volume: volume,
                    });
                  }}
                >
                  <h3>Зарегистрировать тележку и карманы</h3>
                  <div className="form-grid">
                    <label>
                      Склад
                      <select value={wh} onChange={() => {}} disabled>
                        <option value={wh}>
                          {data.warehouses.find((x: Row) => x.id === wh)?.name}
                        </option>
                      </select>
                    </label>
                    <label>
                      Штрихкод тележки
                      <input
                        value={cartCode}
                        onChange={(e) => setCartCode(e.target.value)}
                        placeholder="CART-01"
                        required
                      />
                    </label>
                    <label>
                      Коды карманов, каждый с новой строки
                      <textarea
                        value={slotCodes}
                        onChange={(e) => setSlotCodes(e.target.value)}
                        placeholder={'CART-01-P01\nCART-01-P02'}
                        required
                      />
                    </label>
                    <label>
                      Температурный режим
                      <select value={cartTemp} onChange={(e) => setCartTemp(e.target.value)}>
                        <option value="ambient">Обычный</option>
                        <option value="cold">Охлаждение</option>
                        <option value="frozen">Заморозка</option>
                      </select>
                    </label>
                    <label>
                      Максимальная масса, кг · 0 без ограничения
                      <input
                        type="number"
                        min="0"
                        step="any"
                        value={weight}
                        onChange={(e) => setWeight(e.target.value)}
                      />
                    </label>
                    <label>
                      Максимальный объём, м³ · 0 без ограничения
                      <input
                        type="number"
                        min="0"
                        step="any"
                        value={volume}
                        onChange={(e) => setVolume(e.target.value)}
                      />
                    </label>
                  </div>
                  <button className="button primary" disabled={disabled}>
                    Зарегистрировать оборудование
                  </button>
                </form>
              )}
              <section className="card cluster-panel">
                <h3>Оборудование и этикетки</h3>
                {listing.carts
                  .filter((c: Row) => !warehouse || c.warehouse_id === warehouse)
                  .map((c: Row) => (
                    <article className="cluster-equipment" key={c.id}>
                      <b>
                        {c.name} · {c.busy ? 'В работе' : 'Свободна'}
                      </b>
                      <div className="action-row">
                        {[c.barcode, ...c.slots.map((s: Row) => s.barcode)].map((code) => (
                          <button className="button" key={code} onClick={() => labelDownload(code)}>
                            Этикетка {code}
                          </button>
                        ))}
                      </div>
                      <small>
                        Скачайте SVG, напечатайте и закрепите на реальной тележке и карманах.
                        Физическая проверка выполняется сканированием.
                      </small>
                    </article>
                  ))}
              </section>
            </>
          ) : detail ? (
            <>
              <section className="card cluster-panel">
                <div className="cluster-heading">
                  <div>
                    <h2>
                      {doc.number} · {cart.name}
                    </h2>
                    <p>
                      {phases[doc.status]} · {detail.assignee_name || 'Не назначено'}
                      {station ? ' · ' + station.code : ''}
                    </p>
                  </div>
                  <span className="pill">{cart.barcode}</span>
                </div>
                <div className="cluster-pocket-grid">
                  {detail.members.map((m: Row) => (
                    <button
                      className={'cluster-pocket ' + (memberId === m.id ? 'selected' : '')}
                      key={m.id}
                      onClick={() => setMemberId(m.id)}
                      disabled={!!pending}
                    >
                      <strong>{m.slot_barcode}</strong>
                      <b>{m.order_number}</b>
                      <span>{stages[m.stage] || m.stage}</span>
                      <small>
                        {m.items
                          .map(
                            (i: Row) =>
                              i.product_snapshot.name +
                              ' · ' +
                              num(i.deposited) +
                              '/' +
                              num(i.original_quantity),
                          )
                          .join(' • ')}
                      </small>
                    </button>
                  ))}
                </div>
                {member && (
                  <div className="cluster-member">
                    <button className="button" onClick={() => onDocument(member.order_id)}>
                      Состав заказа, фото и характеристики
                    </button>
                    <p>
                      Карман: {member.slot_barcode} · {stages[member.stage]} · получатель:{' '}
                      {people.find((x: Row) => x.id === (member.processor_id || member.offered_to))
                        ?.name || 'Не назначен'}
                    </p>
                    {member.reserved.map((s: Row) => (
                      <p key={s.id}>
                        {data.products.find((p: Row) => p.id === s.product_id)?.name}:{' '}
                        {num(s.reserved_qty)} · партия {s.lot || '—'} · срок {s.expiry || '—'}{' '}
                        {s.serial}
                      </p>
                    ))}
                  </div>
                )}
              </section>
              {doc.status === 'queued' && can('cluster.execute') && (
                <form className="card cluster-panel" onSubmit={(e) => submit(e, 'claim')}>
                  <h3>Принять физическую тележку</h3>
                  <Text form={form} field={field} name="barcode" label="Скан тележки" />
                  <Check
                    form={form}
                    field={field}
                    name="physical_confirmed"
                    label="Тележку фактически принял"
                  />
                  <button className="button primary" disabled={disabled}>
                    Взять в работу
                  </button>
                </form>
              )}
              {mine &&
                can('cluster.execute') &&
                ['preparing', 'picking'].includes(doc.status) &&
                cur && (
                  <form
                    className="card cluster-panel cluster-scanner"
                    onSubmit={(e) => submit(e, cur.step === 'reverse' ? 'reverse.scan' : 'scan')}
                  >
                    <span className="cluster-step">Следующее физическое действие</span>
                    <h2>
                      {cur.step === 'verify_empty_slots'
                        ? 'Сканируйте пустой карман'
                        : cur.step === 'source'
                          ? 'Сканируйте адрес источника'
                          : cur.step === 'item'
                            ? 'Сканируйте товар'
                            : cur.step === 'slot'
                              ? 'Положите товар в назначенный карман и сканируйте его'
                              : cur.step === 'reverse'
                                ? 'Верните товар отменённого заказа'
                                : cur.step === 'return_pending'
                                  ? 'Верните единицу из рук на источник'
                                  : 'Маршрут завершён'}
                    </h2>
                    <div className="cluster-expected">
                      {cur.step === 'verify_empty_slots'
                        ? cur.remaining.map((s: Row) => s.barcode).join(' · ')
                        : cur.step === 'source'
                          ? cur.source_code
                          : cur.step === 'slot'
                            ? cur.slot_barcode
                            : cur.step === 'reverse'
                              ? cur.expected
                              : cur.product?.name}
                    </div>
                    {cur.item && (
                      <p>
                        Заказ {cur.item.order_number} · карман <b>{cur.slot_barcode}</b> · осталось{' '}
                        {num(cur.remaining)} {cur.product.unit}
                      </p>
                    )}
                    {cur.step !== 'return_pending' && (
                      <>
                        <label>
                          Скан
                          <input
                            ref={input}
                            autoFocus
                            autoComplete="off"
                            value={form.barcode || ''}
                            onChange={(e) => field('barcode', e.target.value)}
                            required
                          />
                          <ScanSimulator
                            label="Шаг отбора на тележке"
                            choices={clusterCodes(cur)}
                            disabled={busy || !!pending}
                            onScan={(code) => field('barcode', code)}
                          />
                        </label>
                        {cur.step === 'verify_empty_slots' && (
                          <Check
                            form={form}
                            field={field}
                            name="physical_empty"
                            label="Этот карман физически пуст"
                          />
                        )}
                        {['item', 'reverse'].includes(cur.step) && (
                          <div className="form-grid">
                            <Text
                              form={form}
                              field={field}
                              name="quantity"
                              type="number"
                              label="Количество (для весового товара)"
                            />
                            {cur.product?.tracking === 'lot' && (
                              <>
                                <Text
                                  form={form}
                                  field={field}
                                  name="lot"
                                  label="Фактическая партия"
                                />
                                <Text
                                  form={form}
                                  field={field}
                                  name="expiry"
                                  label="Фактический срок"
                                  type="date"
                                  required={false}
                                />
                              </>
                            )}
                          </div>
                        )}
                        <button className="button primary" disabled={disabled}>
                          Подтвердить скан
                        </button>
                      </>
                    )}
                  </form>
                )}
              {active &&
                cur?.step === 'reverse' &&
                doc.status !== 'picking' &&
                mine &&
                can('cluster.execute') && (
                  <form className="card cluster-panel" onSubmit={(e) => submit(e, 'reverse.scan')}>
                    <h3>Физический возврат отменённого заказа</h3>
                    <p>Следующий скан: {cur.expected}</p>
                    <Text
                      form={form}
                      field={field}
                      name="barcode"
                      label="Скан адреса / товара / назначения"
                    />
                    <Text
                      form={form}
                      field={field}
                      name="quantity"
                      type="number"
                      label="Количество"
                    />
                    <button className="button primary" disabled={disabled}>
                      Скан возврата
                    </button>
                  </form>
                )}
              {mine && can('cluster.execute') && doc.status === 'ready_handoff' && (
                <form
                  className="card cluster-panel"
                  onSubmit={(e) =>
                    submit(e, 'offer', { station_id: form.station_id, user_id: form.user_id })
                  }
                >
                  <h3>Доставить тележку на упаковку</h3>
                  <div className="form-grid">
                    <Text form={form} field={field} name="cart_barcode" label="Скан тележки" />
                    <label>
                      Рабочее место
                      <select
                        aria-label="Рабочее место"
                        value={form.station_id || ''}
                        onChange={(e) => field('station_id', e.target.value)}
                        required
                      >
                        <option value="">Выберите</option>
                        {data.locations
                          .filter(
                            (l: Row) => l.kind === 'packing' && l.warehouse_id === doc.warehouse_id,
                          )
                          .map((l: Row) => (
                            <option key={l.id} value={l.id}>
                              {l.code}
                            </option>
                          ))}
                      </select>
                    </label>
                    <Text
                      form={form}
                      field={field}
                      name="station_barcode"
                      label="Фактический скан адреса упаковки"
                    />
                    <label>
                      Получатель
                      <select
                        aria-label="Получатель"
                        value={form.user_id || ''}
                        onChange={(e) => field('user_id', e.target.value)}
                        required
                      >
                        <option value="">Выберите сотрудника</option>
                        {people.map((u: Row) => (
                          <option key={u.id} value={u.id}>
                            {u.name} · {data.roles[u.role]}
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>
                  <Check
                    form={form}
                    field={field}
                    name="physical_confirmed"
                    label="Тележка физически доставлена на выбранное место"
                  />
                  <button className="button primary" disabled={disabled}>
                    Передать к получению
                  </button>
                </form>
              )}
              {can('cluster.receive') &&
                member?.offered_to === uid &&
                ['offered', 'receiving'].includes(member.stage) && (
                  <form
                    className="card cluster-panel"
                    onSubmit={(e) =>
                      submit(
                        e,
                        member.stage === 'offered' ? 'receive.start' : 'receive.scan',
                        receiverValues(),
                      )
                    }
                  >
                    <h3>Проверка полученного кармана {member.slot_barcode}</h3>
                    {member.stage === 'offered' ? (
                      <>
                        <Text form={form} field={field} name="slot_barcode" label="Скан кармана" />
                        <Text
                          form={form}
                          field={field}
                          name="station_barcode"
                          label="Скан адреса упаковки"
                        />
                        <button className="button primary" disabled={disabled}>
                          Начать проверку состава
                        </button>
                      </>
                    ) : (
                      <>
                        <div className="form-grid">
                          <Text
                            form={form}
                            field={field}
                            name="barcode"
                            label="Скан товара / полного кода экземпляра"
                          />
                          <Text
                            form={form}
                            field={field}
                            name="quantity"
                            type="number"
                            label="Количество"
                          />
                          <label>
                            Конкретный остаток при совпадении кодов
                            <select
                              value={form.stock_id || ''}
                              onChange={(e) => field('stock_id', e.target.value)}
                            >
                              <option value="">Автоматически при однозначном совпадении</option>
                              {member.reserved.map((s: Row) => (
                                <option key={s.id} value={s.id}>
                                  {data.products.find((p: Row) => p.id === s.product_id)?.name} ·{' '}
                                  {s.lot} · {s.expiry} · {s.serial}
                                </option>
                              ))}
                            </select>
                          </label>
                          <Text
                            form={form}
                            field={field}
                            name="lot"
                            label="Фактическая партия"
                            required={false}
                          />
                          <Text
                            form={form}
                            field={field}
                            name="expiry"
                            label="Фактический срок"
                            type="date"
                            required={false}
                          />
                        </div>
                        <button className="button primary" disabled={disabled}>
                          Подтвердить единицу состава
                        </button>
                      </>
                    )}
                  </form>
                )}
              {can('cluster.receive') &&
                member?.offered_to === uid &&
                member.stage === 'receiving' && (
                  <form
                    className="card cluster-panel"
                    onSubmit={(e) => submit(e, 'receive.complete', receiverValues())}
                  >
                    <h3>Завершить фактическое получение</h3>
                    {detail.scans
                      .filter((s: Row) => s.member_id === member.id && s.kind === 'receive_item')
                      .map((s: Row) => (
                        <div className="cluster-scan-row" key={s.id}>
                          <span>
                            {s.barcode} · {s.quantity}
                            {s.voided ? ' · исправлен: ' + s.void_reason : ''}
                          </span>
                          {!s.voided && (
                            <button
                              type="button"
                              className="button"
                              disabled={disabled || !form.reason || form.reason.length < 3}
                              onClick={() =>
                                act('receive.void', {
                                  ...receiverValues(),
                                  scan_id: s.id,
                                  reason: form.reason,
                                })
                              }
                            >
                              Исправить скан
                            </button>
                          )}
                        </div>
                      ))}
                    <Text
                      form={form}
                      field={field}
                      name="reason"
                      label="Основание исправления скана (если нужно)"
                      required={false}
                    />
                    <div className="form-grid">
                      <Text
                        form={form}
                        field={field}
                        name="slot_barcode"
                        label="Повторный скан кармана"
                      />
                      <Text
                        form={form}
                        field={field}
                        name="station_barcode"
                        label="Повторный скан рабочего места"
                      />
                    </div>
                    <Check
                      form={form}
                      field={field}
                      name="physical_complete"
                      label="Весь состав физически проверен, товар находится в этом кармане"
                    />
                    <button className="button primary" disabled={disabled}>
                      Подписать акт получения и открыть упаковку
                    </button>
                  </form>
                )}
              {member?.stage === 'accepted' && member.processor_id === uid && can('pack.write') && (
                <a
                  className="button primary"
                  href={'/tsd?order_id=' + encodeURIComponent(member.order_id)}
                >
                  Упаковать заказ на ТСД
                </a>
              )}
              {active && (
                <details className="card cluster-panel">
                  <summary>Исключения, передача смены и освобождение</summary>
                  {(mine || can('tsd.supervise')) &&
                    can('cluster.execute') &&
                    Number(cur?.item?.pending) > 0 && (
                      <form onSubmit={(e) => submit(e, 'pending.return')}>
                        <h3>Физически вернуть считанную единицу на источник</h3>
                        <Text
                          form={form}
                          field={field}
                          name="source_barcode"
                          label="Повторный скан исходного адреса"
                        />
                        <Text
                          form={form}
                          field={field}
                          name="product_barcode"
                          label="Повторный скан того же товара"
                        />
                        <Text form={form} field={field} name="reason" label="Основание возврата" />
                        <Check
                          form={form}
                          field={field}
                          name="physical_confirmed"
                          label="Единица фактически возвращена на исходный адрес"
                        />
                        <button className="button" disabled={disabled}>
                          Подтвердить возврат из рук
                        </button>
                      </form>
                    )}
                  {mine &&
                    can('cluster.execute') &&
                    doc.status === 'picking' &&
                    cur?.step === 'item' && (
                      <form onSubmit={(e) => submit(e, 'shortage')}>
                        <h3>Товар не найден</h3>
                        <Text
                          form={form}
                          field={field}
                          name="source_barcode"
                          label="Повторный скан источника"
                        />
                        <Text
                          form={form}
                          field={field}
                          name="reason"
                          label="Что фактически отсутствует"
                        />
                        <Check
                          form={form}
                          field={field}
                          name="physical_checked"
                          label="Источник физически проверен; единиц в руках нет"
                        />
                        <button className="button" disabled={disabled}>
                          Зарегистрировать недостачу и независимый пересчёт
                        </button>
                      </form>
                    )}
                  {doc.status === 'shortage' && can('cluster.plan') && (
                    <button
                      className="button primary"
                      disabled={disabled}
                      onClick={() => act('resume')}
                    >
                      Продолжить после утверждённого пересчёта и выпуска добора
                    </button>
                  )}
                  {(mine || can('tsd.supervise')) &&
                    can('cluster.execute') &&
                    [
                      'preparing',
                      'picking',
                      'shortage',
                      'ready_handoff',
                      'offered',
                      'at_station',
                    ].includes(doc.status) && (
                      <form onSubmit={(e) => submit(e, 'handover')}>
                        <h3>Передать физическую тележку другому комплектовщику</h3>
                        {station && (
                          <Text
                            form={form}
                            field={field}
                            name="station_barcode"
                            label="Скан закреплённого рабочего места"
                          />
                        )}
                        <Text form={form} field={field} name="barcode" label="Скан тележки" />
                        <label>
                          Получатель
                          <select
                            aria-label="Получатель"
                            value={form.user_id || ''}
                            onChange={(e) => field('user_id', e.target.value)}
                            required
                          >
                            <option value="">Выберите</option>
                            {people.map((u: Row) => (
                              <option key={u.id} value={u.id}>
                                {u.name}
                              </option>
                            ))}
                          </select>
                        </label>
                        <Text form={form} field={field} name="reason" label="Основание передачи" />
                        <Check
                          form={form}
                          field={field}
                          name="physical_confirmed"
                          label="Тележка и все товары фактически переданы"
                        />
                        <button className="button" disabled={disabled}>
                          Передать и сменить сессию
                        </button>
                      </form>
                    )}
                  {member &&
                    can('cluster.plan') &&
                    can('tsd.supervise') &&
                    ['offered', 'receiving', 'accepted'].includes(member.stage) && (
                      <form
                        onSubmit={(e) => submit(e, 'processor.handover', { member_id: member.id })}
                      >
                        <h3>Передать получение / упаковку кармана</h3>
                        <Text form={form} field={field} name="slot_barcode" label="Скан кармана" />
                        <Text
                          form={form}
                          field={field}
                          name="station_barcode"
                          label="Скан рабочего места"
                        />
                        <label>
                          Новый упаковщик
                          <select
                            aria-label="Получатель"
                            value={form.user_id || ''}
                            onChange={(e) => field('user_id', e.target.value)}
                            required
                          >
                            <option value="">Выберите</option>
                            {people.map((u: Row) => (
                              <option key={u.id} value={u.id}>
                                {u.name}
                              </option>
                            ))}
                          </select>
                        </label>
                        <Text form={form} field={field} name="reason" label="Основание передачи" />
                        <Check
                          form={form}
                          field={field}
                          name="physical_confirmed"
                          label="Карман и текущая обработка физически переданы"
                        />
                        <button className="button" disabled={disabled}>
                          Передать обработку
                        </button>
                      </form>
                    )}
                  {can('cluster.empty') && (
                    <>
                      <form onSubmit={(e) => submit(e, 'slot.empty')}>
                        <h3>Освободить карман после отгрузки / возврата</h3>
                        <label>
                          Карман
                          <select
                            value={form.slot_id || ''}
                            onChange={(e) => field('slot_id', e.target.value)}
                            required
                          >
                            <option value="">Выберите</option>
                            {detail.slots.map((s: Row) => (
                              <option key={s.id} value={s.id}>
                                {s.barcode}
                                {doc.body.closed_slots?.includes(s.id) ? ' · уже проверен' : ''}
                              </option>
                            ))}
                          </select>
                        </label>
                        <Text form={form} field={field} name="cart_barcode" label="Скан тележки" />
                        <Text
                          form={form}
                          field={field}
                          name="slot_barcode"
                          label="Скан физически пустого кармана"
                        />
                        <Check
                          form={form}
                          field={field}
                          name="physical_empty"
                          label="Карман фактически пуст"
                        />
                        <button className="button" disabled={disabled}>
                          Подтвердить пустоту кармана
                        </button>
                      </form>
                      <form onSubmit={(e) => submit(e, 'close')}>
                        <h3>Закрыть маршрут</h3>
                        <p>
                          Каждый карман должен пройти проверку пустоты. Заказы должны быть отгружены
                          или отменены с фактическим возвратом.
                        </p>
                        <Text form={form} field={field} name="cart_barcode" label="Скан тележки" />
                        <Check
                          form={form}
                          field={field}
                          name="physical_empty"
                          label="Тележка и все карманы физически пусты"
                        />
                        <button className="button primary" disabled={disabled}>
                          Подписать акт освобождения тележки
                        </button>
                      </form>
                    </>
                  )}
                </details>
              )}
              <details className="card cluster-panel">
                <summary>
                  Физические сканы и неизменяемые акты · {detail.scans.length} /{' '}
                  {detail.acts.length}
                </summary>
                {detail.acts.map((a: Row) => (
                  <article key={a.id}>
                    <b>
                      {a.kind === 'receipt' ? 'Акт получения кармана' : 'Акт освобождения тележки'}
                    </b>
                    <p>
                      {a.created} · SHA-256 {a.sha256}
                    </p>
                    <button
                      className="button"
                      onClick={() => {
                        const blob = new Blob(
                            [
                              typeof a.snapshot === 'string'
                                ? a.snapshot
                                : JSON.stringify(a.snapshot, null, 2),
                            ],
                            { type: 'application/json' },
                          ),
                          url = URL.createObjectURL(blob),
                          link = document.createElement('a');
                        link.href = url;
                        link.download = a.id + '.json';
                        link.click();
                        setTimeout(() => URL.revokeObjectURL(url), 1000);
                      }}
                    >
                      Скачать исходный акт
                    </button>
                  </article>
                ))}
                {detail.scans.map((s: Row) => (
                  <p className="cluster-raw" key={s.id}>
                    {s.created} · {s.kind} · {s.barcode} · {s.quantity}
                    {s.voided ? ' · исправлен: ' + s.void_reason : ''}
                    {['handover', 'processor_handover'].includes(s.kind) && (
                      <small>
                        Получатель: {JSON.parse(s.details).next_name} ·{' '}
                        {JSON.parse(s.details).reason}
                      </small>
                    )}
                  </p>
                ))}
              </details>
            </>
          ) : (
            <p className="notice">Загружаем маршрут…</p>
          )}
        </div>
      </div>
      {can('task.read') && <PickIncidents data={data} request={request} onChanged={onChanged} />}
    </div>
  );
}
