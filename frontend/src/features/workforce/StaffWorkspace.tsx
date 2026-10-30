import { useEffect, useState, FormEvent } from 'react';
import { Clock3, MonitorSmartphone, Plus, RefreshCw, ShieldCheck, Users } from 'lucide-react';
import { Row, date } from '../../shared/lib/model';
import { useOperationCommand } from '../../shared/hooks/useOperationCommand';
import '../../styles/workspaces.css';
import StaffPerformance from './StaffPerformance';
type Props = {
  data: Row;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => void | Promise<void>;
};
const hours = (seconds: number) => Math.round(seconds / 60) + ' мин';
function iso(value: string) {
  return new Date(value).toISOString();
}
function localTime(offset = 0) {
  const d = new Date(Date.now() + offset);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}
export default function StaffWorkspace({ data, request, onChanged }: Props) {
  const [view, setView] = useState<Row | null>(null),
    [tab, setTab] = useState('people'),
    [selected, setSelected] = useState<Row | null>(null),
    [form, setForm] = useState<Row>({}),
    [pair, setPair] = useState<Row | null>(null),
    [find, setFind] = useState('');
  async function load() {
    const result = await request('staff');
    setView(result);
    return result;
  }
  const op = useOperationCommand(data.user.id, 'staff', request, async () => {
    await load();
    await onChanged();
  });
  useEffect(() => {
    load().catch((e) => op.setError(e.message));
  }, [data.user.id, data.device.server_time]);
  const deps: Row[] = view?.work.department_options || [],
    people: Row[] = view?.people || [],
    stations: Row[] = view?.stations || [],
    warehouses: Row[] = data.warehouses;
  const department = (id: string) => deps.find((x) => x.id === id)?.name || id,
    wh = (id: string) => warehouses.find((x) => x.id === id)?.name || '—';
  function edit(person: Row) {
    setSelected({ type: 'person', ...person });
    setForm({
      ...person.profile,
      qualifications: Object.entries(person.profile.qualifications).map(([code, until]) => ({
        code,
        until,
      })),
      reason: '',
    });
  }
  function newShift() {
    setSelected({ type: 'shift' });
    setForm({
      warehouse_id: warehouses[0]?.id,
      department:
        deps.find((x) => !['administration', 'customer', 'audit'].includes(x.id))?.id || 'inbound',
      name: 'Рабочая смена',
      start_at: localTime(),
      end_at: localTime(8 * 3600000),
      members: [],
    });
  }
  function newStation() {
    setSelected({ type: 'station' });
    setForm({
      code: '',
      name: '',
      location_id: data.locations.find((x: Row) => x.kind !== 'virtual')?.id || '',
      departments: ['inbound'],
      qualifications: '',
      active: true,
      reason: '',
    });
  }
  function toggle(key: string, value: string) {
    setForm({
      ...form,
      [key]: (form[key] || []).includes(value)
        ? form[key].filter((x: string) => x !== value)
        : [...(form[key] || []), value],
    });
  }
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!selected) return;
    let action = '',
      payload: Row = {};
    if (selected.type === 'person') {
      action = 'staff.profile.save';
      payload = {
        user_id: selected.id,
        ...form,
        qualifications: Object.fromEntries(
          form.qualifications
            .filter((x: Row) => x.code.trim())
            .map((x: Row) => [x.code.trim(), x.until]),
        ),
        version: selected.profile.version,
      };
    }
    if (selected.type === 'shift') {
      action = 'staff.shift.plan';
      payload = { ...form, start_at: iso(form.start_at), end_at: iso(form.end_at) };
    }
    if (selected.type === 'station') {
      action = 'work.station.save';
      payload = {
        ...form,
        qualifications: form.qualifications
          .split(',')
          .map((x: string) => x.trim())
          .filter(Boolean),
      };
    }
    if (selected.type === 'extend') {
      action = 'staff.shift.extend';
      payload = {
        id: selected.id,
        version: selected.version,
        reason: form.reason,
        end_at: iso(form.end_at),
      };
    }
    if (selected.type === 'cancel') {
      action = 'staff.shift.cancel';
      payload = { id: selected.id, version: selected.version, reason: form.reason };
    }
    if (selected.type === 'revoke') {
      action = 'work.device.revoke';
      payload = { id: selected.id, reason: form.reason };
    }
    try {
      const result = await op.run(action, payload);
      if (result) setSelected(null);
    } catch {}
  }
  async function pairing(station: Row) {
    try {
      const result = await op.run('work.station.pairing', { id: station.id });
      if (result?.code) setPair(result);
    } catch {}
  }
  const zones: Row[] = [
    ...new Map<string, Row>(
      data.locations.map((x: Row) => [
        x.warehouse_id + '|' + x.zone,
        { warehouse_id: x.warehouse_id, zone: x.zone },
      ]),
    ).values(),
  ];
  return (
    <div className="staff-workspace">
      <div className="work-welcome">
        <div>
          <span className="work-kicker">ЛЮДИ · ДОПУСКИ · ФАКТИЧЕСКАЯ РАБОТА</span>
          <h2>Команда и рабочие места</h2>
          <p>
            Профиль ограничивает возможности роли. Смена и пост проверяются при каждой физической
            операции.
          </p>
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
      {op.message && (
        <div className="work-success" role="status">
          {op.message}
        </div>
      )}
      {op.pending && !op.busy && (
        <div className="work-attention">
          Сохранённая операция ожидает подтверждения.
          <button className="button" onClick={() => op.retry().catch(() => {})}>
            Подтвердить результат
          </button>
        </div>
      )}
      <div className="work-tabs">
        {[
          ['people', 'Сотрудники', Users],
          ['shifts', 'Смены и время', Clock3],
          ['stations', 'Посты и устройства', MonitorSmartphone],
          ['performance', 'Показатели и нормативы', Clock3],
        ].map(([id, label, Icon]: any) => (
          <button key={id} className={tab === id ? 'active' : ''} onClick={() => setTab(id)}>
            <Icon size={17} />
            {label}
          </button>
        ))}
      </div>
      {tab === 'people' && (
        <>
          <input
            className="work-search"
            aria-label="Поиск сотрудника"
            placeholder="Имя или роль сотрудника"
            value={find}
            onChange={(e) => setFind(e.target.value)}
          />
          <div className="work-job-grid">
            {people
              .filter((x) =>
                (x.name + ' ' + data.roles[x.role]).toLowerCase().includes(find.toLowerCase()),
              )
              .map((person) => (
                <article className="work-job" key={person.id}>
                  <div className="work-job-top">
                    <span className={'work-status ' + (person.active ? 'green' : 'amber')}>
                      {person.active ? 'Активен' : 'Доступ отключён'}
                    </span>
                    <ShieldCheck size={19} />
                  </div>
                  <h4>{person.name}</h4>
                  <p>{data.roles[person.role]}</p>
                  <div className="work-pills">
                    {person.profile.departments.map((id: string) => (
                      <span key={id}>{department(id)}</span>
                    ))}
                  </div>
                  <small>
                    {person.profile.zones.length
                      ? person.profile.zones
                          .map((x: Row) => wh(x.warehouse_id) + ' / ' + x.zone)
                          .join(', ')
                      : 'Все зоны в разрешённых складах'}
                  </small>
                  <small>
                    {person.profile.require_shift
                      ? 'Только в назначенную смену'
                      : 'Без обязательной смены'}{' '}
                    ·{' '}
                    {person.profile.require_device ? 'Нужен разрешённый пост' : 'Пост необязателен'}
                  </small>
                  <div className="work-metrics">
                    <span>
                      <b>{hours(person.metrics.seconds.working)}</b>Работа
                    </span>
                    <span>
                      <b>{person.metrics.confirmed_scans}</b>Сканирования
                    </span>
                    <span>
                      <b>{person.metrics.scans_per_working_hour ?? '—'}</b>Сканов / час
                    </span>
                  </div>
                  {view?.can_manage && (
                    <button className="button" onClick={() => edit(person)}>
                      Настроить рабочий профиль
                    </button>
                  )}
                </article>
              ))}
          </div>
        </>
      )}
      {tab === 'shifts' && (
        <>
          <div className="work-section-title">
            <p>
              План смен на ближайшие 32 дня; показатели за последние 7 дней. Время считается по
              отмеченным интервалам; ожидание и перерывы не входят в работу.
            </p>
            {view?.can_plan && (
              <button className="button primary" onClick={newShift}>
                <Plus size={17} />
                Назначить смену
              </button>
            )}
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Смена</th>
                  <th>Период</th>
                  <th>Сотрудники</th>
                  <th>Статус</th>
                  <th>Действия</th>
                </tr>
              </thead>
              <tbody>
                {view?.shifts.map((row: Row) => (
                  <tr key={row.id}>
                    <td>
                      <b>{row.name}</b>
                      <small>
                        {wh(row.warehouse_id)} · {department(row.department)}
                      </small>
                    </td>
                    <td>
                      {date(row.start_at)}
                      <small>до {date(row.end_at)}</small>
                    </td>
                    <td>
                      {row.members
                        .map(
                          (id: string) =>
                            people.find((x) => x.id === id)?.name || 'Сотрудник вне области',
                        )
                        .join(', ')}
                    </td>
                    <td>{row.status === 'planned' ? 'Назначена' : 'Отменена'}</td>
                    <td>
                      {view.can_plan && row.status === 'planned' && (
                        <div className="action-row">
                          <button
                            className="button"
                            onClick={() => {
                              setSelected({ type: 'extend', ...row });
                              setForm({ reason: '', end_at: localTime(9 * 3600000) });
                            }}
                          >
                            Продлить
                          </button>
                          <button
                            className="button"
                            onClick={() => {
                              setSelected({ type: 'cancel', ...row });
                              setForm({ reason: '' });
                            }}
                          >
                            Отменить
                          </button>
                        </div>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="work-job-grid">
            {people.map((person) => (
              <article className="work-job" key={person.id}>
                <h4>{person.name}</h4>
                <div className="work-metrics">
                  {[
                    ['working', 'Работа'],
                    ['pause', 'Перерыв'],
                    ['waiting', 'Ожидание'],
                  ].map(([key, label]) => (
                    <span key={key}>
                      <b>{hours(person.metrics.seconds[key])}</b>
                      {label}
                    </span>
                  ))}
                </div>
                <small>{person.metrics.time_basis}</small>
              </article>
            ))}
          </div>
        </>
      )}
      {tab === 'stations' && (
        <>
          <div className="work-section-title">
            <p>
              Подключается конкретный браузер. Код одноразовый, действует 15 минут. Аппаратная
              аттестация ТСД не применяется.
            </p>
            {data.permissions.includes('workstation.manage') && (
              <button className="button primary" onClick={newStation}>
                <Plus size={17} />
                Добавить рабочее место
              </button>
            )}
          </div>
          {pair && (
            <div className="work-attention">
              <b>
                Код подключения: <code>{pair.code}</code>
              </b>
              <p>
                {pair.station_name} · до {date(pair.expires)}. Введите его в «Моя работа →
                Подключение рабочего места» на нужном устройстве.
              </p>
              <button className="button" onClick={() => setPair(null)}>
                Скрыть код
              </button>
            </div>
          )}
          <div className="work-job-grid">
            {stations.map((station) => (
              <article className="work-job" key={station.id}>
                <span className={'work-status ' + (station.active ? 'green' : 'amber')}>
                  {station.active ? 'Работает' : 'Отключено'}
                </span>
                <h4>{station.name}</h4>
                <p>
                  {station.code} · {wh(station.warehouse_id)}
                </p>
                <small>{data.locations.find((x: Row) => x.id === station.location_id)?.code}</small>
                <div className="work-pills">
                  {station.departments.map((id: string) => (
                    <span key={id}>{department(id)}</span>
                  ))}
                </div>
                <small>Допуски: {station.qualifications.join(', ') || 'не требуются'}</small>
                {data.permissions.includes('workstation.manage') && (
                  <div className="action-row">
                    <button
                      className="button"
                      disabled={!station.active || op.busy}
                      onClick={() => pairing(station)}
                    >
                      Код подключения
                    </button>
                    <button
                      className="button"
                      onClick={() => {
                        setSelected({ type: 'station', ...station });
                        setForm({
                          ...station,
                          qualifications: station.qualifications.join(', '),
                          reason: '',
                        });
                      }}
                    >
                      Изменить
                    </button>
                  </div>
                )}
                {(view?.devices || [])
                  .filter((device: Row) => device.station_id === station.id)
                  .map((device: Row) => (
                    <div className="work-device" key={device.id}>
                      <small>
                        {device.revoked ? 'Отозван' : 'Подключён'} · {date(device.created)} · до{' '}
                        {date(device.expires)}
                      </small>
                      {!device.revoked && (
                        <button
                          className="button"
                          onClick={() => {
                            setSelected({ type: 'revoke', ...device });
                            setForm({ reason: '' });
                          }}
                        >
                          Отозвать браузер
                        </button>
                      )}
                    </div>
                  ))}
              </article>
            ))}
          </div>
        </>
      )}
      {tab === 'performance' && (
        <StaffPerformance
          data={data}
          request={request}
          people={people}
          shifts={view?.shifts || []}
        />
      )}
      {selected && (
        <div
          className="modal-overlay"
          onMouseDown={(e) => e.target === e.currentTarget && setSelected(null)}
        >
          <form className="modal work-editor" onSubmit={submit}>
            <div className="modal-head">
              <h2>
                {selected.type === 'person'
                  ? selected.name
                  : selected.type === 'shift'
                    ? 'Назначение смены'
                    : selected.type === 'station'
                      ? 'Рабочее место'
                      : selected.type === 'extend'
                        ? 'Продление смены'
                        : selected.type === 'cancel'
                          ? 'Отмена смены'
                          : 'Отзыв устройства'}
              </h2>
              <button type="button" className="button" onClick={() => setSelected(null)}>
                Закрыть
              </button>
            </div>
            {selected.type === 'person' && (
              <>
                <p>
                  Отделы ограничивают действующие права роли и шаблонов. Сами по себе они не выдают
                  новых разрешений.
                </p>
                <fieldset>
                  <legend>Доступные отделы</legend>
                  <div className="work-check-grid">
                    {deps
                      .filter((x) => x.id !== 'customer')
                      .map((dep) => (
                        <label key={dep.id}>
                          <input
                            type="checkbox"
                            checked={form.departments.includes(dep.id)}
                            onChange={() => toggle('departments', dep.id)}
                          />
                          {dep.name}
                        </label>
                      ))}
                  </div>
                </fieldset>
                <fieldset>
                  <legend>Разрешённые зоны · если ничего не выбрано, все зоны своей области</legend>
                  {zones
                    .filter(
                      (x) =>
                        !selected.warehouses.length || selected.warehouses.includes(x.warehouse_id),
                    )
                    .map((zone) => (
                      <label className="work-checkbox" key={zone.warehouse_id + zone.zone}>
                        <input
                          type="checkbox"
                          checked={form.zones.some(
                            (x: Row) =>
                              x.warehouse_id === zone.warehouse_id && x.zone === zone.zone,
                          )}
                          onChange={(e) =>
                            setForm({
                              ...form,
                              zones: e.target.checked
                                ? [...form.zones, zone]
                                : form.zones.filter(
                                    (x: Row) =>
                                      x.warehouse_id !== zone.warehouse_id || x.zone !== zone.zone,
                                  ),
                            })
                          }
                        />
                        {wh(zone.warehouse_id)} / {zone.zone}
                      </label>
                    ))}
                </fieldset>
                <label className="work-checkbox">
                  <input
                    type="checkbox"
                    checked={form.require_shift}
                    onChange={(e) => setForm({ ...form, require_shift: e.target.checked })}
                  />
                  Физические операции только в назначенную смену
                </label>
                <label className="work-checkbox">
                  <input
                    type="checkbox"
                    checked={form.require_device}
                    onChange={(e) => setForm({ ...form, require_device: e.target.checked })}
                  />
                  Требовать разрешённый браузер рабочего места
                </label>
                <fieldset>
                  <legend>Допуски и срок действия</legend>
                  {form.qualifications.map((q: Row, i: number) => (
                    <div className="work-field-row" key={i}>
                      <input
                        aria-label={'Код допуска ' + (i + 1)}
                        placeholder="Код, например cold_zone"
                        pattern="[a-zA-Z0-9_-]{2,80}"
                        value={q.code}
                        onChange={(e) =>
                          setForm({
                            ...form,
                            qualifications: form.qualifications.map((x: Row, n: number) =>
                              n === i ? { ...x, code: e.target.value } : x,
                            ),
                          })
                        }
                      />
                      <input
                        aria-label={'Срок допуска ' + (i + 1)}
                        type="date"
                        value={q.until}
                        onChange={(e) =>
                          setForm({
                            ...form,
                            qualifications: form.qualifications.map((x: Row, n: number) =>
                              n === i ? { ...x, until: e.target.value } : x,
                            ),
                          })
                        }
                      />
                      <button
                        type="button"
                        className="button"
                        onClick={() =>
                          setForm({
                            ...form,
                            qualifications: form.qualifications.filter(
                              (_: Row, n: number) => n !== i,
                            ),
                          })
                        }
                      >
                        Убрать
                      </button>
                    </div>
                  ))}
                  <small>
                    Пустая дата означает бессрочный допуск. Код совпадает с требованиями поста или
                    профиля контроля.
                  </small>
                  <button
                    className="button"
                    type="button"
                    onClick={() =>
                      setForm({
                        ...form,
                        qualifications: [...form.qualifications, { code: '', until: '' }],
                      })
                    }
                  >
                    Добавить допуск
                  </button>
                </fieldset>
              </>
            )}
            {selected.type === 'shift' && (
              <>
                <label>
                  Название
                  <input
                    value={form.name}
                    required
                    minLength={2}
                    onChange={(e) => setForm({ ...form, name: e.target.value })}
                  />
                </label>
                <label>
                  Склад
                  <select
                    value={form.warehouse_id}
                    onChange={(e) =>
                      setForm({ ...form, warehouse_id: e.target.value, members: [] })
                    }
                  >
                    {warehouses.map((x) => (
                      <option key={x.id} value={x.id}>
                        {x.name}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Отдел
                  <select
                    value={form.department}
                    onChange={(e) => setForm({ ...form, department: e.target.value, members: [] })}
                  >
                    {deps
                      .filter((x) => !['administration', 'audit', 'customer'].includes(x.id))
                      .map((x) => (
                        <option key={x.id} value={x.id}>
                          {x.name}
                        </option>
                      ))}
                  </select>
                </label>
                <div className="work-field-row">
                  <label>
                    Начало
                    <input
                      type="datetime-local"
                      required
                      value={form.start_at}
                      onChange={(e) => setForm({ ...form, start_at: e.target.value })}
                    />
                  </label>
                  <label>
                    Окончание
                    <input
                      type="datetime-local"
                      required
                      value={form.end_at}
                      onChange={(e) => setForm({ ...form, end_at: e.target.value })}
                    />
                  </label>
                </div>
                <fieldset>
                  <legend>Сотрудники этого отдела</legend>
                  {people
                    .filter(
                      (x) =>
                        x.active &&
                        x.profile.departments.includes(form.department) &&
                        (!x.warehouses.length || x.warehouses.includes(form.warehouse_id)),
                    )
                    .map((x) => (
                      <label className="work-checkbox" key={x.id}>
                        <input
                          type="checkbox"
                          checked={form.members.includes(x.id)}
                          onChange={() => toggle('members', x.id)}
                        />
                        {x.name}
                      </label>
                    ))}
                </fieldset>
              </>
            )}
            {selected.type === 'station' && (
              <>
                <label>
                  Код поста
                  <input
                    value={form.code}
                    required
                    minLength={2}
                    onChange={(e) => setForm({ ...form, code: e.target.value })}
                  />
                </label>
                <label>
                  Название
                  <input
                    value={form.name}
                    required
                    minLength={2}
                    onChange={(e) => setForm({ ...form, name: e.target.value })}
                  />
                </label>
                <label>
                  Физический адрес
                  <select
                    value={form.location_id}
                    onChange={(e) => setForm({ ...form, location_id: e.target.value })}
                  >
                    {data.locations
                      .filter((x: Row) => x.kind !== 'virtual')
                      .map((x: Row) => (
                        <option key={x.id} value={x.id}>
                          {wh(x.warehouse_id)} / {x.code}
                        </option>
                      ))}
                  </select>
                </label>
                <fieldset>
                  <legend>Отделы поста</legend>
                  {deps
                    .filter((x) => !['administration', 'audit', 'customer'].includes(x.id))
                    .map((x) => (
                      <label className="work-checkbox" key={x.id}>
                        <input
                          type="checkbox"
                          checked={form.departments.includes(x.id)}
                          onChange={() => toggle('departments', x.id)}
                        />
                        {x.name}
                      </label>
                    ))}
                </fieldset>
                <label>
                  Обязательные допуски через запятую
                  <input
                    placeholder="cold_zone, forklift"
                    value={form.qualifications}
                    onChange={(e) => setForm({ ...form, qualifications: e.target.value })}
                  />
                </label>
                <label className="work-checkbox">
                  <input
                    type="checkbox"
                    checked={form.active}
                    onChange={(e) => setForm({ ...form, active: e.target.checked })}
                  />
                  Пост активен
                </label>
                {selected.id && (
                  <label className="work-checkbox">
                    <input
                      type="checkbox"
                      required
                      checked={form.physical_confirmed || false}
                      onChange={(e) => setForm({ ...form, physical_confirmed: e.target.checked })}
                    />
                    Изменение поста физически проверено
                  </label>
                )}
              </>
            )}
            {selected.type === 'extend' && (
              <label>
                Новое окончание
                <input
                  type="datetime-local"
                  required
                  value={form.end_at}
                  onChange={(e) => setForm({ ...form, end_at: e.target.value })}
                />
              </label>
            )}
            {selected.type !== 'shift' && (
              <label>
                Основание
                <input
                  required
                  minLength={3}
                  maxLength={2000}
                  value={form.reason}
                  onChange={(e) => setForm({ ...form, reason: e.target.value })}
                />
              </label>
            )}
            <button className="button primary" disabled={op.busy || !!op.pending}>
              {op.busy ? 'Сохраняем…' : 'Сохранить'}
            </button>
            <small>
              Версия записи проверяется на сервере. Одновременные изменения не перезаписываются.
            </small>
          </form>
        </div>
      )}
    </div>
  );
}
