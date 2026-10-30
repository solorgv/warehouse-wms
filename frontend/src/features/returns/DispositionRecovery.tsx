import { useEffect, useRef, useState, FormEvent } from 'react';
import { Row, num } from '../../shared/lib/model';
type Props = {
  record: Row;
  data: Row;
  busy: boolean;
  pending: boolean;
  photos: string[];
  can: (permission: string) => boolean;
  act: (action: string, values?: Row) => Promise<void>;
};

export default function DispositionRecovery({
  record,
  data,
  busy,
  pending,
  photos,
  can,
  act,
}: Props) {
  const doc = record.document,
    body = doc.body,
    rec = body.reconciliation,
    uid = data.user.id,
    phase = doc.status,
    mine = body.executor === uid,
    groups = record.recovery_materials || [];
  const [reason, setReason] = useState(''),
    [physical, setPhysical] = useState(false),
    [item, setItem] = useState(''),
    [source, setSource] = useState(''),
    [barcode, setBarcode] = useState(''),
    [quantity, setQuantity] = useState('1'),
    [lot, setLot] = useState(''),
    [expiry, setExpiry] = useState(''),
    [consumed, setConsumed] = useState<Record<string, string>>({}),
    [consumptionReasons, setConsumptionReasons] = useState<Record<string, string>>({}),
    [independent, setIndependent] = useState(false);
  const sourceRef = useRef<HTMLInputElement>(null),
    barcodeRef = useRef<HTMLInputElement>(null);
  const raw = record.scans || [],
    active = raw.filter((s: Row) => !s.voided);
  const amount = (kind: string, id: string) =>
    active
      .filter(
        (s: Row) =>
          s.kind === kind && (kind === 'recovery_goods' ? s.hold_id === id : s.stock_id === id),
      )
      .reduce((sum: number, s: Row) => sum + Number(s.quantity), 0);
  const chosen = item.startsWith('g:')
    ? body.lines.find((l: Row) => l.hold_id === item.slice(2))
    : groups.find((m: Row) => m.stock_id === item.slice(2));
  const freshPhotos = photos.filter((id) => !rec?.preexisting_photo_ids?.includes(id));
  useEffect(() => {
    setBarcode('');
    setPhysical(false);
    if (phase === 'reconciling') barcodeRef.current?.focus();
  }, [doc.version]);
  const choose = (value: string) => {
    setItem(value);
    setBarcode('');
    setSource('');
    setQuantity('1');
    setLot('');
    setExpiry('');
    queueMicrotask(() => sourceRef.current?.focus());
  };
  const scan = (event: FormEvent) => {
    event.preventDefault();
    act('reconcile.scan', {
      ...(item.startsWith('g:')
        ? { hold_id: item.slice(2) }
        : { material_stock_id: item.slice(2) }),
      barcode,
      source_barcode: source,
      quantity,
      lot,
      expiry,
    });
  };
  const materialUse = groups
    .filter((g: Row) => Number(consumed[g.stock_id] || 0) > 0)
    .map((g: Row) => ({
      stock_id: g.stock_id,
      quantity: consumed[g.stock_id],
      reason: consumptionReasons[g.stock_id] || '',
    }));
  const participants = new Set([
    rec?.started_by,
    rec?.original_executor,
    rec?.submission?.submitted_by,
    body.executor,
    ...raw.map((s: Row) => s.created_by),
  ]);
  if (
    phase === 'in_progress' &&
    (mine || can('tsd.supervise')) &&
    can('return.disposition.execute')
  )
    return (
      <details className="panel recovery-start">
        <summary>Остановить обработку и выполнить физическую сверку</summary>
        <p>
          Используйте при нехватке упаковки, изменении товара, срока или других обстоятельствах.
          Прежняя операция завершена не будет. Все товары нужно физически вернуть и проверить на
          исходных адресах, упаковку — вернуть либо явно подтвердить фактический расход. Старое
          разрешение уничтожения теряет силу.
        </p>
        <label>
          Причина остановки
          <textarea
            value={reason}
            minLength={10}
            maxLength={2000}
            onChange={(e) => setReason(e.target.value)}
          />
        </label>
        <label className="check">
          <input
            type="checkbox"
            checked={physical}
            onChange={(e) => setPhysical(e.target.checked)}
          />
          Подтверждаю фактическое принятие товара и упаковки на сверку
        </label>
        <button
          className="button"
          disabled={busy || pending || !physical || reason.trim().length < 10}
          onClick={() => act('reconcile.start', { reason, physical_confirmed: physical })}
        >
          Начать сверку незавершённой работы
        </button>
      </details>
    );
  if (!['reconciling', 'reconciliation_review', 'reconciled'].includes(phase)) return null;
  return (
    <>
      <div className="notice">
        <strong>
          {phase === 'reconciling'
            ? 'Физическая сверка незавершённой обработки'
            : phase === 'reconciliation_review'
              ? 'Нужна независимая проверка сверки'
              : 'Обработка остановлена после независимой сверки'}
        </strong>
        <p>{rec.reason}</p>
        <p>
          Товар остаётся в исходном карантине. Выпуск в продажу или утилизация по прежнему
          распоряжению не выполняются. После закрытия сверки оформляется новое предложение клиенту.
        </p>
      </div>
      <div className="panel">
        <h3>Подтвердить товар на исходных адресах</h3>
        <div className="table-scroll">
          <table className="disposition-items">
            <thead>
              <tr>
                <th>Товар / источник</th>
                <th>В исходном распоряжении</th>
                <th>Проверено на источнике</th>
              </tr>
            </thead>
            <tbody>
              {body.lines.map((l: Row) => (
                <tr key={l.hold_id}>
                  <td>
                    {l.name}
                    <small>
                      {l.sku} ·{' '}
                      {data.locations.find((x: Row) => x.id === l.source.location_id)?.code ||
                        l.source.location_id}
                      <br />
                      {l.source.lot} {l.source.expiry} {l.source.serial}
                    </small>
                  </td>
                  <td data-label="По распоряжению">
                    {num(l.quantity)} {l.unit}
                  </td>
                  <td data-label="Проверено на источнике">
                    {num(amount('recovery_goods', l.hold_id))} {l.unit}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      {groups.length > 0 && (
        <div className="panel">
          <h3>Сверить выделенную упаковку</h3>
          <p>
            Пропавшая упаковка не считается израсходованной автоматически. Для каждого источника
            сумма физически возвращённого и явно заявленного расхода должна совпасть с ранее
            выделенным количеством.
          </p>
          {groups.map((g: Row) => (
            <div className="notice" key={g.stock_id}>
              <strong>{g.name}</strong>
              <p>
                Выделено {num(g.quantity)} {g.unit}; на исходный адрес проверено{' '}
                {num(amount('recovery_material', g.stock_id))} {g.unit}. Источник:{' '}
                {data.locations.find((x: Row) => x.id === g.source.location_id)?.code ||
                  g.source.location_id}
                .
              </p>
              {phase === 'reconciling' && mine && (
                <div className="form-grid">
                  <label>
                    Фактически израсходовано · {g.sku}
                    <input
                      type="number"
                      min="0"
                      max={g.quantity}
                      step="any"
                      value={consumed[g.stock_id] || ''}
                      placeholder="0 — расход не заявлен"
                      onChange={(e) => setConsumed((v) => ({ ...v, [g.stock_id]: e.target.value }))}
                    />
                  </label>
                  <label>
                    Основание фактического расхода · {g.sku}
                    <textarea
                      value={consumptionReasons[g.stock_id] || ''}
                      onChange={(e) =>
                        setConsumptionReasons((v) => ({ ...v, [g.stock_id]: e.target.value }))
                      }
                      minLength={10}
                      maxLength={2000}
                    />
                  </label>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
      {phase === 'reconciling' && mine && can('return.disposition.execute') && (
        <>
          <form className="panel" onSubmit={scan}>
            <h3>Сканирование физического возврата на исходный адрес</h3>
            <div className="form-grid">
              <label>
                Что проверяем
                <select value={item} onChange={(e) => choose(e.target.value)} required>
                  <option value="">Выберите строку</option>
                  <optgroup label="Товар в карантине">
                    {body.lines.map((l: Row) => (
                      <option key={l.hold_id} value={'g:' + l.hold_id}>
                        {l.name} · {num(amount('recovery_goods', l.hold_id))}/{num(l.quantity)}
                      </option>
                    ))}
                  </optgroup>
                  {groups.length > 0 && (
                    <optgroup label="Возвращаемая упаковка">
                      {groups.map((g: Row) => (
                        <option key={g.stock_id} value={'m:' + g.stock_id}>
                          {g.name} · {num(amount('recovery_material', g.stock_id))}/
                          {num(g.quantity)}
                        </option>
                      ))}
                    </optgroup>
                  )}
                </select>
              </label>
              <label>
                Скан исходного адреса
                <input
                  ref={sourceRef}
                  value={source}
                  onChange={(e) => setSource(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault();
                      barcodeRef.current?.focus();
                    }
                  }}
                  autoComplete="off"
                  required
                />
              </label>
              <label>
                Скан исходного кода товара или материала
                <input
                  ref={barcodeRef}
                  value={barcode}
                  onChange={(e) => setBarcode(e.target.value)}
                  autoComplete="off"
                  required
                />
              </label>
              <label>
                Количество физической сверки
                <input
                  type="number"
                  min="0.000001"
                  step="any"
                  value={quantity}
                  onChange={(e) => setQuantity(e.target.value)}
                  required
                />
              </label>
              {item.startsWith('g:') && chosen?.tracking === 'lot' && (
                <>
                  <label>
                    Партия при сверке
                    <input value={lot} onChange={(e) => setLot(e.target.value)} required />
                  </label>
                  <label>
                    Срок при сверке
                    <input type="date" value={expiry} onChange={(e) => setExpiry(e.target.value)} />
                  </label>
                </>
              )}
            </div>
            <p className="muted">
              Каждая штука — отдельный скан. Используйте коды исходной отгрузки, даже если карточка
              товара позже изменилась.
            </p>
            <button className="button primary" disabled={busy || pending || !item}>
              Зафиксировать физическую сверку
            </button>
          </form>
          <form
            className="panel"
            onSubmit={(e) => {
              e.preventDefault();
              act('reconcile.submit', {
                reason,
                physical_complete: physical,
                photo_ids: freshPhotos,
                consumed_materials: materialUse,
              });
            }}
          >
            <h3>Передать сверку независимому ответственному</h3>
            <p>
              Добавьте и выберите новые фотографии после начала сверки в блоке фото. Выбрано
              подходящих фото: {freshPhotos.length}.
            </p>
            <label>
              Результат физической сверки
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
                checked={physical}
                onChange={(e) => setPhysical(e.target.checked)}
                required
              />
              Весь товар и выделенная упаковка физически сверены
            </label>
            <button
              className="button primary"
              disabled={busy || pending || !physical || !freshPhotos.length}
            >
              Представить сверку на независимую проверку
            </button>
          </form>
          <details className="panel">
            <summary>Исправить физический скан сверки</summary>
            <p>Укажите основание в результате сверки. Исходная запись сохраняется.</p>
            {raw
              .filter((s: Row) => s.kind.startsWith('recovery_'))
              .map((s: Row) => (
                <div className="disposition-scan" key={s.id}>
                  <span>
                    {data.products.find((p: Row) => p.id === s.product_id)?.name || s.product_id} ·{' '}
                    {s.quantity} · {s.source_barcode}
                    <small>{s.voided ? 'Отменён: ' + s.void_reason : s.barcode}</small>
                  </span>
                  {!s.voided && (
                    <button
                      className="button"
                      disabled={busy || pending || reason.trim().length < 3}
                      onClick={() => act('reconcile.scan.void', { scan_id: s.id, reason })}
                    >
                      Исправить с основанием
                    </button>
                  )}
                </div>
              ))}
          </details>
        </>
      )}
      {rec.submission && (
        <div className="panel">
          <h3>Представленный результат сверки</h3>
          <p>
            {rec.submission.submitted_name} · {rec.submission.submitted_at}
          </p>
          <p>{rec.submission.reason}</p>
          <h4>Явно заявленный фактический расход</h4>
          {rec.submission.consumed_materials.length ? (
            rec.submission.consumed_materials.map((m: Row) => (
              <p key={m.stock_id}>
                {m.name}: {num(m.quantity)} {m.unit}
                <small>{m.reason}</small>
              </p>
            ))
          ) : (
            <p>
              Расход не заявлен. Вся ранее выделенная упаковка подтверждена на исходных адресах.
            </p>
          )}
          <h4>Зафиксированные новые доказательства</h4>
          {rec.submission.photos.map((p: Row) => (
            <p key={p.id}>
              {can('media.read') ? (
                <a href={'/api/media/' + p.id} target="_blank" rel="noreferrer">
                  {p.name}
                </a>
              ) : (
                p.name
              )}
              <small>SHA-256: {p.sha256}</small>
            </p>
          ))}
        </div>
      )}
      {phase === 'reconciliation_review' &&
        can('return.disposition.reconcile') &&
        can('quality.write') && (
          <div className="panel">
            <h3>Независимое решение по остановленной работе</h3>
            {participants.has(uid) ? (
              <p className="notice">
                Вы участвовали в физической обработке. Решение должен принять другой уполномоченный
                сотрудник.
              </p>
            ) : (
              <>
                <p>
                  Проверьте весь товар на исходных адресах, выделенную и возвращённую упаковку, явно
                  заявленный расход и новые фото. Подтверждение остановит прежнее распоряжение;
                  товар останется в карантине.
                </p>
                <label>
                  Основание независимого решения
                  <textarea
                    value={reason}
                    onChange={(e) => setReason(e.target.value)}
                    minLength={10}
                    maxLength={2000}
                  />
                </label>
                <label className="check">
                  <input
                    type="checkbox"
                    checked={independent}
                    onChange={(e) => setIndependent(e.target.checked)}
                  />
                  Независимо проверил физическую сверку и фактический расход
                </label>
                <div className="toolbar">
                  <button
                    className="button primary"
                    disabled={busy || pending || !independent || reason.trim().length < 10}
                    onClick={() =>
                      act('reconcile.approve', { reconciliation_approved: true, reason })
                    }
                  >
                    Подтвердить сверку и остановить прежнюю операцию
                  </button>
                  <button
                    className="button"
                    disabled={busy || pending || reason.trim().length < 10}
                    onClick={() =>
                      act('reconcile.reject', { reconciliation_approved: false, reason })
                    }
                  >
                    Вернуть на исправление
                  </button>
                </div>
              </>
            )}
          </div>
        )}
    </>
  );
}
