import React, { useEffect, useState } from 'react';
import { Camera, Check, FileText, Package, Pencil, ShieldCheck, X } from 'lucide-react';
import { Row, num, tracking, kind, fieldNames } from '../../shared/lib/model';
import ProductGovernance from './ProductGovernance';
import MediaGallery from '../../shared/media/MediaGallery';
type Props = {
  id: string;
  item?: Row;
  orderId?: string;
  data: Row;
  request: (url: string, body?: Row) => Promise<any>;
  onClose: () => void;
  onChanged: () => void;
};
export const sections: [string, [string, string, string?][]][] = [
  [
    'Описание товара',
    [
      ['description', 'Полное описание', 'textarea'],
      ['brand', 'Бренд'],
      ['manufacturer', 'Производитель'],
      ['manufacturer_address', 'Адрес производителя'],
      ['model', 'Модель'],
      ['material', 'Материал'],
      ['composition', 'Состав', 'textarea'],
      ['color', 'Цвет'],
      ['size', 'Размер'],
      ['purpose', 'Назначение'],
      ['gtin', 'GTIN'],
    ],
  ],
  [
    'Таможенные и коммерческие сведения',
    [
      ['tnved_code', 'Код ТН ВЭД'],
      ['hs_code', 'HS-код'],
      ['customs_description', 'Описание для таможни', 'textarea'],
      ['origin_country', 'Страна происхождения (код)'],
      ['country_of_dispatch', 'Страна отправления (код)'],
      ['invoice_name', 'Наименование в инвойсе'],
      ['declared_value', 'Заявленная стоимость', 'number'],
      ['currency', 'Валюта заявленной стоимости'],
      ['net_weight_g', 'Вес нетто, г', 'number'],
      ['gross_weight_g', 'Вес брутто, г', 'number'],
    ],
  ],
  [
    'Документы и обращение с товаром',
    [
      ['certificate_number', 'Сертификат'],
      ['declaration_number', 'Декларация соответствия'],
      ['certificate_valid_until', 'Действует до', 'date'],
      ['storage_conditions', 'Условия хранения', 'textarea'],
      ['handling_instructions', 'Инструкция по обработке', 'textarea'],
      ['dangerous_goods_class', 'Класс опасности'],
      ['un_number', 'Номер UN'],
    ],
  ],
];
const value = (x: any) =>
  x === undefined || x === null || x === ''
    ? 'Не указано'
    : typeof x === 'object'
      ? JSON.stringify(x, null, 2)
      : String(x);
