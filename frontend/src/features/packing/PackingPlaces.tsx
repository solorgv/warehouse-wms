import { useEffect, useRef, useState } from 'react';
import { Package, CheckCircle2, RotateCcw, X, ScanLine, Printer } from 'lucide-react';
import { createPortal } from 'react-dom';
import { Row, num, date } from '../../shared/lib/model';
import { PlaceCode } from './MultiPlacePacking';
type Props = {
  document: Row;
  data: Row;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => Promise<void>;
  onProduct: (id: string) => void;
};
export default function PackingPlaces({
  document: doc,
  data,
  request,
  onChanged,
  onProduct,
}: Props) {
  const [shipping, setShipping] = useState<Row | null>(null);
  const [printing, setPrinting] = useState<Row | null>(null),
    [codes, setCodes] = useState<Row>({}),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false),
    [target, setTarget] = useState<Row | null>(null),
    [reason, setReason] = useState(''),
    [barcode, setBarcode] = useState(''),
    [pending, setPending] = useState<Row | null>(null);
  const command = useRef(crypto.randomUUID());
  useEffect(() => {
    let alive = true;
    setShipping(null);
    if (data.permissions.includes('shipment.read'))
      request('order/' + doc.id + '/shipping')
        .then((r) => {
          if (alive) setShipping(r);
        })
        .catch((e) => {
          if (alive) setError(e.message);
        });
    return () => {
      alive = false;
    };
  }, [doc.id, doc.version, data.parcels]);
  useEffect(() => {
    const stop = () => setPrinting(null);
    window.addEventListener('afterprint', stop);
    return () => window.removeEventListener('afterprint', stop);
  }, []);
  const rows = data.parcels
      .filter((p: Row) => p.order_id === doc.id && p.status !== 'invalid')
      .sort((a: Row, b: Row) => (a.body.position || 0) - (b.body.position || 0)),
    history = data.parcels.filter((p: Row) => p.order_id === doc.id && p.status === 'invalid'),
    can = (p: string) => data.permissions.includes(p);
  async function send(payload: Row) {
    setBusy(true);
    setError('');
    try {
      const result = await request('command', payload);
      setPending(null);
      command.current = crypto.randomUUID();
      setTarget(null);
      await onChanged();
      if (payload.action === 'order.repack')
        location.assign('/tsd?session_id=' + encodeURIComponent(result.session_id));
    } catch (e) {
      const err = e as Error & { status?: number };
      if (err.status) setPending(null);
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }
  function perform(payload: Row) {
    const value = { command_id: command.current, ...payload };
    setPending(value);
    send(value);
  }
  if (!rows.length && !history.length) return null;
  return (
    <section className="packing-places">
      <div className="toolbar">
        <h3>
          <Package size={18} /> Места и фактический состав
        </h3>
        <span className="pill">
          {rows.length} записей ·{' '}
          {rows.filter((p: Row) => ['verified', 'shipped'].includes(p.status)).length} проверено
        </span>
      </div>
      <p>
        Перед передачей требуется проверка всех действующих ярлыков. Вскрытие отменяет прежние
        ярлыки и возвращает заказ на упаковку.
      </p>
      {shipping?.trips.map((t: Row) => (
        <div className="notice" key={t.id}>
          <b>Рейс {t.number}</b>
          <p>
            {t.carrier} · {t.route} · {t.vehicle} · {t.dock}
          </p>
          {t.status === 'loading' && (
            <p>
              Перед изменением или отменой заказа физически извлеките все короба из паллет и снимите
              заказ с рейса.
            </p>
          )}
          {t.can_open && (
            <a
              className="button small"
              href={'/?trip_id=' + encodeURIComponent(t.id) + '#shipping'}
            >
              Открыть рейс и паллеты
            </a>
          )}
        </div>
      ))}
      {rows.map((p: Row, index: number) => (
        <article className="packing-place-card" key={p.id}>
          <header>
            <b>Место {p.body.position || index + 1}</b>
            <span
              className={
                'badge ' + (['verified', 'shipped'].includes(p.status) ? 'green' : 'amber')
              }
            >
              {{
                counted_open: 'Вскрыто при пересчёте',
                printed: 'Ярлык не проверен',
                verified: 'Проверено',
                shipped: 'Передано',
              }[p.status as string] || p.status}
            </span>
          </header>
          <small>
            {num(p.weight_g)} г · {p.body.material || 'Упаковка'}
            {p.body.fbo_code ? ' · FBO: ' + p.body.fbo_code : ''}
          </small>
          {shipping?.places
            .filter((x: Row) => x.parcel_id === p.id)
            .map((x: Row) => (
              <div className="packing-place-location" key={x.pallet_id}>
                <b>Паллета {x.pallet_barcode}</b>
                <span>
                  {x.pallet_status === 'loaded'
                    ? 'Загружено в машину'
                    : x.pallet_status === 'dispatched'
                      ? 'Передано перевозчику'
                      : 'Адрес: ' + x.location_code + ' · ' + x.zone}
                </span>
              </div>
            ))}
          <PlaceCode code={p.barcode} />
          {p.body.schema === 'multi-place-v1' && (
            <button
              className="button small"
              onClick={() => {
                setPrinting(p);
                setTimeout(() => window.print(), 100);
              }}
            >
              <Printer size={14} /> Печатать код места {index + 1}
            </button>
          )}
          {p.body.schema === 'multi-place-v1' ? (
            <div className="packing-place-contents">
              {p.body.contents.map((line: Row, i: number) => (
                <button key={i} onClick={() => onProduct(line.product_id)}>
                  <div>
                    <b>{line.product_snapshot.name}</b>
                    <small>
                      {line.product_snapshot.sku}
                      {line.serial ? ' · серия ' + line.serial : ''}
                      {line.lot ? ' · партия ' + line.lot : ''}
                    </small>
                    {line.mark_raw && <code>{line.mark_raw}</code>}
                  </div>
                  <span>
                    {num(line.quantity)} {line.product_snapshot.unit}
                  </span>
                </button>
              ))}
            </div>
          ) : (
            <div className="notice">
              {p.boxes > 1
                ? 'Старый агрегированный учёт: ' +
                  p.boxes +
                  ' мест под одной записью, без раздельного состава.'
                : 'Упаковка создана в одноместном режиме.'}
            </div>
          )}
          {can('pack.write') &&
            p.status === 'printed' &&
            ['packed', 'waiting_fbo', 'partially_shipped'].includes(doc.status) && (
              <form
                className="packing-place-verify"
                onSubmit={(e) => {
                  e.preventDefault();
                  perform({ action: 'parcel.verify', id: p.id, barcode: codes[p.id] || '' });
                }}
              >
                <label>
                  Физический скан ярлыка
                  <input
                    aria-label={'Проверка ярлыка места ' + (index + 1)}
                    value={codes[p.id] || ''}
                    onChange={(e) => setCodes({ ...codes, [p.id]: e.target.value })}
                    disabled={busy || !!pending}
                    autoComplete="off"
                  />
                </label>
                <button className="button" disabled={busy || !!pending || !codes[p.id]}>
                  <ScanLine size={15} /> Проверить место {index + 1}
                </button>
              </form>
            )}
          {can('pack.reopen') &&
            p.status !== 'shipped' &&
            !shipping?.trips.some((t: Row) => t.status === 'loading') &&
            p.body.schema === 'multi-place-v1' &&
            ['packed', 'waiting_fbo', 'partially_shipped'].includes(doc.status) && (
              <button
                className="button small"
                disabled={busy || !!pending}
                onClick={() => {
                  command.current = crypto.randomUUID();
                  setTarget(p);
                  setReason('');
                  setBarcode('');
                  setError('');
                }}
              >
                <RotateCcw size={14} /> Вскрыть место {index + 1}
              </button>
            )}
        </article>
      ))}
      {!!history.length && (
        <details className="packing-place-history">
          <summary>Аннулированные ярлыки · {history.length}</summary>
          {history.map((p: Row) => (
            <div key={p.id}>
              <b className="mono">{p.barcode}</b>
              <small>
                {date(p.created)} · {num(p.weight_g)} г
              </small>
            </div>
          ))}
        </details>
      )}
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      {pending && !busy && (
        <button className="button" onClick={() => send(pending)}>
          Повторить неподтверждённое действие с местом
        </button>
      )}
      {target && (
        <div className="modal-overlay">
          <section className="modal">
            <div className="modal-head">
              <h2>Вскрытие места</h2>
              <button
                className="icon-button"
                aria-label="Закрыть вскрытие места"
                disabled={busy || !!pending}
                onClick={() => setTarget(null)}
              >
                <X />
              </button>
            </div>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                perform({
                  action: 'order.repack',
                  id: doc.id,
                  version: doc.version,
                  parcel_id: target.id,
                  barcode,
                  reason,
                });
              }}
            >
              <div className="form-body">
                <div className="notice">
                  Сканирование содержимого этого места будет выполнено заново. Состав невскрытых
                  коробов сохранится. Все коробки, вскрытые при пересчёте, потребуют повторных
                  сканов. Ярлыки оставшихся на складе мест будут аннулированы; переданные
                  перевозчику места сохранят свои ярлыки. После завершения проверьте новые коды.
                </div>
                <label>
                  Скан ярлыка вскрываемого места
                  <input
                    aria-label="Скан вскрываемого места"
                    value={barcode}
                    onChange={(e) => setBarcode(e.target.value)}
                    required
                    disabled={busy || !!pending}
                  />
                </label>
                <label>
                  Основание
                  <textarea
                    aria-label="Основание вскрытия места"
                    required
                    minLength={3}
                    maxLength={1000}
                    value={reason}
                    onChange={(e) => setReason(e.target.value)}
                    disabled={busy || !!pending}
                  />
                </label>
              </div>
              <div className="modal-foot">
                <button className="button primary" disabled={busy || !!pending}>
                  Начать переупаковку
                </button>
              </div>
            </form>
          </section>
        </div>
      )}
      {printing &&
        createPortal(
          <div className="place-label-print">
            <h2>СкладOS · место {printing.body.position}</h2>
            <b>{doc.number}</b>
            <PlaceCode code={printing.barcode} />
            <p>{num(printing.weight_g)} г · внутренний код места</p>
          </div>,
          document.body,
        )}
    </section>
  );
}
