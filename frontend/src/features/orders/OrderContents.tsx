import React, { useEffect, useState } from 'react';
import {
  ArrowUpRight,
  Check,
  ChevronRight,
  Image,
  Package,
  Pencil,
  Plus,
  RefreshCw,
  X,
} from 'lucide-react';
import { Row, num, date } from '../../shared/lib/model';
type Props = {
  order: Row;
  data: Row;
  request: (url: string, body?: Row) => Promise<any>;
  onProduct: (id: string, item?: Row, orderId?: string) => void;
  onChanged: () => Promise<void>;
  onOpenOrder: (id: string) => void;
};
const changeStates: Record<string, string> = {
  pending: 'На согласовании',
  reversing: 'Возвращаем подобранные товары',
  approved: 'Изменение применено',
  rejected: 'Отклонено',
};
export default function OrderContents({
  order,
  data,
  request,
  onProduct,
  onChanged,
  onOpenOrder,
}: Props) {
  const [record, setRecord] = useState<Row | null>(null),
    [error, setError] = useState(''),
    [edit, setEdit] = useState<string | null>(null),
    [decision, setDecision] = useState<Row | null>(null),
    [reason, setReason] = useState(''),
    [busy, setBusy] = useState(false);
  const can = (p: string) => data.permissions.includes(p);
  async function load(offset = 0) {
    try {
      const r = await request('order/' + order.id + '/items?offset=' + offset);
      setRecord((old) => (offset && old ? { ...r, items: [...old.items, ...r.items] } : r));
      setError('');
    } catch (e) {
      setError((e as Error).message);
    }
  }
  useEffect(() => {
    load();
  }, [order.id, order.version]);
  async function decide() {
    if (!decision || !record) return;
    setBusy(true);
    try {
      await request('command', {
        action: 'order.change.' + decision.action,
        command_id: crypto.randomUUID(),
        id: decision.id,
        version: decision.version,
        order_version: record.version,
        reason,
      });
      setDecision(null);
      setReason('');
      await onChanged();
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const special = ['cons', 'forward'].includes(order.body?.model),
    pending = record?.changes?.some((c: Row) => ['pending', 'reversing'].includes(c.status));
  return (
    <section className="order-contents">
      <div className="toolbar">
        <div>
          <h3>Товары в заказе</h3>
          <small className="muted">
            Откройте позицию: фото, ТН ВЭД, характеристики и фактический резерв
          </small>
        </div>
        {can('order.write') && !special && (
          <button
            className="button"
            onClick={() =>
              setEdit(
                ['new', 'waiting'].includes(order.status)
                  ? 'direct'
                  : ['shipped', 'return_requested', 'returned', 'canceled'].includes(order.status)
                    ? 'supplement'
                    : 'request',
              )
            }
            disabled={order.status === 'amending' || !!pending}
          >
            <Pencil size={15} />
            {['shipped', 'return_requested', 'returned', 'canceled'].includes(order.status)
              ? 'Дополнительный заказ'
              : 'Изменить состав'}
          </button>
        )}
      </div>
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      {special && (
        <div className="notice">
          Этот заказ объединяет входящие посылки. Их состав и адреса находятся в разделе «Входящие
          посылки».
        </div>
      )}
      {!record && !error && <p className="muted">Загружаем товары…</p>}
      <div className="order-item-list">
        {record?.items.map((item: Row) => {
          const product = item.snapshot || item.current,
            profile = { ...(product.profile || {}), ...item.customs },
            photo = item.media?.find((f: Row) => f.category === 'photo');
          return (
            <button
              className="order-item-card"
              key={item.line_id || item.index}
              onClick={() => onProduct(item.product_id, item, order.id)}
            >
              <div className="order-item-photo">
                {photo ? (
                  <img src={photo.thumbnail_url} alt={product.name} />
                ) : (
                  <Package size={25} />
                )}
              </div>
              <div className="order-item-summary">
                <b>{product.name}</b>
                <span className="mono">{product.sku}</span>
                <small>
                  {profile.tnved_code ? 'ТН ВЭД ' + profile.tnved_code : 'ТН ВЭД не указан'}
                  {profile.origin_country ? ' · ' + profile.origin_country : ''}
                </small>
                <small>
                  {item.locations.length
                    ? 'Резерв: ' +
                      [...new Set(item.locations.map((l: Row) => l.location))].join(', ')
                    : 'Резерв ещё не назначен'}
                </small>
              </div>
              <div className="order-item-quantity">
                <b>
                  {num(item.quantity)} {product.unit}
                </b>
                <small>
                  {num(item.unit_price)} {item.currency} / {product.unit}
                </small>
                <span>
                  Все сведения <ChevronRight size={14} />
                </span>
              </div>
            </button>
          );
        })}
      </div>
      {record?.next_offset !== null && record?.next_offset !== undefined && (
        <button className="button" onClick={() => load(record!.next_offset)}>
          Показать ещё позиции
        </button>
      )}
      {!!record?.related_orders?.length && (
        <div className="change-history">
          <h3>Связанные заказы</h3>
          {record?.related_orders.map((related: Row) => (
            <button
              className="unknown-proposal-line"
              key={related.id}
              onClick={() => onOpenOrder(related.id)}
            >
              <span>
                <b className="mono">{related.number}</b>
                <small>
                  {related.direction === 'parent' ? 'Исходный заказ' : 'Дополнительный заказ'}
                </small>
              </span>
              <ArrowUpRight size={17} />
            </button>
          ))}
        </div>
      )}
      {record && record.changes?.length > 0 && (
        <div className="change-history">
          <h3>Изменения состава</h3>
          {record.changes.map((change: Row) => (
            <article className="change-card" key={change.id}>
              <b>{changeStates[change.status] || change.status}</b>
              <p>{change.reason}</p>
              <small>
                {date(change.created)} · {change.proposed_lines.length} строк после изменения
              </small>
              {change.decision_reason && <p>Решение: {change.decision_reason}</p>}
              {change.status === 'pending' && can('order.reserve') && (
                <div className="toolbar">
                  <button
                    className="button primary"
                    onClick={() => {
                      setDecision({ ...change, action: 'approve' });
                      setReason('');
                    }}
                  >
                    <Check size={15} />
                    Согласовать
                  </button>
                  <button
                    className="button"
                    onClick={() => {
                      setDecision({ ...change, action: 'reject' });
                      setReason('');
                    }}
                  >
                    Отклонить
                  </button>
                </div>
              )}
              {change.status === 'reversing' && (
                <div className="notice">
                  Старый состав остаётся в учёте до выполнения обратного размещения. После этого
                  система пересчитает резерв нового состава.
                </div>
              )}
            </article>
          ))}
        </div>
      )}
      {edit && (
        <OrderEditor
          order={order}
          data={data}
          mode={edit}
          request={request}
          onClose={() => setEdit(null)}
          onSaved={async (result) => {
            setEdit(null);
            await onChanged();
            await load();
            if (edit === 'supplement') onOpenOrder(result.id);
          }}
        />
      )}
      {decision && (
        <div className="modal-overlay">
          <section className="modal">
            <div className="modal-head">
              <h2>
                {decision.action === 'approve' ? 'Согласовать изменение' : 'Отклонить изменение'}
              </h2>
              <button
                className="icon-button"
                onClick={() => setDecision(null)}
                aria-label="Закрыть решение"
              >
                <X />
              </button>
            </div>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                decide();
              }}
            >
              <div className="form-body">
                <p className="muted">
                  Подобранный товар потребуется вернуть по отдельному заданию. Начатую строку отбора
                  сначала нужно завершить.
                </p>
                <label>
                  Основание решения
                  <textarea required value={reason} onChange={(e) => setReason(e.target.value)} />
                </label>
              </div>
              <div className="modal-foot">
                <button className="button primary" disabled={busy || !reason.trim()}>
                  Подтвердить решение
                </button>
              </div>
            </form>
          </section>
        </div>
      )}
    </section>
  );
}

