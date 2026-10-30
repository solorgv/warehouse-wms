import { useEffect, useRef, useState, FormEvent } from 'react';
import JsBarcode from 'jsbarcode';
import { Row, num, date, status } from '../../shared/lib/model';
import {
  ArrowLeft,
  ArrowRight,
  CheckCircle2,
  Package,
  Plus,
  RefreshCw,
  ScanLine,
  Upload,
  Undo2,
} from 'lucide-react';
type Props = {
  data: Row;
  owner: string;
  warehouse: string;
  search: string;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => void;
  onOpenOrder: (id: string) => void;
};
const stages: Record<string, string> = {
  expected: 'Ожидаем посылку',
  arrived: 'Прибытие подтверждено',
  identification: 'Нужна идентификация',
  receiving: 'Проверяем содержимое',
  review: 'Решение товароведа',
  completed: 'Приёмка завершена',
  canceled: 'Отменено',
};
function ReturnBarcode({ value }: { value: string }) {
  const ref = useRef<SVGSVGElement>(null);
  useEffect(() => {
    if (ref.current && value)
      JsBarcode(ref.current, value, {
        format: 'CODE128',
        height: 48,
        width: 1.2,
        fontSize: 11,
        margin: 12,
      });
  }, [value]);
  return <svg className="return-barcode" ref={ref} aria-label={'Штрихкод возврата ' + value} />;
}
function returnPending(userId: string): Row | null {
  try {
    const value = JSON.parse(localStorage.getItem('wos:return:pending:' + userId) || 'null');
    return value?.user_id === userId &&
      value.command?.action?.startsWith('return.') &&
      value.command?.command_id
      ? value
      : null;
  } catch {
    return null;
  }
}
export default function ReturnsWorkspace({
  data,
  owner,
  warehouse,
  search,
  request,
  onChanged,
  onOpenOrder,
}: Props) {
  const [items, setItems] = useState<Row[]>([]),
    [record, setRecord] = useState<Row | null>(null),
    [selected, setSelected] = useState(new URLSearchParams(location.search).get('return_id') || ''),
    [creating, setCreating] = useState(false),
    [source, setSource] = useState(''),
    [unknown, setUnknown] = useState(false),
    [kind, setKind] = useState('partial'),
    [reason, setReason] = useState(''),
    [parcel, setParcel] = useState(''),
    [plan, setPlan] = useState<Record<string, string>>({}),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false),
    [barcode, setBarcode] = useState(''),
    [product, setProduct] = useState(''),
    [quantity, setQuantity] = useState('1'),
    [lot, setLot] = useState(''),
    [expiry, setExpiry] = useState(''),
    [condition, setCondition] = useState('undefined'),
    [packaging, setPackaging] = useState('intact'),
    [physical, setPhysical] = useState(false),
    [complete, setComplete] = useState(false),
    [note, setNote] = useState(''),
    [qc, setQc] = useState<Record<string, string>>({}),
    [assignees, setAssignees] = useState<Row[]>([]),
    [handover, setHandover] = useState(''),
    [handoverReason, setHandoverReason] = useState(''),
    [handoverPhysical, setHandoverPhysical] = useState(false),
    [photos, setPhotos] = useState<Row[]>([]);
  const [emptyConfirmed, setEmptyConfirmed] = useState(false),
    [emptyEvidence, setEmptyEvidence] = useState<string[]>([]),
    [emptyApproved, setEmptyApproved] = useState(false),
    [emptyReview, setEmptyReview] = useState('');
  const [manualProduct, setManualProduct] = useState(false),
    [resolving, setResolving] = useState(false),
    [scanHint, setScanHint] = useState(''),
    [shippedLots, setShippedLots] = useState<Row[]>([]);
  const [pendingWrite, setPendingWrite] = useState<Row | null>(() => returnPending(data.user.id));
  const writeLock = useRef(false),
    loadEpoch = useRef(0),
    identity = useRef(data.user.id),
    lastIdentity = useRef(data.user.id);
  identity.current = data.user.id;
  const activePending = pendingWrite?.user_id === data.user.id ? pendingWrite : null;
  const pending = useRef<Record<string, string>>({}),
    barcodeRef = useRef<HTMLInputElement>(null),
    lotRef = useRef<HTMLInputElement>(null);
  const can = (p: string) => data.permissions.includes(p);
  const name = (id: string) => (data.products.find((p: Row) => p.id === id) || {}).name || id;
  const order = data.documents.find((d: Row) => d.id === source);
  const shipped: Row[] = data.documents.filter(
    (d: Row) =>
      d.kind === 'order' &&
      (['shipped', 'return_requested', 'returned'].includes(d.status) ||
        !!d.body.shipped_lines?.length) &&
      (!owner || d.owner_id === owner) &&
      (!warehouse || d.warehouse_id === warehouse),
  );
  async function load() {
    const epoch = ++loadEpoch.current,
      userId = data.user.id;
    try {
      const result = await request('returns');
      if (epoch !== loadEpoch.current || identity.current !== userId) return;
      if (selected) {
        const detail = await request('returns/' + selected),
          media = data.permissions.includes('media.read')
            ? await request('media?entity_type=document&entity_id=' + encodeURIComponent(selected))
            : { items: [] };
        if (epoch !== loadEpoch.current || identity.current !== userId) return;
        setRecord(detail);
        setPhotos(media.items || []);
      }
      setItems(result.items);
    } catch (e) {
      if (epoch !== loadEpoch.current || identity.current !== userId) return;
      const status = (e as Error & { status?: number }).status;
      if (status === 401 || status === 403) {
        setRecord(null);
        setPhotos([]);
        setItems([]);
      }
      throw e;
    }
  }
  useEffect(() => {
    if (lastIdentity.current !== data.user.id) {
      lastIdentity.current = data.user.id;
      loadEpoch.current++;
      setRecord(null);
      setPhotos([]);
      setItems([]);
      setCreating(false);
      setSelected('');
      setSource('');
      setPlan({});
      setNote('');
      setError('');
    }
    const saved = returnPending(data.user.id);
    setPendingWrite(saved);
    if (saved?.command.id && saved.command.action !== 'return.register') open(saved.command.id);
  }, [data.user.id]);
  useEffect(() => {
    const listen = (event: StorageEvent) => {
      if (event.key === 'wos:return:pending:' + data.user.id)
        setPendingWrite(returnPending(data.user.id));
    };
    window.addEventListener('storage', listen);
    return () => window.removeEventListener('storage', listen);
  }, [data.user.id]);
  useEffect(() => {
    load().catch((e) => setError(e.message));
  }, [selected, owner, warehouse, data.user.id, data.device.server_time]);
  useEffect(() => {
    if (record?.document.status === 'receiving' && !busy && !resolving) {
      if (scanHint && data.products.find((p: Row) => p.id === product)?.tracking === 'lot' && !lot)
        lotRef.current?.focus();
      else barcodeRef.current?.focus();
    }
  }, [record?.document.status, record?.scans.length, busy, resolving, scanHint]);
  function open(id: string) {
    loadEpoch.current++;
    setSelected(id);
    setRecord(null);
    setPhotos([]);
    setBarcode('');
    setEmptyConfirmed(false);
    setEmptyEvidence([]);
    setEmptyApproved(false);
    setEmptyReview('');
    setProduct('');
    setManualProduct(false);
    setShippedLots([]);
    setScanHint('');
    setLot('');
    setExpiry('');
    setQuantity('1');
    setQc({});
    setPhysical(false);
    setComplete(false);
    setNote('');
    setAssignees([]);
    const url = new URL(location.href);
    url.searchParams.set('return_id', id);
    history.replaceState(null, '', url);
  }
  function remember(command: Row) {
    const value = { user_id: data.user.id, command };
    try {
      localStorage.setItem('wos:return:pending:' + data.user.id, JSON.stringify(value));
    } catch {
      throw new Error(
        'Не удалось сохранить команду для безопасного повтора. Операция не отправлена; освободите место в хранилище браузера.',
      );
    }
    setPendingWrite(value);
  }
  function forget(command: Row) {
    const saved = returnPending(data.user.id);
    if (saved?.command.command_id === command.command_id)
      localStorage.removeItem('wos:return:pending:' + data.user.id);
    setPendingWrite(null);
  }
  async function executeWrite(command: Row, retry = false) {
    if (writeLock.current) return;
    writeLock.current = true;
    setBusy(true);
    setError('');
    const durable = command.action.startsWith('return.');
    try {
      let result: Row;
      try {
        result = await request('command', command);
      } catch (e) {
        const error = e as Error & { status?: number; code?: string };
        const businessReject =
          ([400, 409, 422].includes(error.status || 0) && error.code === 'BAD_REQUEST') ||
          [
            'VERSION_CONFLICT',
            'WRONG_RETURN_PARCEL',
            'RETURN_PHOTO_REQUIRED',
            'RETURN_WRONG_SERIAL',
            'RETURN_SERIAL_DUPLICATE',
            'RETURN_EXCESS',
            'WRONG_BARCODE',
            'RETURN_WRONG_LOT',
            'RETURN_BARCODE_NOT_EXPECTED',
            'RETURN_BARCODE_AMBIGUOUS',
            'RETURN_BARCODE_FACTOR_CHANGED',
            'RETURN_PROFILE_CHANGED',
            'RETURN_EMPTY_CONFIRMATION',
            'RETURN_EMPTY_EVIDENCE',
            'RETURN_EMPTY_SEPARATION',
            'RETURN_EMPTY_APPROVAL',
            'RETURN_LIMIT',
            'RETURN_CUSTODY',
            'LEGACY_RETURN_ALREADY_ADOPTED',
            'LEGACY_RETURN_POSTED',
            'LEGACY_RETURN_INCONSISTENT',
            'LEGACY_RETURN_RECONCILIATION',
            'LEGACY_RETURN_PRESENCE_UNVERIFIED',
            'FORBIDDEN_CONTEXT',
          ].includes(error.code || '');
        if (
          durable &&
          error.status &&
          error.status < 500 &&
          (!retry || businessReject) &&
          error.code !== 'IDEMPOTENCY_CONFLICT'
        )
          forget(command);
        setError(error.message);
        await load().catch(() => {});
        throw e;
      }
      if (durable) forget(command);
      const { command_id: finishedId, ...finishedBody } = command;
      delete pending.current[JSON.stringify(finishedBody)];
      try {
        await load();
      } catch {
        setError('Операция подтверждена сервером. Не удалось обновить экран; нажмите «Обновить».');
      }
      onChanged();
      return result;
    } finally {
      writeLock.current = false;
      setBusy(false);
    }
  }
  async function run(action: string, payload: Row = {}, customId?: string) {
    if (writeLock.current || busy) return;
    if (returnPending(data.user.id)) {
      const error = new Error(
        'Сначала повторите неподтверждённую операцию с её исходными данными. Новая складская операция не отправлена.',
      );
      setError(error.message);
      throw error;
    }
    const body = {
        action,
        ...(record ? { id: record.document.id, version: record.document.version } : {}),
        ...payload,
      },
      key = JSON.stringify(body),
      command_id = customId || pending.current[key] || crypto.randomUUID();
    pending.current[key] = command_id;
    const command = { ...body, command_id };
    if (action.startsWith('return.')) {
      try {
        remember(command);
      } catch (e) {
        setError((e as Error).message);
        throw e;
      }
    }
    return executeWrite(command);
  }
  async function retryWrite() {
    const saved = returnPending(data.user.id);
    if (!saved || busy || resolving) return;
    try {
      const result = await executeWrite(saved.command, true);
      if (!result) return;
      if (saved.command.action === 'return.register') {
        setCreating(false);
        open(result.id);
      } else {
        if (saved.command.id && selected !== saved.command.id) open(saved.command.id);
        setBarcode('');
        setScanHint('');
        if (!manualProduct) {
          setProduct('');
          setLot('');
          setExpiry('');
          setShippedLots([]);
        }
      }
    } catch {}
  }
  async function register(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const values = new FormData(e.currentTarget),
      selectedOrder = order;
    const ownerId = unknown ? String(values.get('owner_id')) : selectedOrder?.owner_id,
      warehouseId = unknown ? String(values.get('warehouse_id')) : selectedOrder?.warehouse_id;
    const lines = Object.entries(plan)
      .filter(([, q]) => Number(q) > 0)
      .map(([product_id, quantity]) => ({ product_id, quantity }));
    try {
      const result = await run('return.register', {
        owner_id: ownerId,
        warehouse_id: warehouseId,
        order_id: unknown ? undefined : source,
        return_kind: unknown ? 'unknown' : kind,
        reason,
        parcel_barcode: parcel,
        unknown_order_reference: unknown ? String(values.get('unknown_order_reference')) : '',
        lines,
      });
      if (result) {
        setCreating(false);
        open(result.id);
      }
    } catch {}
  }
  async function upload(file: File) {
    try {
      if (file.size > 8000000) throw Error('Фото должно быть не больше 8 МБ');
      const value = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(',')[1]);
        reader.onerror = reject;
        reader.readAsDataURL(file);
      });
      await run('media.upload', {
        entity_type: 'document',
        entity_id: selected,
        category: 'photo',
        name: file.name,
        caption:
          record?.document.status === 'receiving'
            ? 'Содержимое возвратной посылки после вскрытия'
            : 'Упаковка возврата до вскрытия',
        data: value,
      });
    } catch (e) {
      setError((e as Error).message);
    }
  }
  async function submitScan(e: FormEvent) {
    e.preventDefault();
    if (busy || resolving || !record) return;
    if (returnPending(data.user.id)) {
      setError('Сначала повторите неподтверждённую операцию.');
      return;
    }
    setResolving(true);
    setError('');
    setScanHint('');
    let identified = '';
    try {
      const lookup = await request('command', {
        action: 'return.resolve',
        command_id: crypto.randomUUID(),
        id: record.document.id,
        version: record.document.version,
        barcode,
        ...(manualProduct ? { product_id: product } : {}),
      });
      identified = lookup.product.id;
      setProduct(identified);
      setShippedLots(lookup.shipped_lots || []);
      if (Number(lookup.factor) !== 1) {
        setScanHint(
          'Товар определён. Для возврата сканируйте базовую единицу, а не упаковочный код. Скан состава ещё не записан.',
        );
        return;
      }
      if (lookup.product.tracking === 'lot' && !lot) {
        setScanHint(
          'Товар определён. Укажите фактические количество, партию и срок с упаковки. Подсказки относятся к исходной отгрузке; скан состава ещё не записан.',
        );
        return;
      }
    } catch (e) {
      setError((e as Error).message);
      return;
    } finally {
      setResolving(false);
    }
    try {
      await run('return.scan', {
        product_id: identified,
        barcode,
        quantity,
        lot,
        expiry,
        quality: condition,
      });
      setBarcode('');
      setScanHint('');
      if (!manualProduct) {
        setProduct('');
        setLot('');
        setExpiry('');
        setShippedLots([]);
      }
    } catch {}
  }
  const current = record?.document,
    body = current?.body || {},
    currentProduct = data.products.find((p: Row) => p.id === product),
    scans = (record?.scans || []).filter((s: Row) => !s.voided),
    custodian = record?.case.received_by === data.user.id,
    write = can('return.write'),
    actual = record?.case.expected || [];
  const legacy: Row[] = data.documents.filter(
    (d: Row) =>
      d.kind === 'return' &&
      !d.body.return_v2 &&
      (!owner || d.owner_id === owner) &&
      (!warehouse || d.warehouse_id === warehouse) &&
      (!search || d.number.toLowerCase().includes(search.toLowerCase())),
  );
  const emptyCandidates = photos.filter(
    (photo: Row) =>
      photo.category === 'photo' &&
      !(body.packaging_photos || []).some((before: Row) => before.id === photo.id),
  );
  const rows = items.filter(
    (r) =>
      (!owner || r.owner_id === owner) &&
      (!warehouse || r.warehouse_id === warehouse) &&
      (!search ||
        (r.number + ' ' + r.return_barcode + ' ' + r.parcel_barcode)
          .toLowerCase()
          .includes(search.toLowerCase())),
  );
  return (
    <div className="returns-workspace">
      <div className="card-title">
        <div>
          <h3>Возвратные посылки</h3>
          <a href="/help/legacy-return-intake.html" target="_blank" rel="noreferrer">
            Старые возвраты: порядок перехода
          </a>
          <p>Регистрация → физическое прибытие → сканирование → решение товароведа → карантин</p>
        </div>
        <div className="action-row">
          <button className="button" onClick={() => load().catch((e) => setError(e.message))}>
            <RefreshCw size={15} />
            Обновить
          </button>
          {can('return.request') && (
            <button
              className="button primary"
              onClick={() => {
                setCreating(true);
                setReason('');
                setPlan({});
                setSource('');
                setParcel('');
              }}
            >
              <Plus size={15} />
              Зарегистрировать возврат
            </button>
          )}
        </div>
      </div>
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      {activePending && !busy && (
        <div className="notice" role="status">
          <b>Результат предыдущей складской операции пока не подтверждён</b>
          <p>
            Операция сохранена на этом устройстве. Нажмите «Повторить», чтобы подтвердить её
            результат. Новый скан пока не отправляется.
          </p>
          <button className="button primary" disabled={busy || resolving} onClick={retryWrite}>
            Повторить неподтверждённую операцию
          </button>
        </div>
      )}
      <div className="return-layout">
        <aside className="card return-list">
          {rows.length ? (
            rows.map((row) => (
              <button
                key={row.return_id}
                className={selected === row.return_id ? 'selected' : ''}
                onClick={() => open(row.return_id)}
              >
                <b>{row.number}</b>
                <span>
                  {row.empty_parcel && row.status === 'completed'
                    ? 'Пустая посылка проверена'
                    : stages[row.status] || row.status}
                </span>
                <small>{row.return_barcode}</small>
                <small>{date(row.created)}</small>
              </button>
            ))
          ) : (
            <div className="empty-state">
              <Package size={30} />
              <p>Возвратных посылок пока нет</p>
            </div>
          )}
        </aside>
        <section className="return-detail">
          {!current ? (
            <div className="card empty-state">
              <ScanLine size={34} />
              <h3>Выберите возврат</h3>
              <p>Предварительная регистрация не меняет складской остаток.</p>
            </div>
          ) : (
            <>
              <div className="card return-summary">
                <div className="return-title">
                  <div>
                    <small>Возвратная посылка</small>
                    <h2>{current.number}</h2>
                    <span className="badge">
                      {body.empty_parcel_confirmed
                        ? current.status === 'completed'
                          ? 'Пустая посылка проверена'
                          : 'Проверка пустой посылки'
                        : stages[current.status]}
                    </span>
                  </div>
                  <ReturnBarcode value={record!.case.return_barcode} />
                </div>
                <p className="return-note">{body.reason}</p>
                <div className="action-row">
                  {record!.case.source_order && (
                    <button
                      className="button"
                      onClick={() => onOpenOrder(record!.case.source_order)}
                    >
                      Исходный заказ
                      <ArrowRight size={14} />
                    </button>
                  )}
                  {current.status === 'completed' && (
                    <a
                      className="button"
                      href={'/api/returns/' + current.id + '/act/print'}
                      target="_blank"
                      rel="noreferrer"
                    >
                      Акт фактической приёмки
                    </a>
                  )}
                </div>
              </div>
              {record?.legacy_history && (
                <div className="card return-form">
                  <h3>История перехода со старой приёмки</h3>
                  <p>
                    Исходный статус:{' '}
                    {status[record.legacy_history.original_document.status] ||
                      record.legacy_history.original_document.status}
                    . Снимок документа сохранён в неизменяемом журнале.
                  </p>
                  <code style={{ overflowWrap: 'anywhere' }}>
                    SHA-256: {record.legacy_history.snapshot_sha256}
                  </code>
                  {body.legacy_presence_unverified && (
                    <p className="notice">
                      Физическое наличие старой посылки ещё не подтверждено. Переход не создал
                      приход товара. Простая отмена заблокирована: для отсутствующей посылки нужна
                      отдельная независимая сверка.
                    </p>
                  )}
                </div>
              )}
              {current.status === 'expected' && write && (
                <form
                  className="card return-form"
                  onSubmit={(e) => {
                    e.preventDefault();
                    run('return.arrive', {
                      barcode,
                      packaging_state: packaging,
                      physical_received: physical,
                    })
                      .then(() => setBarcode(''))
                      .catch(() => {});
                  }}
                >
                  <h3>Подтвердить физическое прибытие</h3>
                  <label>
                    Скан возвратной посылки
                    <input
                      aria-label="Скан возвратной посылки"
                      value={barcode}
                      onChange={(e) => setBarcode(e.target.value)}
                      required
                    />
                  </label>
                  <label>
                    Целостность упаковки до вскрытия
                    <select
                      aria-label="Целостность упаковки до вскрытия"
                      value={packaging}
                      onChange={(e) => setPackaging(e.target.value)}
                    >
                      <option value="intact">Целая</option>
                      <option value="damaged">Повреждена</option>
                      <option value="opened">Уже вскрыта</option>
                    </select>
                  </label>
                  <label className="check-field">
                    <input
                      type="checkbox"
                      checked={physical}
                      onChange={(e) => setPhysical(e.target.checked)}
                      required
                    />
                    Посылка фактически у меня
                  </label>
                  <button className="button primary" disabled={busy}>
                    Подтвердить прибытие
                  </button>
                </form>
              )}
              {['arrived', 'receiving', 'identification', 'review', 'completed'].includes(
                current.status,
              ) && (
                <div className="card return-form">
                  <h3>Посылка и сохранённые материалы</h3>
                  <p>
                    Упаковка:{' '}
                    {({ intact: 'целая', damaged: 'повреждена', opened: 'вскрыта' } as Row)[
                      body.packaging_state
                    ] || 'не зафиксирована'}{' '}
                    · {date(record!.case.received_at)}
                  </p>
                  <div className="return-photos">
                    {photos
                      .filter((x) => x.category === 'photo')
                      .map((photo) => (
                        <figure key={photo.id}>
                          <a href={photo.url} target="_blank" rel="noreferrer">
                            <img
                              src={photo.thumbnail_url || photo.url}
                              alt={photo.caption || photo.name}
                            />
                          </a>
                          <figcaption>
                            {(body.empty_parcel_evidence || []).some(
                              (fixed: Row) => fixed.id === photo.id,
                            )
                              ? 'Пустое содержимое · зафиксировано'
                              : (body.packaging_photos || []).some(
                                    (fixed: Row) => fixed.id === photo.id,
                                  )
                                ? 'Упаковка до вскрытия'
                                : 'Дополнительный материал'}
                          </figcaption>
                        </figure>
                      ))}
                  </div>
                  {write &&
                    custodian &&
                    ['arrived', 'receiving', 'identification'].includes(current.status) &&
                    can('media.write') && (
                      <label className="button">
                        <Upload size={15} />
                        {current.status === 'receiving'
                          ? 'Фото содержимого после вскрытия'
                          : 'Фото упаковки до вскрытия'}
                        <input
                          aria-label={
                            current.status === 'receiving'
                              ? 'Фото содержимого возврата'
                              : 'Фото упаковки возврата'
                          }
                          type="file"
                          accept="image/png,image/jpeg,image/webp"
                          disabled={busy}
                          onChange={(e) => {
                            const file = e.target.files?.[0];
                            if (file) upload(file);
                          }}
                        />
                      </label>
                    )}
                  {current.status === 'arrived' && custodian && write && (
                    <button
                      className="button primary"
                      disabled={busy}
                      onClick={() => run('return.open').catch(() => {})}
                    >
                      Начать вскрытие и проверку
                    </button>
                  )}
                  {write && (custodian || can('tsd.supervise')) && (
                    <details>
                      <summary
                        onClick={() => {
                          if (!assignees.length)
                            request('returns/' + current.id + '/assignees')
                              .then((x) => setAssignees(x.items))
                              .catch((e) => setError(e.message));
                        }}
                      >
                        Физическая передача другому сотруднику
                      </summary>
                      <div className="return-form">
                        <select
                          aria-label="Получатель возвратной посылки"
                          value={handover}
                          onChange={(e) => setHandover(e.target.value)}
                        >
                          <option value="">Выберите сотрудника</option>
                          {assignees.map((u) => (
                            <option key={u.id} value={u.id}>
                              {u.name}
                            </option>
                          ))}
                        </select>
                        <input
                          aria-label="Основание передачи возврата"
                          placeholder="Основание передачи"
                          value={handoverReason}
                          onChange={(e) => setHandoverReason(e.target.value)}
                        />
                        <label className="check-field">
                          <input
                            type="checkbox"
                            checked={handoverPhysical}
                            onChange={(e) => setHandoverPhysical(e.target.checked)}
                          />
                          Посылка физически передана
                        </label>
                        <button
                          className="button"
                          disabled={busy || !handover}
                          onClick={() =>
                            run('return.handover', {
                              user_id: handover,
                              reason: handoverReason,
                              physical_confirmed: handoverPhysical,
                            }).catch(() => {})
                          }
                        >
                          Передать посылку
                        </button>
                      </div>
                    </details>
                  )}
                </div>
              )}
              {current.status === 'identification' && write && (
                <form
                  className="card return-form"
                  onSubmit={async (e) => {
                    e.preventDefault();
                    try {
                      await run('return.link', {
                        order_id: source,
                        lines: Object.entries(plan)
                          .filter(([, q]) => Number(q) > 0)
                          .map(([product_id, quantity]) => ({ product_id, quantity })),
                        reason: note,
                      });
                    } catch {}
                  }}
                >
                  <h3>Определить исходный заказ</h3>
                  <p>
                    Неизвестная посылка сохранена под своим номером. До сопоставления товара на
                    остатке нет.
                  </p>
                  <select
                    aria-label="Заказ неизвестного возврата"
                    value={source}
                    onChange={(e) => {
                      setSource(e.target.value);
                      setPlan({});
                    }}
                    required
                  >
                    <option value="">Выберите отгруженный заказ</option>
                    {shipped
                      .filter(
                        (d) =>
                          d.owner_id === current.owner_id &&
                          d.warehouse_id === current.warehouse_id,
                      )
                      .map((d) => (
                        <option key={d.id} value={d.id}>
                          {d.number}
                        </option>
                      ))}
                  </select>
                  {order?.body.lines?.map((l: Row) => (
                    <label key={l.product_id}>
                      {name(l.product_id)}
                      <input
                        type="number"
                        min="0"
                        step="0.000001"
                        value={plan[l.product_id] || '0'}
                        onChange={(e) => setPlan({ ...plan, [l.product_id]: e.target.value })}
                      />
                    </label>
                  ))}
                  <input
                    placeholder="Основание сопоставления"
                    value={note}
                    onChange={(e) => setNote(e.target.value)}
                    required
                  />
                  <button className="button primary" disabled={busy}>
                    Связать с исходным заказом
                  </button>
                </form>
              )}
              {current.status === 'receiving' && custodian && write && (
                <form
                  className="card return-form"
                  onSubmit={submitScan}
                  aria-busy={busy || resolving}
                >
                  <fieldset
                    className="return-form return-scan-fields"
                    disabled={busy || resolving || Boolean(activePending)}
                  >
                    <h3>
                      <ScanLine size={19} /> Фактическое содержимое · режим ТСД
                    </h3>
                    <p className="muted">
                      Сканируйте товар без выбора SKU: артикул определится в пределах этой посылки.
                      При неоднозначном коде выберите товар вручную.
                    </p>
                    <label>
                      Товар возврата
                      <select
                        aria-label="Товар возврата"
                        value={product}
                        onChange={(e) => {
                          setProduct(e.target.value);
                          setManualProduct(Boolean(e.target.value));
                          setLot('');
                          setExpiry('');
                          setQuantity('1');
                          setShippedLots([]);
                          setScanHint('');
                        }}
                        disabled={busy || resolving}
                      >
                        <option value="">Автоматически по скану / выбрать вручную</option>
                        {actual.map((l: Row) => (
                          <option key={l.product_id} value={l.product_id}>
                            {name(l.product_id)} · ожидается {num(l.quantity)}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Скан товара / полного кода экземпляра
                      <input
                        ref={barcodeRef}
                        aria-label="Скан товара возврата"
                        value={barcode}
                        onChange={(e) => {
                          setBarcode(e.target.value);
                          setScanHint('');
                          if (!manualProduct) {
                            setProduct('');
                            setLot('');
                            setExpiry('');
                            setShippedLots([]);
                          }
                        }}
                        required
                        autoComplete="off"
                        disabled={busy || resolving}
                      />
                    </label>
                    <div className="return-fields">
                      <label>
                        Количество
                        <input
                          aria-label="Количество возврата"
                          type="number"
                          min={currentProduct?.unit === 'шт' ? '1' : '0.000001'}
                          step={currentProduct?.unit === 'шт' ? '1' : '0.000001'}
                          value={quantity}
                          onChange={(e) => setQuantity(e.target.value)}
                          required
                        />
                      </label>
                      <label>
                        Фактическое состояние
                        <select
                          aria-label="Состояние товара возврата"
                          value={condition}
                          onChange={(e) => setCondition(e.target.value)}
                        >
                          <option value="undefined">Требует проверки</option>
                          <option value="useful">Визуально годный</option>
                          <option value="defect">Дефект</option>
                          <option value="scrap">Кандидат на утилизацию</option>
                        </select>
                      </label>
                    </div>
                    {currentProduct?.tracking === 'lot' && (
                      <div className="return-fields">
                        <label>
                          Партия
                          <input
                            ref={lotRef}
                            aria-label="Партия возврата"
                            list="return-shipped-lots"
                            value={lot}
                            onChange={(e) => setLot(e.target.value)}
                            required
                          />
                        </label>
                        <datalist id="return-shipped-lots">
                          {shippedLots.map((l) => (
                            <option value={l.lot} key={l.lot + '|' + l.expiry}>
                              {l.expiry || 'Без срока'}
                            </option>
                          ))}
                        </datalist>
                        <label>
                          Срок годности
                          <input
                            aria-label="Срок годности возврата"
                            type="date"
                            required={Boolean(currentProduct?.expiry_required)}
                            value={expiry}
                            onChange={(e) => setExpiry(e.target.value)}
                          />
                        </label>
                      </div>
                    )}
                    {scanHint && (
                      <div className="notice" role="status">
                        {scanHint}
                      </div>
                    )}
                    <button className="button primary" disabled={busy || resolving}>
                      {resolving ? 'Определяем товар…' : 'Записать фактический товар'}
                    </button>
                    <small>
                      Экземпляры проверяются по исходной отгрузке. До проведения остаток не
                      меняется.
                    </small>
                  </fieldset>
                </form>
              )}
              <div className="card return-form">
                <h3>Фактические сканы</h3>
                {(record!.scans || []).map((scan: Row) => (
                  <div key={scan.id} className={'return-scan ' + (scan.voided ? 'voided' : '')}>
                    <div>
                      <b>{name(scan.product_id)}</b>
                      <small>
                        {scan.serial || scan.lot || 'Количественный товар'} · {num(scan.quantity)}
                      </small>
                      {!!scan.voided && <small>Отменён: {scan.void_reason}</small>}
                    </div>
                    {current.status === 'receiving' && !scan.voided && custodian && write && (
                      <button
                        className="button"
                        disabled={busy}
                        onClick={() => {
                          const reason = prompt('Основание отмены скана');
                          if (reason)
                            run('return.scan.void', { scan_id: scan.id, reason }).catch(() => {});
                        }}
                      >
                        <Undo2 size={14} />
                        Исправить
                      </button>
                    )}
                    {current.status === 'review' && !scan.voided && can('quality.write') && (
                      <select
                        aria-label={'Решение товароведа ' + scan.id}
                        value={qc[scan.id] || ''}
                        onChange={(e) => setQc({ ...qc, [scan.id]: e.target.value })}
                      >
                        <option value="">Решение товароведа</option>
                        <option value="useful">Годный → карантин</option>
                        <option value="defective">Брак → карантин</option>
                      </select>
                    )}
                  </div>
                ))}
                {!record!.scans.length && (
                  <p>
                    {body.empty_parcel_confirmed
                      ? 'Посылка проверена: фактических товаров нет.'
                      : 'Содержимое ещё не сканировали.'}
                  </p>
                )}
                {current.status === 'receiving' && custodian && write && (
                  <form
                    className="return-form"
                    onSubmit={(e) => {
                      e.preventDefault();
                      run('return.submit', {
                        physical_complete: complete,
                        reason: note,
                        empty_parcel_confirmed: !scans.length && emptyConfirmed,
                        empty_photo_ids: !scans.length ? emptyEvidence : [],
                      }).catch(() => {});
                    }}
                  >
                    {!scans.length && (
                      <details className="notice">
                        <summary>Посылка оказалась пустой</summary>
                        <label className="check-field">
                          <input
                            aria-label="Подтверждаю пустую возвратную посылку"
                            type="checkbox"
                            checked={emptyConfirmed}
                            onChange={(e) => setEmptyConfirmed(e.target.checked)}
                          />
                          Посылка физически проверена: товаров внутри нет
                        </label>
                        <p>
                          Добавьте фото содержимого после вскрытия и выберите его для независимой
                          проверки.
                        </p>
                        {emptyCandidates.map((photo: Row) => (
                          <label className="check-field" key={photo.id}>
                            <input
                              aria-label={'Фото пустого содержимого ' + photo.id}
                              type="checkbox"
                              checked={emptyEvidence.includes(photo.id)}
                              onChange={(e) =>
                                setEmptyEvidence(
                                  e.target.checked
                                    ? [...emptyEvidence, photo.id]
                                    : emptyEvidence.filter((id) => id !== photo.id),
                                )
                              }
                            />
                            {photo.name}
                          </label>
                        ))}
                        {!emptyCandidates.length && (
                          <small>
                            Сначала добавьте новое фото в разделе материалов выше. Фото упаковки до
                            вскрытия не заменяет фото пустого содержимого.
                          </small>
                        )}
                      </details>
                    )}
                    <label>
                      Результат проверки / причина недовложения
                      <textarea
                        required={!scans.length}
                        minLength={!scans.length ? 10 : undefined}
                        aria-label="Результат проверки возврата"
                        value={note}
                        onChange={(e) => setNote(e.target.value)}
                      />
                    </label>
                    <label className="check-field">
                      <input
                        aria-label="Содержимое возврата проверено полностью"
                        type="checkbox"
                        checked={complete}
                        onChange={(e) => setComplete(e.target.checked)}
                        required
                      />
                      Вся посылка фактически проверена
                    </label>
                    <button
                      className="button primary"
                      disabled={
                        busy ||
                        (!scans.length &&
                          (!emptyConfirmed || !emptyEvidence.length || note.trim().length < 10))
                      }
                    >
                      Передать товароведу
                    </button>
                  </form>
                )}
                {current.status === 'review' &&
                  can('quality.write') &&
                  write &&
                  (body.empty_parcel_confirmed && !scans.length ? (
                    <form
                      className="return-form"
                      onSubmit={(e) => {
                        e.preventDefault();
                        run('return.post', {
                          quality_decisions: {},
                          empty_parcel_approved: emptyApproved,
                          reason: emptyReview,
                        }).catch(() => {});
                      }}
                    >
                      <h3>Независимая проверка пустой посылки</h3>
                      <p>
                        Будут зафиксированы только недовложения. Ни один ожидаемый товар не увеличит
                        складской остаток.
                      </p>
                      {body.submitted_by === data.user.id && (
                        <div className="notice">
                          Решение должен принять другой товаровед: вы подали исходную проверку.
                        </div>
                      )}
                      <label>
                        Основание решения
                        <textarea
                          aria-label="Решение по пустой посылке"
                          value={emptyReview}
                          onChange={(e) => setEmptyReview(e.target.value)}
                          required
                          minLength={10}
                        />
                      </label>
                      <label className="check-field">
                        <input
                          aria-label="Подтверждаю независимую проверку пустой посылки"
                          type="checkbox"
                          checked={emptyApproved}
                          onChange={(e) => setEmptyApproved(e.target.checked)}
                          required
                        />
                        Материалы и независимая проверка подтверждают пустое содержимое
                      </label>
                      <button
                        className="button primary"
                        disabled={
                          busy ||
                          !emptyApproved ||
                          body.submitted_by === data.user.id ||
                          emptyReview.trim().length < 10
                        }
                      >
                        Подтвердить пустую посылку без прихода товара
                      </button>
                    </form>
                  ) : (
                    <button
                      className="button primary"
                      disabled={busy || scans.some((s: Row) => !qc[s.id])}
                      onClick={() => run('return.post', { quality_decisions: qc }).catch(() => {})}
                    >
                      <CheckCircle2 size={16} />
                      Принять фактический состав в карантин
                    </button>
                  ))}
              </div>
              {current.status === 'completed' && (
                <div className="card return-form">
                  <h3>
                    {body.empty_parcel_confirmed ? 'Пустая посылка проверена' : 'Приёмка завершена'}
                  </h3>
                  <p>
                    {body.empty_parcel_confirmed
                      ? 'Товар не принят. Складской остаток не увеличился; все ожидаемые позиции отражены как недовложение.'
                      : 'Приняты только фактические товары. Они находятся в карантине до отдельного решения по доступности.'}{' '}
                    Утилизация и возврат денег автоматически не выполнялись.
                  </p>
                  {record!.shortages.length > 0 && (
                    <>
                      <h4>Ожидалось, но не поступило</h4>
                      {record!.shortages.map((x: Row) => (
                        <p key={x.id}>
                          {name(x.product_id)} — {num(x.quantity)}. Причина: {x.reason}
                        </p>
                      ))}
                    </>
                  )}
                </div>
              )}
            </>
          )}
        </section>
      </div>
      {legacy.length > 0 && (
        <details className="card return-legacy">
          <summary>Ранее созданные возвратные документы · {legacy.length}</summary>
          <p>
            Старый статус не подтверждает наличие посылки. Прямое проведение декларации отключено.
            Перевод сохраняет номер и исходный снимок; затем нужно заново подтвердить посылку и
            отсканировать фактические товары. Проведённые документы требуют отдельной сверки
            остатков.
          </p>
          <div className="action-row">
            {legacy.map((d) => (
              <div className="card return-form" key={d.id}>
                <button className="button" onClick={() => onOpenOrder(d.id)}>
                  {d.number} · {status[d.status] || d.status}
                  <ArrowRight size={14} />
                </button>
                {write && ['expected', 'arrived'].includes(d.status) && (
                  <form
                    className="return-form"
                    onSubmit={async (e) => {
                      e.preventDefault();
                      const values = new FormData(e.currentTarget);
                      try {
                        const result = await run('return.legacy.adopt', {
                          id: d.id,
                          version: d.version,
                          reason: String(values.get('reason') || ''),
                        });
                        if (result) open(result.id);
                      } catch {}
                    }}
                  >
                    <label>
                      Основание перехода
                      <textarea
                        aria-label={'Основание перехода ' + d.number}
                        name="reason"
                        required
                        minLength={10}
                        maxLength={2000}
                      />
                    </label>
                    <button className="button primary" disabled={busy || !!activePending}>
                      Перевести в физическую приёмку
                    </button>
                  </form>
                )}
              </div>
            ))}
          </div>
        </details>
      )}
      {creating && (
        <div className="modal-overlay">
          <form className="modal return-register" onSubmit={register}>
            <div className="modal-header">
              <h2>Зарегистрировать возврат</h2>
              <button type="button" className="button" onClick={() => setCreating(false)}>
                Закрыть
              </button>
            </div>
            <div className="modal-body return-form">
              <label className="check-field">
                <input
                  type="checkbox"
                  checked={unknown}
                  onChange={(e) => {
                    setUnknown(e.target.checked);
                    setPlan({});
                  }}
                />
                Исходный заказ пока неизвестен
              </label>
              {unknown ? (
                <>
                  <label>
                    Клиент
                    <select name="owner_id" defaultValue={owner || data.owners[0]?.id} required>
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
                      name="warehouse_id"
                      defaultValue={warehouse || data.warehouses[0]?.id}
                      required
                    >
                      {data.warehouses.map((w: Row) => (
                        <option key={w.id} value={w.id}>
                          {w.name}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    Номер на посылке / неизвестный заказ
                    <input name="unknown_order_reference" />
                  </label>
                </>
              ) : (
                <>
                  <label>
                    Исходный отгруженный заказ
                    <select
                      aria-label="Исходный заказ возврата"
                      value={source}
                      onChange={(e) => {
                        setSource(e.target.value);
                        setPlan({});
                      }}
                      required
                    >
                      <option value="">Выберите заказ</option>
                      {shipped.map((d) => (
                        <option key={d.id} value={d.id}>
                          {d.number} · {d.body.commerce?.checkout_id || d.body.customer || ''}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    Вид процесса
                    <select value={kind} onChange={(e) => setKind(e.target.value)}>
                      <option value="partial">Частичный возврат</option>
                      <option value="full">Полный возврат</option>
                      <option value="client">Возврат клиенту / по обращению</option>
                    </select>
                  </label>
                  {order?.body.lines?.map((line: Row) => (
                    <label key={line.product_id}>
                      {name(line.product_id)} · отгружено {num(line.quantity)}
                      <input
                        aria-label={'План возврата ' + line.product_id}
                        type="number"
                        min="0"
                        step="0.000001"
                        max={line.quantity}
                        value={plan[line.product_id] || '0'}
                        onChange={(e) => setPlan({ ...plan, [line.product_id]: e.target.value })}
                      />
                    </label>
                  ))}
                </>
              )}
              <label>
                Код посылки перевозчика
                <input value={parcel} onChange={(e) => setParcel(e.target.value)} maxLength={256} />
              </label>
              <label>
                Основание
                <textarea
                  aria-label="Основание регистрации возврата"
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  minLength={3}
                  required
                />
              </label>
              {error && <div className="error">{error}</div>}
              <p className="muted">
                Регистрация создаёт ожидаемую посылку. Прихода товаров и возврата денег нет.
              </p>
            </div>
            <div className="modal-footer">
              <button className="button primary" disabled={busy}>
                Создать ожидаемый возврат
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
