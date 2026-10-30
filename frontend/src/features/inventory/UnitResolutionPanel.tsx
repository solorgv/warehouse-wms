import { useEffect, useState } from 'react';
import { Row, num, date } from '../../shared/lib/model';
import MediaGallery from '../../shared/media/MediaGallery';
import { useOperationCommand } from '../../shared/hooks/useOperationCommand';
type Props = {
  record: Row;
  data: Row;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => Promise<void>;
};
const labels: Row = {
  counted_to_quarantine: 'Фактический товар → физический карантин',
  missing_to_virtual: 'Не найдено → виртуальный карантин; владение сохранено',
  recovered_missing: 'Найдено ранее ненайденное имущество → физический карантин',
  surplus_to_quarantine: 'Подтверждённый излишек → физический карантин',
};
export default function UnitResolutionPanel({ record, data, request, onChanged }: Props) {
  const [view, setView] = useState<Row | null>(null),
    [opened, setOpened] = useState(false),
    [target, setTarget] = useState(''),
    [reason, setReason] = useState(''),
    [rootCode, setRootCode] = useState(''),
    [sourceCode, setSourceCode] = useState(''),
    [destinationCode, setDestinationCode] = useState(''),
    [physical, setPhysical] = useState(false),
    [box, setBox] = useState(''),
    [itemKey, setItemKey] = useState(''),
    [code, setCode] = useState(''),
    [serialCode, setSerialCode] = useState(''),
    [quantity, setQuantity] = useState('1'),
    [moveTarget, setMoveTarget] = useState('');
  const doc = record.document,
    canReview = data.permissions.includes('inventory.approve'),
    row = view?.resolution,
    plan = view?.plan,
    active =
      row?.status === 'collecting' &&
      row.operator_id === data.user.id &&
      view?.custodian_id === data.user.id &&
      !!row.lease;
  async function load() {
    const result = await request('unit-inventories/' + doc.id + '/resolution');
    setView(result);
    if (result.plan) setTarget(result.plan.target_location.id);
  }
  const op = useOperationCommand(data.user.id, 'unit-resolution-' + doc.id, request, async () => {
    await load();
    await onChanged();
  });
  useEffect(() => {
    if (opened) load().catch((e) => op.setError(e.message));
  }, [opened, doc.id, doc.version]);
  const blocked = op.busy || !!op.pending,
    manifest: Row[] = plan?.manifest || [],
    items = manifest.filter((x) => x.parcel_barcode === box),
    item = items.find((x) => x.key === itemKey),
    product = item && data.products.find((x: Row) => x.id === item.product_id),
    currentPlace = plan?.parcels.find((x: Row) => x.barcode === box),
    placeState = view?.places?.find((x: Row) => x.parcel_id === currentPlace?.id)?.status;
  async function run(action: string, values: Row = {}) {
    if (!action.endsWith('.scan')) setPhysical(false);
    try {
      const result = await op.run(action, {
        id: doc.id,
        version: doc.version,
        ...(row ? { resolution_version: row.version, resolution_lease: row.lease || '' } : {}),
        ...values,
      });
      return result;
    } catch {
      return undefined;
    }
  }
  const status: Row = {
    planned: 'План подготовлен',
    collecting: 'Физический разбор',
    submitted: 'Независимое проведение',
    posted: 'Проведено',
    abandoned: 'Подготовка отменена',
  };
  return (
    <section className="card work-form">
      <div className="work-section-title">
        <div>
          <h3>Разбор реальной недостачи или излишка</h3>
          <small>
            Два совпавших независимых раунда → повторные физические сканы → отдельный проверяющий →
            карантин и остановка заказов.
          </small>
        </div>
        <button
          className="button"
          onClick={() => {
            setOpened(true);
            load().catch((e) => op.setError(e.message));
          }}
        >
          Открыть разбор расхождений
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
          Подтвердить сохранённое действие разбора
        </button>
      )}
      {opened && view && (
        <>
          {(!row || row.status === 'abandoned') && (
            <>
              <aside className="work-attention">
                Разбор не списывает владение ненайденным товаром и не делает найденный товар
                доступным для продажи. В область должны входить все оставшиеся коробки каждого
                затронутого заказа; вложенность и присутствие коробок должны совпасть.
              </aside>
              {record.custodian_id === data.user.id && doc.status === 'review' && (
                <details>
                  <summary>Передать область на адрес упаковки</summary>
                  <div className="work-form">
                    <label>
                      Адрес упаковки
                      <select
                        aria-label="Адрес упаковки разбора"
                        value={moveTarget}
                        onChange={(e) => setMoveTarget(e.target.value)}
                      >
                        <option value="">Выберите адрес</option>
                        {data.locations
                          .filter(
                            (x: Row) =>
                              x.warehouse_id === doc.warehouse_id &&
                              x.kind === 'packing' &&
                              !x.blocked,
                          )
                          .map((x: Row) => (
                            <option key={x.id} value={x.id}>
                              {x.code}
                            </option>
                          ))}
                      </select>
                    </label>
                    <label>
                      Скан корневой тары
                      <input
                        aria-label="Скан тары для переноса разбора"
                        value={rootCode}
                        onChange={(e) => setRootCode(e.target.value)}
                      />
                    </label>
                    <label>
                      Скан адреса упаковки
                      <input
                        aria-label="Скан адреса упаковки разбора"
                        value={destinationCode}
                        onChange={(e) => setDestinationCode(e.target.value)}
                      />
                    </label>
                    <label>
                      Основание
                      <input value={reason} onChange={(e) => setReason(e.target.value)} />
                    </label>
                    <label className="work-checkbox">
                      <input
                        type="checkbox"
                        checked={physical}
                        onChange={(e) => setPhysical(e.target.checked)}
                      />
                      Вся тара и её фактическое содержимое физически доставлены
                    </label>
                    <button
                      className="button"
                      disabled={blocked || !physical}
                      onClick={() =>
                        run('unit_inventory.area.move', {
                          location_id: moveTarget,
                          location_barcode: destinationCode,
                          barcode: rootCode,
                          reason,
                          physical_confirmed: physical,
                        })
                      }
                    >
                      Зафиксировать перенос без движения остатков
                    </button>
                  </div>
                </details>
              )}
            </>
          )}
          {canReview &&
            (!row || ['planned', 'collecting', 'submitted', 'abandoned'].includes(row.status)) && (
              <form
                className="work-form policy-line"
                onSubmit={(e) => {
                  e.preventDefault();
                  run('unit_inventory.resolve.prepare', { location_id: target, reason });
                }}
              >
                <h4>
                  {row && row.status !== 'abandoned'
                    ? 'Новая версия плана'
                    : 'Подготовить план разбора'}
                </h4>
                <label>
                  Физический карантин
                  <select
                    aria-label="Физический карантин разбора"
                    required
                    disabled={!!row && row.status !== 'abandoned'}
                    value={target}
                    onChange={(e) => setTarget(e.target.value)}
                  >
                    <option value="">Выберите адрес возвратов / карантина</option>
                    {data.locations
                      .filter(
                        (x: Row) =>
                          x.warehouse_id === doc.warehouse_id && x.kind === 'returns' && !x.blocked,
                      )
                      .map((x: Row) => (
                        <option key={x.id} value={x.id}>
                          {x.code} · {x.zone}
                        </option>
                      ))}
                  </select>
                </label>
                <label>
                  Основание плана
                  <input
                    aria-label="Основание плана разбора"
                    required
                    minLength={3}
                    value={reason}
                    onChange={(e) => setReason(e.target.value)}
                  />
                </label>
                <button className="button primary" disabled={blocked || !target}>
                  {row && row.status !== 'abandoned'
                    ? 'Выпустить новую версию плана'
                    : 'Подготовить план по двум пересчётам'}
                </button>
                <small>
                  Новая версия сохраняет все физические сканы. Фактический состав и адрес после
                  начала разбора не меняются.
                </small>
              </form>
            )}
          {row && row.status !== 'abandoned' && (
            <>
              <div className="work-metrics">
                <span>
                  <b>{status[row.status]}</b>Версия плана {row.revision}
                </span>
                <span>
                  <b>{plan.target_location.code}</b>Физический карантин
                </span>
                <span>
                  <b>
                    {view.places.filter((x: Row) => x.status === 'done').length} /{' '}
                    {view.places.length}
                  </b>
                  Коробок разобрано
                </span>
              </div>
              <small className="work-hash">SHA-256 плана: {view.plan_sha256}</small>
              {plan.actions && (
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Проводка после независимого подтверждения</th>
                        <th>Товар</th>
                        <th>Количество</th>
                      </tr>
                    </thead>
                    <tbody>
                      {plan.actions.map((x: Row, i: number) => (
                        <tr key={i}>
                          <td>{labels[x.kind]}</td>
                          <td>
                            {plan.products[x.analytics.product_id]?.sku || x.analytics.product_id}
                            <small>
                              {x.analytics.lot || x.analytics.serial || 'Без партии / серии'}
                            </small>
                          </td>
                          <td>
                            {num(x.quantity)} {plan.products[x.analytics.product_id]?.unit}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {['planned', 'collecting'].includes(row.status) &&
                !active &&
                view.custodian_id === data.user.id && (
                  <form
                    className="work-form"
                    onSubmit={(e) => {
                      e.preventDefault();
                      run('unit_inventory.resolve.claim', {
                        barcode: rootCode,
                        physical_confirmed: physical,
                      });
                    }}
                  >
                    <label>
                      Скан принятой тары
                      <input
                        aria-label="Скан принятой тары разбора"
                        required
                        value={rootCode}
                        onChange={(e) => setRootCode(e.target.value)}
                      />
                    </label>
                    <label className="work-checkbox">
                      <input
                        type="checkbox"
                        required
                        checked={physical}
                        onChange={(e) => setPhysical(e.target.checked)}
                      />
                      Физическую область и фактический товар принял под ответственность
                    </label>
                    <button className="button primary" disabled={blocked || !physical}>
                      Начать физический разбор
                    </button>
                  </form>
                )}
              {row.status === 'planned' && canReview && (
                <button
                  className="button"
                  disabled={blocked || reason.length < 3}
                  onClick={() => run('unit_inventory.resolve.abandon', { reason })}
                >
                  Отменить ещё не начатую подготовку
                </button>
              )}
              {active && (
                <>
                  <label>
                    Текущая коробка
                    <select
                      aria-label="Коробка физического разбора"
                      value={box}
                      onChange={(e) => {
                        setBox(e.target.value);
                        setItemKey('');
                        setCode('');
                        setSourceCode('');
                      }}
                    >
                      <option value="">Выберите коробку</option>
                      {plan.parcels.map((x: Row) => (
                        <option key={x.id} value={x.barcode}>
                          {x.barcode} ·{' '}
                          {
                            (
                              {
                                pending: 'Не начата',
                                open: 'Разбирается',
                                done: 'Разобрана',
                              } as Row
                            )[view.places.find((p: Row) => p.parcel_id === x.id)?.status]
                          }
                        </option>
                      ))}
                    </select>
                  </label>
                  {box && placeState === 'pending' && (
                    <form
                      className="work-form"
                      onSubmit={(e) => {
                        e.preventDefault();
                        run('unit_inventory.resolve.begin', {
                          parcel_barcode: sourceCode,
                          physical_confirmed: physical,
                        });
                      }}
                    >
                      <label>
                        Скан коробки для начала
                        <input
                          aria-label="Скан коробки для разбора"
                          required
                          value={sourceCode}
                          onChange={(e) => setSourceCode(e.target.value)}
                        />
                      </label>
                      <label className="work-checkbox">
                        <input
                          type="checkbox"
                          checked={physical}
                          onChange={(e) => setPhysical(e.target.checked)}
                        />
                        Коробка физически принята для полного разбора
                      </label>
                      <button
                        className="button"
                        disabled={blocked || !physical || sourceCode !== box}
                      >
                        Принять коробку в разбор
                      </button>
                    </form>
                  )}
                  {box && placeState === 'open' && (
                    <>
                      <form
                        className="work-form policy-line"
                        onSubmit={async (e) => {
                          e.preventDefault();
                          if (!item) return;
                          const result = await run('unit_inventory.resolve.scan', {
                            parcel_barcode: box,
                            product_id: item.product_id,
                            quantity,
                            barcode: code,
                            serial_barcode: serialCode,
                            ...item.analytics,
                          });
                          if (result) {
                            setCode('');
                            setSerialCode('');
                          }
                        }}
                      >
                        <h4>Повторный физический скан товара</h4>
                        <label>
                          Фактически подтверждённая строка
                          <select
                            aria-label="Строка физического разбора"
                            required
                            value={itemKey}
                            onChange={(e) => {
                              setItemKey(e.target.value);
                              setQuantity('1');
                            }}
                          >
                            <option value="">Выберите по товару</option>
                            {items.map((x: Row) => (
                              <option key={x.key} value={x.key}>
                                {plan.products[x.product_id]?.sku} ·{' '}
                                {x.analytics.lot || x.analytics.serial || 'Без партии'} ·{' '}
                                {num(x.quantity)} {plan.products[x.product_id]?.unit}
                              </option>
                            ))}
                          </select>
                        </label>
                        {item && (
                          <>
                            <small>
                              {item.analytics.expiry
                                ? 'Срок: ' + item.analytics.expiry + ' · '
                                : ''}
                              {item.analytics.lpn ? 'LPN: ' + item.analytics.lpn + ' · ' : ''}
                              {item.analytics.quality === 'defective' ? 'Брак' : 'Годный'} →
                              карантин
                            </small>
                            <label>
                              Скан базового кода товара
                              <input
                                aria-label="Скан товара разбора"
                                required
                                disabled={blocked}
                                autoComplete="off"
                                value={code}
                                onChange={(e) => setCode(e.target.value)}
                              />
                            </label>
                            {['serial', 'marked'].includes(product?.tracking) && (
                              <label>
                                Отдельный скан полного кода экземпляра
                                <input
                                  aria-label="Полный код экземпляра разбора"
                                  required
                                  value={serialCode}
                                  onChange={(e) => setSerialCode(e.target.value)}
                                />
                              </label>
                            )}
                            <label>
                              Количество
                              <input
                                aria-label="Количество товара разбора"
                                type="number"
                                step="any"
                                min="0.000001"
                                required
                                value={quantity}
                                onChange={(e) => setQuantity(e.target.value)}
                              />
                            </label>
                            <button className="button primary" disabled={blocked || !code}>
                              Записать скан разбора
                            </button>
                          </>
                        )}
                      </form>
                      <form
                        className="work-form"
                        onSubmit={(e) => {
                          e.preventDefault();
                          run('unit_inventory.resolve.finish', {
                            parcel_barcode: box,
                            location_barcode: destinationCode,
                            empty_checked: physical,
                          });
                        }}
                      >
                        <label>
                          Скан адреса физического карантина
                          <input
                            aria-label="Скан карантина разобранной коробки"
                            required
                            value={destinationCode}
                            onChange={(e) => setDestinationCode(e.target.value)}
                          />
                        </label>
                        <label className="work-checkbox">
                          <input
                            type="checkbox"
                            required
                            checked={physical}
                            onChange={(e) => setPhysical(e.target.checked)}
                          />
                          Весь фактический товар передан в карантин, коробка полностью пуста
                        </label>
                        <button className="button" disabled={blocked || !physical}>
                          Завершить разбор этой коробки
                        </button>
                      </form>
                    </>
                  )}
                  {box && placeState === 'done' && (
                    <button
                      className="button"
                      disabled={blocked}
                      onClick={() => {
                        const why = prompt(
                          'Основание повторной проверки физического разбора коробки',
                        );
                        if (why && confirm('Коробка и переданные товары физически проверены?'))
                          run('unit_inventory.resolve.reopen', {
                            parcel_barcode: box,
                            reason: why,
                            physical_confirmed: true,
                          });
                      }}
                    >
                      Открыть коробку для исправления
                    </button>
                  )}
                  <MediaGallery
                    entityType="unit_resolution"
                    entityId={row.id}
                    data={data}
                    request={request}
                  />
                  <label className="work-checkbox">
                    <input
                      type="checkbox"
                      checked={physical}
                      onChange={(e) => setPhysical(e.target.checked)}
                    />
                    Все коробки разобраны, товары и документы сохранены
                  </label>
                  <button
                    className="button primary"
                    disabled={
                      blocked || !physical || view.places.some((x: Row) => x.status !== 'done')
                    }
                    onClick={() =>
                      run('unit_inventory.resolve.submit', { physical_confirmed: physical })
                    }
                  >
                    Сдать фактический разбор на независимое проведение
                  </button>
                </>
              )}
              <details>
                <summary>История повторных сканов · {view.scans.length}</summary>
                {view.scans.map((x: Row) => (
                  <div className="work-device" key={x.id}>
                    <b>
                      {plan.products[x.product_id]?.sku} · {num(x.quantity)}
                    </b>
                    <small>
                      {x.parcel_barcode} ·{' '}
                      {x.void_id ? 'Исправлен; исходный скан сохранён' : 'Учтён'}
                    </small>
                    {active && !x.void_id && (
                      <button
                        className="button"
                        disabled={blocked}
                        onClick={() => {
                          const why = prompt('Основание исправления скана разбора');
                          if (why && confirm('Физически проверили исправление?'))
                            run('unit_inventory.resolve.void', {
                              scan_id: x.id,
                              reason: why,
                              physical_confirmed: true,
                            });
                        }}
                      >
                        Исправить скан разбора
                      </button>
                    )}
                  </div>
                ))}
              </details>
              {row.status === 'submitted' && canReview && (
                <section className="work-form policy-line">
                  <h4>Независимое проведение</h4>
                  <p>
                    Подтвердите фактическую передачу в карантин и каждую строку плана. Ненайденное
                    имущество сохранится в виртуальном карантине. Старые ярлыки аннулируются,
                    оставшиеся резервы снимаются, заказы останавливаются. Уже переданные коробки
                    сохраняются.
                  </p>
                  <MediaGallery
                    entityType="unit_resolution"
                    entityId={row.id}
                    data={data}
                    request={request}
                    readOnly
                  />
                  <label>
                    Основание независимого проведения
                    <input
                      aria-label="Основание проведения разбора"
                      value={reason}
                      onChange={(e) => setReason(e.target.value)}
                    />
                  </label>
                  <label className="work-checkbox">
                    <input
                      type="checkbox"
                      checked={physical}
                      onChange={(e) => setPhysical(e.target.checked)}
                    />
                    Независимо проверены физическая сохранность, план и происхождение остатков
                  </label>
                  <button
                    className="button primary"
                    disabled={blocked || !view.can_post || !physical || reason.length < 3}
                    onClick={() =>
                      run('unit_inventory.resolve.post', { reason, physical_confirmed: physical })
                    }
                  >
                    Провести разбор и сохранить акт
                  </button>
                  {!view.can_post && (
                    <small>
                      Проведение выполняет другой проверяющий: не счётчик, не исполнитель и не автор
                      любой версии плана.
                    </small>
                  )}
                  <button
                    className="button"
                    disabled={blocked || reason.length < 3}
                    onClick={() => run('unit_inventory.resolve.return', { reason })}
                  >
                    Вернуть на физическую доработку
                  </button>
                </section>
              )}
              {row.status === 'posted' && (
                <section className="work-form">
                  <h4>Разбор проведён</h4>
                  <p>
                    Фактический товар находится в карантине; ненайденное владение сохранено
                    отдельно. Для продолжения: контроль качества реального товара → карточка
                    исходного заказа → «Восстановить оставшуюся комплектацию». При отсутствии
                    доступного остатка заказ останется в ожидании.
                  </p>
                  <small>
                    Утвердил: {view.act?.snapshot.approved_by} ·{' '}
                    {date(view.act?.snapshot.approved_at)}
                  </small>
                  <small className="work-hash">SHA-256 акта: {view.act?.sha256}</small>
                  <MediaGallery
                    entityType="unit_resolution"
                    entityId={row.id}
                    data={data}
                    request={request}
                    readOnly
                  />
                  <a
                    className="button"
                    href={'/api/unit-inventories/' + doc.id + '/act/print'}
                    target="_blank"
                    rel="noreferrer"
                  >
                    Печатать акт разбора
                  </a>
                  <a className="button" href="/#orders">
                    Перейти к исходным заказам
                  </a>
                </section>
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}
