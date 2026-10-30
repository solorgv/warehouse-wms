import React, { useEffect, useState } from 'react';
import {
  ArrowLeft,
  ArrowRight,
  Boxes,
  CheckCircle2,
  HelpCircle,
  MapPin,
  Plus,
  Search,
  X,
} from 'lucide-react';
import { Row, num, date } from '../../shared/lib/model';
import MediaGallery from '../../shared/media/MediaGallery';
type Props = {
  data: Row;
  owner: string;
  warehouse: string;
  request: (url: string, body?: Row) => Promise<any>;
  onChanged: () => Promise<void>;
  onProduct: (id: string) => void;
};
const labels: Record<string, string> = {
  awaiting_identification: 'Ожидает идентификации',
  identified: 'Соответствие предложено',
  converted: 'Оприходовано',
  returned: 'Возвращено',
};
const actions: Record<string, string> = {
  'unknown.receive': 'Зарегистрировать неизвестный товар',
  'unknown.assign': 'Определить владельца',
  'unknown.propose': 'Предложить соответствие',
  'unknown.post': 'Подтвердить и оприходовать',
  'unknown.move': 'Переместить временный объект',
  'unknown.reverse': 'Отменить проведённую идентификацию',
};
export default function UnknownWorkspace({
  data,
  owner,
  warehouse,
  request,
  onChanged,
  onProduct,
}: Props) {
  const [list, setList] = useState<Row[]>([]),
    [detail, setDetail] = useState<Row | null>(null),
    [search, setSearch] = useState(''),
    [status, setStatus] = useState('all'),
    [error, setError] = useState(''),
    [form, setForm] = useState<string | null>(null),
    [next, setNext] = useState<string | null>(null);
  const can = (p: string) => data.permissions.includes(p);
  const params = new URLSearchParams();
  if (owner) params.set('owner_id', owner);
  if (warehouse) params.set('warehouse_id', warehouse);
  if (search) params.set('search', search);
  if (status !== 'all') params.set('status', status);
  const query = 'unknown?' + params;
  async function load(before?: string) {
    try {
      const r = await request(query + (before ? '&before=' + encodeURIComponent(before) : ''));
      setList((old) => (before ? [...old, ...r.items] : r.items));
      setNext(r.next);
      setError('');
    } catch (e) {
      setError((e as Error).message);
    }
  }
  useEffect(() => {
    const timer = setTimeout(() => load(), 200);
    return () => clearTimeout(timer);
  }, [query]);
  async function show(id: string) {
    try {
      setDetail(await request('unknown/' + id));
      setError('');
    } catch (e) {
      setError((e as Error).message);
    }
  }
  async function changed(id?: string) {
    setForm(null);
    await load();
    await onChanged();
    if (id || detail?.item?.id) await show(id || detail!.item.id);
  }
  const item = detail?.item,
    open = item && ['awaiting_identification', 'identified'].includes(item.status),
    location = (id: string) => data.locations.find((l: Row) => l.id === id)?.code || '—';
  return (
    <div className="unknown-workspace">
      <div className="storage-intro">
        <HelpCircle size={27} />
        <div>
          <b>Неопознанный товар учитывается отдельно</b>
          <p>
            Временный код, адрес и фотографии сохраняются до подтверждённого оприходования в SKU.
          </p>
        </div>
        {can('unknown.receive') && (
          <button className="button primary" onClick={() => setForm('unknown.receive')}>
            <Plus size={16} />
            Принять неизвестный товар
          </button>
        )}
      </div>
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      {!detail ? (
        <>
          <div className="toolbar">
            <label className="storage-search">
              <Search size={17} />
              <input
                aria-label="Поиск неизвестного товара"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Временный код, трек или описание"
              />
            </label>
            <select
              aria-label="Статус идентификации"
              value={status}
              onChange={(e) => setStatus(e.target.value)}
            >
              <option value="all">Все статусы</option>
              {Object.entries(labels).map(([key, label]) => (
                <option key={key} value={key}>
                  {label}
                </option>
              ))}
            </select>
          </div>
          <div className="unknown-grid">
            {list.map((row) => (
              <button className="card unknown-card" key={row.id} onClick={() => show(row.id)}>
                <div>
                  <Boxes size={23} />
                  <span className={'badge ' + (row.status === 'converted' ? 'green' : 'amber')}>
                    {labels[row.status]}
                  </span>
                </div>
                <h3 className="mono">{row.number}</h3>
                <b>{row.description}</b>
                <p>
                  {num(row.quantity)} {row.unit} · {location(row.location_id)}
                </p>
                <small>Входящий код: {row.incoming_code}</small>
                <span className="text-button">
                  Открыть карточку <ArrowRight size={15} />
                </span>
              </button>
            ))}
          </div>
          {!list.length && (
            <div className="empty">
              <HelpCircle size={30} />
              <h3>Нет объектов по выбранным условиям</h3>
            </div>
          )}
          {next && (
            <button className="button" onClick={() => load(next)}>
              Показать ещё
            </button>
          )}
        </>
      ) : (
        <>
          <button className="text-button" onClick={() => setDetail(null)}>
            <ArrowLeft size={15} />К очереди идентификации
          </button>
          <section className="card unknown-detail">
            <div className="toolbar">
              <div>
                <span className="eyebrow">ВРЕМЕННЫЙ ОБЪЕКТ</span>
                <h2 className="mono">{item.number}</h2>
              </div>
              <span className={'badge ' + (item.status === 'converted' ? 'green' : 'amber')}>
                {labels[item.status]}
              </span>
            </div>
            <p>{item.description}</p>
            <dl className="dossier-grid">
              <div>
                <dt>Входящий код</dt>
                <dd className="mono">{item.incoming_code}</dd>
              </div>
              <div>
                <dt>Количество</dt>
                <dd>
                  {num(item.quantity)} {item.unit}
                </dd>
              </div>
              <div>
                <dt>Адрес</dt>
                <dd>{location(item.location_id)}</dd>
              </div>
              <div>
                <dt>Владелец</dt>
                <dd>
                  {data.owners.find((o: Row) => o.id === item.owner_id)?.name || 'Ещё не определён'}
                </dd>
              </div>
              <div>
                <dt>Общий измеренный вес</dt>
                <dd>{num(item.weight_g)} г</dd>
              </div>
              <div>
                <dt>Размеры места, мм</dt>
                <dd>
                  {item.length_mm} × {item.width_mm} × {item.height_mm}
                </dd>
              </div>
            </dl>
            <div className="toolbar">
              {open && can('unknown.assign') && (
                <button className="button" onClick={() => setForm('unknown.assign')}>
                  Определить владельца
                </button>
              )}
              {open && item.owner_id && can('unknown.identify') && (
                <button className="button primary" onClick={() => setForm('unknown.propose')}>
                  Указать товары
                </button>
              )}
              {item.status === 'identified' && can('unknown.post') && (
                <button className="button primary" onClick={() => setForm('unknown.post')}>
                  <CheckCircle2 size={16} />
                  Оприходовать
                </button>
              )}
              {open && can('unknown.receive') && (
                <button className="button" onClick={() => setForm('unknown.move')}>
                  <MapPin size={16} />
                  Переместить
                </button>
              )}
              {item.status === 'converted' && can('unknown.post') && (
                <button className="button" onClick={() => setForm('unknown.reverse')}>
                  Исправить идентификацию
                </button>
              )}
            </div>
            {!!item.proposal.length && (
              <section className="dossier-section">
                <h3>Предложенное соответствие</h3>
                {item.proposal.map((line: Row, index: number) => (
                  <button
                    className="unknown-proposal-line"
                    key={index}
                    onClick={() => onProduct(line.product_id)}
                  >
                    <PackageName data={data} id={line.product_id} />
                    <b>
                      {num(line.quantity)} {item.unit}
                    </b>
                    <small>{line.lot || line.serial || ''}</small>
                  </button>
                ))}
              </section>
            )}
            <section className="dossier-section">
              <h3>Фото поступившего товара и документы</h3>
              <MediaGallery entityType="unknown" entityId={item.id} data={data} request={request} />
            </section>
            <section className="dossier-section">
              <h3>История идентификации</h3>
              {detail.history.map((event: Row) => (
                <div className="unknown-history" key={event.id}>
                  <b>{actions[event.action] || event.action}</b>
                  <small>{date(event.created)}</small>
                  {event.details.reason && <p>{event.details.reason}</p>}
                </div>
              ))}
            </section>
          </section>
        </>
      )}
      {form && (
        <UnknownForm
          action={form}
          item={item}
          data={data}
          owner={owner}
          warehouse={warehouse}
          request={request}
          onClose={() => setForm(null)}
          onSaved={changed}
        />
      )}
    </div>
  );
}
function PackageName({ data, id }: { data: Row; id: string }) {
  const p = data.products.find((p: Row) => p.id === id);
  return (
    <span>
      <b>{p?.name || 'Товар'}</b>
      <small className="mono">{p?.sku}</small>
    </span>
  );
}
function UnknownForm({
  action,
  item,
  data,
  owner,
  warehouse,
  request,
  onClose,
  onSaved,
}: {
  action: string;
  item?: Row;
  data: Row;
  owner: string;
  warehouse: string;
  request: Props['request'];
  onClose: () => void;
  onSaved: (id?: string) => void;
}) {
  const [v, setV] = useState<Row>({
    owner_id: owner || item?.owner_id || data.owners[0]?.id || '',
    warehouse_id: warehouse || item?.warehouse_id || data.warehouses[0]?.id || '',
    quantity: '1',
    unit: 'шт',
    description: '',
    incoming_code: '',
    observed_barcodes: [],
    weight_g: '0',
    length_mm: 0,
    width_mm: 0,
    height_mm: 0,
    reason: '',
    ...item,
    lines: structuredClone(
      item?.proposal?.length
        ? item.proposal
        : [
            {
              product_id:
                data.products.find(
                  (p: Row) => p.owner_id === (item?.owner_id || owner || data.owners[0]?.id),
                )?.id || '',
              quantity: item?.quantity || '1',
            },
          ],
    ),
    location_id: '',
  });
  const [error, setError] = useState(''),
    [busy, setBusy] = useState(false);
  const change = (key: string, value: any) => setV({ ...v, [key]: value });
  const locations = data.locations.filter(
      (l: Row) =>
        l.warehouse_id === v.warehouse_id &&
        !l.blocked &&
        ['storage', 'receiving', 'returns'].includes(l.kind),
    ),
    products = data.products.filter((p: Row) => p.owner_id === v.owner_id && p.active);
  const text = (key: string, label: string, type = 'text', required = true) => (
    <label key={key}>
      {label}
      <input
        aria-label={label}
        type={type}
        step={type === 'number' ? 'any' : undefined}
        min={type === 'number' ? '0' : undefined}
        required={required}
        value={v[key] ?? ''}
        onChange={(e) => change(key, e.target.value)}
      />
    </label>
  );
  const address = (
    <>
      <label>
        Адрес назначения
        <select
          aria-label="Адрес назначения"
          required
          value={v.location_id}
          onChange={(e) => change('location_id', e.target.value)}
        >
          <option value="">Выберите адрес</option>
          {locations.map((l: Row) => (
            <option key={l.id} value={l.id}>
              {l.code} · {l.zone}
            </option>
          ))}
        </select>
      </label>
      {text('location_barcode', 'Скан адреса назначения')}
    </>
  );
  async function submit() {
    setBusy(true);
    setError('');
    try {
      const r = await request('command', {
        ...v,
        action,
        command_id: crypto.randomUUID(),
        ...(item ? { id: item.id, version: item.version } : {}),
      });
      onSaved(r.id);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="modal-overlay unknown-form-overlay">
      <section
        className="modal wide-modal"
        role="dialog"
        aria-modal="true"
        aria-label={actions[action]}
      >
        <div className="modal-head">
          <h2>{actions[action]}</h2>
          <button
            className="icon-button"
            aria-label="Закрыть операцию идентификации"
            onClick={onClose}
          >
            <X />
          </button>
        </div>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            submit();
          }}
        >
          <div className="form-body">
            <div className="dossier-form">
              {['unknown.receive', 'unknown.assign'].includes(action) && (
                <label>
                  Владелец
                  <select
                    aria-label="Владелец неизвестного товара"
                    value={v.owner_id}
                    onChange={(e) => change('owner_id', e.target.value)}
                  >
                    {action === 'unknown.receive' &&
                      data.permissions.includes('unknown.unassigned') && (
                        <option value="">Ещё не определён</option>
                      )}
                    {data.owners.map((o: Row) => (
                      <option key={o.id} value={o.id}>
                        {o.name}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              {action === 'unknown.receive' && (
                <>
                  <label>
                    Склад
                    <select
                      aria-label="Склад неизвестного товара"
                      value={v.warehouse_id}
                      onChange={(e) => change('warehouse_id', e.target.value)}
                    >
                      {data.warehouses.map((w: Row) => (
                        <option key={w.id} value={w.id}>
                          {w.name}
                        </option>
                      ))}
                    </select>
                  </label>
                  {text('incoming_code', 'Входящий трек / код', 'text', false)}
                  {text('description', 'Описание поступившего товара')}
                  {text('quantity', 'Количество временного объекта', 'number')}
                  <label>
                    Единица
                    <select value={v.unit} onChange={(e) => change('unit', e.target.value)}>
                      {['шт', 'кг', 'г', 'л', 'м', 'м²', 'м³'].map((unit) => (
                        <option key={unit}>{unit}</option>
                      ))}
                    </select>
                  </label>
                  {text('weight_g', 'Общий вес, г', 'number', false)}
                  {text('length_mm', 'Длина места, мм', 'number', false)}
                  {text('width_mm', 'Ширина места, мм', 'number', false)}
                  {text('height_mm', 'Высота места, мм', 'number', false)}
                  <label>
                    Связанная поставка
                    <select
                      value={v.receipt_id || ''}
                      onChange={(e) => change('receipt_id', e.target.value)}
                    >
                      <option value="">Без предварительной поставки</option>
                      {data.documents
                        .filter(
                          (d: Row) =>
                            d.kind === 'receipt' &&
                            d.owner_id === v.owner_id &&
                            d.warehouse_id === v.warehouse_id &&
                            ['expected', 'receiving', 'partial'].includes(d.status),
                        )
                        .map((d: Row) => (
                          <option key={d.id} value={d.id}>
                            {d.number}
                          </option>
                        ))}
                    </select>
                  </label>
                  {address}
                </>
              )}
              {['unknown.post', 'unknown.move', 'unknown.reverse'].includes(action) && (
                <>
                  {text('source_barcode', 'Скан исходного адреса')}
                  {text('barcode', 'Скан временного кода / трека')}
                  {address}
                </>
              )}
            </div>
            {action === 'unknown.propose' && (
              <>
                <div className="notice">
                  Всего принято {num(item?.quantity)} {item?.unit}. Сумма строк должна точно
                  совпадать. На этом шаге складской остаток ещё не увеличится.
                </div>
                {v.lines.map((line: Row, index: number) => {
                  const p = products.find((p: Row) => p.id === line.product_id);
                  const update = (key: string, value: any) =>
                    change(
                      'lines',
                      v.lines.map((l: Row, i: number) =>
                        i === index ? { ...l, [key]: value } : l,
                      ),
                    );
                  return (
                    <div className="order-edit-line" key={index}>
                      <label>
                        Товар
                        <select
                          aria-label={'Товар идентификации ' + (index + 1)}
                          required
                          value={line.product_id}
                          onChange={(e) => update('product_id', e.target.value)}
                        >
                          <option value="">Выберите товар</option>
                          {products.map((p: Row) => (
                            <option key={p.id} value={p.id}>
                              {p.sku} · {p.name}
                            </option>
                          ))}
                        </select>
                      </label>
                      <div className="dossier-form">
                        <label>
                          Количество
                          <input
                            aria-label={'Количество идентификации ' + (index + 1)}
                            required
                            type="number"
                            min="0.000001"
                            step="any"
                            value={line.quantity}
                            onChange={(e) => update('quantity', e.target.value)}
                          />
                        </label>
                        {p?.tracking === 'lot' && (
                          <label>
                            Партия
                            <input
                              required
                              value={line.lot || ''}
                              onChange={(e) => update('lot', e.target.value)}
                            />
                          </label>
                        )}
                        {p?.expiry_required === 1 && (
                          <label>
                            Годен до
                            <input
                              required
                              type="date"
                              value={line.expiry || ''}
                              onChange={(e) => update('expiry', e.target.value)}
                            />
                          </label>
                        )}
                        <label>
                          Качество
                          <select
                            value={line.quality || 'useful'}
                            onChange={(e) => update('quality', e.target.value)}
                          >
                            <option value="useful">Годный</option>
                            <option value="defective">Брак</option>
                          </select>
                        </label>
                        <label>
                          Фонд
                          <select
                            value={line.state || 'stock'}
                            onChange={(e) => update('state', e.target.value)}
                          >
                            <option value="stock">Основной</option>
                            <option value="quarantine">Карантин</option>
                          </select>
                        </label>
                      </div>
                      {p && ['serial', 'marked'].includes(p.tracking) && (
                        <label>
                          Серии / маркировка — одна единица на строку
                          <textarea
                            placeholder="Серия | полный код маркировки"
                            value={(line.serials || [])
                              .map((x: any) =>
                                typeof x === 'string' ? x : x.serial + ' | ' + x.mark_raw,
                              )
                              .join('\n')}
                            onChange={(e) =>
                              update(
                                'serials',
                                e.target.value
                                  .split('\n')
                                  .filter(Boolean)
                                  .map((x) =>
                                    p.tracking === 'marked'
                                      ? {
                                          serial: x.split(' | ')[0],
                                          mark_raw: x.split(' | ').slice(1).join(' | '),
                                        }
                                      : x,
                                  ),
                              )
                            }
                          />
                        </label>
                      )}
                      <button
                        type="button"
                        className="text-button"
                        onClick={() =>
                          change(
                            'lines',
                            v.lines.filter((_: any, i: number) => i !== index),
                          )
                        }
                      >
                        Удалить строку
                      </button>
                    </div>
                  );
                })}
                <button
                  type="button"
                  className="button"
                  onClick={() =>
                    change('lines', [...v.lines, { product_id: products[0]?.id, quantity: '1' }])
                  }
                >
                  <Plus size={15} />
                  Добавить SKU
                </button>
              </>
            )}
            {action === 'unknown.post' && (
              <label className="check-label">
                <input
                  type="checkbox"
                  checked={!!v.separate_receipt}
                  onChange={(e) => change('separate_receipt', e.target.checked)}
                />
                Выделить в отдельную поставку, если товар не входит в исходный план
              </label>
            )}
            {action !== 'unknown.receive' && (
              <label>
                Основание
                <textarea
                  aria-label="Основание операции идентификации"
                  required
                  value={v.reason}
                  onChange={(e) => change('reason', e.target.value)}
                />
              </label>
            )}
            {error && (
              <div className="error" role="alert">
                {error}
              </div>
            )}
          </div>
          <div className="modal-foot">
            <button type="button" className="button" onClick={onClose}>
              Отмена
            </button>
            <button className="button primary" disabled={busy}>
              {busy
                ? 'Выполняем…'
                : action === 'unknown.receive'
                  ? 'Зарегистрировать'
                  : 'Подтвердить операцию'}
            </button>
          </div>
        </form>
      </section>
    </div>
  );
}
