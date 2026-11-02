import { FormEvent, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import JsBarcode from 'jsbarcode';
import { Package, Plus, ScanLine, CheckCircle2, RotateCcw, Trash2, Printer } from 'lucide-react';
import PackingInstructions from './PackingInstructions';
import PackingRulePanel from './PackingRulePanel';
import { Row, num } from '../../shared/lib/model';
import ScanSimulator from '../devices/ScanSimulator';
import { packingCodes } from '../devices/scanSimulation';
export function PlaceCode({ code }: { code: string }) {
  const ref = useRef<SVGSVGElement>(null);
  useEffect(() => {
    if (ref.current)
      JsBarcode(ref.current, code, {
        format: 'CODE128',
        height: 45,
        width: 1.4,
        fontSize: 11,
        margin: 8,
      });
  }, [code]);
  return <svg className="place-code" ref={ref} />;
}
type Props = {
  request: (path: string, body?: Row) => Promise<any>;
  session: Row;
  data: Row;
  execute: (payload: Row) => Promise<any>;
  busy: boolean;
  pending: boolean;
  onProduct: (id: string) => void;
};
export default function MultiPlacePacking({
  session,
  data,
  execute,
  busy,
  pending,
  onProduct,
  request,
}: Props) {
  const [packingInputs, setPackingInputs] = useState<Row>({});
  const body = session.body,
    places = body.places.filter((p: Row) => p.status !== 'removed'),
    active = places.find((p: Row) => p.id === body.active_place),
    doc = data.documents.find((d: Row) => d.id === session.document_id);
  const [placeCode, setPlaceCode] = useState(''),
    [barcode, setBarcode] = useState(''),
    [quantity, setQuantity] = useState('1'),
    [weight, setWeight] = useState(''),
    [material, setMaterial] = useState('Короб'),
    [printing, setPrinting] = useState<Row | null>(null),
    codeInput = useRef<HTMLInputElement>(null),
    productInput = useRef<HTMLInputElement>(null);
  useEffect(() => {
    setWeight(active?.weight_g || '');
    setMaterial(active?.material || 'Короб');
    setBarcode('');
    setQuantity('1');
    if (active) productInput.current?.focus();
    else codeInput.current?.focus();
  }, [active?.id]);
  useEffect(() => {
    const stop = () => setPrinting(null);
    window.addEventListener('afterprint', stop);
    return () => window.removeEventListener('afterprint', stop);
  }, []);
  useEffect(() => {
    setBarcode('');
    setQuantity('1');
  }, [active?.scans?.at(-1)?.id]);
  const locked = busy || pending;
  async function call(action: string, extra: Row = {}) {
    return execute({ action, id: session.id, version: session.version, ...extra });
  }
  async function select(e: FormEvent) {
    e.preventDefault();
    const r = await call('tsd.pack.place.select', { barcode: placeCode });
    if (r) setPlaceCode('');
  }
  async function scan(e: FormEvent) {
    e.preventDefault();
    const r = await call('tsd.pack.scan', { barcode, quantity });
    if (r) {
      setBarcode('');
      setQuantity('1');
      productInput.current?.focus();
    }
  }
  function reason(action: string, p: Row, extra: Row = {}) {
    const value = window.prompt(
      action.endsWith('reopen')
        ? 'Основание вскрытия. Состав этого места нужно будет проверить заново.'
        : 'Основание изменения состава места:',
    );
    if (value) call(action, { place_id: p.id, reason: value, ...extra });
  }
  const amounts: Row = {};
  for (const p of places)
    for (const scan of p.scans)
      for (const a of scan.allocations)
        amounts[a.product_id] = (amounts[a.product_id] || 0) + Number(a.quantity);
  const plan: Row = {};
  for (const r of data.reservations.filter((r: Row) => r.order_id === session.document_id)) {
    const s = data.stock.find((s: Row) => s.id === r.stock_id);
    if (s) plan[s.product_id] = (plan[s.product_id] || 0) + Number(r.quantity);
  }
  return (
    <section className="multi-pack-workspace">
      <div className="notice">
        <Package size={21} />
        <span>
          У каждого места свой состав, масса и код. Сначала напечатайте и прикрепите код, затем
          сканируйте его для выбора короба. Новые места станут готовыми к отгрузке после завершения
          всей упаковки и проверки ярлыков.
        </span>
      </div>
      <div className="multi-pack-plan">
        {Object.entries(plan).map(([id, expected]) => {
          const p = data.products.find((p: Row) => p.id === id);
          return (
            <button key={id} onClick={() => onProduct(id)}>
              <b>{p?.name}</b>
              <span>
                {num(amounts[id] || 0)} / {num(expected)} {p?.unit}
              </span>
            </button>
          );
        })}
      </div>
      <div className="toolbar">
        <h3>Места заказа · {places.length}</h3>
        <button className="button" disabled={locked} onClick={() => call('tsd.pack.place.add')}>
          <Plus size={16} /> Добавить место
        </button>
      </div>
      <div className="multi-pack-places">
        {places.map((p: Row, index: number) => (
          <article
            className={'multi-pack-place ' + (p.id === active?.id ? 'active' : '')}
            key={p.id}
          >
            <header>
              <Package size={20} />
              <div>
                <b>Место {index + 1}</b>
                <small>
                  {p.status === 'closed' ? 'Закрыто · ' + num(p.weight_g) + ' г' : 'Открыто'} ·{' '}
                  {p.scans.length} сканов
                </small>
              </div>
              <span className={'badge ' + (p.status === 'closed' ? 'green' : '')}>
                {p.id === active?.id
                  ? 'Выбрано'
                  : p.status === 'closed'
                    ? 'Закрыто'
                    : 'Сканируйте код'}
              </span>
            </header>
            <PlaceCode code={p.barcode} />
            <div className="multi-pack-place-actions">
              <button
                className="button small"
                disabled={locked}
                onClick={() => {
                  setPrinting({ ...p, position: index + 1 });
                  setTimeout(() => window.print(), 100);
                }}
              >
                <Printer size={14} /> Печатать код места
              </button>
              {p.status === 'closed' ? (
                <button
                  className="button small"
                  disabled={locked}
                  onClick={() => reason('tsd.pack.place.reopen', p)}
                >
                  <RotateCcw size={14} /> Вскрыть и пересканировать
                </button>
              ) : (
                !p.scans.length && (
                  <button
                    className="icon-button"
                    aria-label={'Удалить пустое место ' + (index + 1)}
                    disabled={locked}
                    onClick={() => reason('tsd.pack.place.remove', p)}
                  >
                    <Trash2 size={15} />
                  </button>
                )
              )}
            </div>
          </article>
        ))}
      </div>
      <form className="multi-pack-place-select" onSubmit={select}>
        <label>
          Скан кода короба
          <input
            ref={codeInput}
            aria-label="Код выбранного места упаковки"
            value={placeCode}
            onChange={(e) => setPlaceCode(e.target.value)}
            disabled={locked}
            autoComplete="off"
            placeholder="Сканируйте прикреплённый код места"
          />
          <ScanSimulator
            label="Короб упаковки"
            choices={places
              .filter((p: Row) => p.status !== 'closed')
              .map((p: Row, i: number) => ({
                code: p.barcode,
                label: 'Место ' + (i + 1) + ' · ' + p.barcode,
              }))}
            disabled={locked}
            onScan={setPlaceCode}
          />
        </label>
        <button className="button" disabled={locked || !placeCode}>
          <ScanLine size={16} /> Выбрать место
        </button>
      </form>
      {active && (
        <section className="multi-pack-active">
          <h3>Товары выбранного места</h3>
          <small className="mono">{active.barcode}</small>
          <form className="tsd-pack-form" onSubmit={scan}>
            <label>
              Скан товара / серии / полного DataMatrix
              <input
                ref={productInput}
                aria-label="Товар выбранного места"
                value={barcode}
                onChange={(e) => setBarcode(e.target.value)}
                disabled={locked}
                autoComplete="off"
              />
              <ScanSimulator
                label="Товар в короб"
                choices={packingCodes(data, session.document_id)}
                disabled={locked}
                onScan={setBarcode}
              />
            </label>
            <label>
              Количество за скан
              <input
                aria-label="Количество товара выбранного места"
                type="number"
                min="0.000001"
                step="any"
                value={quantity}
                onChange={(e) => setQuantity(e.target.value)}
                disabled={locked}
              />
              <small>
                Для весовых и мерных товаров. Штучные единицы — по отдельному или упаковочному коду.
              </small>
            </label>
            <button className="button primary" disabled={locked || !barcode}>
              Записать товар в место
            </button>
          </form>
          <div className="multi-pack-scans">
            {active.scans.map((scan: Row) => {
              const p = data.products.find((p: Row) => p.id === scan.product_id);
              return (
                <div key={scan.id}>
                  <button onClick={() => onProduct(scan.product_id)}>
                    <b>{p?.name}</b>
                    <small>
                      {num(scan.unit_quantity)} {p?.unit}
                    </small>
                  </button>
                  <button
                    className="icon-button"
                    aria-label={'Удалить скан ' + scan.id}
                    disabled={locked}
                    onClick={() =>
                      reason('tsd.pack.place.scan_remove', active, { scan_id: scan.id })
                    }
                  >
                    <Trash2 size={15} />
                  </button>
                </div>
              );
            })}
          </div>
          <PackingInstructions
            session={session}
            place={active}
            data={data}
            request={request}
            execute={execute}
            disabled={locked}
          />
          <PackingRulePanel
            session={session}
            placeId={active.id + ':' + active.revision}
            request={request}
            value={packingInputs}
            onChange={setPackingInputs}
            disabled={locked}
          />
          <form
            className="multi-pack-close"
            onSubmit={(e) => {
              e.preventDefault();
              call('tsd.pack.place.close', {
                place_id: active.id,
                weight_g: weight,
                material,
                ...packingInputs,
              });
            }}
          >
            <label>
              Фактическая масса, г · ручной ввод
              <input
                aria-label="Масса выбранного места"
                type="number"
                min="0.000001"
                step="any"
                required
                value={weight}
                onChange={(e) => setWeight(e.target.value)}
                disabled={locked}
              />
            </label>
            <label>
              Упаковочный материал
              <input
                aria-label="Материал выбранного места"
                required
                value={material}
                maxLength={200}
                onChange={(e) => setMaterial(e.target.value)}
                disabled={locked}
              />
            </label>
            <button className="button" disabled={locked || !active.scans.length}>
              Закрыть выбранное место
            </button>
          </form>
        </section>
      )}
      <div className="multi-pack-finish">
        <button
          className="button"
          disabled={locked}
          onClick={() => {
            const reason = window.prompt('Основание отмены упаковочной сессии:');
            if (reason) {
              const spent = places.some(
                (p: Row) => p.material_consumption_id || p.previous_material_consumptions?.length,
              );
              if (
                spent &&
                !confirm(
                  'Подтвердите: товары сохранены и находятся под контролем. Израсходованная упаковка не возвращается автоматически.',
                )
              )
                return;
              call('tsd.cancel', { reason, physical_goods_secured: spent });
            }
          }}
        >
          Отменить сессию упаковки
        </button>
        <p>
          Проведение проверит сумму состава всех мест. Остатки спишутся при фактической отгрузке.
        </p>
        <button
          className="button primary"
          disabled={locked || !places.length || places.some((p: Row) => p.status !== 'closed')}
          onClick={() => call('tsd.commit')}
        >
          <CheckCircle2 size={18} /> Завершить упаковку заказа
        </button>
      </div>
      {printing &&
        createPortal(
          <div className="place-label-print">
            <h2>СкладOS · место {printing.position}</h2>
            <b>{doc?.number}</b>
            <PlaceCode code={printing.barcode} />
            <p>Внутренний код места упаковки</p>
          </div>,
          document.body,
        )}
    </section>
  );
}
