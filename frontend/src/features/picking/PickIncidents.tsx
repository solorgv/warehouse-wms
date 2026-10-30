import { FormEvent, useEffect, useRef, useState } from 'react';
import { Row, num } from '../../shared/lib/model';
import { AlertTriangle, ArrowRight, RefreshCw } from 'lucide-react';
type Props = {
  data: Row;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => void;
};
const labels: Record<string, string> = {
  awaiting_count: 'Нужен независимый пересчёт',
  awaiting_replenishment: 'Ожидает товара для добора',
  resolved: 'Добор выпущен',
  cancelled: 'Заказ отменён, адрес проверен',
};
export default function PickIncidents({ data, request, onChanged }: Props) {
  const [items, setItems] = useState<Row[]>([]),
    [selected, setSelected] = useState(''),
    [reason, setReason] = useState(''),
    [source, setSource] = useState(''),
    [destination, setDestination] = useState(''),
    [physical, setPhysical] = useState(false),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false),
    [resolution, setResolution] = useState<Record<string, string>>({});
  const pending = useRef<Record<string, string>>({});
  const active: Row[] = data.tasks.filter(
      (t: Row) =>
        t.kind === 'pick' &&
        !t.body.cluster_id &&
        t.status === 'in_progress' &&
        t.assignee === data.user.id,
    ),
    task = active.find((t) => t.id === selected),
    line = task?.body.lines.find((l: Row) => !l.done),
    product = data.products.find((p: Row) => p.id === line?.product_id),
    stock = data.stock.find((s: Row) => s.id === line?.stock_id),
    location = data.locations.find((l: Row) => l.id === stock?.location_id),
    target = data.locations.find((l: Row) => l.id === line?.destination_id);
  async function load() {
    const r = await request('pick-incidents');
    setItems(r.items);
  }
  useEffect(() => {
    load().catch((e) => setError(e.message));
  }, [data.device.server_time, data.user.id]);
  useEffect(() => {
    if (active.length === 1 && !active.some((t) => t.id === selected)) setSelected(active[0].id);
  }, [active.map((t) => t.id).join('|')]);
  async function run(action: string, body: Row) {
    if (busy) return;
    setBusy(true);
    setError('');
    const key = JSON.stringify({ action, ...body }),
      command_id = pending.current[key] || crypto.randomUUID();
    pending.current[key] = command_id;
    try {
      const result = await request('command', { action, command_id, ...body });
      delete pending.current[key];
      await load();
      onChanged();
      return result;
    } catch (e) {
      setError((e as Error).message);
      await load().catch(() => {});
      throw e;
    } finally {
      setBusy(false);
    }
  }
  async function report(e: FormEvent) {
    e.preventDefault();
    if (!task) return;
    try {
      await run('task.shortage', {
        id: task.id,
        version: task.version,
        lease: task.lease,
        reason,
        source_barcode: source,
        destination_barcode: destination,
        physical_checked: physical,
      });
      setReason('');
      setSource('');
      setDestination('');
      setPhysical(false);
    } catch {}
  }
  return (
    <section className="card pick-incidents">
      <div className="card-title">
        <div>
          <h3>
            <AlertTriangle size={18} />
            Недостачи и добор
          </h3>
          <p>Собранное сохраняется. Отсутствующее проходит пересчёт, затем — отдельный добор.</p>
        </div>
        <button className="button" onClick={() => load().catch((e) => setError(e.message))}>
          <RefreshCw size={14} />
          Обновить
        </button>
      </div>
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      {data.permissions.includes('task.pick') && (
        <details className="pick-report">
          <summary>Не хватает товара в текущем отборе</summary>
          {active.length ? (
            <form className="return-form" onSubmit={report}>
              <label>
                Моё задание отбора
                <select
                  aria-label="Задание с недостачей"
                  value={selected}
                  onChange={(e) => setSelected(e.target.value)}
                  required
                >
                  <option value="">Выберите задание</option>
                  {active.map((t) => (
                    <option value={t.id} key={t.id}>
                      {t.number}
                    </option>
                  ))}
                </select>
              </label>
              {line && (
                <>
                  <p>
                    <b>{product?.name}</b> · по заданию {num(line.quantity)} · подтверждено{' '}
                    {num(line.confirmed || 0)} · не найдено{' '}
                    {num(Number(line.quantity) - Number(line.confirmed || 0))}
                  </p>
                  <label>
                    Повторный скан адреса {location?.code}
                    <input
                      aria-label="Адрес недостачи"
                      value={source}
                      onChange={(e) => setSource(e.target.value)}
                      required
                    />
                  </label>
                  {Number(line.confirmed) > 0 && (
                    <label>
                      Доставка собранной части в {target?.code}
                      <input
                        aria-label="Назначение собранной части"
                        value={destination}
                        onChange={(e) => setDestination(e.target.value)}
                        required
                      />
                    </label>
                  )}
                  <label>
                    Причина
                    <textarea
                      aria-label="Причина недостачи отбора"
                      value={reason}
                      onChange={(e) => setReason(e.target.value)}
                      required
                      minLength={3}
                    />
                  </label>
                  <label className="check-field">
                    <input
                      aria-label="Адрес недостачи физически проверен"
                      type="checkbox"
                      checked={physical}
                      onChange={(e) => setPhysical(e.target.checked)}
                      required
                    />
                    Адрес физически проверен; уже собранное доставлено в назначение
                  </label>
                  <p>
                    Адрес клиента будет заблокирован для независимого пересчёта. Товар не
                    списывается по одному сообщению о недостаче.
                  </p>
                  <button
                    className="button primary"
                    disabled={
                      busy ||
                      !line.source_verified ||
                      Number(line.confirmed) >= Number(line.quantity)
                    }
                  >
                    Зафиксировать недостачу и сохранить собранное
                  </button>
                  {!line.source_verified && (
                    <small>Сначала выполните обычный скан исходного адреса в задании.</small>
                  )}
                </>
              )}
            </form>
          ) : (
            <p className="muted">
              Сначала возьмите задание отбора на себя и проверьте исходный адрес.
            </p>
          )}
        </details>
      )}
      <div className="pick-exception-list">
        {items.map((row) => (
          <article key={row.id}>
            <header>
              <b>
                {row.order_number} · {row.task_number}
              </b>
              <span>{labels[row.status] || row.status}</span>
            </header>
            <p>
              {row.product_name} · адрес {row.source_code} · сохранено {num(row.confirmed)} ·
              добрать {num(row.missing)}
            </p>
            <small>{row.reason}</small>
            <div className="action-row">
              {data.permissions.includes('inventory.read') && (
                <a className="button" href={'/?inventory_id=' + row.inventory_id + '#inventory'}>
                  Пересчёт {row.inventory_number}
                  <ArrowRight size={13} />
                </a>
              )}
              {['awaiting_count', 'awaiting_replenishment'].includes(row.status) &&
                data.permissions.includes('task.assign') && (
                  <>
                    <input
                      aria-label={'Основание добора ' + row.id}
                      placeholder="Основание добора / завершения"
                      value={resolution[row.id] || ''}
                      onChange={(e) => setResolution({ ...resolution, [row.id]: e.target.value })}
                    />
                    <button
                      className="button primary"
                      disabled={busy || row.inventory_status !== 'completed'}
                      onClick={() =>
                        run('task.shortage.resolve', {
                          id: row.id,
                          version: row.version,
                          reason: resolution[row.id],
                        }).catch(() => {})
                      }
                    >
                      Проверить наличие и выпустить добор
                    </button>
                  </>
                )}
            </div>
          </article>
        ))}
        {!items.length && <p className="muted">Зарегистрированных недостач отбора нет.</p>}
      </div>
    </section>
  );
}
