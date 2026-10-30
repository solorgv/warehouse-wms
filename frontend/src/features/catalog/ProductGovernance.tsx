import { useEffect, useState } from 'react';
import { Row, date, num } from '../../shared/lib/model';
import { useOperationCommand } from '../../shared/hooks/useOperationCommand';
import '../../styles/workspaces.css';
type Props = {
  product: Row;
  data: Row;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => void | Promise<void>;
};
export function TypedFields({
  fields,
  values,
  onChange,
  disabled = false,
}: {
  fields: Row[];
  values: Row;
  onChange: (values: Row) => void;
  disabled?: boolean;
}) {
  return (
    <div className="dossier-form">
      {fields.map((field) => (
        <label key={field.code}>
          {field.label}
          {field.required ? ' *' : ''}
          {field.type === 'boolean' ? (
            <select
              disabled={disabled}
              value={values[field.code] === undefined ? '' : String(values[field.code])}
              required={field.required}
              onChange={(e) =>
                onChange({
                  ...values,
                  [field.code]: e.target.value === '' ? undefined : e.target.value === 'true',
                })
              }
            >
              <option value="">Не указано</option>
              <option value="true">Да</option>
              <option value="false">Нет</option>
            </select>
          ) : field.type === 'choice' ? (
            <select
              disabled={disabled}
              required={field.required}
              value={values[field.code] || ''}
              onChange={(e) => onChange({ ...values, [field.code]: e.target.value })}
            >
              <option value="">Не указано</option>
              {field.options.map((x: string) => (
                <option key={x}>{x}</option>
              ))}
            </select>
          ) : field.type === 'multi_choice' ? (
            <div>
              {field.options.map((x: string) => (
                <label className="work-checkbox" key={x}>
                  <input
                    disabled={disabled}
                    type="checkbox"
                    checked={(values[field.code] || []).includes(x)}
                    onChange={(e) =>
                      onChange({
                        ...values,
                        [field.code]: e.target.checked
                          ? [...(values[field.code] || []), x]
                          : (values[field.code] || []).filter((v: string) => v !== x),
                      })
                    }
                  />
                  {x}
                </label>
              ))}
            </div>
          ) : (
            <input
              disabled={disabled}
              required={field.required}
              type={
                ['decimal', 'integer'].includes(field.type)
                  ? 'number'
                  : field.type === 'date'
                    ? 'date'
                    : 'text'
              }
              min={field.min}
              max={field.max}
              step={field.type === 'integer' ? 1 : 'any'}
              value={values[field.code] ?? ''}
              onChange={(e) => onChange({ ...values, [field.code]: e.target.value })}
            />
          )}
        </label>
      ))}
    </div>
  );
}
export default function ProductGovernance({ product, data, request, onChanged }: Props) {
  const [view, setView] = useState<Row | null>(null),
    [custom, setCustom] = useState<Row>(product.attributes?.custom || {}),
    [measure, setMeasure] = useState<Row>({
      weight_g: product.weight_g,
      length_mm: product.length_mm,
      width_mm: product.width_mm,
      height_mm: product.height_mm,
    }),
    [reason, setReason] = useState('');
  async function load() {
    setView(await request('product-governance/' + product.id));
  }
  const op = useOperationCommand(data.user.id, 'product-governance', request, async () => {
    await load();
    await onChanged();
  });
  useEffect(() => {
    load().catch((e) => op.setError(e.message));
    setCustom(product.attributes?.custom || {});
    setMeasure({
      weight_g: product.weight_g,
      length_mm: product.length_mm,
      width_mm: product.width_mm,
      height_mm: product.height_mm,
    });
  }, [product.id, product.version]);
  const disabled = op.busy || !!op.pending;
  return (
    <section className="dossier-section work-form">
      <h3>Контролируемые характеристики и измерения</h3>
      {op.error && <div className="error">{op.error}</div>}
      {op.message && <div className="work-success">{op.message}</div>}
      {op.pending && !op.busy && (
        <button className="button" onClick={() => op.retry().catch(() => {})}>
          Подтвердить сохранённую операцию
        </button>
      )}
      {view?.fields_schema && (
        <form
          className="work-form"
          onSubmit={(e) => {
            e.preventDefault();
            op.run('catalog.custom.save', {
              id: product.id,
              version: product.version,
              custom,
              reason,
            }).catch(() => {});
          }}
        >
          <h4>Дополнительные поля · версия {view.fields_schema_version.revision}</h4>
          <TypedFields
            fields={view.fields_schema.fields}
            values={custom}
            onChange={setCustom}
            disabled={disabled || !data.permissions.includes('products.write')}
          />
          {data.permissions.includes('products.write') && (
            <>
              <label>
                Основание изменения
                <input
                  required
                  minLength={3}
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                />
              </label>
              <button className="button" disabled={disabled}>
                Сохранить характеристики
              </button>
            </>
          )}
        </form>
      )}
      {data.permissions.includes('catalog.measure') && (
        <details>
          <summary>Зафиксировать фактическое измерение</summary>
          <form
            className="work-form"
            onSubmit={(e) => {
              e.preventDefault();
              op.run('catalog.measure', {
                id: product.id,
                version: product.version,
                ...measure,
                source: 'manual',
                reason,
              }).catch(() => {});
            }}
          >
            <p>
              Ручное измерение. Весы и объёмомер пока не подключены. Существующие снимки товара в
              заказах сохраняют свои значения.
            </p>
            <div className="work-field-row">
              {[
                ['weight_g', 'Вес, г'],
                ['length_mm', 'Длина, мм'],
                ['width_mm', 'Ширина, мм'],
                ['height_mm', 'Высота, мм'],
              ].map(([key, label]) => (
                <label key={key}>
                  {label}
                  <input
                    type="number"
                    required
                    min={key === 'weight_g' ? '0.000001' : 1}
                    step={key === 'weight_g' ? 'any' : 1}
                    value={measure[key]}
                    onChange={(e) => setMeasure({ ...measure, [key]: e.target.value })}
                  />
                </label>
              ))}
            </div>
            <label>
              Метод / основание
              <input
                required
                minLength={3}
                value={reason}
                onChange={(e) => setReason(e.target.value)}
              />
            </label>
            <button className="button primary" disabled={disabled}>
              Записать новую версию измерения
            </button>
          </form>
        </details>
      )}
      <details>
        <summary>История измерений · {view?.measurements.length || 0}</summary>
        {view?.measurements.map((x: Row) => (
          <article className="work-device" key={x.id}>
            <b>
              Измерение {x.revision}: {num(x.weight_g)} г · {x.length_mm} × {x.width_mm} ×{' '}
              {x.height_mm} мм
            </b>
            <small>
              {date(x.created)} ·{' '}
              {x.source === 'manual' ? 'Ручное измерение' : 'Изменение каталога'} · {x.created_by}
            </small>
            <p>{x.reason}</p>
          </article>
        ))}
      </details>
    </section>
  );
}