export default function ProductDossier({
  id,
  item,
  orderId,
  data,
  request,
  onClose,
  onChanged,
}: Props) {
  const [record, setRecord] = useState<Row | null>(null),
    [tab, setTab] = useState(item?.snapshot ? 'order' : 'catalog'),
    [editing, setEditing] = useState(false),
    [profile, setProfile] = useState<Row>({}),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('');
  async function load() {
    try {
      const r = await request('product/' + id);
      setRecord(r);
      setProfile(r.product.profile || {});
      setError('');
    } catch (e) {
      setError((e as Error).message);
    }
  }
  useEffect(() => {
    load();
  }, [id]);
  async function save() {
    if (!record) return;
    setBusy(true);
    setError('');
    try {
      await request('command', {
        action: 'product.profile',
        command_id: crypto.randomUUID(),
        id,
        version: record.product.version,
        profile,
      });
      setEditing(false);
      await load();
      onChanged();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const current = record?.product || item?.current;
  if (!current)
    return (
      <div className="dossier-overlay">
        <section className="dossier-panel">
          <button
            autoFocus
            className="icon-button"
            aria-label="Закрыть сведения о товаре"
            onClick={onClose}
          >
            <X />
          </button>
          <p>{error || 'Загружаем сведения о товаре…'}</p>
        </section>
      </div>
    );
  const source = tab === 'order' && item?.snapshot ? item.snapshot : current;
  const displayProfile =
    tab === 'order'
      ? { ...(source.profile || {}), ...(item?.customs || {}) }
      : source.profile || {};
  const heroPhotos =
    (tab === 'order' ? item?.snapshot_media : record?.media || item?.media || [])?.filter(
      (f: Row) => f.category === 'photo',
    ) || [];
  const stats = [
    ['Артикул', source.sku],
    ['Тип', kind[source.type] || source.type],
    ['Учёт', tracking[source.tracking]],
    ['Единица', source.unit],
    ['Вес из каталога, г', num(source.weight_g)],
    [
      'Длина × ширина × высота, мм',
      [source.length_mm, source.width_mm, source.height_mm].map(num).join(' × '),
    ],
    ['Температурная зона', source.temperature],
    ['Контроль годности', source.expiry_required ? 'Да' : 'Нет'],
    ['Мин. остаточный срок, дней', source.min_days],
    ['Версия карточки', source.version],
  ];
  return (
    <div
      className="dossier-overlay"
      onKeyDown={(e) => {
        if (e.key === 'Escape') {
          e.stopPropagation();
          onClose();
        }
      }}
      onMouseDown={(e) => e.target === e.currentTarget && onClose()}
    >
      <section
        className="dossier-panel"
        role="dialog"
        aria-modal="true"
        aria-label="Полная информация о товаре"
      >
        <header className="dossier-head">
          <span className="product-icon">
            <Package size={26} />
          </span>
          <div>
            <span className="eyebrow">ПОЛНАЯ ИНФОРМАЦИЯ О ТОВАРЕ</span>
            <h2>{source.name}</h2>
            <small className="mono">{source.sku}</small>
          </div>
          <button
            autoFocus
            className="icon-button"
            aria-label="Закрыть сведения о товаре"
            onClick={onClose}
          >
            <X />
          </button>
        </header>
        <nav className="dossier-tabs">
          {item?.snapshot && (
            <button
              className={tab === 'order' ? 'active' : ''}
              onClick={() => {
                setTab('order');
                setEditing(false);
              }}
            >
              <ShieldCheck size={16} />
              Данные в заказе
            </button>
          )}
          <button
            className={tab === 'catalog' ? 'active' : ''}
            onClick={() => {
              setTab('catalog');
              setEditing(false);
            }}
          >
            <Package size={16} />
            Каталог сейчас
          </button>
          <button
            className={tab === 'photos' ? 'active' : ''}
            onClick={() => {
              setTab('photos');
              setEditing(false);
            }}
          >
            <Camera size={16} />
            Фото и документы
          </button>
        </nav>
        <div className="dossier-body">
          {error && (
            <div className="error" role="alert">
              {error}
            </div>
          )}
          {item && !item.snapshot && (
            <div className="notice">
              У старой позиции отсутствует исторический снимок. Ниже показаны сведения из текущего
              каталога.
            </div>
          )}
          {tab === 'order' && item?.snapshot && (
            <div className="notice">
              <ShieldCheck size={17} />
              <span>
                Сведения зафиксированы{' '}
                {new Date(item!.snapshot.captured_at).toLocaleString('ru-RU')}. Изменение каталога
                сохраняет этот снимок.
              </span>
            </div>
          )}
          <div className="dossier-overview">
            <div className="dossier-overview-photo">
              {heroPhotos.length ? (
                <MediaGallery
                  entityType="product"
                  entityId={id}
                  data={data}
                  request={request}
                  items={heroPhotos.slice(0, 1)}
                  readOnly
                />
              ) : (
                <button className="photo-empty" onClick={() => setTab('photos')}>
                  <Camera size={26} />
                  <span>Добавить / посмотреть фото</span>
                </button>
              )}
            </div>
            <dl>
              <div>
                <dt>ТН ВЭД</dt>
                <dd className="mono">{displayProfile.tnved_code || 'Не указан'}</dd>
              </div>
              <div>
                <dt>HS-код</dt>
                <dd className="mono">{displayProfile.hs_code || 'Не указан'}</dd>
              </div>
              <div>
                <dt>Страна происхождения</dt>
                <dd>{displayProfile.origin_country || 'Не указана'}</dd>
              </div>
              <div>
                <dt>Бренд</dt>
                <dd>{displayProfile.brand || 'Не указан'}</dd>
              </div>
            </dl>
          </div>
          {item && (
            <div className="dossier-metrics">
              <div>
                <small>В заказе</small>
                <strong>
                  {num(item.quantity)} {source.unit}
                </strong>
              </div>
              <div>
                <small>Цена позиции</small>
                <strong>
                  {num(item.unit_price)} {item.currency}
                </strong>
              </div>
              <div>
                <small>Партия / серия</small>
                <strong>
                  {item.analytics?.lot || item.analytics?.serial || 'По фактическому отбору'}
                </strong>
              </div>
            </div>
          )}
          {tab !== 'photos' && (
            <>
              {!editing && (
                <div className="dossier-shortcuts">
                  {['Описание', 'Таможня и стоимость', 'Документы и хранение'].map(
                    (label, index) => (
                      <button
                        key={label}
                        className="button small"
                        onClick={() =>
                          document
                            .getElementById('dossier-section-' + index)
                            ?.scrollIntoView({ behavior: 'smooth', block: 'start' })
                        }
                      >
                        {label}
                      </button>
                    ),
                  )}
                </div>
              )}
              <section className="dossier-section">
                <div className="toolbar">
                  <h3>Основные сведения</h3>
                  {tab === 'catalog' && data.permissions.includes('products.write') && (
                    <button className="button" onClick={() => setEditing(!editing)}>
                      <Pencil size={15} />
                      {editing ? 'Закрыть редактор' : 'Дополнить сведения'}
                    </button>
                  )}
                </div>
                <dl className="dossier-grid">
                  {stats.map(([label, x]) => (
                    <div key={label}>
                      <dt>{label}</dt>
                      <dd>{value(x)}</dd>
                    </div>
                  ))}
                </dl>
              </section>
              {editing ? (
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    save();
                  }}
                >
                  {sections.map(([title, fields]) => (
                    <fieldset className="dossier-fieldset" key={title}>
                      <legend>{title}</legend>
                      <div className="dossier-form">
                        {fields.map(([key, label, type]) => (
                          <label key={key}>
                            {label}
                            {type === 'textarea' ? (
                              <textarea
                                aria-label={label}
                                rows={3}
                                value={profile[key] || ''}
                                onChange={(e) => setProfile({ ...profile, [key]: e.target.value })}
                              />
                            ) : (
                              <input
                                aria-label={label}
                                type={type || 'text'}
                                step={type === 'number' ? 'any' : undefined}
                                min={type === 'number' ? '0' : undefined}
                                value={profile[key] ?? ''}
                                onChange={(e) => setProfile({ ...profile, [key]: e.target.value })}
                              />
                            )}
                          </label>
                        ))}
                      </div>
                    </fieldset>
                  ))}
                  <button className="button primary" disabled={busy}>
                    <Check size={17} />
                    {busy ? 'Сохраняем…' : 'Сохранить сведения'}
                  </button>
                </form>
              ) : (
                sections.map(([title, fields], index) => (
                  <section className="dossier-section" id={'dossier-section-' + index} key={title}>
                    <h3>{title}</h3>
                    <dl className="dossier-grid">
                      {fields.map(([key, label]) => (
                        <div key={key}>
                          <dt>{label}</dt>
                          <dd>{value(displayProfile[key])}</dd>
                        </div>
                      ))}
                    </dl>
                  </section>
                ))
              )}
              {tab === 'catalog' && (
                <ProductGovernance
                  key={data.user.id + id}
                  product={current}
                  data={data}
                  request={request}
                  onChanged={async () => {
                    await load();
                    onChanged();
                  }}
                />
              )}
              <section className="dossier-section">
                <h3>Штрихкоды и упаковочные коэффициенты</h3>
                {source.barcodes?.length ? (
                  source.barcodes.map((b: Row) => (
                    <div className="dossier-code" key={b.code}>
                      <code>{b.code}</code>
                      <span>
                        {num(b.factor)} {source.unit}
                      </span>
                    </div>
                  ))
                ) : (
                  <p className="muted">Штрихкоды не заданы</p>
                )}
              </section>
              <section className="dossier-section">
                <h3>Дополнительные характеристики</h3>
                <dl className="dossier-grid">
                  {Object.entries(source.attributes || {})
                    .filter(([key]) => key !== 'profile')
                    .map(([key, x]) => (
                      <div key={key}>
                        <dt>{fieldNames[key] || key}</dt>
                        <dd>
                          <pre>{value(x)}</pre>
                        </dd>
                      </div>
                    ))}
                </dl>
                {Object.keys(source.attributes || {}).filter((key) => key !== 'profile').length ===
                  0 && <p className="muted">Дополнительных характеристик нет</p>}
              </section>
              {item && item.locations?.length > 0 && (
                <section className="dossier-section">
                  <h3>Фактический резерв SKU в заказе</h3>
                  <div className="dossier-reservations">
                    {item.locations.map((l: Row, i: number) => (
                      <div key={i}>
                        <b>
                          {l.zone} · {l.location}
                        </b>
                        <span>
                          {num(l.quantity)} {source.unit} ·{' '}
                          {l.stage === 'ready' ? 'Подобрано' : 'Ожидает отбора'}
                        </span>
                        <small>
                          {[
                            l.lot && 'Партия ' + l.lot,
                            l.serial && 'Серия ' + l.serial,
                            l.expiry && 'Годен до ' + l.expiry,
                            l.mark_raw && 'Маркировка ' + l.mark_raw,
                            l.lpn && 'Короб ' + l.lpn,
                          ]
                            .filter(Boolean)
                            .join(' · ') || 'Без дополнительных аналитик'}
                        </small>
                      </div>
                    ))}
                  </div>
                </section>
              )}
              {item && Object.keys(item.analytics || {}).length > 0 && (
                <section className="dossier-section">
                  <h3>Дополнительные данные позиции заказа</h3>
                  <pre className="readable-json">{JSON.stringify(item.analytics, null, 2)}</pre>
                </section>
              )}
            </>
          )}
          <section className="dossier-section">
            <h3>
              {tab === 'order'
                ? 'Фотографии и документы, зафиксированные в заказе'
                : 'Фотографии и документы товара'}
            </h3>
            {tab === 'order' ? (
              <MediaGallery
                entityType="product"
                entityId={id}
                data={data}
                request={request}
                items={item?.snapshot_media || []}
                readOnly
              />
            ) : (
              <MediaGallery
                entityType="product"
                entityId={id}
                data={data}
                request={request}
                onChanged={() => {
                  load();
                  onChanged();
                }}
              />
            )}
          </section>
          {orderId && tab === 'photos' && (
            <section className="dossier-section">
              <h3>Фото и документы обработки этого заказа</h3>
              <p className="muted">Материалы конкретной складской операции.</p>
              <MediaGallery
                entityType="document"
                entityId={orderId}
                data={data}
                request={request}
              />
            </section>
          )}
        </div>
      </section>
    </div>
  );
}