function OrderEditor({
  order,
  data,
  mode,
  request,
  onClose,
  onSaved,
}: {
  order: Row;
  data: Row;
  mode: string;
  request: Props['request'];
  onClose: () => void;
  onSaved: (r: Row) => void;
}) {
  const products = data.products.filter((p: Row) => p.owner_id === order.owner_id && p.active);
  const [lines, setLines] = useState<Row[]>(
      mode === 'supplement' ? [] : structuredClone(order.body.lines || []),
    ),
    [reason, setReason] = useState(''),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false);
  const update = (index: number, key: string, value: any) =>
    setLines((ls) => ls.map((line, i) => (i === index ? { ...line, [key]: value } : line)));
  async function submit() {
    setBusy(true);
    setError('');
    try {
      const action =
        mode === 'direct'
          ? 'order.lines.replace'
          : mode === 'supplement'
            ? 'order.supplement'
            : 'order.change.request';
      const r = await request('command', {
        action,
        command_id: crypto.randomUUID(),
        id: order.id,
        version: order.version,
        lines,
        reason,
      });
      onSaved(r);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="modal-overlay order-editor-overlay">
      <section
        className="modal wide-modal"
        role="dialog"
        aria-modal="true"
        aria-label="Изменение состава заказа"
      >
        <div className="modal-head">
          <div>
            <span className="eyebrow">{order.number}</span>
            <h2>
              {mode === 'direct'
                ? 'Редактирование состава'
                : mode === 'supplement'
                  ? 'Дополнительный заказ'
                  : 'Запрос изменения состава'}
            </h2>
          </div>
          <button className="icon-button" aria-label="Закрыть изменение состава" onClick={onClose}>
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
            <div className="notice">
              {mode === 'direct'
                ? 'Новый состав будет сохранён с историей изменения.'
                : mode === 'supplement'
                  ? 'Будет создан отдельный связанный заказ. Исходная отгрузка сохранится.'
                  : 'Запрос рассмотрит ответственный сотрудник склада. Физические работы меняются после согласования.'}
            </div>
            <div className="toolbar">
              <h3>Товарные позиции</h3>
              <button
                type="button"
                className="button"
                onClick={() =>
                  setLines([
                    ...lines,
                    {
                      product_id: products[0]?.id || '',
                      quantity: '1',
                      unit_price: products[0]?.price || '0',
                      currency: 'RUB',
                    },
                  ])
                }
              >
                <Plus size={16} />
                Добавить позицию
              </button>
            </div>
            {lines.map((line, index) => {
              const product = products.find((p: Row) => p.id === line.product_id);
              return (
                <article className="order-edit-line" key={index}>
                  <div className="order-edit-line-head">
                    <b>Позиция {index + 1}</b>
                    <button
                      type="button"
                      className="icon-button"
                      aria-label={'Удалить позицию ' + (index + 1)}
                      onClick={() => setLines(lines.filter((_, i) => i !== index))}
                    >
                      <X size={16} />
                    </button>
                  </div>
                  <label>
                    Товар
                    <select
                      aria-label={'Товар позиции ' + (index + 1)}
                      value={line.product_id}
                      required
                      onChange={(e) => {
                        const p = products.find((p: Row) => p.id === e.target.value);
                        setLines(
                          lines.map((l, i) =>
                            i === index
                              ? {
                                  product_id: e.target.value,
                                  quantity: line.quantity,
                                  unit_price: p?.price || '0',
                                  currency: 'RUB',
                                }
                              : l,
                          ),
                        );
                      }}
                    >
                      {!product && (
                        <option value={line.product_id}>
                          {line.product_snapshot?.name || 'Выберите товар'}
                        </option>
                      )}
                      {products.map((p: Row) => (
                        <option key={p.id} value={p.id}>
                          {p.sku} · {p.name}
                        </option>
                      ))}
                    </select>
                  </label>
                  <div className="dossier-form">
                    <label>
                      Количество, {product?.unit || 'шт'}
                      <input
                        aria-label={'Количество позиции ' + (index + 1)}
                        type="number"
                        step="any"
                        min="0.000001"
                        required
                        value={line.quantity}
                        onChange={(e) => update(index, 'quantity', e.target.value)}
                      />
                    </label>
                    <label>
                      Цена за единицу
                      <input
                        aria-label={'Цена позиции ' + (index + 1)}
                        type="number"
                        step="any"
                        min="0"
                        value={line.unit_price ?? product?.price ?? 0}
                        onChange={(e) => update(index, 'unit_price', e.target.value)}
                      />
                    </label>
                    <label>
                      Валюта
                      <input
                        aria-label={'Валюта позиции ' + (index + 1)}
                        value={line.currency || 'RUB'}
                        maxLength={3}
                        onChange={(e) => update(index, 'currency', e.target.value.toUpperCase())}
                      />
                    </label>
                  </div>
                  <details>
                    <summary>Сведения для этого заказа</summary>
                    <div className="dossier-form">
                      {[
                        ['tnved_code', 'ТН ВЭД'],
                        ['hs_code', 'HS-код'],
                        ['invoice_name', 'Наименование в инвойсе'],
                        ['customs_description', 'Описание для таможни'],
                        ['declared_value', 'Заявленная стоимость'],
                        ['currency', 'Валюта заявленной стоимости'],
                      ].map(([key, label]) => (
                        <label key={key}>
                          {label}
                          <input
                            value={line.customs?.[key] || ''}
                            placeholder={
                              line.product_snapshot?.profile?.[key] ||
                              product?.attributes?.profile?.[key] ||
                              'Из каталога'
                            }
                            onChange={(e) =>
                              update(index, 'customs', {
                                ...(line.customs || {}),
                                [key]: e.target.value,
                              })
                            }
                          />
                        </label>
                      ))}
                    </div>
                  </details>
                </article>
              );
            })}
            <label>
              Основание изменения
              <textarea
                required
                maxLength={1000}
                value={reason}
                onChange={(e) => setReason(e.target.value)}
              />
            </label>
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
            <button className="button primary" disabled={busy || !lines.length}>
              {busy
                ? 'Сохраняем…'
                : mode === 'request'
                  ? 'Отправить на согласование'
                  : 'Сохранить состав'}
            </button>
          </div>
        </form>
      </section>
    </div>
  );
}
