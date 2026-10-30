import { useEffect, useState, FormEvent } from 'react';
import { ArrowLeft, Boxes, Plus, RefreshCw } from 'lucide-react';
import { Row, date, num } from '../../shared/lib/model';
import { useOperationCommand } from '../../shared/hooks/useOperationCommand';
import '../../styles/workspaces.css';
import UnitCapacityPanel from './UnitCapacityPanel';
type Props = {
  data: Row;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => void | Promise<void>;
  onDocument: (id: string) => void;
  onProduct: (id: string) => void;
};
const states: Row = {
    available: 'Доступна',
    in_use: 'В работе',
    issued: 'Выдана получателю',
    maintenance: 'На обслуживании',
    retired: 'Выведена из эксплуатации',
  },
  labels: Row = {
    'container.register': 'Регистрация тары',
    'container.attach': 'Поместить коробку в тару',
    'container.detach': 'Физически снять коробку',
    'container.nest': 'Вложить в другую грузовую единицу',
    'container.unnest': 'Снять с родительской тары',
    'container.move': 'Переместить грузовую единицу',
    'container.issue': 'Передать оборотную тару получателю',
    'container.return_empty': 'Принять обратно пустую тару',
    'container.empty.confirm': 'Подтвердить отсутствие товаров',
    'container.maintenance': 'Передать на обслуживание',
    'container.activate': 'Вернуть в работу',
    'container.retire': 'Вывести из эксплуатации',
  };
