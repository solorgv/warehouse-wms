import { FormEvent, useContext, useEffect, useRef, useState } from 'react';
import {
  ScanLine,
  Package,
  ArrowDownToLine,
  CheckCircle2,
  RefreshCw,
  Trash2,
  ArrowLeft,
  Info,
  AlertTriangle,
  Camera,
} from 'lucide-react';
import { useOperationCommand } from '../../shared/hooks/useOperationCommand';
import { Row, num, date, tracking } from '../../shared/lib/model';
import PackingRulePanel from '../packing/PackingRulePanel';
import PackingInstructions from '../packing/PackingInstructions';
import MultiPlacePacking from '../packing/MultiPlacePacking';
import TsdHandover from './TsdHandover';
import ScanSimulator, { ScannerContext } from './ScanSimulator';
import { packingCodes, productCodes, receiptCanScan } from './scanSimulation';

type Props = {
  onActivity?: (active: boolean) => void;
  data: Row;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => Promise<void>;
  onProduct: (id: string) => void;
  onDocument: (id: string) => void;
};
export default function TsdSessions({
  data,
  request,
  onChanged,
  onProduct,
  onDocument,
  onActivity,
}: Props) {
  const simulated = useContext(ScannerContext);
  const syncLock = useRef(false);
  const [syncBusy, setSyncBusy] = useState(false);
  const [packingInputs, setPackingInputs] = useState<Row>({});
  const [handover, setHandover] = useState(false),
    [multi, setMulti] = useState(true),
    [kind, setKind] = useState(
      new URLSearchParams(location.search).has('order_id')
        ? 'packing'
        : new URLSearchParams(location.search).has('receipt_id')
          ? 'receipt'
          : data.permissions.includes('receipt.post')
            ? 'receipt'
            : 'packing',
    ),
    [documentId, setDocumentId] = useState(
      new URLSearchParams(location.search).get('receipt_id') ||
        new URLSearchParams(location.search).get('order_id') ||
        '',
    ),
    [sessions, setSessions] = useState<Row[]>([]),
    [session, setSession] = useState<Row | null>(null),
    [productId, setProductId] = useState(''),
    [barcode, setBarcode] = useState(''),
    [draft, setDraft] = useState<Row>({ quantity: '1', quality: 'useful', state: 'stock' }),
    [locationCode, setLocationCode] = useState(''),
    [packCode, setPackCode] = useState(''),
    [packQuantity, setPackQuantity] = useState('1'),
    [weight, setWeight] = useState(''),
    [material, setMaterial] = useState('Короб'),
    [error, setError] = useState('');
  const productInput = useRef<HTMLInputElement>(null),
    packInput = useRef<HTMLInputElement>(null);
  const foreign = !!session && session.user_id !== data.user.id;
  const can = (p: string) => data.permissions.includes(p),
    doc = data.documents.find((d: Row) => d.id === (session?.document_id || documentId));
  const product = data.products.find((p: Row) => p.id === productId);
  const ownerProducts = data.products.filter(
    (p: Row) => p.owner_id === doc?.owner_id && p.active && p.type !== 'service',
  );
  const products = ownerProducts.filter((p: Row) =>
    doc?.body.lines?.some((line: Row) => line.product_id === p.id),
  );
  useEffect(() => {
    onActivity?.(!!session && session.status === 'open');
    return () => onActivity?.(false);
  }, [session?.id, session?.status, onActivity]);
  async function list() {
    const result = await request('tsd/sessions');
    setSessions(result.items);
  }
  async function load(id: string) {
    const next = await request('tsd/session/' + id);
    setSession(next);
    return next;
  }
  useEffect(() => {
    list().catch((e) => setError(e.message));
    const ident = new URLSearchParams(location.search).get('session_id');
    if (ident) load(ident).catch((e) => setError(e.message));
  }, [data.user.id]);
  const op = useOperationCommand(data.user.id, 'tsd', request, async () => {
      await list();
      await onChanged();
    }),
    busy = op.busy || syncBusy,
    pending = op.pending;
  async function afterCommand(command: Row, result: Row | undefined) {
    if (!result) return null;
    let ident = command.id;
    if (command.action === 'tsd.open') {
      ident = result.id;
      if (!ident) {
        const rows = await request('tsd/sessions');
        ident = rows.items.find(
          (row: Row) =>
            row.document_id === command.document_id &&
            row.kind === command.kind &&
            row.status === 'open',
        )?.id;
      }
    }
    if (ident) await load(ident);
    if (navigator.vibrate) navigator.vibrate(40);
    return result;
  }
  async function execute(payload: Row) {
    if (syncLock.current) return null;
    syncLock.current = true;
    setSyncBusy(true);
    setError('');
    try {
      const { action, ...values } = payload;
      return await afterCommand(payload, await op.run(action, values));
    } catch (e) {
      if ((e as Error & { status?: number }).status === 403) setSession(null);
      return null;
    } finally {
      syncLock.current = false;
      setSyncBusy(false);
    }
  }
  async function retry() {
    const command = op.pending;
    if (!command || syncLock.current) return;
    syncLock.current = true;
    setSyncBusy(true);
    try {
      await afterCommand(command, await op.retry());
    } catch {
    } finally {
      syncLock.current = false;
      setSyncBusy(false);
    }
  }
  function findProduct(code: string) {
    const matches = products.filter(
      (p: Row) => p.sku === code || p.barcodes.some((b: Row) => b.code === code),
    );
    if (matches.length !== 1) {
      setProductId('');
      const outsidePlan = ownerProducts.some(
        (p: Row) => p.sku === code || p.barcodes.some((b: Row) => b.code === code),
      );
      setError(
        matches.length
          ? 'Штрихкод встречается у нескольких SKU. Выберите товар и проверьте код.'
          : outsidePlan
            ? 'Товар есть в каталоге, но не включён в план этой поставки. Проверьте номер поставки. Для неопознанного фактического поступления используйте «Идентификация».'
            : 'Товар не найден у владельца поставки. Проверьте код или оформите неопознанное поступление.',
      );
      return;
    }
    const p = matches[0];
    setProductId(p.id);
    const factor = p.barcodes.find((b: Row) => b.code === code)?.factor || '1';
    setDraft({
      quantity: factor,
      quality: 'useful',
      state: 'stock',
      lot: '',
      expiry: '',
      serial: '',
      mark_raw: '',
      lpn: '',
    });
    setError('');
  }
  async function receive(e: FormEvent) {
    e.preventDefault();
    if (!session || busy || pending || foreign) return;
    const loc = data.locations.find(
      (l: Row) => l.warehouse_id === doc.warehouse_id && l.code === locationCode,
    );
    if (!loc) {
      setError('Адрес не найден на складе поставки');
      return;
    }
    const result = await execute({
      action: 'tsd.receipt.add',
      id: session.id,
      version: session.version,
      product_id: productId,
      barcode,
      ...draft,
      location_id: loc.id,
      location_barcode: locationCode,
      serial_barcode: product?.tracking === 'marked' ? draft.mark_raw : draft.serial || '',
    });
    if (result) {
      setBarcode('');
      setProductId('');
      setLocationCode('');
      setDraft({ quantity: '1', quality: 'useful', state: 'stock' });
      productInput.current?.focus();
    }
  }
  async function scanPack(e: FormEvent) {
    e.preventDefault();
    if (!session || busy || pending || foreign || !packCode) return;
    const result = await execute({
      action: 'tsd.pack.scan',
      id: session.id,
      version: session.version,
      barcode: packCode,
      quantity: packQuantity,
    });
    if (result) {
      setPackCode('');
      setPackQuantity('1');
      packInput.current?.focus();
    }
  }
  async function remove(line?: Row, index?: number) {
    if (!session) return;
    const reason = window.prompt(
      'Основание удаления скана: товар физически проверен и не будет проведён по этой строке.',
    );
    if (!reason) return;
    await execute({
      action: 'tsd.line.remove',
      id: session.id,
      version: session.version,
      line_id: line?.line_id,
      index,
      reason,
    });
  }
  async function cancel() {
    if (!session) return;
    const reason = window.prompt(
      'Основание отмены сессии. Сканированные товары ещё не проведены в учёт.',
    );
    if (reason) {
      const secured = !!session.body.places?.some(
        (p: Row) =>
          p.material_consumption_id ||
          p.previous_material_consumptions?.length ||
          p.instruction_placements?.length,
      );
      if (
        secured &&
        !confirm(
          'Подтвердите: товар и выданные вложения сохранены под контролем. Израсходованная упаковка не возвращается автоматически.',
        )
      )
        return;
      await execute({
        action: 'tsd.cancel',
        id: session.id,
        version: session.version,
        reason,
        physical_goods_secured: secured,
      });
    }
  }
  const change = (key: string, value: any) => setDraft((old: Row) => ({ ...old, [key]: value }));
  const readyDocuments = data.documents.filter((d: Row) =>
    kind === 'receipt' ? receiptCanScan(d) : d.kind === 'order' && d.status === 'picked',
  );
  const allowed = can('tsd.use');
  if (!allowed || (!can('receipt.post') && !can('pack.write') && !sessions.length)) return null;
  return (
    <section className="tsd-sessions card">
      {can('inventory.count') && (
        <div className="notice">
          <a className="button" href="/#inventory">
            Слепой пересчёт адресов и товаров
          </a>
        </div>
      )}
      {can('shipment.read') && (
        <div className="notice">
          <a className="button" href="/#shipping">
            Сборка паллет и погрузка рейса
          </a>
        </div>
      )}
      <div className="tsd-session-head">
        <ScanLine size={24} />
        <div>
          <h3>Приёмка и упаковка со сканированием</h3>
          <p>Сканы сохраняются на сервере. Остатки и статус документа меняются после проведения.</p>
        </div>
        <button
          className="icon-button"
          aria-label="Обновить сессии ТСД"
          onClick={() => {
            list().catch((e) => setError(e.message));
            if (session) load(session.id).catch((e) => setError(e.message));
          }}
        >
          <RefreshCw size={18} />
        </button>
      </div>
      {!session ? (
        <>
          <div className="tsd-session-start">
            <label>
              Операция
              <select
                aria-label="Операция ТСД"
                value={kind}
                onChange={(e) => {
                  setKind(e.target.value);
                  setDocumentId('');
                }}
              >
                {can('receipt.post') && <option value="receipt">Приёмка поставки</option>}
                {can('pack.write') && <option value="packing">Контроль и упаковка заказа</option>}
              </select>
            </label>
            {kind === 'packing' && (
              <label>
                Способ упаковки
                <select
                  aria-label="Способ упаковки ТСД"
                  value={multi ? 'multi' : 'single'}
                  onChange={(e) => setMulti(e.target.value === 'multi')}
                >
                  <option value="multi">По отдельным местам</option>
                  <option value="single">Одноместная проверка</option>
                </select>
              </label>
            )}
            <label>
              Документ
              <select
                aria-label="Документ ТСД"
                value={documentId}
                onChange={(e) => setDocumentId(e.target.value)}
              >
                <option value="">Выберите документ…</option>
                {readyDocuments.map((d: Row) => (
                  <option key={d.id} value={d.id}>
                    {d.number} ·{' '}
                    {d.body.reference || data.owners.find((o: Row) => o.id === d.owner_id)?.name}
                  </option>
                ))}
              </select>
            </label>
            <button
              className="button primary"
              disabled={!documentId || busy || !!pending}
              onClick={() =>
                execute({
                  action: 'tsd.open',
                  kind,
                  document_id: documentId,
                  ...(kind === 'packing' && multi ? { mode: 'multi' } : {}),
                  device: simulated ? 'browser-simulator' : 'web-tsd-hid',
                })
              }
            >
              <ScanLine size={17} /> Открыть сканирование
            </button>
          </div>
          {!readyDocuments.length && (
            <div className="notice">
              {kind === 'receipt'
                ? 'Нет поставок, готовых к сканированию. В разделе «Поставки» откройте прибывшую поставку и начните приёмку. План и подтверждение прибытия оформляет сотрудник с соответствующим доступом.'
                : 'Нет заказов, готовых к упаковке. Сначала завершите отбор заказа.'}
            </div>
          )}
          <div className="tsd-session-list">
            {sessions.map((s) => (
              <button
                key={s.id}
                onClick={() => load(s.id).catch((e) => setError(e.message))}
                className="tsd-session-row"
              >
                <span>
                  {s.kind === 'receipt' ? <ArrowDownToLine size={19} /> : <Package size={19} />}
                </span>
                <div>
                  <b>
                    {data.documents.find((d: Row) => d.id === s.document_id)?.number ||
                      'Складской документ'}
                  </b>
                  <small>
                    {s.kind === 'receipt'
                      ? s.body.lines.length + ' строк приёмки'
                      : s.body.scans.length + ' сканов упаковки'}{' '}
                    · {date(s.updated)}
                  </small>
                </div>
                <strong>
                  {s.status === 'open'
                    ? 'Продолжить'
                    : s.status === 'committed'
                      ? 'Проведено'
                      : 'Отменено'}
                </strong>
              </button>
            ))}
          </div>
        </>
      ) : (
        <>
          <div className="tsd-session-toolbar">
            <button
              className="button"
              disabled={!!pending || busy}
              onClick={() => {
                setSession(null);
                setProductId('');
                setBarcode('');
                setError('');
              }}
            >
              <ArrowLeft size={16} /> Сессии
            </button>
            <div>
              <b>{doc?.number || session.document_id}</b>
              <small>
                {session.kind === 'receipt' ? 'Приёмка' : 'Упаковка'} · версия {session.version}
              </small>
            </div>
            <button className="button" onClick={() => onDocument(session.document_id)}>
              Открыть документ
            </button>
            {session.status === 'open' && can('tsd.supervise') && (
              <button
                className="button"
                disabled={busy || !!pending}
                onClick={() => setHandover(true)}
              >
                Передать сессию сотруднику
              </button>
            )}
            {session.status === 'open' && foreign && can('tsd.supervise') && (
              <button className="button" disabled={busy || !!pending} onClick={cancel}>
                Отменить чужую сессию
              </button>
            )}
          </div>
          {session.status !== 'open' ? (
            <div className="tsd-session-result">
              <CheckCircle2 size={38} />
              <div>
                <h3>{session.status === 'committed' ? 'Операция проведена' : 'Сессия отменена'}</h3>
                <p>
                  {session.status === 'committed'
                    ? 'Результат сохранён в документе и журнале складских операций.'
                    : 'История сканов сохранена; по этой сессии движения не проводились.'}
                </p>
                {session.body.result?.barcode && (
                  <b className="mono">Место: {session.body.result.barcode}</b>
                )}
              </div>
            </div>
          ) : session.body.mode === 'multi' ? (
            <MultiPlacePacking
              request={request}
              session={session}
              data={data}
              execute={execute}
              busy={busy || foreign}
              pending={!!pending}
              onProduct={onProduct}
            />
          ) : session.kind === 'receipt' ? (
            <form className="tsd-receive-form" onSubmit={receive}>
              <label className="tsd-wide">
                1. Скан товара
                <div className="tsd-code-entry">
                  <input
                    aria-label="Штрихкод товара при приёмке"
                    ref={productInput}
                    value={barcode}
                    autoComplete="off"
                    placeholder="Артикул или зарегистрированный штрихкод"
                    disabled={busy || !!pending || foreign}
                    onChange={(e) => setBarcode(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        e.preventDefault();
                        findProduct(barcode);
                      }
                    }}
                  />
                  <button
                    type="button"
                    className="button"
                    disabled={!barcode || busy || !!pending}
                    onClick={() => findProduct(barcode)}
                  >
                    Найти товар
                  </button>
                </div>
                <ScanSimulator
                  label="Товар приёмки"
                  choices={productCodes(products)}
                  disabled={busy || !!pending || foreign}
                  onScan={(code) => {
                    setBarcode(code);
                    findProduct(code);
                  }}
                />
              </label>
              <label className="tsd-wide">
                Товар
                <small>
                  Только товары из плана выбранной поставки. Новый SKU добавляется в план до
                  физического поступления.
                </small>
                <select
                  aria-label="Товар приёмки ТСД"
                  value={productId}
                  disabled={busy || !!pending || foreign}
                  required
                  onChange={(e) => setProductId(e.target.value)}
                >
                  <option value="">Выберите после сканирования…</option>
                  {products.map((p: Row) => (
                    <option key={p.id} value={p.id}>
                      {p.sku} · {p.name}
                    </option>
                  ))}
                </select>
              </label>
              {product && (
                <>
                  <div className="tsd-product-summary tsd-wide">
                    <div>
                      <b>{product.name}</b>
                      <small>
                        {tracking[product.tracking]} · {product.unit}
                      </small>
                    </div>
                    <button type="button" className="button" onClick={() => onProduct(product.id)}>
                      <Camera size={16} /> Фото и полная карточка
                    </button>
                  </div>
                  <label>
                    Количество, {product.unit}
                    <input
                      aria-label="Количество приёмки ТСД"
                      type="number"
                      min="0.000001"
                      step="any"
                      required
                      disabled={busy || !!pending || foreign}
                      value={draft.quantity}
                      onChange={(e) => change('quantity', e.target.value)}
                    />
                  </label>
                  {product.tracking === 'lot' && (
                    <label>
                      Партия
                      <input
                        aria-label="Партия ТСД"
                        required
                        value={draft.lot || ''}
                        onChange={(e) => change('lot', e.target.value)}
                      />
                    </label>
                  )}
                  {!!product.expiry_required && (
                    <label>
                      Годен до
                      <input
                        aria-label="Годен до ТСД"
                        type="date"
                        required
                        value={draft.expiry || ''}
                        onChange={(e) => change('expiry', e.target.value)}
                      />
                    </label>
                  )}
                  {['serial', 'marked'].includes(product.tracking) && (
                    <label>
                      {product.tracking === 'marked'
                        ? 'Серийный номер экземпляра'
                        : '2. Скан серийного номера'}
                      <input
                        aria-label="Серийный номер ТСД"
                        required
                        value={draft.serial || ''}
                        onChange={(e) => change('serial', e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') e.preventDefault();
                        }}
                      />
                    </label>
                  )}
                  {product.tracking === 'marked' && (
                    <label className="tsd-wide">
                      2. Скан полного DataMatrix
                      <input
                        aria-label="Полный код маркировки ТСД"
                        required
                        autoComplete="off"
                        value={draft.mark_raw || ''}
                        onChange={(e) => change('mark_raw', e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') e.preventDefault();
                        }}
                      />
                      <small>
                        Сохраняется полный код со служебными разделителями. Проверка в
                        государственной системе требует подключённого адаптера.
                      </small>
                    </label>
                  )}
                  <label>
                    Короб / LPN
                    <input
                      aria-label="Короб ТСД"
                      value={draft.lpn || ''}
                      onChange={(e) => change('lpn', e.target.value)}
                    />
                  </label>
                  <label>
                    Качество
                    <select
                      aria-label="Качество приёмки ТСД"
                      value={draft.quality}
                      onChange={(e) => change('quality', e.target.value)}
                    >
                      <option value="useful">Годный</option>
                      <option value="defective">Брак</option>
                    </select>
                  </label>
                  <label>
                    Фонд
                    <select
                      aria-label="Фонд приёмки ТСД"
                      value={draft.state}
                      onChange={(e) => change('state', e.target.value)}
                    >
                      <option value="stock">Доступный фонд</option>
                      <option value="quarantine">Карантин</option>
                      <option value="long_storage">Длительное хранение</option>
                      <option value="transit">В пути</option>
                    </select>
                  </label>
                  <label className="tsd-wide">
                    3. Скан ячейки размещения
                    <input
                      aria-label="Ячейка размещения ТСД"
                      required
                      autoComplete="off"
                      placeholder="Сканируйте адрес на складе поставки"
                      value={locationCode}
                      onChange={(e) => setLocationCode(e.target.value)}
                    />
                    <ScanSimulator
                      label="Ячейка приёмки"
                      choices={data.locations
                        .filter((l: Row) => l.warehouse_id === doc.warehouse_id && l.active !== 0)
                        .map((l: Row) => ({ code: l.code, label: l.code + ' · ' + l.zone }))}
                      disabled={busy || !!pending || foreign}
                      onScan={setLocationCode}
                    />
                  </label>
                  <button
                    className="button primary tsd-wide"
                    disabled={busy || !!pending || !barcode || !locationCode}
                  >
                    <CheckCircle2 size={18} /> Записать строку приёмки
                  </button>
                </>
              )}
            </form>
          ) : (
            <form className="tsd-pack-form" onSubmit={scanPack}>
              <label>
                Скан товара, серии или полного DataMatrix
                <input
                  aria-label="Скан товара на упаковке ТСД"
                  ref={packInput}
                  autoFocus
                  autoComplete="off"
                  value={packCode}
                  disabled={busy || !!pending || foreign}
                  onChange={(e) => setPackCode(e.target.value)}
                  placeholder="Сканируйте каждую единицу"
                />
                <ScanSimulator
                  label="Товар на упаковке"
                  choices={packingCodes(data, session.document_id)}
                  disabled={busy || !!pending || foreign}
                  onScan={setPackCode}
                />
              </label>
              <label>
                Количество за скан
                <input
                  aria-label="Количество упаковки ТСД"
                  type="number"
                  min="0.000001"
                  step="any"
                  value={packQuantity}
                  onChange={(e) => setPackQuantity(e.target.value)}
                />
                <small>
                  Для весового и мерного товара. Штучный товар сканируется по единице или
                  упаковочным кодом.
                </small>
              </label>
              <button className="button primary" disabled={!packCode || busy || !!pending}>
                <ScanLine size={17} /> Проверить и записать скан
              </button>
            </form>
          )}
          {session.body.mode !== 'multi' && (
            <div className="tsd-scan-history">
              <h4>{session.kind === 'receipt' ? 'Строки приёмки' : 'Проверенные сканы'}</h4>
              {session.kind === 'receipt'
                ? session.body.lines.map((l: Row) => (
                    <div key={l.line_id}>
                      <button className="tsd-line-product" onClick={() => onProduct(l.product_id)}>
                        <b>
                          {data.products.find((p: Row) => p.id === l.product_id)?.name ||
                            l.product_id}
                        </b>
                        <small>
                          {num(l.quantity)} ·{' '}
                          {data.locations.find((p: Row) => p.id === l.location_id)?.code}
                          {l.lot ? ' · партия ' + l.lot : ''}
                          {l.expiry ? ' · до ' + l.expiry : ''}
                          {l.serials?.[0]?.serial ? ' · серия ' + l.serials[0].serial : ''}
                          {l.lpn ? ' · короб ' + l.lpn : ''}
                        </small>
                      </button>
                      {session.status === 'open' && (
                        <button
                          className="icon-button"
                          disabled={busy || !!pending || foreign}
                          aria-label="Удалить строку приёмки"
                          onClick={() => remove(l)}
                        >
                          <Trash2 size={16} />
                        </button>
                      )}
                    </div>
                  ))
                : session.body.scans.map((scan: any, index: number) => (
                    <div key={index}>
                      <span className="mono">
                        {typeof scan === 'string' ? scan : scan.barcode}
                        <small>
                          Количество за скан: {typeof scan === 'string' ? '1' : scan.quantity}
                        </small>
                      </span>
                      {session.status === 'open' && (
                        <button
                          className="icon-button"
                          disabled={busy || !!pending || foreign}
                          aria-label="Удалить скан упаковки"
                          onClick={() => remove(undefined, index)}
                        >
                          <Trash2 size={16} />
                        </button>
                      )}
                    </div>
                  ))}
            </div>
          )}
          {session.status === 'open' && session.body.mode !== 'multi' && (
            <div className="tsd-session-commit">
              {session.kind === 'packing' && (
                <>
                  <PackingInstructions
                    session={session}
                    data={data}
                    request={request}
                    execute={execute}
                    disabled={busy || !!pending || foreign}
                  />
                  <PackingRulePanel
                    session={session}
                    request={request}
                    value={packingInputs}
                    onChange={setPackingInputs}
                    disabled={busy || !!pending || foreign}
                  />
                </>
              )}
              {session.kind === 'packing' && (
                <div className="tsd-session-start">
                  <label>
                    Измеренный вес, г
                    <input
                      aria-label="Вес упаковки ТСД"
                      type="number"
                      min="0.000001"
                      step="any"
                      value={weight}
                      onChange={(e) => setWeight(e.target.value)}
                    />
                  </label>
                  <label>
                    Материал
                    <input
                      aria-label="Материал упаковки ТСД"
                      value={material}
                      onChange={(e) => setMaterial(e.target.value)}
                    />
                  </label>
                </div>
              )}
              <div className="notice">
                <Info size={18} />
                {session.kind === 'receipt'
                  ? 'Будут проведены только записанные строки. Остальная часть поставки останется к приёмке.'
                  : 'Сервер повторно проверит полный состав, создаст место и ярлык. Перед отгрузкой ярлык нужно физически проверить.'}
              </div>
              <div className="tsd-session-commit-buttons">
                <button className="button" disabled={busy || !!pending || foreign} onClick={cancel}>
                  Отменить сессию
                </button>
                <button
                  className="button primary"
                  disabled={
                    busy ||
                    !!pending ||
                    (session.kind === 'receipt'
                      ? !session.body.lines.length
                      : !session.body.scans.length || !weight)
                  }
                  onClick={() =>
                    execute({
                      action: 'tsd.commit',
                      id: session.id,
                      version: session.version,
                      weight_g: weight,
                      material,
                      boxes: 1,
                      ...packingInputs,
                    })
                  }
                >
                  <CheckCircle2 size={18} />
                  {session.kind === 'receipt' ? 'Провести приёмку' : 'Завершить упаковку'}
                </button>
              </div>
            </div>
          )}
        </>
      )}
      {session && foreign && session.status === 'open' && (
        <div className="notice">
          Просмотр сессии другого сотрудника. Для продолжения оформите передачу.
        </div>
      )}
      {handover && session && (
        <TsdHandover
          session={session}
          request={request}
          onClose={() => setHandover(false)}
          onChanged={async () => {
            await load(session.id);
            await list();
            await onChanged();
          }}
        />
      )}
      {(error || op.error) && (
        <div className="error" role="alert">
          {error || op.error}
        </div>
      )}
      {pending && !busy && (
        <div className="tsd-retry">
          <AlertTriangle size={18} />
          <p>
            Ответ сервера не получен. Повтор отправит ту же команду, чтобы избежать двойного
            проведения.
          </p>
          <button className="button" onClick={retry}>
            Повторить неподтверждённую команду
          </button>
        </div>
      )}
    </section>
  );
}
