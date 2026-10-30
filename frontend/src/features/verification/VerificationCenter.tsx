import { useState } from 'react';
import {
  ClipboardCheck,
  Download,
  Search,
  ShieldCheck,
  CheckCircle2,
  AlertTriangle,
  BookOpen,
  ChevronRight,
  ExternalLink,
  Save,
} from 'lucide-react';
import { Row } from '../../shared/lib/model';
import source from './verificationPlan';
const plan = source as Row;
const states: Record<string, string> = {
  not_executed: 'Не проверено',
  passed: 'Пройдено',
  failed: 'Ошибка',
  blocked: 'Блокировано',
};
type Entry = { status: string; actual: string; evidence: string; updated: string };
type Draft = { revision: string; run: string; entries: Record<string, Entry | undefined> };
function blank(): Draft {
  return { revision: plan.revision, run: '', entries: {} };
}
function read(key: string): { draft: Draft; error: string } {
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return { draft: blank(), error: '' };
    const saved = JSON.parse(raw);
    if (
      saved.revision !== plan.revision ||
      typeof saved.run !== 'string' ||
      typeof saved.entries !== 'object' ||
      !saved.entries ||
      Array.isArray(saved.entries)
    )
      throw Error();
    for (const entry of Object.values(saved.entries) as Row[]) {
      if (
        !entry ||
        !Object.hasOwn(states, entry.status) ||
        typeof entry.actual !== 'string' ||
        typeof entry.evidence !== 'string' ||
        typeof entry.updated !== 'string'
      )
        throw Error();
    }
    return { draft: saved, error: '' };
  } catch {
    return {
      draft: blank(),
      error:
        'Сохранённый черновик недоступен или имеет другую версию. Текущие изменения можно выгрузить в JSON.',
    };
  }
}
export default function VerificationCenter({ data }: { data: Row }) {
  const key = 'warehouseos.verification.' + plan.revision + '.' + data.user.id;
  const initial = read(key),
    [draft, setDraft] = useState<Draft>(initial.draft),
    [error, setError] = useState(initial.error),
    [tab, setTab] = useState('flow'),
    [phase, setPhase] = useState(plan.phases[0].id),
    [search, setSearch] = useState(''),
    [status, setStatus] = useState(''),
    [selectedRole, setSelectedRole] = useState(data.user.role),
    [message, setMessage] = useState('');
  const flow: Row[] = plan.phases.flatMap((p: Row) =>
      p.cases.map((c: Row) => ({ ...c, phase: p.id, phase_title: p.title, roles: p.roles })),
    ),
    acceptance: Row[] = plan.acceptance,
    requirements: Row[] = plan.requirements;
  const all: Row[] = [...flow, ...acceptance, ...requirements];
  function persist(next: Draft) {
    setDraft(next);
    setMessage('');
    try {
      localStorage.setItem(key, JSON.stringify(next));
      setError('');
    } catch {
      setError('Браузер не сохранил черновик. Выгрузите JSON до закрытия вкладки.');
    }
  }
  function update(id: string, fields: Partial<Entry>) {
    const entry = {
      status: 'not_executed',
      actual: '',
      evidence: '',
      ...draft.entries[id],
      ...fields,
      updated: new Date().toISOString(),
    };
    persist({ ...draft, entries: { ...draft.entries, [id]: entry } });
  }
  function download() {
    const report = {
      format: 'warehouseos.personal-verification-draft',
      revision: plan.revision,
      exported_at: new Date().toISOString(),
      operator: { id: data.user.id, name: data.user.name, role: data.roles[data.user.role] },
      run: draft.run,
      notice:
        'Личный черновик из браузера. Статусы не являются серверным аудитом или подписанной промышленной приёмкой. Непроверенные записи включены явно.',
      items: all.map((c) => ({
        id: c.id,
        title: c.title || c.scenario || c.requirement,
        type: c.id.startsWith('REQ-')
          ? 'requirement'
          : c.id.startsWith('AT-')
            ? 'acceptance'
            : 'detailed_case',
        ...{ status: 'not_executed', actual: '', evidence: '', updated: '' },
        ...draft.entries[c.id],
      })),
    };
    const url = URL.createObjectURL(
      new Blob([JSON.stringify(report, null, 2)], { type: 'application/json;charset=utf-8' }),
    );
    const a = document.createElement('a');
    a.href = url;
    a.download = 'СкладOS_проверка_' + new Date().toISOString().slice(0, 10) + '.json';
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    setMessage(
      'Черновик выгружен. Приложите сами файлы доказательств отдельно; ссылки в отчёте не копируют их содержимое.',
    );
  }
  const counts: Row = {};
  for (const c of all) {
    const st = draft.entries[c.id]?.status || 'not_executed';
    counts[st] = (counts[st] || 0) + 1;
  }
  const chosen = plan.phases.find((p: Row) => p.id === phase),
    role = plan.roles.find((r: Row) => r.id === selectedRole) || plan.roles[0];
  const visible = (items: Row[]) =>
    items.filter(
      (c) =>
        (!status || (draft.entries[c.id]?.status || 'not_executed') === status) &&
        (!search ||
          [c.id, c.title, c.scenario, c.requirement, c.acceptance, c.expected, c.phase_title]
            .filter(Boolean)
            .join(' ')
            .toLocaleLowerCase()
            .includes(search.toLocaleLowerCase())),
    );
  function result(c: Row) {
    const value = draft.entries[c.id] || {
      status: 'not_executed',
      actual: '',
      evidence: '',
      updated: '',
    };
    return (
      <div className="verification-result">
        <label>
          Результат
          <select
            aria-label={'Результат ' + c.id}
            value={value.status}
            onChange={(e) => update(c.id, { status: e.target.value })}
          >
            {Object.entries(states).map(([id, name]) => (
              <option value={id} key={id}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <label>
          Фактический результат
          <textarea
            aria-label={'Факт ' + c.id}
            value={value.actual}
            maxLength={6000}
            placeholder="Версия, что получилось, отклонение или причина блокировки…"
            onChange={(e) => update(c.id, { actual: e.target.value })}
          />
        </label>
        <label>
          Доказательства / дефект
          <input
            aria-label={'Доказательства ' + c.id}
            value={value.evidence}
            maxLength={3000}
            placeholder="ID документов и команд, путь к снимку/логу, номер дефекта. Без паролей и токенов."
            onChange={(e) => update(c.id, { evidence: e.target.value })}
          />
        </label>
        <small>
          <Save size={12} /> Личный черновик в этом браузере
          {value.updated ? ' · ' + new Date(value.updated).toLocaleString('ru-RU') : ''}
        </small>
        {value.status === 'passed' && (!value.actual.trim() || !value.evidence.trim()) && (
          <p className="verification-incomplete">
            Для подтверждаемого результата заполните факт и доказательства. Эта запись ещё не готова
            к независимому рассмотрению.
          </p>
        )}
      </div>
    );
  }
  function card(c: Row, type: string) {
    const st = draft.entries[c.id]?.status || 'not_executed';
    return (
      <details className={'verification-case ' + st} key={c.id}>
        <summary>
          <span className="verification-case-id">{c.id}</span>
          <b>{c.title || c.scenario || c.requirement}</b>
          <span className={'badge verification-state ' + st}>
            {states[st] || states.not_executed}
          </span>
          <ChevronRight size={16} />
        </summary>
        <div className="verification-case-body">
          {type === 'flow' ? (
            <>
              <p>
                <b>Кто:</b> {c.roles.map((id: string) => data.roles[id]).join(', ')}
              </p>
              <ol>
                {c.steps.map((s: string, i: number) => (
                  <li key={i}>{s}</li>
                ))}
              </ol>
              <p>
                <b>Ожидается:</b> {c.expected}
              </p>
              <p>
                <b>Ошибки и исключения:</b> {c.negative}
              </p>
              <p>
                <b>Доказательства:</b> {c.evidence}
              </p>
            </>
          ) : (
            <>
              {c.section && <small>{c.section}</small>}
              <p>
                <b>Ожидается:</b> {c.expected || c.acceptance}
              </p>
              {c.requirements?.length > 0 && (
                <p>
                  <b>Связанные требования:</b> {c.requirements.join(', ')}
                </p>
              )}
              <p className="verification-help">
                Проверяется отдельно на конкретной версии. Прохождение похожего автотеста не меняет
                этот статус.
              </p>
            </>
          )}
          {result(c)}
        </div>
      </details>
    );
  }
  return (
    <div className="verification-workspace">
      <a className="button" href="/help/quick-walkthrough.html" target="_blank" rel="noreferrer">
        Куда нажимать: короткий маршрут
      </a>
      <section className="verification-intro card">
        <ClipboardCheck size={30} />
        <div>
          <h2>От справочников до промышленного допуска</h2>
          <p>
            {plan.phases.length} этапа · {flow.length} подробных случаев · {acceptance.length}{' '}
            сценария ТЗ · {requirements.length} требований · {plan.roles.length} ролей
          </p>
          <small>{plan.revision}</small>
        </div>
        <a className="button" href="/help/verification.html" target="_blank" rel="noreferrer">
          <ExternalLink size={16} /> Полная инструкция
        </a>
      </section>
      <div className="notice verification-notice">
        <AlertTriangle size={21} />
        <div>
          <b>План полного объёма и личный черновик</b>
          <p>
            {plan.notice} Записи сохраняются только в этом браузере для вашего пользователя. Для
            общего, подписанного и защищённого от изменения протокола нужен отдельный процесс
            приёмки.
          </p>
        </div>
      </div>
      <details className="card verification-limits">
        <summary>Что ещё не подтверждено в текущей сборке</summary>
        <ul>
          {plan.current_limits.map((v: string) => (
            <li key={v}>{v}</li>
          ))}
        </ul>
      </details>
      <section className="card verification-passport">
        <label>
          Версия, стенд и прогон
          <input
            aria-label="Паспорт проверки"
            value={draft.run}
            maxLength={1500}
            placeholder="EXE/хеш, схема БД, устройства, даты, ответственный…"
            onChange={(e) => persist({ ...draft, run: e.target.value })}
          />
        </label>
        <button className="button primary" onClick={download}>
          <Download size={17} /> Выгрузить протокол
        </button>
      </section>
      <div className="verification-counts">
        {Object.entries(states).map(([id, name]) => (
          <div className={'card ' + id} key={id}>
            <small>{name}</small>
            <b>{counts[id] || 0}</b>
          </div>
        ))}
      </div>
      <p className="verification-help">
        Счётчики показывают записи личного черновика: подробные случаи, сценарии и требования
        считаются отдельно. Результат одного не закрывает остальные.
      </p>
      <div className="filter-tabs verification-tabs">
        {[
          ['flow', 'Порядок проверки', ClipboardCheck],
          ['acceptance', '123 сценария ТЗ', BookOpen],
          ['requirements', '299 требований', CheckCircle2],
          ['roles', 'Роли и права', ShieldCheck],
        ].map(([id, name, Icon]: any) => (
          <button
            key={id}
            className={tab === id ? 'active' : ''}
            onClick={() => {
              setTab(id);
              setSearch('');
              setStatus('');
            }}
          >
            <Icon size={16} />
            {name}
          </button>
        ))}
      </div>
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      {message && (
        <div className="notice" role="status">
          {message}
        </div>
      )}
      {tab === 'roles' ? (
        <section className="card verification-role">
          <label>
            Стандартная роль
            <select
              aria-label="Роль программы проверки"
              value={selectedRole}
              onChange={(e) => setSelectedRole(e.target.value)}
            >
              {plan.roles.map((r: Row) => (
                <option key={r.id} value={r.id}>
                  {data.roles[r.id] || r.name}
                </option>
              ))}
            </select>
          </label>
          <h2>{data.roles[role.id] || role.name}</h2>
          <p>
            {role.audience} · {role.permissions.length} стандартных разрешений.
          </p>
          <p>
            Фактические права могут изменяться шаблоном и личным запретом, а данные ограничиваются
            владельцами и складами. Для проверки используйте «Права доступа» и реальный запрос под
            выбранным пользователем.
          </p>
          <ul className="verification-role-rights">
            {role.permissions.map((p: Row) => (
              <li key={p.id}>
                <CheckCircle2 size={15} />
                {p.label}
              </li>
            ))}
          </ul>
        </section>
      ) : (
        <>
          <div className="verification-filters">
            <label className="storage-search">
              <Search size={16} />
              <input
                aria-label="Поиск по программе проверки"
                value={search}
                placeholder="Номер, операция или требование…"
                onChange={(e) => setSearch(e.target.value)}
              />
            </label>
            <label>
              Результат
              <select
                aria-label="Фильтр результата проверки"
                value={status}
                onChange={(e) => setStatus(e.target.value)}
              >
                <option value="">Все результаты</option>
                {Object.entries(states).map(([id, name]) => (
                  <option key={id} value={id}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
          </div>
          {tab === 'flow' ? (
            <div className="verification-layout">
              <aside className="card verification-phases">
                {plan.phases.map((p: Row, i: number) => (
                  <button
                    className={phase === p.id ? 'active' : ''}
                    key={p.id}
                    onClick={() => setPhase(p.id)}
                  >
                    <span>{String(i + 1).padStart(2, '0')}</span>
                    <b>{p.title}</b>
                    <small>{p.cases.length}</small>
                  </button>
                ))}
              </aside>
              <div>
                <section className="card verification-phase">
                  <span className="eyebrow">
                    {chosen.id} · {data.roles[data.user.role]}
                  </span>
                  <h2>{chosen.title}</h2>
                  <p>
                    <b>Подготовка:</b> {chosen.setup}
                  </p>
                  <p>
                    <b>Условие завершения:</b> {chosen.exit_gate}
                  </p>
                </section>
                {visible(flow.filter((c) => (search ? true : c.phase === phase))).map((c) =>
                  card(c, 'flow'),
                )}
              </div>
            </div>
          ) : (
            <div>
              {visible(tab === 'acceptance' ? acceptance : requirements).map((c) => card(c, tab))}
            </div>
          )}
        </>
      )}
    </div>
  );
}
