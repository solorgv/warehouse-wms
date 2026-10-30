import { useEffect, useState } from 'react';
import { Plus, ScanLine, RefreshCw, ShieldCheck } from 'lucide-react';
import { Row, num } from '../../shared/lib/model';
import MediaGallery from '../../shared/media/MediaGallery';
import UnitResolutionPanel from './UnitResolutionPanel';
import { useOperationCommand } from '../../shared/hooks/useOperationCommand';
import '../../styles/workspaces.css';
type Props = {
  data: Row;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => void | Promise<void>;
};
export default function UnitInventoryWorkspace({ data, request, onChanged }: Props) {
  const [list, setList] = useState<Row | null>(null),
    [units, setUnits] = useState<Row[]>([]),
    [selected, setSelected] = useState(
      new URLSearchParams(location.search).get('unit_inventory_id') || '',
    ),
    [record, setRecord] = useState<Row | null>(null),
    [planning, setPlanning] = useState(false),
    [unit, setUnit] = useState(new URLSearchParams(location.search).get('unit_id') || ''),
    [owner, setOwner] = useState(''),
    [mode, setMode] = useState('contents'),
    [barcode, setBarcode] = useState(''),
    [reason, setReason] = useState(''),
    [physical, setPhysical] = useState(false),
    [complete, setComplete] = useState(false),
    [kind, setKind] = useState('unit'),
    [parent, setParent] = useState(''),
    [parcel, setParcel] = useState(''),
    [product, setProduct] = useState(''),
    [quantity, setQuantity] = useState('1'),
    [analytics, setAnalytics] = useState<Row>({ quality: 'useful', state: 'stock' }),
    [person, setPerson] = useState(''),
    [reveal, setReveal] = useState(false);
  async function load(show = false) {
    const index = await request('unit-inventories');
    setList(index);
    if (selected)
      setRecord(await request('unit-inventories/' + selected + (show ? '?review=1' : '')));
    if (index.can_plan && data.permissions.includes('container.read'))
      setUnits((await request('containers')).items);
  }
  const op = useOperationCommand(data.user.id, 'unit-inventory', request, async () => {
    await load();
    await onChanged();
  });
  useEffect(() => {
    load(false).catch((e) => op.setError(e.message));
  }, [selected, data.user.id, data.device.server_time]);
  useEffect(() => {
    if (unit) {
      const row = units.find((x) => x.id === unit);
      if (row?.owner_id) setOwner(row.owner_id);
      setPlanning(!selected);
    }
  }, [unit, units.length]);
  const doc = record?.document,
    r = record?.round,
    own = r?.operator_id === data.user.id,
    active = own && !!r?.lease && doc?.status === 'counting',
    blocked = op.busy || !!op.pending,
    scans: Row[] = (record?.scans || []).filter((x: Row) => !x.void_id),
    actualUnits = scans.filter((x) => x.kind === 'unit'),
    actualParcels = scans.filter((x) => x.kind === 'parcel'),
    p = data.products.find((x: Row) => x.id === product);
  async function run(action: string, payload: Row = {}) {
    try {
      return await op.run(action, {
        ...(doc ? { id: doc.id, version: doc.version, lease: r?.lease || '' } : {}),
        ...payload,
      });
    } catch {
      return undefined;
    }
  }
  function open(id: string) {
    setSelected(id);
    setRecord(null);
    setPlanning(false);
    setReveal(false);
    setBarcode('');
    setReason('');
    setPhysical(false);
    setComplete(false);
    setKind('unit');
    setParent('');
    setParcel('');
  }
  async function scan() {
    const result = await run('unit_inventory.scan', {
      kind,
      barcode,
      parent_barcode: parent,
      parcel_barcode: parcel,
      product_id: product,
      quantity,
      reason,
      ...analytics,
    });
    if (result) setBarcode('');
  }
  return (
    <div className="department-workspace">
      <div className="work-welcome">
        <div>
          <span className="work-kicker">СЛЕПОЙ ПЕРЕСЧЁТ · БЕЗ АВТОКОРРЕКТИРОВКИ ОСТАТКА</span>
          <h2>{doc?.number || 'Пересчёт грузовой единицы'}</h2>
          <p>
            Тара → закрытые места → фактические товары. Вскрытая коробка требует переупаковки;
            расхождения остаются под блокировкой до разбора.
          </p>
        </div>
        <button
          className="button"
          onClick={() => load(reveal).catch((e) => op.setError(e.message))}
        >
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
        <button className="button" onClick={() => op.retry().catch(() => {})}>
          Подтвердить результат сохранённой операции
        </button>
      )}
      {!selected ? (
        <>
          <div className="work-section-title">
            <h3>Задания и завершённые акты</h3>
            {list?.can_plan && (
              <button className="button primary" onClick={() => setPlanning(!planning)}>
                <Plus size={17} />
                Назначить пересчёт тары
              </button>
            )}
          </div>
          {planning && (
            <form
              className="card work-form"
              onSubmit={async (e) => {
                e.preventDefault();
                const result = await run('unit_inventory.plan', {
                  unit_id: unit,
                  owner_id: owner,
                  mode,
                  barcode,
                  reason,
                  physical_confirmed: physical,
                });
                if (result?.id) open(result.id);
              }}
            >
              <label>
                Корневая тара
                <select
                  aria-label="Корневая тара для пересчёта"
                  required
                  value={unit}
                  onChange={(e) => setUnit(e.target.value)}
                >
                  <option value="">Выберите грузовую единицу</option>
                  {units
                    .filter((x) => !x.parent_id && ['available', 'in_use'].includes(x.status))
                    .map((x) => (
                      <option key={x.id} value={x.id}>
                        {x.name} · {x.barcode}
                      </option>
                    ))}
                </select>
              </label>
              <label>
                Клиент
                <select
                  aria-label="Клиент пересчёта"
                  required
                  value={owner}
                  onChange={(e) => setOwner(e.target.value)}
                >
                  <option value="">Выберите клиента</option>
                  {data.owners.map((x: Row) => (
                    <option key={x.id} value={x.id}>
                      {x.name}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Что проверяем
                <select
                  aria-label="Режим пересчёта тары"
                  value={mode}
                  onChange={(e) => setMode(e.target.value)}
                >
                  <option value="contents">Вложенность, коробки и фактическое содержимое</option>
                  <option value="places">
                    Только присутствие закрытых мест, без проверки товаров
                  </option>
                </select>
              </label>
              <label>
                Скан корневой тары
                <input
                  aria-label="Скан тары при назначении"
                  required
                  value={barcode}
                  onChange={(e) => setBarcode(e.target.value)}
                />
              </label>
              <label>
                Основание
                <input
                  required
                  minLength={3}
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                />
              </label>
              <label className="work-checkbox">
                <input
                  type="checkbox"
                  required
                  checked={physical}
                  onChange={(e) => setPhysical(e.target.checked)}
                />
                Физическая область проверена и передаётся на пересчёт
              </label>
              <button className="button primary" disabled={blocked || !physical}>
                Создать задание и заблокировать область
              </button>
            </form>
          )}
          <div className="work-job-grid">
            {list?.items.map((x: Row) => (
              <article className={'work-job ' + (x.mine ? 'mine' : '')} key={x.id}>
                <span className="work-status">
                  {
                    (
                      {
                        counting: 'Пересчёт',
                        review: 'Независимая проверка',
                        completed: 'Акт оформлен',
                        canceled: 'Отменён',
                      } as Row
                    )[x.status]
                  }
                </span>
                <h4>{x.number}</h4>
                <code>{x.unit_barcode}</code>
                <p>
                  {x.mode === 'contents'
                    ? 'Проверка товаров со вскрытием'
                    : 'Только закрытые места'}
                </p>
                <button className="button primary" onClick={() => open(x.id)}>
                  Открыть задание
                </button>
              </article>
            ))}
          </div>
        </>
      ) : !record ? (
        <p>Загружаем пересчёт…</p>
      ) : (
        <>
          <button
            className="button"
            onClick={() => {
              setSelected('');
              setRecord(null);
              setReveal(false);
            }}
          >
            К заданиям пересчёта
          </button>
          <div className="card work-form">
            <b>
              {doc.body.unit_barcode} · раунд {r.number}
            </b>
            <p>
              {record.mode === 'contents'
                ? 'Пересчитывается фактическое содержимое коробок'
                : 'Подтверждается присутствие закрытых мест; содержимое не проверяется'}
            </p>
            {data.work?.blind_unit_count && (
              <div className="work-attention">
                <ShieldCheck size={19} />
                Включён слепой режим. Плановые остатки и состав скрыты также в остальных разделах до
                сдачи раунда.
              </div>
            )}
            {doc.status === 'counting' && !active && record.can_count && (
              <form
                className="work-form"
                onSubmit={async (e) => {
                  e.preventDefault();
                  const result = await run('unit_inventory.claim', {
                    barcode,
                    physical_confirmed: physical,
                  });
                  if (result) {
                    setBarcode('');
                    setPhysical(false);
                  }
                }}
              >
                <label>
                  Скан кода принятой тары
                  <input
                    aria-label="Скан принятой тары"
                    value={barcode}
                    required
                    onChange={(e) => setBarcode(e.target.value)}
                  />
                </label>
                <label className="work-checkbox">
                  <input
                    type="checkbox"
                    required
                    checked={physical}
                    onChange={(e) => setPhysical(e.target.checked)}
                  />
                  Физическая область принята под мою ответственность
                </label>
                <button className="button primary" disabled={blocked || !physical}>
                  Начать слепой пересчёт
                </button>
              </form>
            )}
          </div>
          {active && (
            <>
              <form
                className="card work-form"
                onSubmit={(e) => {
                  e.preventDefault();
                  scan();
                }}
              >
                <h3>
                  <ScanLine size={19} />
                  Сканировать фактический объект
                </h3>
                <label>
                  Что сканируем
                  <select
                    aria-label="Вид скана пересчёта"
                    value={kind}
                    disabled={blocked}
                    onChange={(e) => {
                      setKind(e.target.value);
                      setBarcode('');
                      setParent('');
                    }}
                  >
                    <option value="unit">Тара / вложенная грузовая единица</option>
                    <option value="parcel">Коробка внутри тары</option>
                    <option value="unknown">Неидентифицированный объект — исключение</option>
                    {record.mode === 'contents' && (
                      <option value="goods">Товар внутри коробки</option>
                    )}
                  </select>
                </label>
                {kind !== 'goods' && (
                  <label>
                    Фактический родитель
                    <select
                      aria-label="Фактическая родительская тара"
                      disabled={blocked}
                      value={parent}
                      onChange={(e) => setParent(e.target.value)}
                    >
                      <option value="">Без родителя — корневая тара</option>
                      {actualUnits.map((x) => (
                        <option key={x.id} value={x.barcode}>
                          {x.barcode}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
                {kind === 'goods' && (
                  <>
                    <label>
                      Фактически посчитанная коробка
                      <select
                        aria-label="Коробка сканируемого товара"
                        required
                        disabled={blocked}
                        value={parcel}
                        onChange={(e) => setParcel(e.target.value)}
                      >
                        <option value="">Выберите коробку</option>
                        {actualParcels.map((x) => (
                          <option key={x.id} value={x.barcode}>
                            {x.barcode}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Товар
                      <select
                        aria-label="SKU пересчитываемого товара"
                        required
                        disabled={blocked}
                        value={product}
                        onChange={(e) => setProduct(e.target.value)}
                      >
                        <option value="">Выберите SKU по фактическому товару</option>
                        {data.products
                          .filter((x: Row) => x.owner_id === doc.owner_id && x.type !== 'service')
                          .map((x: Row) => (
                            <option key={x.id} value={x.id}>
                              {x.sku} · {x.name}
                            </option>
                          ))}
                      </select>
                    </label>
                    <label>
                      Количество за скан
                      <input
                        type="number"
                        required
                        min="0.000001"
                        step="any"
                        disabled={blocked}
                        value={quantity}
                        onChange={(e) => setQuantity(e.target.value)}
                      />
                    </label>
                    {[
                      ['lot', 'Партия'],
                      ['expiry', 'Срок годности'],
                      ['lpn', 'Короб / LPN'],
                    ].map(([key, label]) => (
                      <label key={key}>
                        {label}
                        <input
                          type={key === 'expiry' ? 'date' : 'text'}
                          disabled={blocked}
                          value={analytics[key] || ''}
                          onChange={(e) => setAnalytics({ ...analytics, [key]: e.target.value })}
                        />
                      </label>
                    ))}
                    {p && ['serial', 'marked'].includes(p.tracking) && (
                      <>
                        <label>
                          Серийный номер
                          <input
                            required
                            disabled={blocked}
                            value={analytics.serial || ''}
                            onChange={(e) => setAnalytics({ ...analytics, serial: e.target.value })}
                          />
                        </label>
                        <label>
                          Скан полного кода экземпляра
                          <input
                            required
                            disabled={blocked}
                            value={analytics.serial_barcode || ''}
                            onChange={(e) =>
                              setAnalytics({
                                ...analytics,
                                serial_barcode: e.target.value,
                                ...(p.tracking === 'marked' ? { mark_raw: e.target.value } : {}),
                              })
                            }
                          />
                        </label>
                      </>
                    )}
                    <div className="work-field-row">
                      <label>
                        Качество
                        <select
                          aria-label="Качество пересчитанного товара"
                          value={analytics.quality}
                          onChange={(e) => setAnalytics({ ...analytics, quality: e.target.value })}
                        >
                          <option value="useful">Годный</option>
                          <option value="defective">Брак</option>
                        </select>
                      </label>
                      <label>
                        Фонд
                        <select
                          aria-label="Фонд пересчитанного товара"
                          value={analytics.state}
                          onChange={(e) => setAnalytics({ ...analytics, state: e.target.value })}
                        >
                          <option value="stock">Основной</option>
                          <option value="quarantine">Карантин</option>
                          <option value="long_storage">Длительное хранение</option>
                          <option value="transit">Транзит</option>
                        </select>
                      </label>
                    </div>
                  </>
                )}
                {kind === 'unknown' && (
                  <label>
                    Описание обнаруженного объекта
                    <input
                      minLength={3}
                      required
                      value={reason}
                      onChange={(e) => setReason(e.target.value)}
                    />
                  </label>
                )}
                <label>
                  Штрихкод
                  <input
                    aria-label="Фактический код пересчёта"
                    required
                    disabled={blocked}
                    autoComplete="off"
                    value={barcode}
                    onChange={(e) => setBarcode(e.target.value)}
                  />
                </label>
                <button className="button primary" disabled={blocked || !barcode}>
                  Записать фактический скан
                </button>
              </form>
              {record.mode === 'contents' &&
                actualParcels
                  .filter((x) => !record.opened_barcodes.includes(x.barcode))
                  .map((x) => (
                    <OpeningForm
                      key={x.id}
                      code={x.barcode}
                      blocked={blocked}
                      onOpen={(values) => run('unit_inventory.parcel.open', values)}
                    />
                  ))}
              <section className="card work-form">
                <h3>Фото текущего раунда</h3>
                <MediaGallery
                  key={r.id}
                  entityType="unit_inventory_round"
                  entityId={r.id}
                  data={data}
                  request={request}
                />
              </section>
              <section className="card work-form">
                <h3>Сдать физический результат</h3>
                <label className="work-checkbox">
                  <input
                    type="checkbox"
                    checked={complete}
                    onChange={(e) => setComplete(e.target.checked)}
                  />
                  Вся тара и все обнаруженные места проверены; непроверенных участков не осталось
                </label>
                <button
                  className="button primary"
                  disabled={blocked || !complete}
                  onClick={() =>
                    run('unit_inventory.submit', {
                      physical_confirmed: complete,
                      empty_checked: complete,
                    })
                  }
                >
                  Сдать раунд на независимую проверку
                </button>
              </section>
            </>
          )}
          <section className="card work-form">
            <h3>Фактические сканы текущего раунда</h3>
            {record.scans.map((x: Row) => (
              <div className="work-device" key={x.id}>
                <b>
                  {x.kind === 'goods'
                    ? data.products.find((p: Row) => p.id === x.product_id)?.sku
                    : x.kind === 'unit'
                      ? 'Тара'
                      : 'Коробка'}{' '}
                  · {x.barcode}
                </b>
                <small>
                  {x.parent_barcode || x.parcel_barcode} · {num(x.quantity)} ·{' '}
                  {x.void_id ? 'Исправлен, сохранён в истории' : 'Учтён в раунде'}
                </small>
                {active && !x.void_id && (
                  <button
                    className="button"
                    disabled={blocked}
                    onClick={() => {
                      const why = prompt('Основание исправления ошибочного скана');
                      if (why && confirm('Физически проверили исправление?'))
                        run('unit_inventory.scan.void', {
                          scan_id: x.id,
                          reason: why,
                          physical_confirmed: true,
                        });
                    }}
                  >
                    Исправить ошибочный скан
                  </button>
                )}
              </div>
            ))}
          </section>
          {(doc.status === 'review' ||
            (doc.status === 'completed' && record.resolution_status === 'posted')) && (
            <UnitResolutionPanel
              record={record}
              data={data}
              request={request}
              onChanged={async () => {
                await load();
                await onChanged();
              }}
            />
          )}
          {doc.status === 'review' &&
            (!record.resolution_status || record.resolution_status === 'abandoned') &&
            data.permissions.includes('inventory.approve') && (
              <section className="card work-form">
                <h3>Независимый разбор</h3>
                <button
                  className="button"
                  disabled={blocked}
                  onClick={async () => {
                    try {
                      setRecord(await request('unit-inventories/' + doc.id + '?review=1'));
                      setReveal(true);
                    } catch (e) {
                      op.setError((e as Error).message);
                    }
                  }}
                >
                  Открыть план и фактическое сравнение
                </button>
                {record.comparison && (
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>Объект</th>
                          <th>Код / товар</th>
                          <th>План</th>
                          <th>Факт</th>
                          <th>Разница</th>
                        </tr>
                      </thead>
                      <tbody>
                        {record.comparison.map((x: Row, i: number) => (
                          <tr key={i}>
                            <td>
                              {(
                                {
                                  goods: 'Товар',
                                  parcel: 'Коробка',
                                  unit: 'Тара',
                                  unknown: 'Неопознанный объект',
                                } as Row
                              )[x.kind] || x.kind}
                            </td>
                            <td>{x.barcode || x.product_snapshot?.sku || x.product_id}</td>
                            <td>{x.expected}</td>
                            <td>{x.actual}</td>
                            <td>{x.delta}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
                {record.comparison && (
                  <section>
                    <h4>Фото и документы проверяемого раунда</h4>
                    <MediaGallery
                      entityType="unit_inventory_round"
                      entityId={r.id}
                      data={data}
                      request={request}
                      readOnly
                    />
                  </section>
                )}
                <label>
                  Основание независимого решения
                  <input value={reason} onChange={(e) => setReason(e.target.value)} />
                </label>
                <label className="work-checkbox">
                  <input
                    type="checkbox"
                    checked={physical}
                    onChange={(e) => setPhysical(e.target.checked)}
                  />
                  Результат и фактическая сохранность области проверены
                </label>
                {record.can_approve && (
                  <button
                    className="button primary"
                    disabled={
                      blocked ||
                      !physical ||
                      reason.length < 3 ||
                      !record.comparison ||
                      record.comparison.some((x: Row) => Number(x.delta) !== 0)
                    }
                    onClick={() =>
                      run('unit_inventory.approve', { reason, physical_confirmed: physical })
                    }
                  >
                    Утвердить совпавший результат без изменения остатка
                  </button>
                )}
                <label>
                  Независимый повторный счётчик
                  <select
                    aria-label="Независимый счётчик"
                    value={person}
                    onChange={(e) => setPerson(e.target.value)}
                  >
                    <option value="">Выберите сотрудника, не видевшего план</option>
                    {record.assignees
                      .filter((x: Row) => x.can_recount)
                      .map((x: Row) => (
                        <option key={x.id} value={x.id}>
                          {x.name}
                        </option>
                      ))}
                  </select>
                </label>
                <button
                  className="button"
                  disabled={blocked || !person || !physical || reason.length < 3}
                  onClick={() => {
                    setReveal(false);
                    run('unit_inventory.recount', {
                      user_id: person,
                      reason,
                      physical_confirmed: physical,
                    });
                  }}
                >
                  Назначить независимый повторный раунд
                </button>
                <small>
                  При расхождениях движения и отгрузка остаются заблокированными. Автоматического
                  списания недостачи или оприходования излишка нет.
                </small>
              </section>
            )}
          {['counting', 'review'].includes(doc.status) &&
            (record.custodian_id === data.user.id ||
              data.permissions.includes('inventory.approve')) && (
              <details className="card work-form">
                <summary>Физическая передача ответственности</summary>
                <label>
                  Получатель
                  <select
                    aria-label="Получатель области пересчёта"
                    value={person}
                    onChange={(e) => setPerson(e.target.value)}
                  >
                    <option value="">Выберите сотрудника</option>
                    {record.assignees
                      .filter((x: Row) => x.id !== record.custodian_id)
                      .map((x: Row) => (
                        <option key={x.id} value={x.id}>
                          {x.name}
                        </option>
                      ))}
                  </select>
                </label>
                <label>
                  Основание передачи
                  <input value={reason} onChange={(e) => setReason(e.target.value)} />
                </label>
                <label className="work-checkbox">
                  <input
                    type="checkbox"
                    checked={physical}
                    onChange={(e) => setPhysical(e.target.checked)}
                  />
                  Тара, товары и документы физически переданы
                </label>
                <button
                  className="button"
                  disabled={blocked || !person || !physical || reason.length < 3}
                  onClick={() =>
                    run('unit_inventory.handover', {
                      user_id: person,
                      reason,
                      physical_confirmed: physical,
                    })
                  }
                >
                  Передать область
                </button>
              </details>
            )}
          {doc.status === 'counting' && data.permissions.includes('inventory.approve') && (
            <details className="card work-form">
              <summary>Отмена ошибочного назначения до вскрытия и сдачи</summary>
              <label>
                Основание отмены
                <input value={reason} onChange={(e) => setReason(e.target.value)} />
              </label>
              <label className="work-checkbox">
                <input
                  type="checkbox"
                  checked={physical}
                  onChange={(e) => setPhysical(e.target.checked)}
                />
                Закрытые коробки и тара сохранены
              </label>
              <button
                className="button"
                disabled={blocked || !physical || reason.length < 3}
                onClick={() =>
                  run('unit_inventory.cancel', { reason, physical_confirmed: physical })
                }
              >
                Отменить назначение с сохранением истории
              </button>
            </details>
          )}
          {record.act && (
            <section className="card work-form">
              <h3>Акт оформлен</h3>
              <p>
                {record.act.snapshot.contents_checked
                  ? 'Проверены фактические товары'
                  : 'Проверены только закрытые места'}
                .{' '}
                {record.act.snapshot.stock_changed
                  ? 'Учёт скорректирован по акту разбора; товары в карантине, заказы остановлены.'
                  : 'Остаток не изменён.'}
              </p>
              {record.act.snapshot.repacking_required && (
                <div className="work-attention">
                  Вскрытые коробки требуют переупаковки. Верните тару на адрес упаковки, снимите
                  коробки сканами и откройте переупаковку в карточке заказа.
                </div>
              )}
              <small className="work-hash">SHA-256: {record.act.sha256}</small>
              {record.act.snapshot.rounds.map((round: Row) => (
                <details key={round.id}>
                  <summary>Материалы раунда {round.number}</summary>
                  <MediaGallery
                    entityType="unit_inventory_round"
                    entityId={round.id}
                    data={data}
                    request={request}
                    readOnly
                  />
                </details>
              ))}
              <a
                className="button"
                href={'/api/unit-inventories/' + doc.id + '/act/print'}
                target="_blank"
                rel="noreferrer"
              >
                Печатная форма акта
              </a>
            </section>
          )}
        </>
      )}
    </div>
  );
}

function OpeningForm({
  code,
  blocked,
  onOpen,
}: {
  code: string;
  blocked: boolean;
  onOpen: (values: Row) => Promise<any>;
}) {
  const [scan, setScan] = useState(''),
    [reason, setReason] = useState(''),
    [physical, setPhysical] = useState(false);
  return (
    <section className="card work-form">
      <h3>Вскрытие {code}</h3>
      <p>
        Сканируйте код ещё раз. Ярлык утратит готовность к отгрузке; после проверки понадобится
        переупаковка.
      </p>
      <label>
        Повторный скан коробки
        <input
          aria-label={'Код вскрытия ' + code}
          disabled={blocked}
          value={scan}
          onChange={(e) => setScan(e.target.value)}
        />
      </label>
      <label>
        Основание вскрытия
        <input disabled={blocked} value={reason} onChange={(e) => setReason(e.target.value)} />
      </label>
      <label className="work-checkbox">
        <input
          type="checkbox"
          disabled={blocked}
          checked={physical}
          onChange={(e) => setPhysical(e.target.checked)}
        />
        Коробка физически вскрыта, необходимость переупаковки подтверждаю
      </label>
      <button
        className="button"
        disabled={blocked || scan !== code || reason.length < 3 || !physical}
        onClick={() =>
          onOpen({
            barcode: scan,
            reason,
            physical_confirmed: physical,
            tamper_confirmed: physical,
          })
        }
      >
        Зафиксировать вскрытие
      </button>
    </section>
  );
}