export default function ContainerWorkspace({
  data,
  request,
  onChanged,
  onDocument,
  onProduct,
}: Props) {
  const [view, setView] = useState<Row | null>(null),
    [selected, setSelected] = useState(''),
    [record, setRecord] = useState<Row | null>(null),
    [search, setSearch] = useState(''),
    [action, setAction] = useState(''),
    [form, setForm] = useState<Row>({});
  async function load() {
    setView(await request('containers'));
    if (selected) setRecord(await request('containers/' + selected));
  }
  const op = useOperationCommand(data.user.id, 'containers', request, async () => {
    await load();
    await onChanged();
  });
  useEffect(() => {
    load().catch((e) => op.setError(e.message));
  }, [data.user.id, data.device.server_time, selected]);
  function open(id: string) {
    setSelected(id);
    setRecord(null);
  }
  function begin(action: string) {
    setAction(action);
    setForm({
      barcode: '',
      name: '',
      kind: 'tote',
      owner_id: data.owners[0]?.id || '',
      location_id:
        record?.unit.location_id || data.locations.find((x: Row) => x.kind !== 'virtual')?.id || '',
      location_barcode: '',
      parcel_barcode: '',
      parent_id: '',
      parent_barcode: '',
      custodian: '',
      reason: '',
      physical_confirmed: false,
      empty_checked: false,
    });
  }
  async function submit(e: FormEvent) {
    e.preventDefault();
    const parent = view?.items.find((x: Row) => x.id === form.parent_id);
    try {
      const result = await op.run(action, {
        ...(record ? { id: record.unit.id, version: record.unit.version } : {}),
        ...form,
        ...(parent ? { parent_version: parent.version } : {}),
      });
      if (result) {
        setAction('');
        if (action === 'container.register' && result.id) open(result.id);
      }
    } catch {}
  }
  const u = record?.unit,
    blocked = op.busy || !!op.pending,
    locationName = (id: string) => data.locations.find((x: Row) => x.id === id)?.code || id,
    wh = (id: string) => data.warehouses.find((x: Row) => x.id === id)?.name || '—';
  function tree(node: Row, depth = 0): any {
    return (
      <div
        className="container-tree-node"
        key={node.id}
        style={{ marginLeft: Math.min(depth, 6) * 16 }}
      >
        <div className="work-context">
          <Boxes size={19} />
          <div>
            <b>{node.name}</b>
            <small>
              {node.barcode} · {states[node.status]} · {locationName(node.location_id)}
            </small>
          </div>
        </div>
        {record?.parcels
          .filter((x: Row) => x.unit_id === node.id)
          .map((parcel: Row) => (
            <div className="container-parcel" key={parcel.id}>
              <button className="text-button" onClick={() => onDocument(parcel.order_id)}>
                <b>{parcel.order_number}</b> · {parcel.barcode}
              </button>
              <small>
                {parcel.status === 'shipped'
                  ? 'Фактически передано'
                  : parcel.status === 'counted_open'
                    ? 'Вскрыто при пересчёте — требуется переупаковка'
                    : 'Упаковано'}{' '}
                · {parcel.body.material}
              </small>
              {(parcel.body.contents || parcel.body.lines || []).map((line: Row, i: number) => (
                <button
                  className="container-product"
                  key={i}
                  onClick={() => onProduct(line.product_id)}
                >
                  <span>
                    {line.product_snapshot?.name ||
                      data.products.find((x: Row) => x.id === line.product_id)?.name ||
                      line.product_id}
                  </span>
                  <b>
                    {num(line.quantity)} {line.product_snapshot?.unit || 'ед.'}
                  </b>
                  <small>{[line.lot, line.serial, line.expiry].filter(Boolean).join(' · ')}</small>
                </button>
              ))}
            </div>
          ))}
        {record?.nodes
          .filter((x: Row) => x.parent_id === node.id)
          .map((x: Row) => tree(x, depth + 1))}
      </div>
    );
  }
  return (
    <div className="department-workspace">
      <div className="work-welcome">
        <div>
          <span className="work-kicker">ТАРА → КОРОБКИ → ТОВАРЫ</span>
          <h2>{u?.name || 'Грузовые единицы и оборотная тара'}</h2>
          <p>Вложенность, фактический адрес, выдача и возврат пустой тары с сохранением истории.</p>
        </div>
        <button className="button" onClick={() => load().catch((e) => op.setError(e.message))}>
          <RefreshCw size={17} />
          Обновить
        </button>
      </div>
      {op.error && (
        <div className="error" role="alert">
          {op.error}
        </div>
      )}
      {op.message && <div className="work-success">{op.message}</div>}
      {op.pending && !op.busy && (
        <div className="work-attention">
          Подтвердите предыдущую операцию.
          <button className="button" onClick={() => op.retry().catch(() => {})}>
            Проверить результат
          </button>
        </div>
      )}
      {!selected ? (
        <>
          <div className="work-section-title">
            <input
              className="work-search"
              aria-label="Поиск грузовой единицы"
              placeholder="Код, название или адрес"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
            {view?.can_manage && (
              <button className="button primary" onClick={() => begin('container.register')}>
                <Plus size={17} />
                Зарегистрировать тару
              </button>
            )}
          </div>
          <div className="work-job-grid">
            {view?.items
              .filter((x: Row) =>
                (x.name + ' ' + x.barcode + ' ' + x.location_code)
                  .toLowerCase()
                  .includes(search.toLowerCase()),
              )
              .map((row: Row) => (
                <article className="work-job" key={row.id}>
                  <span
                    className={'work-status ' + (row.status === 'available' ? 'green' : 'amber')}
                  >
                    {states[row.status]}
                  </span>
                  <h4>{row.name}</h4>
                  <code>{row.barcode}</code>
                  <small>
                    {view.kinds[row.kind]} · {wh(row.warehouse_id)} / {row.location_code}
                  </small>
                  {row.parent_id && (
                    <small>
                      Внутри:{' '}
                      {view.items.find((x: Row) => x.id === row.parent_id)?.name ||
                        'другой единицы'}
                    </small>
                  )}
                  {row.custodian && <small>У получателя: {row.custodian}</small>}
                  <button className="button primary" onClick={() => open(row.id)}>
                    Состав и действия
                  </button>
                </article>
              ))}
          </div>
          {!view?.items.length && (
            <div className="work-empty">
              <Boxes size={35} />
              <h3>Оборотная тара ещё не зарегистрирована</h3>
              <p>
                Технолог или начальник смены создаёт единицы и печатает их коды. Упаковщик и
                оператор отгрузки работают со сканами.
              </p>
            </div>
          )}
        </>
      ) : !record ? (
        <div className="work-empty">Загружаем состав…</div>
      ) : (
        <>
          <button
            className="button"
            onClick={() => {
              setSelected('');
              setRecord(null);
            }}
          >
            <ArrowLeft size={17} />К грузовым единицам
          </button>
          <div className="card work-form">
            <span className="work-status">{states[u!.status]}</span>
            <p>
              {wh(u!.warehouse_id)} · {locationName(u!.location_id)} · код {u!.barcode}
            </p>
            <a
              className="button"
              href={'/api/containers/' + u!.id + '/label/print'}
              target="_blank"
              rel="noreferrer"
            >
              Печатать код тары
            </a>
            <div className="action-row">
              {u!.status !== 'retired' && (
                <>
                  {record.can_handle && ['available', 'in_use'].includes(u!.status) && (
                    <>
                      <button className="button" onClick={() => begin('container.attach')}>
                        Добавить коробку сканированием
                      </button>
                      <button className="button" onClick={() => begin('container.detach')}>
                        Снять коробку
                      </button>
                      {u!.parent_id ? (
                        <button className="button" onClick={() => begin('container.unnest')}>
                          Снять с родителя
                        </button>
                      ) : (
                        <>
                          <button className="button" onClick={() => begin('container.nest')}>
                            Вложить в другую тару
                          </button>
                          <button className="button" onClick={() => begin('container.move')}>
                            Переместить на адрес
                          </button>
                          <button className="button" onClick={() => begin('container.issue')}>
                            Передать тару получателю
                          </button>
                          <button
                            className="button"
                            onClick={() => begin('container.empty.confirm')}
                          >
                            Подтвердить пустую тару
                          </button>
                        </>
                      )}
                    </>
                  )}
                  {record.can_handle && u!.status === 'issued' && !u!.parent_id && (
                    <button
                      className="button primary"
                      onClick={() => begin('container.return_empty')}
                    >
                      Принять пустую тару обратно
                    </button>
                  )}
                  {record.can_manage && !u!.parent_id && (
                    <>
                      <button
                        className="button"
                        onClick={() =>
                          begin(
                            u!.status === 'maintenance'
                              ? 'container.activate'
                              : 'container.maintenance',
                          )
                        }
                      >
                        {u!.status === 'maintenance' ? 'Вернуть в работу' : 'Обслуживание'}
                      </button>
                      <button className="button" onClick={() => begin('container.retire')}>
                        Вывести из эксплуатации
                      </button>
                    </>
                  )}
                </>
              )}
            </div>
            <small>
              Адрес тары отражает её физическое положение. Товарные остатки сохраняют свой резерв до
              фактической отгрузки.
            </small>
          </div>
          {record.capacity && (
            <UnitCapacityPanel
              unit={u!}
              capacity={record.capacity}
              parcels={record.parcels}
              data={data}
              request={request}
              onChanged={async () => {
                await load();
                await onChanged();
              }}
            />
          )}
          {data.permissions.includes('inventory.approve') && !u!.parent_id && (
            <a className="button" href={'/?unit_id=' + u!.id + '#unit-inventory'}>
              Назначить физический пересчёт этой тары
            </a>
          )}
          <section className="card work-form">
            <h3>Вся вложенность и товары</h3>
            {tree(u!)}
            {!record.parcels.length && <p>В этой иерархии нет действующих коробок с товаром.</p>}
          </section>
          <details className="card work-form">
            <summary>История операций · {record.acts.length}</summary>
            {record.acts.map((act: Row) => (
              <div className="work-device" key={act.id}>
                <b>{labels[act.snapshot.action] || act.snapshot.action}</b>
                <small>
                  {date(act.created)} · {act.snapshot.actor}
                </small>
                <p>{act.snapshot.reason}</p>
              </div>
            ))}
          </details>
        </>
      )}
      {action && (
        <div className="modal-overlay">
          <form className="modal work-editor" onSubmit={submit}>
            <div className="modal-head">
              <h2>{labels[action]}</h2>
              <button type="button" className="button" onClick={() => setAction('')}>
                Закрыть
              </button>
            </div>
            {action === 'container.register' && (
              <>
                <label>
                  Название
                  <input
                    required
                    minLength={2}
                    value={form.name}
                    onChange={(e) => setForm({ ...form, name: e.target.value })}
                  />
                </label>
                <label>
                  Вид
                  <select
                    aria-label="Вид"
                    value={form.kind}
                    onChange={(e) => setForm({ ...form, kind: e.target.value })}
                  >
                    {Object.entries(view?.kinds || {}).map(([id, name]) => (
                      <option key={id} value={id}>
                        {String(name)}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Владелец
                  <select
                    aria-label="Владелец"
                    value={form.owner_id}
                    onChange={(e) => setForm({ ...form, owner_id: e.target.value })}
                  >
                    {!data.user.owners.length && <option value="">Общая тара склада</option>}
                    {data.owners.map((x: Row) => (
                      <option key={x.id} value={x.id}>
                        {x.name}
                      </option>
                    ))}
                  </select>
                </label>
              </>
            )}
            <label>
              {action === 'container.register'
                ? 'Код новой грузовой единицы'
                : 'Скан кода выбранной грузовой единицы'}
              <input
                aria-label="Скан тары для операции"
                required
                minLength={3}
                autoComplete="off"
                value={form.barcode}
                onChange={(e) => setForm({ ...form, barcode: e.target.value })}
              />
            </label>
            {['container.attach', 'container.detach'].includes(action) && (
              <label>
                Скан кода коробки
                <input
                  autoComplete="off"
                  required
                  value={form.parcel_barcode}
                  onChange={(e) => setForm({ ...form, parcel_barcode: e.target.value })}
                />
              </label>
            )}
            {action === 'container.nest' && (
              <label>
                Родительская тара
                <select
                  aria-label="Родительская тара"
                  required
                  value={form.parent_id}
                  onChange={(e) => setForm({ ...form, parent_id: e.target.value })}
                >
                  <option value="">Выберите родителя</option>
                  {view?.items
                    .filter(
                      (x: Row) =>
                        x.id !== u?.id &&
                        x.warehouse_id === u?.warehouse_id &&
                        x.location_id === u?.location_id,
                    )
                    .map((x: Row) => (
                      <option key={x.id} value={x.id}>
                        {x.name} · {x.barcode}
                      </option>
                    ))}
                </select>
              </label>
            )}
            {['container.nest', 'container.unnest'].includes(action) && (
              <label>
                Скан родительской тары
                <input
                  required
                  autoComplete="off"
                  value={form.parent_barcode}
                  onChange={(e) => setForm({ ...form, parent_barcode: e.target.value })}
                />
              </label>
            )}
            {['container.register', 'container.move', 'container.return_empty'].includes(
              action,
            ) && (
              <>
                <label>
                  Физический адрес
                  <select
                    aria-label="Физический адрес"
                    required
                    value={form.location_id}
                    onChange={(e) => setForm({ ...form, location_id: e.target.value })}
                  >
                    {data.locations
                      .filter(
                        (x: Row) =>
                          x.kind !== 'virtual' && (!u || x.warehouse_id === u.warehouse_id),
                      )
                      .map((x: Row) => (
                        <option key={x.id} value={x.id}>
                          {wh(x.warehouse_id)} / {x.code}
                        </option>
                      ))}
                  </select>
                </label>
                {action !== 'container.register' && (
                  <label>
                    Скан адреса назначения
                    <input
                      required
                      autoComplete="off"
                      value={form.location_barcode}
                      onChange={(e) => setForm({ ...form, location_barcode: e.target.value })}
                    />
                  </label>
                )}
              </>
            )}
            {action === 'container.issue' && (
              <label>
                Кому передана тара
                <input
                  required
                  minLength={3}
                  value={form.custodian}
                  onChange={(e) => setForm({ ...form, custodian: e.target.value })}
                />
              </label>
            )}
            {action === 'container.return_empty' && (
              <label className="work-checkbox">
                <input
                  type="checkbox"
                  required
                  checked={form.empty_checked}
                  onChange={(e) => setForm({ ...form, empty_checked: e.target.checked })}
                />
                Вся возвращаемая тара проверена: товаров нет. Эта операция не приходует возвратные
                товары.
              </label>
            )}
            <label>
              Основание
              <input
                required
                minLength={3}
                value={form.reason}
                onChange={(e) => setForm({ ...form, reason: e.target.value })}
              />
            </label>
            <label className="work-checkbox">
              <input
                type="checkbox"
                required
                checked={form.physical_confirmed}
                onChange={(e) => setForm({ ...form, physical_confirmed: e.target.checked })}
              />
              Действие физически выполнено и проверено
            </label>
            <button className="button primary" disabled={blocked || !form.physical_confirmed}>
              Подтвердить операцию
            </button>
          </form>
        </div>
      )}
    </div>
  );
}
