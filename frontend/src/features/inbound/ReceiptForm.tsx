import { FormEvent, useEffect, useRef, useState } from 'react';
import { Check, Plus, Trash2, X } from 'lucide-react';
import { TypedFields } from '../catalog/ProductGovernance';
import { Row } from '../../shared/lib/model';
type Props = {
  data: Row;
  initial: Row;
  request: (url: string, body?: Row) => Promise<any>;
  onClose: () => void;
  onSaved: (id: string) => Promise<void>;
};
const localTime = (value: string) => {
  if (!value) return '';
  const d = new Date(value);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
};
export default function ReceiptForm({ data, initial, request, onClose, onSaved }: Props) {
  const editing = !!initial.id,
    body = initial.body || initial,
    meta = body.inbound || {};
  const [form, setForm] = useState<Row>({
      owner_id: initial.owner_id || data.owners[0]?.id,
      warehouse_id: initial.warehouse_id || data.warehouses[0]?.id,
      reference: body.reference || '',
      custom: body.custom || {},
      lines: body.lines || [{ product_id: '', quantity: '1' }],
      inbound: {
        expected_at: localTime(meta.expected_at || ''),
        priority: meta.priority || 0,
        importer_id: meta.importer_id || '',
        supplier_id: meta.supplier_id || '',
        dock_code: meta.dock_code || '',
        quality_required: !!meta.quality_required,
        require_arrival: meta.require_arrival ?? true,
        transport_reference: meta.transport_reference || '',
        invoice_reference: meta.invoice_reference || '',
        customs_reference: meta.customs_reference || '',
        origin_country: meta.origin_country || '',
        notes: meta.notes || '',
      },
    }),
    [fieldSchema, setFieldSchema] = useState<Row | null>(null),
    [parties, setParties] = useState<Row[]>([]),
    [reason, setReason] = useState(''),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false);
  const commandId = useRef(crypto.randomUUID());
  const products = data.products.filter(
    (p: Row) => p.owner_id === form.owner_id && p.active && p.type !== 'service',
  );
  useEffect(() => {
    let active = true;
    if (data.permissions.includes('party.read'))
      request('counterparties?owner_id=' + encodeURIComponent(form.owner_id))
        .then((r) => {
          if (active) setParties(r.items);
        })
        .catch((e) => setError(e.message));
    return () => {
      active = false;
    };
  }, [form.owner_id]);
  useEffect(() => {
    let alive = true;
    request(
      'field-schema?' +
        (editing
          ? 'document_id=' + encodeURIComponent(initial.id)
          : 'entity=receipt&owner_id=' +
            encodeURIComponent(form.owner_id) +
            '&warehouse_id=' +
            encodeURIComponent(form.warehouse_id)),
    )
      .then((result) => {
        if (alive) setFieldSchema(result.schema);
      })
      .catch((e) => {
        if (alive) setError(e.message);
      });
    return () => {
      alive = false;
    };
  }, [form.owner_id, form.warehouse_id, editing, initial.id]);
  const set = (key: string, value: any) => setForm((old: Row) => ({ ...old, [key]: value })),
    inbound = (key: string, value: any) =>
      setForm((old: Row) => ({ ...old, inbound: { ...old.inbound, [key]: value } }));
  function line(index: number, key: string, value: any) {
    set(
      'lines',
      form.lines.map((l: Row, i: number) => (i === index ? { ...l, [key]: value } : l)),
    );
  }
  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError('');
    try {
      const payload = {
        ...form,
        inbound: {
          ...form.inbound,
          expected_at: form.inbound.expected_at
            ? new Date(form.inbound.expected_at).toISOString()
            : '',
        },
      };
      const result = await request('command', {
        action: editing ? 'receipt.plan' : 'receipt.create',
        command_id: commandId.current,
        ...payload,
        ...(editing ? { id: initial.id, version: initial.version, reason } : {}),
      });
      await onSaved(result.id);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div
      className="modal-overlay inbound-form-overlay"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !busy) onClose();
      }}
    >
      <section className="modal wide-modal">
        <div className="modal-head">
          <div>
            <span className="eyebrow">{editing ? 'ПЛАН ПОСТАВКИ' : 'НОВАЯ ПОСТАВКА'}</span>
            <h2>{editing ? initial.number : 'Клиент, товары и условия поступления'}</h2>
          </div>
          <button className="icon-button" onClick={onClose} aria-label="Закрыть поставку">
            <X />
          </button>
        </div>
        <form onSubmit={submit}>
          <div className="form-body">
            <div className="form-grid">
              <label>
                Клиент
                <select
                  aria-label="Клиент новой поставки"
                  disabled={editing}
                  value={form.owner_id}
                  required
                  onChange={(e) => {
                    setForm((old: Row) => ({
                      ...old,
                      owner_id: e.target.value,
                      lines: [{ product_id: '', quantity: '1' }],
                      inbound: { ...old.inbound, importer_id: '', supplier_id: '' },
                    }));
                  }}
                >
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
                  aria-label="Склад новой поставки"
                  disabled={editing}
                  value={form.warehouse_id}
                  required
                  onChange={(e) => set('warehouse_id', e.target.value)}
                >
                  {data.warehouses.map((w: Row) => (
                    <option key={w.id} value={w.id}>
                      {w.name}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Внешний номер
                <input
                  aria-label="Внешний номер поставки"
                  value={form.reference}
                  maxLength={500}
                  onChange={(e) => set('reference', e.target.value)}
                />
              </label>
              <label>
                Плановое прибытие
                <input
                  aria-label="Плановое прибытие поставки"
                  type="datetime-local"
                  value={form.inbound.expected_at}
                  onChange={(e) => inbound('expected_at', e.target.value)}
                />
              </label>
              {['importer', 'supplier'].map((type) => (
                <label key={type}>
                  {type === 'importer' ? 'Импортёр' : 'Поставщик'}
                  <select
                    aria-label={
                      type === 'importer' ? 'Импортёр новой поставки' : 'Поставщик новой поставки'
                    }
                    value={form.inbound[type + '_id']}
                    onChange={(e) => inbound(type + '_id', e.target.value)}
                  >
                    <option value="">Не указан</option>
                    {parties
                      .filter((p) => p.active && p.types.includes(type))
                      .map((p) => (
                        <option key={p.id} value={p.id}>
                          {p.name} · {p.country}
                        </option>
                      ))}
                  </select>
                </label>
              ))}
              <label>
                Ворота / док
                <input
                  aria-label="Ворота поставки"
                  value={form.inbound.dock_code}
                  maxLength={100}
                  onChange={(e) => inbound('dock_code', e.target.value)}
                />
              </label>
              <label>
                Приоритет
                <select
                  aria-label="Приоритет новой поставки"
                  value={form.inbound.priority}
                  onChange={(e) => inbound('priority', Number(e.target.value))}
                >
                  <option value={0}>Обычный</option>
                  <option value={1}>Высокий</option>
                  <option value={2}>Срочный</option>
                </select>
              </label>
              {[
                ['transport_reference', 'Транспорт / накладная'],
                ['invoice_reference', 'Инвойс / УПД'],
                ['customs_reference', 'Таможенный документ'],
                ['origin_country', 'Страна отправления, ISO'],
              ].map(([key, label]) => (
                <label key={key}>
                  {label}
                  <input
                    aria-label={label}
                    value={form.inbound[key]}
                    maxLength={key === 'origin_country' ? 2 : 200}
                    onChange={(e) => inbound(key, e.target.value)}
                  />
                </label>
              ))}
              <label className="check-label">
                <input
                  type="checkbox"
                  checked={form.inbound.require_arrival}
                  onChange={(e) => inbound('require_arrival', e.target.checked)}
                />{' '}
                Подтверждать прибытие и начало приёмки
              </label>
              <label className="check-label">
                <input
                  aria-label="Обязательный контроль качества"
                  type="checkbox"
                  checked={form.inbound.quality_required}
                  onChange={(e) => inbound('quality_required', e.target.checked)}
                />{' '}
                Карантин до решения товароведа
              </label>
              <label className="wide">
                Комментарий
                <textarea
                  aria-label="Комментарий поставки"
                  value={form.inbound.notes}
                  maxLength={5000}
                  onChange={(e) => inbound('notes', e.target.value)}
                />
              </label>
              <div className="wide receipt-plan-lines">
                <div className="toolbar">
                  <h3>Товары поставки</h3>
                  <button
                    className="button small"
                    type="button"
                    onClick={() => set('lines', [...form.lines, { product_id: '', quantity: '1' }])}
                  >
                    <Plus size={15} /> Позиция
                  </button>
                </div>
                {form.lines.map((l: Row, index: number) => (
                  <div className="receipt-plan-line" key={index}>
                    <label>
                      Товар
                      <select
                        aria-label={'Товар поставки ' + (index + 1)}
                        value={l.product_id}
                        required
                        onChange={(e) => line(index, 'product_id', e.target.value)}
                      >
                        <option value="">Выберите SKU…</option>
                        {products.map((p: Row) => (
                          <option key={p.id} value={p.id}>
                            {p.sku} · {p.name}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Количество · {products.find((p: Row) => p.id === l.product_id)?.unit || 'ед.'}
                      <input
                        aria-label={'Количество поставки ' + (index + 1)}
                        type="number"
                        min="0.000001"
                        step="any"
                        required
                        value={l.quantity}
                        onChange={(e) => line(index, 'quantity', e.target.value)}
                      />
                    </label>
                    <button
                      type="button"
                      className="icon-button"
                      aria-label={'Удалить товар поставки ' + (index + 1)}
                      disabled={form.lines.length < 2}
                      onClick={() =>
                        set(
                          'lines',
                          form.lines.filter((_: Row, i: number) => i !== index),
                        )
                      }
                    >
                      <Trash2 size={17} />
                    </button>
                  </div>
                ))}
              </div>
              {!editing && fieldSchema && (
                <div className="wide work-form">
                  <h3>Дополнительные поля поставки</h3>
                  <TypedFields
                    fields={fieldSchema.fields}
                    values={form.custom}
                    onChange={(value) => set('custom', value)}
                  />
                </div>
              )}
              {editing && (
                <label className="wide">
                  Основание изменения
                  <input
                    aria-label="Основание изменения плана"
                    required
                    minLength={3}
                    maxLength={1000}
                    value={reason}
                    onChange={(e) => setReason(e.target.value)}
                  />
                </label>
              )}
            </div>
            {form.inbound.quality_required && (
              <div className="notice">
                Принятый товар останется в карантине до решения по количеству и качеству этой
                поставки.
              </div>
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
              <Check size={17} />
              {busy ? 'Сохраняем…' : editing ? 'Сохранить план' : 'Создать поставку'}
            </button>
          </div>
        </form>
      </section>
    </div>
  );
}
