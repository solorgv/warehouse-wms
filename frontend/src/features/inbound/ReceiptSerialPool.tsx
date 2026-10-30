import { useEffect, useState } from 'react';
import { Row } from '../../shared/lib/model';
import { useOperationCommand } from '../../shared/hooks/useOperationCommand';
type Props = {
  document: Row;
  data: Row;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => void | Promise<void>;
};
export default function ReceiptSerialPool({ document: doc, data, request, onChanged }: Props) {
  const [view, setView] = useState<Row | null>(null),
    [product, setProduct] = useState(''),
    [text, setText] = useState('');
  async function load() {
    setView(await request('receipt-serials/' + doc.id));
  }
  const op = useOperationCommand(data.user.id, 'serial-pool', request, async () => {
    await load();
    await onChanged();
  });
  useEffect(() => {
    load().catch((e) => op.setError(e.message));
  }, [doc.id, doc.version]);
  const ids = (doc.body.lines || []).map((x: Row) => x.product_id),
    products = data.products.filter(
      (x: Row) => ids.includes(x.id) && ['serial', 'marked'].includes(x.tracking),
    );
  if (!products.length) return null;
  const current = data.products.find((x: Row) => x.id === product),
    canEdit =
      data.permissions.includes('receipt.serials.write') &&
      ['expected', 'receiving', 'partial'].includes(doc.status);
  return (
    <details className="card work-form">
      <summary>Объявленные серии и маркировка поставки</summary>
      <p>
        Пул описывает ожидаемые экземпляры. Остаток появляется после физической приёмки. Строгая
        сверка включается в профиле контроля.
      </p>
      {op.error && <div className="error">{op.error}</div>}
      {op.pending && !op.busy && (
        <button className="button" onClick={() => op.retry().catch(() => {})}>
          Подтвердить сохранённый пул
        </button>
      )}
      {products.map((p: Row) => {
        const count = view?.counts.find((x: Row) => x.product_id === p.id);
        return (
          <div key={p.id}>
            <b>
              {p.sku} · {p.name}
            </b>
            <small>
              Объявлено {count?.total || 0} · принято {count?.used || 0}
            </small>
          </div>
        );
      })}
      {canEdit && (
        <form
          className="work-form"
          onSubmit={async (e) => {
            e.preventDefault();
            const serials = text
              .split(/\r?\n/)
              .filter((x) => x.trim())
              .map((value) => {
                const separator = value.indexOf('\t');
                return {
                  serial: (separator < 0 ? value : value.slice(0, separator)).trim(),
                  mark_raw: separator < 0 ? '' : value.slice(separator + 1),
                };
              });
            try {
              const result = await op.run('quality.serial_pool.save', {
                id: doc.id,
                version: view?.version ?? doc.version,
                product_id: product,
                serials,
              });
              if (result) setText('');
            } catch {}
          }}
        >
          <label>
            Товар
            <select required value={product} onChange={(e) => setProduct(e.target.value)}>
              <option value="">Выберите экземплярный SKU</option>
              {products.map((x: Row) => (
                <option key={x.id} value={x.id}>
                  {x.sku} · {x.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            {current?.tracking === 'marked'
              ? 'Каждая строка: серия, затем Tab и полный код маркировки'
              : 'По одной серии на строку'}
            <textarea
              required
              aria-label="Объявленные экземпляры поставки"
              rows={6}
              value={text}
              onChange={(e) => setText(e.target.value)}
            />
          </label>
          <button className="button" disabled={op.busy || !!op.pending || !product}>
            Добавить объявленные экземпляры
          </button>
        </form>
      )}
      <details>
        <summary>Посмотреть коды · до 1000 строк</summary>
        {view?.items.map((x: Row) => (
          <div className="work-device" key={x.product_id + x.serial}>
            <b>{x.serial}</b>
            <small>{x.used_event_id ? 'Принят в складской учёт' : 'Ожидается'}</small>
            {x.mark_raw && <code className="work-hash">{x.mark_raw}</code>}
          </div>
        ))}
        {view?.more && <p>Показана первая 1000 строк; итоговые счётчики учитывают весь пул.</p>}
      </details>
    </details>
  );
}
