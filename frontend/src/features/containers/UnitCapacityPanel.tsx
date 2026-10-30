import { useEffect, useState } from 'react';
import { Row, num } from '../../shared/lib/model';
import { useOperationCommand } from '../../shared/hooks/useOperationCommand';
type Props = {
  unit: Row;
  capacity: Row;
  parcels: Row[];
  data: Row;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => void | Promise<void>;
};
export default function UnitCapacityPanel({
  unit,
  capacity,
  parcels,
  data,
  request,
  onChanged,
}: Props) {
  const load = capacity.loads[unit.id],
    limits = load.limits,
    [editing, setEditing] = useState(false),
    [draft, setDraft] = useState<Row>({}),
    [barcode, setBarcode] = useState(''),
    [reason, setReason] = useState(''),
    [physical, setPhysical] = useState(false),
    [measure, setMeasure] = useState<Row | null>(null),
    [dims, setDims] = useState(['', '', '']);
  const op = useOperationCommand(data.user.id, 'unit-capacity', request, onChanged),
    blocked = op.busy || !!op.pending;
  useEffect(() => {
    setDraft({
      ...limits,
      outer_mm: limits.outer_mm || ['', '', ''],
      inner_mm: limits.inner_mm || ['', '', ''],
    });
  }, [unit.id, unit.version]);
  function start() {
    setEditing(!editing);
    setBarcode('');
    setReason('');
    setPhysical(false);
  }
  return (
    <section className="card work-form">
      <h3>Вместимость и фактическая загрузка</h3>
      <div className="work-metrics">
        <span>
          <b>{load.gross_g === null ? 'Неизвестна' : num(load.gross_g) + ' г'}</b>Масса с вложенной
          тарой
        </span>
        <span>
          <b>
            {load.parcel_count}
            {limits.max_parcels !== null ? ' / ' + limits.max_parcels : ''}
          </b>
          Коробок во всей иерархии
        </span>
        <span>
          <b>
            {load.direct_children}
            {limits.max_children !== null ? ' / ' + limits.max_children : ''}
          </b>
          Непосредственных вложений
        </span>
      </div>
      {load.unknown_mass.length > 0 && (
        <small>
          Нужна масса пустой тары: {load.unknown_mass.join(', ')}. Неизвестная масса не считается
          нулём.
        </small>
      )}
      <p>
        Брутто: {limits.max_gross_g === null ? 'лимит не задан' : num(limits.max_gross_g) + ' г'} ·
        Внутренние размеры: {limits.inner_mm?.join(' × ') || 'не заданы'} · Наружные:{' '}
        {limits.outer_mm?.join(' × ') || 'не заданы'}
      </p>
      {capacity.issues.map((x: Row, i: number) => (
        <div className="work-attention" key={i}>
          <b>{x.barcode}</b> · {x.message}
        </div>
      ))}
      {op.error && <div className="error">{op.error}</div>}
      {op.message && <div className="work-success">{op.message}</div>}
      {op.pending && !op.busy && (
        <button className="button" onClick={() => op.retry().catch(() => {})}>
          Подтвердить сохранённую операцию
        </button>
      )}
      {data.permissions.includes('container.manage') && (
        <button className="button" onClick={start}>
          {editing ? 'Закрыть параметры' : 'Измерить / настроить ограничения тары'}
        </button>
      )}
      {editing && (
        <form
          className="work-form"
          onSubmit={async (e) => {
            e.preventDefault();
            try {
              const capacity = {
                ...draft,
                outer_mm: draft.outer_mm.every((x: any) => x === '') ? null : draft.outer_mm,
                inner_mm: draft.inner_mm.every((x: any) => x === '') ? null : draft.inner_mm,
              };
              const result = await op.run('container.capacity.save', {
                id: unit.id,
                version: unit.version,
                barcode,
                capacity,
                reason,
                physical_confirmed: physical,
              });
              if (result) setEditing(false);
            } catch {}
          }}
        >
          <div className="work-field-row">
            {[
              ['tare_g', 'Масса пустой тары, г'],
              ['max_gross_g', 'Предельный брутто, г'],
              ['max_parcels', 'Лимит коробок во всей иерархии'],
              ['max_children', 'Лимит непосредственно вложенной тары'],
            ].map(([key, label]) => (
              <label key={key}>
                {label}
                <input
                  type="number"
                  min={0}
                  step={key.startsWith('max_') && key !== 'max_gross_g' ? 1 : 'any'}
                  value={draft[key] ?? ''}
                  onChange={(e) => setDraft({ ...draft, [key]: e.target.value })}
                />
              </label>
            ))}
          </div>
          {[
            ['outer_mm', 'Наружные размеры'],
            ['inner_mm', 'Внутренние размеры'],
          ].map(([key, label]) => (
            <fieldset key={key}>
              <legend>{label} · мм</legend>
              <div className="work-field-row">
                {['Длина', 'Ширина', 'Высота'].map((name, i) => (
                  <label key={name}>
                    {name}
                    <input
                      aria-label={label + ' ' + name}
                      type="number"
                      min={1}
                      step={1}
                      value={draft[key]?.[i] || ''}
                      onChange={(e) =>
                        setDraft({
                          ...draft,
                          [key]: draft[key].map((x: any, n: number) =>
                            n === i ? e.target.value : x,
                          ),
                        })
                      }
                    />
                  </label>
                ))}
              </div>
            </fieldset>
          ))}
          <label>
            Скан кода тары
            <input
              aria-label="Код тары при измерении"
              required
              value={barcode}
              onChange={(e) => setBarcode(e.target.value)}
            />
          </label>
          <label>
            Основание / способ измерения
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
              checked={physical}
              onChange={(e) => setPhysical(e.target.checked)}
            />
            Параметры фактически проверены
          </label>
          <button className="button primary" disabled={blocked || !physical}>
            Сохранить новую версию параметров
          </button>
          <small>
            Пустое поле означает отсутствие измерения или лимита. Выявленное превышение сохраняется
            как факт и блокирует дальнейшее заполнение и передачу.
          </small>
        </form>
      )}
      {data.permissions.includes('pack.write') &&
        parcels.some((x) => ['printed', 'verified'].includes(x.status)) && (
          <details>
            <summary>Измерить наружные размеры закрытой коробки</summary>
            <form
              className="work-form"
              onSubmit={async (e) => {
                e.preventDefault();
                if (!measure) return;
                try {
                  const result = await op.run('container.parcel.measure', {
                    parcel_id: measure.parcel_id,
                    barcode,
                    outer_mm: dims,
                    reason,
                    physical_confirmed: physical,
                  });
                  if (result) {
                    setMeasure(null);
                    setBarcode('');
                    setPhysical(false);
                  }
                } catch {}
              }}
            >
              <label>
                Коробка
                <select
                  aria-label="Измеряемая коробка"
                  required
                  value={measure?.parcel_id || ''}
                  onChange={(e) => {
                    setMeasure(parcels.find((x) => x.parcel_id === e.target.value) || null);
                    setBarcode('');
                    setPhysical(false);
                  }}
                >
                  <option value="">Выберите коробку</option>
                  {parcels
                    .filter((x) => ['printed', 'verified'].includes(x.status))
                    .map((x) => (
                      <option key={x.parcel_id} value={x.parcel_id}>
                        {x.barcode}
                      </option>
                    ))}
                </select>
              </label>
              <div className="work-field-row">
                {['Длина', 'Ширина', 'Высота'].map((name, i) => (
                  <label key={name}>
                    {name}, мм
                    <input
                      aria-label={'Наружный размер коробки ' + name}
                      type="number"
                      required
                      min={1}
                      step={1}
                      value={dims[i]}
                      onChange={(e) => setDims(dims.map((x, n) => (n === i ? e.target.value : x)))}
                    />
                  </label>
                ))}
              </div>
              <label>
                Скан кода коробки
                <input
                  aria-label="Код коробки при измерении"
                  required
                  value={barcode}
                  onChange={(e) => setBarcode(e.target.value)}
                />
              </label>
              <label>
                Основание измерения
                <input
                  minLength={3}
                  required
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
                Наружные размеры фактически измерены
              </label>
              <button className="button primary" disabled={blocked || !physical || !measure}>
                Записать габариты коробки
              </button>
              <small>
                Эта операция не меняет массу или ярлык. Для изменения состава и массы используйте
                переупаковку.
              </small>
            </form>
          </details>
        )}
      <small>
        Масса вводится вручную. Проверка объёма и размеров — необходимые ограничения; фактическая
        укладка подтверждается отдельно.
      </small>
    </section>
  );
}
