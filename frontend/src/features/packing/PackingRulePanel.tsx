import { useEffect, useState } from 'react';
import { Row, num } from '../../shared/lib/model';
import '../../styles/workspaces.css';
type Props = {
  session: Row;
  placeId?: string;
  request: (path: string, body?: Row) => Promise<any>;
  value: Row;
  onChange: (value: Row) => void;
  disabled: boolean;
};
export default function PackingRulePanel({
  session,
  placeId,
  request,
  value,
  onChange,
  disabled,
}: Props) {
  const [view, setView] = useState<Row | null>(null),
    [error, setError] = useState('');
  useEffect(() => {
    request(
      'packing-policy/' + session.document_id + '?session_id=' + encodeURIComponent(session.id),
    )
      .then(setView)
      .catch((e) => setError(e.message));
  }, [session.id, session.version, request]);
  useEffect(() => {
    onChange({
      material_stock_id: '',
      material_barcode: '',
      material_location_barcode: '',
      material_scans: [],
      physical_fit_confirmed: false,
    });
  }, [session.id, placeId]);
  if (error)
    return (
      <div className="error" role="alert">
        Правила упаковки не загружены: {error}
      </div>
    );
  if (!view) return <p>Загружаем правила упаковки…</p>;
  const qualityStatus = view.quality_controls?.length ? (
    <section className="work-form quality-checks-status">
      <h3>Готовность контроля качества</h3>
      {view.quality_controls.map((x: Row) => (
        <div
          key={x.product_id}
          className={x.status === 'approved' ? 'work-success' : 'work-attention'}
        >
          <b>{x.name}</b>
          <span>
            {
              (
                {
                  needed: 'Товароведы должны провести проверку',
                  in_progress: 'Контролёр проверяет товар',
                  approved:
                    'Есть действующий акт; осталось ' +
                    x.approved_remaining +
                    ' проверенных единиц',
                  failed: 'Есть несоответствие; нужен разбор товароведа',
                  expired: 'После изменения или истечения срока нужна новая проверка',
                } as Row
              )[x.status]
            }
          </span>
        </div>
      ))}
    </section>
  ) : null;
  if (!view.profiles.length) return qualityStatus;
  const stocks: Row[] = view.materials,
    selected = stocks.find((x) => x.id === value.material_stock_id),
    facts = new Set<string>();
  view.profiles.forEach((profile: Row) =>
    profile.snapshot.body.norms
      .filter((x: Row) => x.mode === 'fact')
      .forEach((x: Row) => facts.add(x.product_id)),
  );
  return (
    <>
      {qualityStatus}
      <fieldset className="packing-rule-panel work-form" disabled={disabled}>
        <legend>Обязательные правила упаковки</legend>
        <div className="work-pills">
          {view.profiles.map((x: Row) => (
            <span key={x.id}>
              {x.snapshot.name} · v{x.revision}
            </span>
          ))}
        </div>
        <p>
          Упаковка и расходники списываются при закрытии этого места. Вес вводится вручную; весы
          пока не подключены.
        </p>
        <label>
          Фактическая основная упаковка
          <select
            aria-label="Упаковочный материал из остатков"
            value={value.material_stock_id || ''}
            onChange={(e) =>
              onChange({
                ...value,
                material_stock_id: e.target.value,
                material_barcode: '',
                material_location_barcode: '',
              })
            }
          >
            <option value="">Выберите доступный материал</option>
            {stocks
              .filter((x) => x.primary)
              .map((x) => (
                <option key={x.id} value={x.id}>
                  {x.name} · {x.location_code} · доступно {num(x.available)}
                </option>
              ))}
          </select>
        </label>
        {selected && (
          <div className="work-field-row">
            <label>
              Скан материала
              <input
                aria-label="Штрихкод упаковочного материала"
                autoComplete="off"
                value={value.material_barcode || ''}
                onChange={(e) => onChange({ ...value, material_barcode: e.target.value })}
              />
            </label>
            <label>
              Скан адреса материала
              <input
                aria-label="Адрес упаковочного материала"
                placeholder={selected.location_code}
                autoComplete="off"
                value={value.material_location_barcode || ''}
                onChange={(e) => onChange({ ...value, material_location_barcode: e.target.value })}
              />
            </label>
          </div>
        )}
        {[...facts].map((pid) => {
          const options = stocks.filter((x) => x.product_id === pid),
            item = (value.material_scans || []).find((x: Row) => x.product_id === pid) || {
              product_id: pid,
              stock_id: '',
              barcode: '',
              location_barcode: '',
              quantity: '1',
            },
            update = (values: Row) =>
              onChange({
                ...value,
                material_scans: [
                  ...(value.material_scans || []).filter((x: Row) => x.product_id !== pid),
                  { ...item, ...values },
                ],
              });
          return (
            <section className="policy-line" key={pid}>
              <b>Фактический расход: {options[0]?.name || pid}</b>
              <label>
                Остаток
                <select
                  value={item.stock_id}
                  onChange={(e) => update({ stock_id: e.target.value })}
                >
                  <option value="">Выберите материал</option>
                  {options.map((x) => (
                    <option key={x.id} value={x.id}>
                      {x.location_code} · доступно {x.available}
                    </option>
                  ))}
                </select>
              </label>
              <div className="work-field-row">
                <label>
                  Скан расходника
                  <input
                    value={item.barcode}
                    onChange={(e) => update({ barcode: e.target.value })}
                  />
                </label>
                <label>
                  Скан адреса
                  <input
                    value={item.location_barcode}
                    onChange={(e) => update({ location_barcode: e.target.value })}
                  />
                </label>
                <label>
                  Фактическое количество
                  <input
                    type="number"
                    min="0.000001"
                    step="any"
                    value={item.quantity}
                    onChange={(e) => update({ quantity: e.target.value })}
                  />
                </label>
              </div>
            </section>
          );
        })}
        <details>
          <summary>Допуски и нормы</summary>
          {view.profiles.map((x: Row) => (
            <div key={x.id}>
              <h4>{x.snapshot.name}</h4>
              <small>
                Допуск массы: {x.snapshot.body.tolerance.absolute_g} г или{' '}
                {x.snapshot.body.tolerance.percent}% · заполнение{' '}
                {Number(x.snapshot.body.max_fill_ratio) * 100}%
              </small>
              {x.snapshot.body.materials.map((mat: Row) => (
                <p key={mat.product_id}>
                  {stocks.find((s) => s.product_id === mat.product_id)?.name || mat.product_id}:
                  внутри {mat.inner_length_mm} × {mat.inner_width_mm} × {mat.inner_height_mm} мм;
                  собранная тара {mat.tare_g} г; брутто до {mat.max_weight_g} г.
                </p>
              ))}
              {x.snapshot.body.norms.map((norm: Row) => (
                <p key={norm.product_id + norm.basis}>
                  {stocks.find((s) => s.product_id === norm.product_id)?.name || norm.product_id}:{' '}
                  {norm.quantity} {norm.basis === 'per_place' ? 'на коробку' : 'на единицу товара'}{' '}
                  · {norm.mode === 'norm' ? 'списание по норме' : 'фактический скан'}
                </p>
              ))}
            </div>
          ))}
        </details>
        <label className="work-checkbox">
          <input
            aria-label="Фактическая укладка упаковки подтверждена"
            type="checkbox"
            checked={value.physical_fit_confirmed || false}
            onChange={(e) => onChange({ ...value, physical_fit_confirmed: e.target.checked })}
          />
          Товар фактически помещается, уложен и коробка закрыта
        </label>
      </fieldset>
    </>
  );
}
