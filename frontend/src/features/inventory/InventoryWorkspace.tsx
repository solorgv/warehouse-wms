import { FormEvent, useEffect, useRef, useState } from 'react';
import {
  ArrowLeft,
  ClipboardCheck,
  Plus,
  RefreshCw,
  ScanLine,
  ShieldCheck,
  Trash2,
  X,
} from 'lucide-react';
import { Row, num, date, quality, stockState } from '../../shared/lib/model';
import ScanSimulator from '../devices/ScanSimulator';
import { productCodes } from '../devices/scanSimulation';
type Props = {
  data: Row;
  owner: string;
  warehouse: string;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => Promise<void>;
  onProduct: (id: string) => void;
  onDocument: (id: string) => void;
};
const states: Record<string, string> = {
  counting: 'Пересчёт',
  review: 'Ожидает решения',
  completed: 'Утверждено',
  canceled: 'Отменено',
  pending: 'Не проверена',
  done: 'Проверена',
};
const initial = {
  quantity: '1',
  lot: '',
  expiry: '',
  serial: '',
  instance: '',
  lpn: '',
  quality: 'useful',
  state: 'stock',
};
export default function InventoryWorkspace({
  data,
  owner,
  warehouse,
  request,
  onChanged,
  onProduct,
  onDocument,
}: Props) {
  const [selected, setSelected] = useState(
      () => new URLSearchParams(location.search).get('inventory_id') || '',
    ),
    [current, setCurrent] = useState<Row | null>(null),
    [form, setForm] = useState<Row | null>(null),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false),
    [pending, setPending] = useState<Row | null>(null),
    [filter, setFilter] = useState('active'),
    [locationCode, setLocationCode] = useState(''),
    [barcode, setBarcode] = useState(''),
    [productId, setProductId] = useState(''),
    [productSearch, setProductSearch] = useState(''),
    [draft, setDraft] = useState<Row>(initial),
    [physical, setPhysical] = useState(false),
    [decision, setDecision] = useState(''),
    [handover, setHandover] = useState<Row | null>(null);
  const barcodeInput = useRef<HTMLInputElement>(null),
    can = (p: string) => data.permissions.includes(p),
    blocked = busy || !!pending,
    doc = current?.document,
    round = current?.round,
    owned = round?.operator_id === data.user.id && doc?.status === 'counting',
    activeLocation = current?.locations.find((l: Row) => l.id === round.active_location_id),
    product = data.products.find((p: Row) => p.id === productId),
    products = data.products.filter(
      (p: Row) => p.owner_id === doc?.owner_id && p.active && p.type !== 'service',
    ),
    shownProducts = products
      .filter(
        (p: Row) =>
          !productSearch ||
          (p.sku + ' ' + p.name).toLowerCase().includes(productSearch.toLowerCase()),
      )
      .slice(0, 200);
  const documents = data.documents.filter(
    (d: Row) =>
      d.kind === 'inventory' &&
      !d.body.unit_inventory_v1 &&
      (!owner || d.owner_id === owner) &&
      (!warehouse || d.warehouse_id === warehouse) &&
      (filter === 'all' ||
        (filter === 'active' && ['counting', 'review'].includes(d.status)) ||
        filter === d.status),
  );
  async function load(id = selected) {
    if (id) {
      const result = await request('inventory/' + id);
      setCurrent(result);
      return result;
    }
  }
  useEffect(() => {
    let alive = true;
    setCurrent(null);
    setError('');
    if (selected)
      request('inventory/' + selected)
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
  const latestScan = current ? current.round.id + ':' + current.scans.length : '';
  useEffect(() => {
    setBarcode('');
    setDraft((d) => ({ ...d, quantity: '1', serial: '', instance: '' }));
    if (latestScan) barcodeInput.current?.focus();
  }, [latestScan]);
  useEffect(() => {
    setPhysical(false);
    setLocationCode('');
    setBarcode('');
  }, [round?.active_location_id]);
  async function send(payload: Row) {
    setBusy(true);
    setError('');
    try {
      const result = await request('command', payload);
      setPending(null);
      if (payload.action === 'inventory.plan') {
        setForm(null);
        setSelected(result.id);
      } else {
        await load();
        if (payload.action === 'inventory.round.handover') setHandover(null);
      }
      await onChanged();
      return result;
    } catch (e) {
      const err = e as Error & { status?: number };
      if (err.status) setPending(null);
      if (err.status === 403) {
        setCurrent(null);
        await onChanged().catch(() => {});
      }
      setError(err.message);
      return null;
    } finally {
      setBusy(false);
    }
  }
  async function run(action: string, value: Row = {}) {
    if (blocked) return null;
    const payload = {
      action,
      command_id: crypto.randomUUID(),
      ...(doc ? { id: doc.id, version: doc.version } : {}),
      ...value,
    };
    setPending(payload);
    return send(payload);
  }
  function goodsCode(value: string) {
    setBarcode(value);
    const found = products.filter(
      (p: Row) => p.sku === value || p.barcodes.some((b: Row) => b.code === value),
    );
    if (found.length === 1) {
      const p = found[0],
        factor =
          p.sku === value ? '1' : p.barcodes.find((b: Row) => b.code === value)?.factor || '1';
      setProductId(p.id);
      setDraft((d) => ({ ...(p.id === productId ? d : initial), quantity: factor }));
    }
  }
  async function photo(file: File) {
    if (file.size > 8000000) {
      setError('Фотография должна быть до 8 МБ');
      return;
    }
    try {
      const value = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(',')[1]);
        reader.onerror = () => reject(new Error('Не удалось прочитать фотографию'));
        reader.readAsDataURL(file);
      });
      await run('inventory.photo', {
        name: file.name,
        data: value,
        caption: 'Раунд ' + round.number + (activeLocation ? ' · ' + activeLocation.code : ''),
      });
    } catch (e) {
      setError((e as Error).message);
    }
  }
  async function scan(e: FormEvent) {
    e.preventDefault();
    if (!product) return;
    await run('inventory.scan', {
      product_id: product.id,
      barcode,
      quantity: draft.quantity,
      lot: draft.lot,
      expiry: draft.expiry,
      lpn: draft.lpn,
      quality: draft.quality,
      state: draft.state,
      serial: draft.serial,
      mark_raw: product.tracking === 'marked' ? draft.instance : '',
      serial_barcode: draft.instance,
    });
  }
  const changed = current?.comparison?.filter((x: Row) => Number(x.delta) !== 0) || [],
    locationName = (id: string) => current?.locations.find((l: Row) => l.id === id)?.code || id;
  return (
    <div className="inventory-workspace">
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      {pending && !busy && (
        <div className="notice">
          <b>Ответ на команду не получен.</b>
          <p>Сохранённые данные можно безопасно подтвердить повтором той же команды.</p>
          <button className="button primary" onClick={() => send(pending)}>
            Повторить команду пересчёта
          </button>
        </div>
      )}
      {!selected ? (
        <>
          <div className="storage-intro">
            <ClipboardCheck size={27} />
            <div>
              <b>Инвентаризация с независимой проверкой</b>
              <p>Слепой ввод, пустые адреса, повторные раунды и отдельное утверждение коррекции.</p>
            </div>
            {can('inventory.manage') && (
              <button
                className="button primary"
                disabled={blocked}
                onClick={() => {
                  setError('');
                  setForm({
                    owner_id: owner || data.owners[0]?.id,
                    warehouse_id: warehouse || data.warehouses[0]?.id,
                    scope: 'zone',
                    zone: '',
                    location_ids: [],
                    mode: 'blocking',
                    recount_threshold: '0',
                    reason: '',
                    product_ids: [],
                    lot_filter: '',
                    serial_filter: '',
                  });
                }}
              >
                <Plus size={17} />
                Запланировать инвентаризацию
              </button>
            )}
          </div>
          <div className="inventory-filter">
            <select
              aria-label="Фильтр инвентаризаций"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            >
              <option value="active">Открытые</option>
              <option value="completed">Утверждённые</option>
              <option value="canceled">Отменённые</option>
              <option value="all">Все</option>
            </select>
            <button className="button" onClick={onChanged}>
              <RefreshCw size={16} />
              Обновить
            </button>
          </div>
          <div className="inventory-list">
            {documents.map((d: Row) => (
              <button
                className="card inventory-document"
                key={d.id}
                onClick={() => (d.body.inventory_v2 ? setSelected(d.id) : onDocument(d.id))}
              >
                <ClipboardCheck />
                <div>
                  <b>{d.number}</b>
                  <span>{data.owners.find((o: Row) => o.id === d.owner_id)?.name}</span>
                  <small>
                    {d.body.inventory_v2
                      ? (d.body.zone || d.body.location_ids.length + ' адресов') +
                        ' · ' +
                        (d.body.mode === 'blocking' ? 'с блокировкой' : 'контрольный режим') +
                        ' · раунд ' +
                        d.body.round
                      : 'Старый пересчёт одной ячейки'}
                  </small>
                </div>
                <span className="badge">{states[d.status] || d.status}</span>
                <small>{date(d.created)}</small>
              </button>
            ))}
          </div>
          {!documents.length && (
            <div className="empty">
              <ClipboardCheck />
              <h3>Пересчётов в этом отборе нет</h3>
              <p>
                Начальник смены выбирает область, а инвентаризатор подтверждает её фактический
                состав.
              </p>
            </div>
          )}
        </>
      ) : !current ? (
        <p>Загружаем инвентаризацию…</p>
      ) : (
        <>
          <div className="inventory-title">
            <button
              className="button"
              disabled={blocked}
              onClick={() => {
                setSelected('');
                setProductId('');
                setDraft(initial);
              }}
            >
              <ArrowLeft size={16} />К пересчётам
            </button>
            <div>
              <span className="eyebrow">
                {states[doc.status]} · раунд {round.number}
              </span>
              <h2>{doc.number}</h2>
              <p>
                {data.owners.find((o: Row) => o.id === doc.owner_id)?.name} ·{' '}
                {data.warehouses.find((w: Row) => w.id === doc.warehouse_id)?.name}
              </p>
            </div>
            <button
              className="button"
              disabled={busy}
              onClick={() => load().catch((e) => setError(e.message))}
            >
              <RefreshCw size={16} />
              Обновить раунд
            </button>
          </div>
          <div className="inventory-metrics">
            <div>
              <strong>
                {current.locations.filter((l: Row) => l.status === 'done').length} /{' '}
                {current.locations.length}
              </strong>
              <span>адресов проверено</span>
            </div>
            <div>
              <strong>{current.scans.filter((s: Row) => !s.voided).length}</strong>
              <span>видимых подтверждений</span>
            </div>
            <div>
              <strong>{doc.body.mode === 'blocking' ? 'Блокировка' : 'Контроль'}</strong>
              <span>
                {doc.body.mode === 'blocking'
                  ? 'движения выбранного клиента остановлены'
                  : 'движения проверяются перед проведением'}
              </span>
            </div>
          </div>
          {!current.snapshot_current && ['counting', 'review'].includes(doc.status) && (
            <div className="error">
              В области были движения после снимка. Провести этот результат нельзя: руководитель
              должен отменить задание и создать новый снимок.
            </div>
          )}
          {current.blind && (
            <div className="notice">
              <ShieldCheck size={18} />
              <span>
                Слепой пересчёт: учётные количества и результаты других исполнителей скрыты.
                Сканируйте весь фактически найденный товар и подтвердите каждый адрес, включая
                пустые.
              </span>
            </div>
          )}
          <section className="card inventory-section">
            <div className="inventory-title">
              <h3>Исполнитель раунда</h3>
              <span>{round.operator_name || 'Не назначен'}</span>
            </div>
            <div className="inventory-actions">
              {can('inventory.count') &&
                doc.status === 'counting' &&
                (!round.operator_id || round.operator_id === data.user.id) && (
                  <button
                    className="button primary"
                    disabled={blocked}
                    onClick={() => run('inventory.round.claim')}
                  >
                    {round.operator_id ? 'Подтвердить продолжение раунда' : 'Взять раунд на себя'}
                  </button>
                )}
              {can('inventory.manage') && doc.status === 'counting' && (
                <button
                  className="button"
                  disabled={blocked}
                  onClick={() =>
                    setHandover({ user_id: '', reason: '', physical_confirmed: false })
                  }
                >
                  Назначить / передать область
                </button>
              )}
            </div>
          </section>
          <section className="card inventory-section">
            <h3>Адреса пересчёта</h3>
            <div className="inventory-locations">
              {current.locations.map((l: Row) => (
                <div
                  className={
                    'inventory-address ' + (l.id === round.active_location_id ? 'selected' : '')
                  }
                  key={l.id}
                >
                  <b>{l.code}</b>
                  <span>{l.zone}</span>
                  <span className="badge">{states[l.status] || 'Проверяется'}</span>
                  {owned && l.status === 'done' && (
                    <button
                      className="link"
                      disabled={blocked}
                      onClick={() => {
                        const barcode = window.prompt('Сканируйте адрес для исправления');
                        if (!barcode) return;
                        const reason = window.prompt('Основание повторного открытия адреса');
                        if (reason)
                          run('inventory.location.reopen', { location_id: l.id, barcode, reason });
                      }}
                    >
                      Исправить со сканом
                    </button>
                  )}
                </div>
              ))}
            </div>
            {owned && (
              <form
                className="inventory-scan-address"
                onSubmit={async (e) => {
                  e.preventDefault();
                  if (await run('inventory.location.select', { barcode: locationCode }))
                    setPhysical(false);
                }}
              >
                <label>
                  Скан адреса из задания
                  <input
                    aria-label="Скан адреса инвентаризации"
                    value={locationCode}
                    required
                    disabled={blocked}
                    autoComplete="off"
                    onChange={(e) => setLocationCode(e.target.value)}
                  />
                  <ScanSimulator
                    label="Адрес пересчёта"
                    choices={current.locations.map((l: Row) => ({ code: l.code, label: l.code }))}
                    disabled={blocked}
                    onScan={setLocationCode}
                  />
                </label>
                <button className="button primary" disabled={blocked}>
                  <ScanLine size={17} />
                  Начать проверку адреса
                </button>
              </form>
            )}
          </section>
          {owned && activeLocation && (
            <section className="card inventory-section">
              <div className="inventory-title">
                <h3>Товар в {activeLocation.code}</h3>
                <span className="pill">Учётное количество скрыто</span>
              </div>
              <fieldset disabled={blocked}>
                <form onSubmit={scan}>
                  <div className="form-grid">
                    <label className="wide">
                      Скан артикула или зарегистрированного штрихкода
                      <input
                        ref={barcodeInput}
                        aria-label="Штрихкод товара инвентаризации"
                        value={barcode}
                        required
                        autoComplete="off"
                        onChange={(e) => goodsCode(e.target.value)}
                      />
                      <ScanSimulator
                        label="Товар пересчёта"
                        choices={productCodes(shownProducts)}
                        disabled={blocked}
                        onScan={goodsCode}
                      />
                    </label>
                    <label>
                      Поиск карточки
                      <input
                        aria-label="Поиск карточки для пересчёта"
                        value={productSearch}
                        placeholder="Артикул или название…"
                        onChange={(e) => setProductSearch(e.target.value)}
                      />
                    </label>
                    <label>
                      Карточка найденного товара
                      <select
                        aria-label="Товар инвентаризации"
                        value={productId}
                        required
                        onChange={(e) => {
                          setProductId(e.target.value);
                          setDraft(initial);
                        }}
                      >
                        <option value="">Сканируйте код или выберите карточку</option>
                        {product && !shownProducts.some((p: Row) => p.id === product.id) && (
                          <option value={product.id}>
                            {product.sku} · {product.name}
                          </option>
                        )}
                        {shownProducts.map((p: Row) => (
                          <option key={p.id} value={p.id}>
                            {p.sku} · {p.name}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Фактическое количество {product ? '(' + product.unit + ')' : ''}
                      <input
                        aria-label="Количество при пересчёте"
                        type="number"
                        min={product?.unit === 'шт' ? '1' : '0.000001'}
                        step={product?.unit === 'шт' ? '1' : 'any'}
                        required
                        value={draft.quantity}
                        onChange={(e) => setDraft({ ...draft, quantity: e.target.value })}
                      />
                    </label>
                    <label>
                      Короб / LPN
                      <input
                        aria-label="LPN при пересчёте"
                        maxLength={2000}
                        value={draft.lpn}
                        onChange={(e) => setDraft({ ...draft, lpn: e.target.value })}
                      />
                    </label>
                    {product?.tracking === 'lot' && (
                      <label>
                        Партия
                        <input
                          aria-label="Партия при пересчёте"
                          required
                          value={draft.lot}
                          onChange={(e) => setDraft({ ...draft, lot: e.target.value })}
                        />
                      </label>
                    )}
                    <label>
                      Годен до
                      <input
                        aria-label="Срок годности при пересчёте"
                        type="date"
                        required={!!product?.expiry_required}
                        value={draft.expiry}
                        onChange={(e) => setDraft({ ...draft, expiry: e.target.value })}
                      />
                    </label>
                    {['serial', 'marked'].includes(product?.tracking) && (
                      <>
                        <label>
                          Серийный номер
                          <input
                            aria-label="Серия при пересчёте"
                            required
                            value={draft.serial}
                            onChange={(e) => setDraft({ ...draft, serial: e.target.value })}
                          />
                        </label>
                        <label className="wide">
                          {product.tracking === 'marked'
                            ? 'Полный скан маркировки с разделителями'
                            : 'Подтверждающий скан серийного номера'}
                          <input
                            aria-label="Полный код экземпляра при пересчёте"
                            required
                            value={draft.instance}
                            onChange={(e) => setDraft({ ...draft, instance: e.target.value })}
                          />
                        </label>
                      </>
                    )}
                    <label>
                      Качество
                      <select
                        aria-label="Качество при пересчёте"
                        value={draft.quality}
                        onChange={(e) => setDraft({ ...draft, quality: e.target.value })}
                      >
                        {Object.entries(quality).map(([id, name]) => (
                          <option key={id} value={id}>
                            {name}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Фонд
                      <select
                        aria-label="Фонд при пересчёте"
                        value={draft.state}
                        onChange={(e) => setDraft({ ...draft, state: e.target.value })}
                      >
                        {Object.entries(stockState).map(([id, name]) => (
                          <option key={id} value={id}>
                            {name}
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>
                  <button className="button primary" disabled={!product || blocked}>
                    <ScanLine size={17} />
                    Записать фактический товар
                  </button>
                </form>
                <div className="inventory-complete-address">
                  <label className="check-label">
                    <input
                      type="checkbox"
                      aria-label="Адрес полностью проверен"
                      checked={physical}
                      onChange={(e) => setPhysical(e.target.checked)}
                    />
                    Весь адрес физически проверен; всё найденное записано, отсутствие товара
                    подтверждено.
                  </label>
                  <button
                    className="button"
                    disabled={!physical || blocked}
                    onClick={() => run('inventory.location.finish', { physical_complete: true })}
                  >
                    Завершить проверку адреса
                  </button>
                </div>
              </fieldset>
            </section>
          )}
          {!!current.scans.length && (
            <section className="card inventory-section">
              <h3>Сохранённые сканы текущего раунда</h3>
              <div className="inventory-scan-list">
                {current.scans.map((scan: Row) => (
                  <div className={scan.voided ? 'voided' : ''} key={scan.id}>
                    <div>
                      <button className="link" onClick={() => onProduct(scan.product_id)}>
                        {scan.product_snapshot.name}
                      </button>
                      <small>
                        {scan.product_snapshot.sku} · {locationName(scan.location_id)}
                        {scan.analytics.lot ? ' · партия ' + scan.analytics.lot : ''}
                        {scan.analytics.serial ? ' · серия ' + scan.analytics.serial : ''}
                      </small>
                      {scan.analytics.mark_raw && <code>{scan.analytics.mark_raw}</code>}
                      {scan.voided && <small>Отменён: {scan.reason}</small>}
                    </div>
                    <b>
                      {num(scan.quantity)} {scan.product_snapshot.unit}
                    </b>
                    {owned &&
                      !scan.voided &&
                      current.locations.find((l: Row) => l.id === scan.location_id)?.status !==
                        'done' && (
                        <button
                          className="icon-button"
                          aria-label={'Отменить скан ' + scan.id}
                          disabled={blocked}
                          onClick={() => {
                            const reason = window.prompt('Основание отмены ошибочного скана');
                            if (reason) run('inventory.scan.void', { scan_id: scan.id, reason });
                          }}
                        >
                          <Trash2 size={16} />
                        </button>
                      )}
                  </div>
                ))}
              </div>
            </section>
          )}
          <section className="card inventory-section">
            <h3>Фотографии раунда {round.number}</h3>
            <p>
              Фотографии предыдущих раундов скрыты от независимого исполнителя. После утверждения их
              ссылки и контрольные суммы сохраняются в протоколе.
            </p>
            {owned && (
              <label className="inventory-photo-input">
                Добавить фото адреса или найденного товара
                <input
                  aria-label="Фотография раунда инвентаризации"
                  type="file"
                  accept="image/png,image/jpeg,image/webp"
                  capture="environment"
                  disabled={blocked}
                  onChange={async (e) => {
                    const file = e.target.files?.[0];
                    if (file) await photo(file);
                    e.target.value = '';
                  }}
                />
              </label>
            )}
            <div className="inventory-photos">
              {current.photos?.map((m: Row) => (
                <article key={m.id}>
                  <a href={m.url} target="_blank" rel="noreferrer">
                    <img src={m.thumbnail_url} alt={m.caption || m.name} />
                  </a>
                  <small>{m.caption || m.name}</small>
                  {owned && (
                    <button
                      className="link"
                      disabled={blocked}
                      onClick={() => {
                        const reason = window.prompt(
                          'Основание снятия фотографии из активного протокола',
                        );
                        if (reason) run('inventory.photo.archive', { media_id: m.id, reason });
                      }}
                    >
                      Снять фото с основанием
                    </button>
                  )}
                </article>
              ))}
            </div>
          </section>
          {owned && (
            <button
              className="button primary"
              disabled={
                blocked ||
                !current.snapshot_current ||
                current.locations.some((l: Row) => l.status !== 'done')
              }
              onClick={() => run('inventory.round.submit')}
            >
              Передать раунд на проверку
            </button>
          )}
          {current.comparison && (
            <section className="card inventory-section">
              <h3>Сверка раунда {round.number}</h3>
              <p>
                {changed.length} строк с расхождениями. Порог обязательного повторного раунда:{' '}
                {num(doc.body.recount_threshold)} в единице каждой строки. Излишек и найденное
                имущество после проведения поступают в карантин до решения по качеству.
              </p>
              <Comparison
                rows={current.comparison}
                locationName={locationName}
                onProduct={onProduct}
              />
              {current.previous_rounds.map((r: Row) => (
                <details key={r.id}>
                  <summary>
                    Предыдущий раунд {r.number} · {date(r.submitted_at)}
                  </summary>
                  <Comparison
                    rows={r.comparison}
                    locationName={locationName}
                    onProduct={onProduct}
                  />
                </details>
              ))}
            </section>
          )}
          {doc.status === 'review' && (can('inventory.manage') || can('inventory.approve')) && (
            <section className="card inventory-section">
              <h3>Решение по пересчёту</h3>
              <label>
                Основание решения
                <textarea
                  aria-label="Основание решения по инвентаризации"
                  minLength={3}
                  maxLength={1000}
                  value={decision}
                  disabled={blocked}
                  onChange={(e) => setDecision(e.target.value)}
                />
              </label>
              <div className="inventory-actions">
                {can('inventory.manage') && (
                  <button
                    className="button"
                    disabled={blocked || decision.trim().length < 3 || !current.snapshot_current}
                    onClick={() => run('inventory.recount', { reason: decision })}
                  >
                    Назначить независимый повторный раунд
                  </button>
                )}
                {current.can_approve && (
                  <button
                    className="button primary"
                    disabled={blocked || decision.trim().length < 3 || !current.snapshot_current}
                    onClick={() => run('inventory.approve', { reason: decision })}
                  >
                    Утвердить коррекцию по этому раунду
                  </button>
                )}
              </div>
              {can('inventory.approve') && !current.can_approve && (
                <p>Вы участвовали в пересчёте. Утверждение выполнит другой сотрудник.</p>
              )}
            </section>
          )}
          {current.act && (
            <div className="notice">
              <b>Протокол утверждён · {date(current.act.created)}</b>
              <p>Исходный снимок, все раунды и решения сохранены в акте.</p>
              <a
                className="button"
                href={'/api/inventory-act/' + current.act.id + '/print'}
                target="_blank"
                rel="noreferrer"
              >
                Открыть акт инвентаризации
              </a>
              <a className="button" href={'/api/inventory-act/' + current.act.id}>
                Снимок JSON
              </a>
              <small className="inventory-hash">SHA-256: {current.act.sha256}</small>
            </div>
          )}
          {can('inventory.manage') && ['counting', 'review'].includes(doc.status) && (
            <button
              className="button"
              disabled={blocked}
              onClick={() => {
                const reason = window.prompt(
                  'Основание отмены. Снимок и все сканы сохранятся; блокировка адресов будет снята.',
                );
                if (reason) run('inventory.cancel', { reason });
              }}
            >
              Отменить задание и освободить область
            </button>
          )}
        </>
      )}
      {form && (
        <div className="modal-overlay">
          <section className="modal wide-modal">
            <div className="modal-head">
              <h2>План инвентаризации</h2>
              <button
                className="icon-button"
                aria-label="Закрыть план инвентаризации"
                disabled={blocked}
                onClick={() => setForm(null)}
              >
                <X />
              </button>
            </div>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                run('inventory.plan', {
                  owner_id: form.owner_id,
                  warehouse_id: form.warehouse_id,
                  mode: form.mode,
                  recount_threshold: form.recount_threshold,
                  reason: form.reason,
                  product_ids: form.product_ids,
                  lot_filter: form.lot_filter,
                  serial_filter: form.serial_filter,
                  ...(form.scope === 'zone'
                    ? { zone: form.zone }
                    : { location_ids: form.location_ids }),
                });
              }}
            >
              <fieldset className="form-body" disabled={blocked}>
                <div className="form-grid">
                  <label>
                    Клиент
                    <select
                      aria-label="Клиент инвентаризации"
                      value={form.owner_id}
                      onChange={(e) =>
                        setForm({
                          ...form,
                          owner_id: e.target.value,
                          product_ids: [],
                          lot_filter: '',
                          serial_filter: '',
                        })
                      }
                    >
                      {data.owners.map((o: Row) => (
                        <option key={o.id} value={o.id}>
                          {o.name}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    Склад
                    <select
                      aria-label="Склад инвентаризации"
                      value={form.warehouse_id}
                      onChange={(e) =>
                        setForm({
                          ...form,
                          warehouse_id: e.target.value,
                          location_ids: [],
                          zone: '',
                        })
                      }
                    >
                      {data.warehouses.map((w: Row) => (
                        <option key={w.id} value={w.id}>
                          {w.name}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    Область
                    <select
                      aria-label="Тип области инвентаризации"
                      value={form.scope}
                      onChange={(e) => setForm({ ...form, scope: e.target.value })}
                    >
                      <option value="zone">Вся зона, включая пустые адреса</option>
                      <option value="locations">Выбранные адреса</option>
                    </select>
                  </label>
                  <label>
                    Режим
                    <select
                      aria-label="Режим инвентаризации"
                      value={form.mode}
                      onChange={(e) => setForm({ ...form, mode: e.target.value })}
                    >
                      <option value="blocking">Блокировать движения клиента в области</option>
                      <option value="control">
                        Контроль без блокировки; запрет устаревшего снимка
                      </option>
                    </select>
                  </label>
                  {form.scope === 'zone' ? (
                    <label className="wide">
                      Зона
                      <select
                        aria-label="Зона инвентаризации"
                        required
                        value={form.zone}
                        onChange={(e) => setForm({ ...form, zone: e.target.value })}
                      >
                        <option value="">Выберите зону</option>
                        {[
                          ...new Set<string>(
                            data.locations
                              .filter(
                                (l: Row) =>
                                  l.warehouse_id === form.warehouse_id && l.kind !== 'virtual',
                              )
                              .map((l: Row) => l.zone),
                          ),
                        ].map((z: string) => (
                          <option key={z}>{z}</option>
                        ))}
                      </select>
                    </label>
                  ) : (
                    <div className="wide inventory-location-options">
                      {data.locations
                        .filter(
                          (l: Row) =>
                            l.warehouse_id === form.warehouse_id &&
                            l.kind !== 'virtual' &&
                            !l.blocked,
                        )
                        .map((l: Row) => (
                          <label className="check-label" key={l.id}>
                            <input
                              type="checkbox"
                              checked={form.location_ids.includes(l.id)}
                              onChange={(e) =>
                                setForm({
                                  ...form,
                                  location_ids: e.target.checked
                                    ? [...form.location_ids, l.id]
                                    : form.location_ids.filter((id: string) => id !== l.id),
                                })
                              }
                            />
                            {l.code} · {l.zone}
                          </label>
                        ))}
                    </div>
                  )}
                  <label className="wide">
                    Выборочный пересчёт по SKU
                    <select
                      aria-label="Выборочные SKU инвентаризации"
                      multiple
                      size={5}
                      value={form.product_ids}
                      onChange={(e) =>
                        setForm({
                          ...form,
                          product_ids: Array.from(e.target.selectedOptions).map((o) => o.value),
                        })
                      }
                    >
                      {data.products
                        .filter(
                          (p: Row) =>
                            p.owner_id === form.owner_id && p.active && p.type !== 'service',
                        )
                        .map((p: Row) => (
                          <option key={p.id} value={p.id}>
                            {p.sku} · {p.name}
                          </option>
                        ))}
                    </select>
                    <small>
                      Без выбора — все товары клиента в области. При блокирующем режиме
                      останавливаются движения клиента во всех выбранных адресах.
                    </small>
                  </label>
                  <label>
                    Только партия
                    <input
                      aria-label="Фильтр партии инвентаризации"
                      value={form.lot_filter}
                      maxLength={2000}
                      onChange={(e) => setForm({ ...form, lot_filter: e.target.value })}
                    />
                  </label>
                  <label>
                    Только экземпляр / серия
                    <input
                      aria-label="Фильтр серии инвентаризации"
                      value={form.serial_filter}
                      maxLength={2000}
                      onChange={(e) => setForm({ ...form, serial_filter: e.target.value })}
                    />
                  </label>
                  <label>
                    Порог обязательного повторного раунда
                    <input
                      aria-label="Порог повторного пересчёта"
                      type="number"
                      min="0"
                      step="any"
                      required
                      value={form.recount_threshold}
                      onChange={(e) => setForm({ ...form, recount_threshold: e.target.value })}
                    />
                    <small>
                      0 — любой ненулевой результат расхождения требует второго исполнителя.
                    </small>
                  </label>
                  <label className="wide">
                    Основание
                    <textarea
                      aria-label="Основание плана инвентаризации"
                      required
                      minLength={3}
                      maxLength={1000}
                      value={form.reason}
                      onChange={(e) => setForm({ ...form, reason: e.target.value })}
                    />
                  </label>
                </div>
                {error && <div className="error">{error}</div>}
              </fieldset>
              <div className="modal-foot">
                <button
                  className="button primary"
                  disabled={blocked || (form.scope === 'locations' && !form.location_ids.length)}
                >
                  Создать снимок и задание
                </button>
              </div>
            </form>
          </section>
        </div>
      )}
      {handover && current && (
        <div className="modal-overlay">
          <section className="modal">
            <div className="modal-head">
              <h2>Назначение / передача области</h2>
              <button
                className="icon-button"
                disabled={blocked}
                aria-label="Закрыть передачу инвентаризации"
                onClick={() => setHandover(null)}
              >
                <X />
              </button>
            </div>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                run('inventory.round.handover', handover);
              }}
            >
              <fieldset className="form-body" disabled={blocked}>
                <p>
                  Сохраняются сканы и проверенные адреса. Прежний исполнитель теряет возможность
                  вводить данные. В повторный раунд допускаются сотрудники, не участвовавшие ранее и
                  не видевшие предыдущий результат.
                </p>
                <label>
                  Новый исполнитель
                  <select
                    aria-label="Получатель области пересчёта"
                    required
                    value={handover.user_id}
                    onChange={(e) => setHandover({ ...handover, user_id: e.target.value })}
                  >
                    <option value="">Выберите сотрудника</option>
                    {current.eligible_assignees
                      .filter((a: Row) => a.id !== round.operator_id)
                      .map((a: Row) => (
                        <option key={a.id} value={a.id}>
                          {a.name} · {a.role_name}
                        </option>
                      ))}
                  </select>
                </label>
                <label>
                  Основание
                  <textarea
                    aria-label="Основание передачи пересчёта"
                    required
                    minLength={3}
                    maxLength={1000}
                    value={handover.reason}
                    onChange={(e) => setHandover({ ...handover, reason: e.target.value })}
                  />
                </label>
                <label className="check-label">
                  <input
                    type="checkbox"
                    aria-label="Передача области физически подтверждена"
                    required
                    checked={handover.physical_confirmed}
                    onChange={(e) =>
                      setHandover({ ...handover, physical_confirmed: e.target.checked })
                    }
                  />
                  Область и незавершённый результат физически переданы сотруднику.
                </label>
                {error && <div className="error">{error}</div>}
              </fieldset>
              <div className="modal-foot">
                <button className="button primary" disabled={blocked}>
                  Подтвердить передачу области
                </button>
              </div>
            </form>
          </section>
        </div>
      )}
    </div>
  );
}

function Comparison({
  rows,
  locationName,
  onProduct,
}: {
  rows: Row[];
  locationName: (id: string) => string;
  onProduct: (id: string) => void;
}) {
  return (
    <div className="inventory-comparison">
      <table>
        <thead>
          <tr>
            <th>Адрес / товар</th>
            <th>Учёт</th>
            <th>Факт</th>
            <th>Отклонение</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((x: Row) => (
            <tr key={x.key}>
              <td>
                <b>{locationName(x.location_id)}</b>
                <button className="link" onClick={() => onProduct(x.analytics.product_id)}>
                  {x.product_snapshot.sku} · {x.product_snapshot.name}
                </button>
                <small>
                  {[x.analytics.lot, x.analytics.expiry, x.analytics.serial, x.analytics.lpn]
                    .filter(Boolean)
                    .join(' · ')}{' '}
                  · {quality[x.analytics.quality]} · {stockState[x.analytics.state]}
                </small>
              </td>
              <td>{num(x.expected)}</td>
              <td>{num(x.actual)}</td>
              <td className={Number(x.delta) ? 'inventory-discrepancy' : ''}>
                {num(x.delta)} {x.product_snapshot.unit}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {!rows.length && <p>Товарных строк нет: все выбранные адреса подтверждены пустыми.</p>}
    </div>
  );
}
