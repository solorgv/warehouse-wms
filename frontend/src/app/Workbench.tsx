import { useEffect, useRef, useState, FormEvent } from 'react';
import {
  ArrowRight,
  BriefcaseBusiness,
  CheckCircle2,
  Clock3,
  MonitorSmartphone,
  Pause,
  Play,
  RefreshCw,
  ScanLine,
  ShieldCheck,
  Users,
} from 'lucide-react';
import { Row, date } from '../shared/lib/model';
import { useOperationCommand } from '../shared/hooks/useOperationCommand';
import '../styles/workspaces.css';
import StaffPerformance from '../features/workforce/StaffPerformance';
type Props = {
  data: Row;
  sections: { id: string; label: string }[];
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => void | Promise<void>;
  navigate: (page: string) => void;
  onDocument: (id: string) => void;
};
const states: Record<string, string> = {
  working: 'Работа',
  pause: 'Перерыв',
  waiting: 'Ожидание',
  closed: 'Смена завершена',
};
export default function Workbench({
  data,
  sections,
  request,
  onChanged,
  navigate,
  onDocument,
}: Props) {
  const initialQueue = useRef(false);
  const [insights, setInsights] = useState(false),
    [view, setView] = useState<Row | null>(null),
    [filter, setFilter] = useState('mine'),
    [search, setSearch] = useState(''),
    [warehouse, setWarehouse] = useState(data.user.warehouses[0] || data.warehouses[0]?.id || ''),
    [shift, setShift] = useState(''),
    [reason, setReason] = useState(''),
    [pairCode, setPairCode] = useState(''),
    [pairBusy, setPairBusy] = useState(false);
  async function load() {
    const result = await request('workbench');
    setView(result);
    if (!initialQueue.current) {
      initialQueue.current = true;
      setFilter(result.items.some((x: Row) => x.mine) ? 'mine' : 'available');
    }
  }
  const op = useOperationCommand(data.user.id, 'workbench', request, async () => {
    await load();
    await onChanged();
  });
  useEffect(() => {
    load().catch((e) => op.setError(e.message));
  }, [data.user.id, data.device.server_time]);
  const work = view?.work || data.work || {},
    clock = work.clock,
    station = work.station,
    items = (view?.items || []).filter(
      (row: Row) =>
        (filter === 'all' || (filter === 'mine' ? row.mine : !row.mine)) &&
        (!search ||
          (row.number + ' ' + row.label).toLocaleLowerCase().includes(search.toLocaleLowerCase())),
    );
  async function pair(e: FormEvent) {
    e.preventDefault();
    setPairBusy(true);
    op.setError('');
    try {
      await request('workstation/pair', { code: pairCode.trim() });
      setPairCode('');
      await load();
      await onChanged();
    } catch (e) {
      op.setError((e as Error).message);
    } finally {
      setPairBusy(false);
    }
  }
  function open(row: Row) {
    if (row.url) {
      location.href = row.url;
      return;
    }
    if (row.kind === 'task') {
      navigate('tasks');
      return;
    }
    if (row.kind === 'label_check') {
      navigate('packing');
      onDocument(row.id);
      return;
    }
    if (row.kind === 'quality_receipt') {
      navigate('quality');
      return;
    }
    if (row.page === 'receipts') {
      navigate('receipts');
      onDocument(row.id);
      return;
    }
    navigate(row.page);
  }
  const canClock = view?.can_clock ?? data.permissions.includes('staff.clock'),
    needDevice = work.require_device && !station,
    needShift = work.require_shift && !clock;
  return (
    <div className="workbench">
      <section className="work-welcome">
        <div>
          <span className="work-kicker">МОЁ РАБОЧЕЕ МЕСТО</span>
          <h2>{work.department_names?.join(' · ') || 'Моя работа'}</h2>
          <p>{data.user.name}, здесь собраны ваши текущие и доступные задания.</p>
        </div>
        <button className="button" onClick={() => load().catch((e) => op.setError(e.message))}>
          <RefreshCw size={17} />
          Обновить очередь
        </button>
      </section>
      <div className="work-shortcuts" aria-label="Быстрый переход к моей работе">
        {sections
          .filter((section) =>
            [
              'receipts',
              'tasks',
              'clusters',
              'packing',
              'handover',
              'quality',
              'inventory',
              'orders',
              'returns',
              'unknown',
            ].includes(section.id),
          )
          .slice(0, 5)
          .map((section) => (
            <button key={section.id} onClick={() => navigate(section.id)}>
              <b>{section.label}</b>
              <ArrowRight size={18} />
            </button>
          ))}
        {data.permissions.includes('tsd.use') && (
          <button onClick={() => navigate('tsd')}>
            <b>ТСД на экране</b>
            <ScanLine size={20} />
          </button>
        )}
      </div>
      {op.error && (
        <div className="error" role="alert">
          {op.error}
        </div>
      )}
      {op.message && (
        <div className="work-success" role="status">
          <CheckCircle2 size={18} />
          {op.message}
        </div>
      )}
      {op.pending && !op.busy && (
        <div className="work-attention">
          <b>Результат операции пока не подтверждён</b>
          <p>
            Команда сохранена на этом устройстве. Подтвердите результат перед следующим действием.
          </p>
          <button className="button primary" onClick={() => op.retry().catch(() => {})}>
            Повторить сохранённую операцию
          </button>
        </div>
      )}
      <div className="work-context-grid">
        <section className="work-context">
          <MonitorSmartphone size={23} />
          <div>
            <b>{station?.name || 'Рабочее место не подключено'}</b>
            <small>
              {station
                ? station.code
                : work.require_device
                  ? 'Для операций нужен разрешённый пост'
                  : 'Можно работать в браузере; пост подключается по необходимости'}
            </small>
          </div>
          {station && <span className="work-status green">Подключено</span>}
        </section>
        <section className="work-context">
          <Clock3 size={23} />
          <div>
            <b>{clock ? states[clock.state] : 'Смена не начата'}</b>
            <small>
              {clock
                ? 'Начало: ' + date(clock.start_at)
                : work.require_shift
                  ? 'Начните назначенную смену перед операциями'
                  : 'Учёт времени можно включить вручную'}
            </small>
          </div>
          {clock && (
            <span className={'work-status ' + (clock.state === 'working' ? 'green' : 'amber')}>
              {states[clock.state]}
            </span>
          )}
        </section>
      </div>
      {(needDevice || needShift || (clock && clock.state !== 'working')) && (
        <div className="work-attention">
          <ShieldCheck size={21} />
          <div>
            <b>
              {needDevice
                ? 'Сначала подключите рабочее место'
                : needShift
                  ? 'Сначала начните смену'
                  : 'Физические операции приостановлены'}
            </b>
            <p>
              {needDevice
                ? 'Получите у руководителя одноразовый код поста и введите его ниже.'
                : needShift
                  ? 'Выберите свой склад и назначенную смену.'
                  : 'Для продолжения подтвердите возвращение к работе.'}
            </p>
          </div>
        </div>
      )}
      <a className="button" href="/help/departments.html" target="_blank" rel="noreferrer">
        Короткая инструкция по отделам
      </a>
      <div className="work-tools">
        <details className="work-disclosure" open={needDevice}>
          <summary>
            <MonitorSmartphone size={17} />
            Подключение рабочего места
          </summary>
          <form className="work-form" onSubmit={pair}>
            <p>
              Код привяжет этот браузер к разрешённому посту. После отзыва подключение перестанет
              разрешать операции.
            </p>
            <label>
              Одноразовый код поста
              <input
                aria-label="Одноразовый код рабочего места"
                value={pairCode}
                onChange={(e) => setPairCode(e.target.value)}
                minLength={16}
                maxLength={100}
                required
                autoComplete="off"
              />
            </label>
            <button className="button primary" disabled={pairBusy || op.busy}>
              Подключить этот браузер
            </button>
          </form>
        </details>
        {canClock && (
          <details className="work-disclosure" open={needShift || !!clock}>
            <summary>
              <Clock3 size={17} />
              Моя смена
            </summary>
            {!clock ? (
              <form
                className="work-form"
                onSubmit={(e) => {
                  e.preventDefault();
                  op.run('work.clock.start', {
                    warehouse_id: warehouse,
                    ...(shift ? { shift_id: shift } : {}),
                  }).catch(() => {});
                }}
              >
                <label>
                  Склад
                  <select
                    aria-label="Склад моей смены"
                    value={warehouse}
                    onChange={(e) => setWarehouse(e.target.value)}
                    required
                  >
                    {data.warehouses.map((row: Row) => (
                      <option key={row.id} value={row.id}>
                        {row.name}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Назначенная смена
                  <select
                    aria-label="Назначенная смена"
                    value={shift}
                    onChange={(e) => setShift(e.target.value)}
                    required={work.require_shift}
                  >
                    <option value="">
                      {work.require_shift ? 'Выберите смену' : 'Без плановой смены'}
                    </option>
                    {(work.shifts || [])
                      .filter((row: Row) => row.warehouse_id === warehouse)
                      .map((row: Row) => (
                        <option key={row.id} value={row.id}>
                          {row.name} · {date(row.start_at)} — {date(row.end_at)}
                        </option>
                      ))}
                  </select>
                </label>
                <button className="button primary" disabled={op.busy || needDevice}>
                  <Play size={16} />
                  Начать работу
                </button>
              </form>
            ) : (
              <div className="work-form">
                {clock.state === 'working' ? (
                  <>
                    <label>
                      Причина перерыва или ожидания
                      <input
                        aria-label="Причина перерыва или ожидания"
                        value={reason}
                        onChange={(e) => setReason(e.target.value)}
                        minLength={3}
                      />
                    </label>
                    <div className="action-row">
                      <button
                        className="button"
                        disabled={op.busy || reason.trim().length < 3}
                        onClick={() =>
                          op
                            .run('work.clock.pause', { version: clock.version, reason })
                            .catch(() => {})
                        }
                      >
                        <Pause size={16} />
                        Перерыв
                      </button>
                      <button
                        className="button"
                        disabled={op.busy || reason.trim().length < 3}
                        onClick={() =>
                          op
                            .run('work.clock.wait', { version: clock.version, reason })
                            .catch(() => {})
                        }
                      >
                        Ожидание
                      </button>
                    </div>
                  </>
                ) : (
                  <button
                    className="button primary"
                    disabled={op.busy}
                    onClick={() =>
                      op.run('work.clock.resume', { version: clock.version }).catch(() => {})
                    }
                  >
                    <Play size={16} />
                    Вернулся к работе
                  </button>
                )}
                <button
                  className="button"
                  disabled={op.busy}
                  onClick={() =>
                    op.run('work.clock.end', { version: clock.version }).catch(() => {})
                  }
                >
                  Завершить смену
                </button>
                <small>
                  Незавершённые товары и задания нужно сначала закончить или физически передать.
                </small>
              </div>
            )}
          </details>
        )}
        {data.permissions.includes('staff.read') && (
          <button className="work-manager-link" onClick={() => navigate('staff')}>
            <Users size={21} />
            <span>
              <b>Команда и смены</b>
              <small>Загрузка, допуски, время и рабочие места</small>
            </span>
            <ArrowRight size={18} />
          </button>
        )}
      </div>
      {data.permissions.includes('staff.clock') && (
        <details className="work-disclosure" onToggle={(e) => setInsights(e.currentTarget.open)}>
          <summary>Мои показатели по операциям</summary>
          {insights && (
            <StaffPerformance personal data={data} request={request} shifts={work.shifts || []} />
          )}
        </details>
      )}
      <section className="work-queue">
        <div className="work-section-title">
          <div>
            <span className="work-kicker">СЛЕДУЮЩИЙ ШАГ</span>
            <h3>Очередь моей работы</h3>
          </div>
          <span className="work-count">В очереди: {view?.total || 0}</span>
        </div>
        <div className="work-queue-toolbar">
          <div className="work-tabs">
            {[
              ['mine', 'Мои', view?.counts?.mine || 0],
              ['available', 'Доступные', view?.counts?.available || 0],
              ['all', 'Все', view?.total || 0],
            ].map(([id, name, count]) => (
              <button
                key={id}
                className={filter === id ? 'active' : ''}
                onClick={() => setFilter(String(id))}
              >
                {name}
                <span>{count}</span>
              </button>
            ))}
          </div>
          <input
            className="work-search"
            aria-label="Поиск в моей очереди"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Номер или операция"
          />
        </div>
        {!view ? (
          <div className="work-empty">Загружаем доступную работу…</div>
        ) : !items.length ? (
          <div className="work-empty">
            <BriefcaseBusiness size={36} />
            <h3>
              {filter === 'mine'
                ? 'У вас нет незавершённых заданий'
                : 'В этой очереди пока нет работы'}
            </h3>
            <p>
              {filter === 'mine'
                ? 'Откройте доступные задания своего участка.'
                : 'Новые задачи появятся после предыдущего этапа или назначения руководителем.'}
            </p>
            {filter === 'mine' && (
              <button className="button primary" onClick={() => setFilter('available')}>
                Показать доступные задания
              </button>
            )}
          </div>
        ) : (
          <div className="work-job-grid">
            {items.map((row: Row) => (
              <article className={'work-job ' + (row.mine ? 'mine' : '')} key={row.kind + row.id}>
                <div className="work-job-top">
                  <span className="work-status">
                    {row.mine ? 'У меня в работе' : 'Доступно на участке'}
                  </span>
                  <ScanLine size={20} />
                </div>
                <h4>{row.number}</h4>
                <p>{row.label}</p>
                <button
                  className="button primary"
                  disabled={
                    needDevice ||
                    needShift ||
                    op.busy ||
                    !!op.pending ||
                    (clock && clock.state !== 'working')
                  }
                  onClick={() => open(row)}
                >
                  {row.mine ? 'Продолжить' : 'Открыть работу'}
                  <ArrowRight size={17} />
                </button>
              </article>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
