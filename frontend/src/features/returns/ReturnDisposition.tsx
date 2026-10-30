import { useEffect, useRef, useState, FormEvent } from 'react';
import DispositionRecovery from './DispositionRecovery';
import { Row, num, date } from '../../shared/lib/model';
import { ArrowLeft, CheckCircle2, RefreshCw, ScanLine, Upload } from 'lucide-react';

type Props = {
  data: Row;
  owner: string;
  warehouse: string;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => void;
  onReturnToParcels?: () => void;
};
const operations: Record<string, string> = {
  release: 'Допуск к продаже',
  repack: 'Переупаковка и повторный контроль',
  dispose: 'Утилизация',
};
const states: Record<string, string> = {
  awaiting_client: 'Ждём решения клиента',
  approved: 'Согласовано клиентом',
  in_progress: 'Физическая обработка',
  completed: 'Выполнено',
  rejected: 'Клиент отклонил',
  canceled: 'Отменено до начала',
  reconciling: 'Физическая сверка остановленной работы',
  reconciliation_review: 'Независимое решение по сверке',
  reconciled: 'Остановлено после сверки',
};
const clientRoles = ['owner', 'client_operator', 'client_viewer'];

export default function ReturnDisposition({
  data,
  owner,
  warehouse,
  request,
  onChanged,
  onReturnToParcels,
}: Props) {
  const [list, setList] = useState<Row>({ items: [], holds: [] }),
    [record, setRecord] = useState<Row | null>(null),
    [identity, setIdentity] = useState(''),
    [selected, setSelected] = useState(''),
    [pending, setPending] = useState<Row | null>(null),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false),
    [reason, setReason] = useState(''),
    [ret, setRet] = useState(''),
    [operation, setOperation] = useState('release'),
    [destination, setDestination] = useState(''),
    [amounts, setAmounts] = useState<Record<string, string>>({}),
    [material, setMaterial] = useState(''),
    [materialQty, setMaterialQty] = useState('1'),
    [holdId, setHoldId] = useState(''),
    [materialStock, setMaterialStock] = useState(''),
    [barcode, setBarcode] = useState(''),
    [source, setSource] = useState(''),
    [scanQty, setScanQty] = useState('1'),
    [lot, setLot] = useState(''),
    [expiry, setExpiry] = useState(''),
    [targetCode, setTargetCode] = useState(''),
    [physical, setPhysical] = useState(false),
    [rechecked, setRechecked] = useState(false),
    [destroyed, setDestroyed] = useState(false),
    [authorized, setAuthorized] = useState(false),
    [certificate, setCertificate] = useState(''),
    [handover, setHandover] = useState(''),
    [photoIds, setPhotoIds] = useState<string[]>([]),
    [media, setMedia] = useState<Row[]>([]);
  const barcodeRef = useRef<HTMLInputElement>(null),
    sourceRef = useRef<HTMLInputElement>(null),
    epoch = useRef(0),
    running = useRef(false);
  const user = data.user.id,
    key = 'wos:disposition:pending:' + user;
  const can = (p: string) => data.permissions.includes(p),
    client = clientRoles.includes(data.user.role);
  const readPending = () => {
    const raw = localStorage.getItem(key);
    if (!raw) return null;
    const value = JSON.parse(raw);
    if (
      value.user_id !== user ||
      !value.command?.action?.startsWith('disposition.') ||
      !value.command?.command_id
    )
      throw new Error(
        'Повреждена запись незавершённой операции. Нужна сверка журнала команд администратором.',
      );
    return value as Row;
  };
  const refresh = async (id = selected) => {
    const seq = ++epoch.current;
    const result = await request('dispositions');
    const detail = id ? await request('dispositions/' + id) : null;
    const files =
      id && can('media.read')
        ? (await request('media?entity_type=document&entity_id=' + encodeURIComponent(id))).items ||
          []
        : [];
    if (seq !== epoch.current) return;
    setList(result);
    setRecord(detail);
    setMedia(files);
    setIdentity(user);
  };
  useEffect(() => {
    epoch.current++;
    setIdentity('');
    setRecord(null);
    setMedia([]);
    setSelected('');
    setPhotoIds([]);
    setReason('');
    setBarcode('');
    setHoldId('');
    setMaterialStock('');
    try {
      setPending(readPending());
    } catch (e) {
      setError((e as Error).message);
    }
    refresh('').catch((e) => setError(e.message));
    return () => {
      epoch.current++;
    };
  }, [user]);
  useEffect(() => {
    const listener = (event: StorageEvent) => {
      if (event.key === key) {
        try {
          setPending(readPending());
        } catch (e) {
          setError((e as Error).message);
        }
      }
    };
    window.addEventListener('storage', listener);
    return () => window.removeEventListener('storage', listener);
  }, [key]);
  const open = async (id: string) => {
    setSelected(id);
    setRecord(null);
    setMedia([]);
    setPhotoIds([]);
    setReason('');
    setHoldId('');
    setMaterialStock('');
    setBarcode('');
    setPhysical(false);
    setRechecked(false);
    setDestroyed(false);
    setAuthorized(false);
    setCertificate('');
    try {
      await refresh(id);
    } catch (e) {
      setError((e as Error).message);
    }
  };
  const dispatch = async (command: Row, retry = false) => {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    setError('');
    let confirmed = false;
    try {
      const old = readPending();
      if (old && !retry) throw new Error('Сначала восстановите незавершённую команду.');
      const saved = { user_id: user, command, created: new Date().toISOString() };
      localStorage.setItem(key, JSON.stringify(saved));
      if (localStorage.getItem(key) !== JSON.stringify(saved))
        throw new Error('Не удалось сохранить команду до отправки.');
      setPending(saved);
      const result = await request('command', command);
      confirmed = true;
      localStorage.removeItem(key);
      setPending(null);
      setBarcode('');
      setPhotoIds([]);
      setReason('');
      setPhysical(false);
      setAuthorized(false);
      const id = result.id || command.id;
      setSelected(id);
      await refresh(id);
      if (command.action === 'disposition.scan') barcodeRef.current?.focus();
      onChanged();
    } catch (e) {
      const err = e as Error & { status?: number; code?: string };
      if (
        !confirmed &&
        err.status &&
        err.status >= 400 &&
        err.status < 500 &&
        err.code !== 'RETRY_TRANSACTION'
      ) {
        localStorage.removeItem(key);
        setPending(null);
      }
      setError(confirmed ? 'Операция сохранена. Обновите карточку: ' + err.message : err.message);
    } finally {
      running.current = false;
      setBusy(false);
    }
  };
  useEffect(() => {
    if (holdId || materialStock) sourceRef.current?.focus();
  }, [holdId, materialStock]);
  const act = (action: string, values: Row = {}) => {
    const doc = record?.document;
    return dispatch({
      action: 'disposition.' + action,
      command_id: crypto.randomUUID(),
      ...(doc ? { id: doc.id, version: doc.version, lease: doc.body.lease } : {}),
      ...values,
    });
  };
  const upload = async (file: File) => {
    if (busy) return;
    setBusy(true);
    setError('');
    const id = selected,
      seq = epoch.current;
    try {
      const encoded = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(',')[1]);
        reader.onerror = reject;
        reader.readAsDataURL(file);
      });
      await request('command', {
        action: 'media.upload',
        command_id: crypto.randomUUID(),
        entity_type: 'document',
        entity_id: id,
        category: 'photo',
        name: file.name,
        caption: 'Материал физической обработки возврата',
        data: encoded,
      });
      if (seq === epoch.current && id === selected) await refresh(id);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const doc = record?.document,
    body = doc?.body,
    working = doc?.status === 'in_progress',
    mine = (working || doc?.status === 'reconciling') && body.executor === user,
    hasPermit = record?.authorizations?.some(
      (a: Row) => JSON.parse(a.snapshot).lease === body?.lease,
    );
  const products = data.products || [],
    locations = data.locations || [];
  const product = (id: string) => products.find((p: Row) => p.id === id);
  const locationName = (id: string) => locations.find((l: Row) => l.id === id)?.code || id;
  const visible = (row: Row) =>
    (!owner || row.owner_id === owner) && (!warehouse || row.warehouse_id === warehouse);
  const available = list.holds.filter(
      (h: Row) => visible(h) && Number(h.remaining) > Number(h.allocated),
    ),
    returns = [...new Set(available.map((h: Row) => h.return_id))] as string[];
  const selectedReturnScope = available.find((h: Row) => h.return_id === ret);
  const retDoc = (id: string) => data.documents.find((d: Row) => d.id === id)?.number || id;
  const requestPlan = (event: FormEvent) => {
    event.preventDefault();
    const lines = available
      .filter((h: Row) => h.return_id === ret && Number(amounts[h.id] || 0) > 0)
      .map((h: Row) => ({ hold_id: h.id, quantity: amounts[h.id] }));
    act('request', {
      return_id: ret,
      operation,
      location_id: destination,
      reason,
      lines,
      materials: operation === 'repack' ? [{ product_id: material, quantity: materialQty }] : [],
    });
  };
  const rawScans = record?.scans || [],
    activeScans = rawScans.filter((s: Row) => !s.voided);
  const sum = (line: Row, kind = 'goods') =>
    activeScans
      .filter(
        (s: Row) =>
          s.kind === kind &&
          (kind === 'goods' ? s.hold_id === line.hold_id : s.product_id === line.product_id),
      )
      .reduce((a: number, s: Row) => a + Number(s.quantity), 0);
  const chooseHold = (id: string) => {
    setHoldId(id);
    setMaterialStock('');
    setLot('');
    setExpiry('');
    setScanQty('1');
    setBarcode('');
    setSource('');
  };
  const materialStocks = (data.stock || []).filter(
    (s: Row) =>
      s.owner_id === doc?.owner_id &&
      s.warehouse_id === doc?.warehouse_id &&
      s.state === 'stock' &&
      s.quality === 'useful' &&
      Number(s.available) > 0 &&
      body?.materials.some((m: Row) => m.product_id === s.product_id),
  );
  const frozenPhotos = new Set((body?.fixed_photos || []).map((p: Row) => p.id));
  if (identity !== user)
    return (
      <div className="notice">
        Загружаем решения по товарам…{error && <p role="alert">{error}</p>}
      </div>
    );
  return (
    <div className="disposition-workspace">
      <div className="toolbar">
        <div>
          <h2>Действия с возвращённым товаром</h2>
          <p>Согласие клиента → физические сканы → движение товара → неизменяемый акт.</p>
        </div>
        <button
          className="button"
          onClick={() => refresh().catch((e) => setError(e.message))}
          disabled={busy}
        >
          <RefreshCw size={16} />
          Обновить
        </button>
        <a
          href="#returns"
          className="button"
          onClick={
            onReturnToParcels
              ? (event) => {
                  event.preventDefault();
                  onReturnToParcels();
                }
              : undefined
          }
        >
          К возвратным посылкам
        </a>
      </div>
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      {pending && (
        <div className="notice warning">
          <strong>Есть незавершённая команда</strong>
          <p>
            Результат мог сохраниться на сервере. Повтор использует исходный состав и тот же номер
            команды.
          </p>
          <code>{pending.command.action}</code>
          <button
            className="button"
            disabled={busy}
            onClick={() => dispatch(pending.command, true)}
          >
            Проверить и повторить исходную команду
          </button>
        </div>
      )}
      {doc ? (
        <>
          <button className="button ghost" onClick={() => open('')}>
            <ArrowLeft size={16} />
            Все решения
          </button>
          <div className="panel">
            <div className="toolbar">
              <div>
                <h2>
                  {doc.number} · {operations[body.operation]}
                </h2>
                <span className={'badge ' + (doc.status === 'completed' ? 'good' : '')}>
                  {states[doc.status]}
                </span>
                <p>
                  Возврат {retDoc(body.return_id)} · {date(doc.created)}
                </p>
              </div>
              <div>
                <p>
                  Назначение:{' '}
                  {body.operation === 'dispose'
                    ? 'Уничтожение по акту'
                    : locationName(body.location_id)}
                </p>
                <p>Основание: {body.reason}</p>
              </div>
            </div>
            <div className="table-scroll">
              <table className="disposition-items">
                <thead>
                  <tr>
                    <th>Товар / исходные признаки</th>
                    <th>Распоряжение</th>
                    <th>Фактически проверено</th>
                  </tr>
                </thead>
                <tbody>
                  {body.lines.map((l: Row) => (
                    <tr key={l.hold_id}>
                      <td>
                        <strong>{l.name}</strong>
                        <small>
                          {l.sku} · {l.unit} · {locationName(l.source.location_id)}
                          <br />
                          {l.source.lot && 'Партия ' + l.source.lot + ' '}
                          {l.source.expiry && 'Годен до ' + l.source.expiry}
                          <br />
                          {l.source.serial && 'Серия ' + l.source.serial} ·{' '}
                          {l.source.quality === 'useful' ? 'Годный' : 'Брак'}
                        </small>
                      </td>
                      <td data-label="По распоряжению">
                        {num(l.quantity)} {l.unit}
                      </td>
                      <td data-label="Проверено в работе">
                        {num(sum(l))} {l.unit}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {body.materials.length > 0 && (
              <div className="notice">
                <strong>Согласованный расход упаковки</strong>
                {body.materials.map((m: Row) => (
                  <p key={m.product_id}>
                    {m.name}: {num(sum(m, 'material'))} из {num(m.quantity)} {m.unit}
                  </p>
                ))}
              </div>
            )}
          </div>
          {doc.status === 'awaiting_client' && (
            <div className="panel">
              <h3>Распоряжение клиента</h3>
              <p>
                Согласие охватывает действие, весь состав, назначение и расход упаковки. Для
                изменения отклоните предложение и создайте новое.
              </p>
              {client && can('return.disposition.approve') ? (
                <>
                  <label>
                    Основание решения
                    <textarea
                      value={reason}
                      onChange={(e) => setReason(e.target.value)}
                      maxLength={2000}
                    />
                  </label>
                  <div className="toolbar">
                    <button
                      className="button primary"
                      disabled={busy || !!pending || reason.trim().length < 3}
                      onClick={() => act('decide', { approve: true, reason })}
                    >
                      <CheckCircle2 size={16} />
                      Согласовать от имени клиента
                    </button>
                    <button
                      className="button"
                      disabled={busy || !!pending || reason.trim().length < 3}
                      onClick={() => act('decide', { approve: false, reason })}
                    >
                      Отклонить
                    </button>
                  </div>
                </>
              ) : (
                <p className="notice">
                  Подтверждение доступно администратору клиента или делегированному сотруднику
                  клиента с правом согласования.
                </p>
              )}
            </div>
          )}
          {doc.status === 'approved' &&
            can('return.disposition.execute') &&
            can('quality.write') && (
              <div className="panel">
                <h3>Принять физическую обработку</h3>
                <p>
                  После начала отмена без сверки недоступна. Для смены исполнителя оформляется
                  физическая передача.
                </p>
                <button
                  className="button primary"
                  disabled={busy || !!pending}
                  onClick={() => act('claim')}
                >
                  Принять в работу
                </button>
              </div>
            )}
          {['awaiting_client', 'approved'].includes(doc.status) &&
            can('return.disposition.request') && (
              <details className="panel">
                <summary>Отменить до начала работы</summary>
                <label>
                  Причина
                  <textarea value={reason} onChange={(e) => setReason(e.target.value)} />
                </label>
                <button
                  className="button"
                  disabled={busy || !!pending || reason.trim().length < 3}
                  onClick={() => act('cancel', { reason })}
                >
                  Отменить распоряжение
                </button>
              </details>
            )}
          {working && (
            <div className="notice">
              Исполнитель:{' '}
              {data.assignees?.find((u: Row) => u.id === body.executor)?.name || body.executor}.{' '}
              {mine
                ? 'Операция закреплена за вами.'
                : 'Физическая обработка закреплена за другим сотрудником.'}
            </div>
          )}
          {['in_progress', 'reconciling'].includes(doc.status) && can('media.read') && (
            <div className="panel">
              <h3>{working ? 'Фото до и после обработки' : 'Новые фото физической сверки'}</h3>
              <p>
                {!working
                  ? 'Для сверки нужны новые фото, добавленные после её начала. Выберите изображения физически проверенного товара и упаковки.'
                  : body.operation === 'repack'
                    ? 'До первого скана загрузите и выберите фото исходного состояния. После переупаковки загрузите новые фото результата.'
                    : body.operation === 'dispose'
                      ? 'Ответственный фиксирует фото до уничтожения. Исполнитель добавляет новые фото после физического уничтожения.'
                      : 'При необходимости добавьте фотографии.'}
              </p>
              <div className="disposition-photos">
                {media.map((m: Row) => (
                  <label key={m.id}>
                    <input
                      type="checkbox"
                      checked={photoIds.includes(m.id)}
                      onChange={(e) =>
                        setPhotoIds((ids) =>
                          e.target.checked ? [...ids, m.id] : ids.filter((x) => x !== m.id),
                        )
                      }
                    />
                    <img src={m.thumbnail_url || m.url} alt={m.name} />
                    <span>
                      {m.name}
                      {frozenPhotos.has(m.id) ? ' · Зафиксировано' : ''}
                    </span>
                  </label>
                ))}
              </div>
              {mine && can('media.write') && (
                <label className="button">
                  <Upload size={16} />
                  Добавить фото
                  <input
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    disabled={busy || !!pending}
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      if (f) upload(f);
                      e.target.value = '';
                    }}
                  />
                </label>
              )}
            </div>
          )}
          {mine && can('return.disposition.execute') && (
            <>
              {!hasPermit && (
                <form
                  className="panel"
                  onSubmit={(e) => {
                    e.preventDefault();
                    act('scan', {
                      ...(materialStock
                        ? { material_stock_id: materialStock }
                        : { hold_id: holdId }),
                      barcode,
                      source_barcode: source,
                      quantity: scanQty,
                      lot,
                      expiry,
                      before_photo_ids: photoIds,
                    });
                  }}
                >
                  <h3>
                    <ScanLine size={18} /> Проверка товаров и упаковки
                  </h3>
                  <div className="form-grid">
                    <label>
                      Строка товара
                      <select value={holdId} onChange={(e) => chooseHold(e.target.value)}>
                        <option value="">Выберите товар</option>
                        {body.lines.map((l: Row) => (
                          <option value={l.hold_id} key={l.hold_id}>
                            {l.name} · {num(sum(l))}/{num(l.quantity)} ·{' '}
                            {locationName(l.source.location_id)}
                          </option>
                        ))}
                      </select>
                    </label>
                    {body.operation === 'repack' && (
                      <label>
                        Или согласованный материал
                        <select
                          value={materialStock}
                          onChange={(e) => {
                            setMaterialStock(e.target.value);
                            setHoldId('');
                            setBarcode('');
                            setSource('');
                            setScanQty('1');
                          }}
                        >
                          <option value="">Товар из распоряжения</option>
                          {materialStocks.map((s: Row) => (
                            <option key={s.id} value={s.id}>
                              {product(s.product_id)?.name} · {locationName(s.location_id)} ·
                              свободно {num(s.available)}
                            </option>
                          ))}
                        </select>
                      </label>
                    )}
                    <label>
                      Скан адреса источника
                      <input
                        ref={sourceRef}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') {
                            e.preventDefault();
                            barcodeRef.current?.focus();
                          }
                        }}
                        value={source}
                        onChange={(e) => setSource(e.target.value)}
                        autoComplete="off"
                        required
                      />
                    </label>
                    <label>
                      Скан товара / полный код экземпляра
                      <input
                        ref={barcodeRef}
                        value={barcode}
                        onChange={(e) => setBarcode(e.target.value)}
                        autoComplete="off"
                        required
                      />
                    </label>
                    <label>
                      Количество
                      <input
                        type="number"
                        value={scanQty}
                        onChange={(e) => setScanQty(e.target.value)}
                        min="0.000001"
                        step="any"
                        required
                      />
                    </label>
                    {holdId &&
                      body.lines.find((l: Row) => l.hold_id === holdId)?.tracking === 'lot' && (
                        <>
                          <label>
                            Фактическая партия
                            <input value={lot} onChange={(e) => setLot(e.target.value)} required />
                          </label>
                          <label>
                            Фактический срок
                            <input
                              type="date"
                              value={expiry}
                              onChange={(e) => setExpiry(e.target.value)}
                            />
                          </label>
                        </>
                      )}
                  </div>
                  <p className="muted">
                    Каждая штука — отдельный скан. Партия и срок проверяются по карантину; код
                    маркировки передаётся полностью.
                  </p>
                  <button
                    className="button primary"
                    disabled={busy || !!pending || (!holdId && !materialStock)}
                  >
                    Зафиксировать скан
                  </button>
                </form>
              )}
              {body.operation !== 'dispose' && (
                <form
                  className="panel"
                  onSubmit={(e) => {
                    e.preventDefault();
                    act('target', { barcode: targetCode });
                  }}
                >
                  <h3>Адрес назначения: {locationName(body.location_id)}</h3>
                  <label>
                    Скан физической ячейки
                    <input
                      value={targetCode}
                      onChange={(e) => setTargetCode(e.target.value)}
                      autoComplete="off"
                      required
                    />
                  </label>
                  <button className="button" disabled={busy || !!pending}>
                    Подтвердить адрес
                  </button>
                  {body.target_verified && <p className="notice">Ячейка отсканирована</p>}
                </form>
              )}
              <form
                className="panel"
                onSubmit={(e) => {
                  e.preventDefault();
                  act('finish', {
                    reason,
                    physical_complete: physical,
                    quality_rechecked: rechecked,
                    physical_destroyed: destroyed,
                    certificate_reference: certificate,
                    after_photo_ids: photoIds.filter((id) => !frozenPhotos.has(id)),
                  });
                }}
              >
                <h3>Завершить {operations[body.operation].toLowerCase()}</h3>
                {body.operation === 'dispose' && (
                  <p className="notice">
                    {hasPermit
                      ? 'Независимое разрешение получено. Завершайте только после фактического уничтожения.'
                      : 'Сначала другой начальник смены должен разрешить уничтожение. До разрешения уничтожать товар нельзя.'}
                  </p>
                )}
                <label className="check">
                  <input
                    type="checkbox"
                    checked={physical}
                    onChange={(e) => setPhysical(e.target.checked)}
                    required
                  />
                  Весь согласованный объём физически обработан
                </label>
                {body.operation === 'repack' && (
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={rechecked}
                      onChange={(e) => setRechecked(e.target.checked)}
                      required
                    />
                    Повторный контроль подтвердил годность после переупаковки
                  </label>
                )}
                {body.operation === 'dispose' && (
                  <>
                    <label className="check">
                      <input
                        type="checkbox"
                        checked={destroyed}
                        onChange={(e) => setDestroyed(e.target.checked)}
                        required
                      />
                      Товары фактически уничтожены после разрешения
                    </label>
                    <label>
                      Номер акта / документа уничтожения
                      <input
                        value={certificate}
                        onChange={(e) => setCertificate(e.target.value)}
                        required
                        maxLength={300}
                      />
                    </label>
                  </>
                )}
                <label>
                  Результат операции
                  <textarea
                    value={reason}
                    onChange={(e) => setReason(e.target.value)}
                    required
                    minLength={10}
                    maxLength={2000}
                  />
                </label>
                <button
                  className="button primary"
                  disabled={busy || !!pending || (body.operation === 'dispose' && !hasPermit)}
                >
                  Провести товар и сформировать акт
                </button>
              </form>
            </>
          )}
          {working &&
            body.operation === 'dispose' &&
            can('return.disposition.authorize') &&
            !mine &&
            !hasPermit && (
              <form
                className="panel"
                onSubmit={(e) => {
                  e.preventDefault();
                  act('authorize', {
                    authorize_destruction: authorized,
                    photo_ids: photoIds,
                    reason,
                  });
                }}
              >
                <h3>Независимое разрешение до уничтожения</h3>
                <p>
                  Сверьте согласие клиента, весь отсканированный состав и выбранные фотографии.
                  Исполнитель не может разрешить собственное уничтожение.
                </p>
                <label>
                  Основание
                  <textarea
                    value={reason}
                    onChange={(e) => setReason(e.target.value)}
                    minLength={10}
                    maxLength={2000}
                    required
                  />
                </label>
                <label className="check">
                  <input
                    type="checkbox"
                    checked={authorized}
                    onChange={(e) => setAuthorized(e.target.checked)}
                    required
                  />
                  Разрешаю уничтожение проверенного состава текущим исполнителем
                </label>
                <button className="button" disabled={busy || !!pending || !photoIds.length}>
                  Зафиксировать разрешение
                </button>
              </form>
            )}
          {['in_progress', 'reconciling'].includes(doc.status) &&
            (mine || can('tsd.supervise')) &&
            can('return.disposition.execute') && (
              <details className="panel">
                <summary>Физическая передача сотруднику</summary>
                <label>
                  Получатель
                  <select value={handover} onChange={(e) => setHandover(e.target.value)}>
                    <option value="">Выберите сотрудника</option>
                    {(data.assignees || [])
                      .filter((u: Row) => u.active && u.id !== body.executor)
                      .map((u: Row) => (
                        <option key={u.id} value={u.id}>
                          {u.name} · {data.roles[u.role]}
                        </option>
                      ))}
                  </select>
                </label>
                <label>
                  Основание
                  <textarea value={reason} onChange={(e) => setReason(e.target.value)} />
                </label>
                <label className="check">
                  <input
                    type="checkbox"
                    checked={physical}
                    onChange={(e) => setPhysical(e.target.checked)}
                  />
                  Подтверждаю передачу физического товара и материалов
                </label>
                <p>
                  Сканы сохраняются. Разрешение уничтожения после передачи нужно получить заново.
                </p>
                <button
                  className="button"
                  disabled={busy || !!pending || !handover || !physical || reason.trim().length < 3}
                  onClick={() =>
                    act('handover', { user_id: handover, physical_confirmed: physical, reason })
                  }
                >
                  Передать
                </button>
              </details>
            )}
          <DispositionRecovery
            key={doc.id}
            record={record!}
            data={data}
            busy={busy}
            pending={!!pending}
            photos={photoIds}
            can={can}
            act={act}
          />
          {!!rawScans.length && (
            <details className="panel">
              <summary>Журнал физических сканов · {rawScans.length}</summary>
              {rawScans.map((s: Row) => (
                <div className="disposition-scan" key={s.id}>
                  <span>
                    {product(s.product_id)?.name || s.product_id} · {num(s.quantity)} ·{' '}
                    {s.source_barcode}
                    <small>{s.voided ? 'Отменён: ' + s.void_reason : s.barcode}</small>
                  </span>
                  {working && mine && !hasPermit && !s.voided && (
                    <button
                      className="button"
                      disabled={busy || !!pending || reason.trim().length < 3}
                      onClick={() => act('scan.void', { scan_id: s.id, reason })}
                    >
                      Отменить с основанием
                    </button>
                  )}
                </div>
              ))}
              <p className="muted">
                Для исправления скана заполните основание в форме результата. Исходная запись
                остаётся в журнале.
              </p>
            </details>
          )}
          {record.act && (
            <div className="panel">
              <h3>
                <CheckCircle2 size={18} />
                {doc.status === 'reconciled'
                  ? 'Неизменяемый акт сверки и остановки'
                  : 'Неизменяемый акт выполнения'}
              </h3>
              <p>
                Физические движения, согласие клиента, исполнители, материалы и доказательства
                зафиксированы.
              </p>
              <a
                href={'/api/dispositions/' + doc.id + '/act/print'}
                target="_blank"
                rel="noreferrer"
                className="button"
              >
                Открыть акт для печати
              </a>
              <a
                download={doc.number + '.json'}
                href={
                  'data:application/json;charset=utf-8,' +
                  encodeURIComponent(JSON.stringify(JSON.parse(record.act.snapshot), null, 2))
                }
                className="button"
              >
                Скачать полный акт JSON
              </a>
              <p className="muted disposition-hash">SHA-256: {record.act.sha256}</p>
            </div>
          )}
        </>
      ) : (
        <>
          <div className="notice">
            Новая приёмка создаёт блокировку фактического карантинного остатка. Старые возвраты без
            такой связи требуют отдельной сверки происхождения; автоматически привязывать или
            списывать их нельзя.
          </div>
          <div className="panel">
            <h3>Распоряжения</h3>
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>Документ</th>
                    <th>Действие</th>
                    <th>Возврат</th>
                    <th>Этап</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {list.items.filter(visible).map((d: Row) => (
                    <tr key={d.id}>
                      <td>
                        <strong>{d.number}</strong>
                        <small>{date(d.created)}</small>
                      </td>
                      <td>{operations[d.body.operation]}</td>
                      <td>{retDoc(d.body.return_id)}</td>
                      <td>{states[d.status]}</td>
                      <td>
                        <button className="button" onClick={() => open(d.id)}>
                          Открыть
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {!list.items.filter(visible).length && <p>Распоряжений пока нет</p>}
            </div>
          </div>
          {can('return.disposition.request') && (
            <form className="panel" onSubmit={requestPlan}>
              <h3>Предложить решение клиенту</h3>
              <div className="form-grid">
                <label>
                  Фактически принятый возврат
                  <select
                    value={ret}
                    onChange={(e) => {
                      setRet(e.target.value);
                      setAmounts({});
                      setDestination('');
                      setMaterial('');
                    }}
                    required
                  >
                    <option value="">Выберите возврат с карантинным остатком</option>
                    {returns.map((id) => (
                      <option key={id} value={id}>
                        {retDoc(id)}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Действие
                  <select value={operation} onChange={(e) => setOperation(e.target.value)}>
                    {Object.entries(operations).map(([k, v]) => (
                      <option key={k} value={k}>
                        {v}
                      </option>
                    ))}
                  </select>
                </label>
                {operation !== 'dispose' && (
                  <label>
                    Ячейка назначения
                    <select
                      value={destination}
                      onChange={(e) => setDestination(e.target.value)}
                      required
                    >
                      <option value="">Выберите физическую ячейку</option>
                      {locations
                        .filter(
                          (l: Row) =>
                            ['storage', 'long', 'packing'].includes(l.kind) &&
                            !l.blocked &&
                            l.warehouse_id === selectedReturnScope?.warehouse_id,
                        )
                        .map((l: Row) => (
                          <option key={l.id} value={l.id}>
                            {l.code} · {l.zone}
                          </option>
                        ))}
                    </select>
                  </label>
                )}
              </div>
              {available
                .filter((h: Row) => h.return_id === ret)
                .map((h: Row) => (
                  <label key={h.id}>
                    {product(h.product_id)?.name || h.product_id} · {locationName(h.location_id)} ·{' '}
                    {h.lot || h.serial || 'Без партии'} ·{' '}
                    {h.quality === 'useful' ? 'Годный' : 'Брак'} · доступно{' '}
                    {num(Number(h.remaining) - Number(h.allocated))}
                    <input
                      aria-label={'Количество ' + h.id}
                      type="number"
                      value={amounts[h.id] || ''}
                      min="0"
                      max={Number(h.remaining) - Number(h.allocated)}
                      step="any"
                      placeholder="0 — не включать"
                      onChange={(e) => setAmounts((v) => ({ ...v, [h.id]: e.target.value }))}
                    />
                  </label>
                ))}
              {operation === 'repack' && (
                <div className="form-grid">
                  <label>
                    Упаковочный материал клиента
                    <select value={material} onChange={(e) => setMaterial(e.target.value)} required>
                      <option value="">Выберите материал</option>
                      {products
                        .filter(
                          (p: Row) =>
                            p.type === 'pack' &&
                            p.tracking === 'bulk' &&
                            p.active &&
                            p.owner_id === selectedReturnScope?.owner_id,
                        )
                        .map((p: Row) => (
                          <option key={p.id} value={p.id}>
                            {p.name} · {p.sku}
                          </option>
                        ))}
                    </select>
                  </label>
                  <label>
                    Общий согласуемый расход
                    <input
                      type="number"
                      value={materialQty}
                      onChange={(e) => setMaterialQty(e.target.value)}
                      min="0.000001"
                      step="any"
                      required
                    />
                  </label>
                </div>
              )}
              <label>
                Основание и инструкция
                <textarea
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  minLength={3}
                  maxLength={2000}
                  required
                />
              </label>
              <button
                className="button primary"
                disabled={
                  busy || !!pending || !ret || !Object.values(amounts).some((v) => Number(v) > 0)
                }
              >
                Отправить клиенту на согласование
              </button>
            </form>
          )}
        </>
      )}
    </div>
  );
}
