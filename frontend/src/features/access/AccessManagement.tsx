import { useEffect, useState } from 'react';
import {
  ShieldCheck,
  Users,
  Copy,
  Plus,
  RefreshCw,
  Search,
  Save,
  Lock,
  Check,
  AlertTriangle,
} from 'lucide-react';
import { Row } from '../../shared/lib/model';

const groups: Record<string, string> = {
  dashboard: 'Обзор',
  products: 'Каталог',
  stock: 'Остатки',
  receipt: 'Приёмка',
  party: 'Импортёры и поставщики',
  order: 'Заказы',
  task: 'Задания и ТСД',
  tsd: 'Сессии ТСД',
  pack: 'Упаковка',
  shipment: 'Отгрузка',
  parcel: 'Входящие посылки',
  return: 'Возвраты',
  inventory: 'Инвентаризация',
  location: 'Адресное хранение',
  move: 'Перемещения',
  quality: 'Качество',
  kit: 'Комплекты',
  service: 'Услуги',
  billing: 'Финансы',
  report: 'Отчёты',
  integration: 'Интеграции',
  user: 'Учётные записи',
  access: 'Управление доступом',
  organization: 'Организации и склады',
  system: 'Система',
  settings: 'Настройки',
  audit: 'Аудит',
  claim: 'Претензии',
  files: 'Вложения',
  media: 'Фотографии',
  customer: 'Данные получателей',
  job: 'Фоновые задания',
  unknown: 'Идентификация',
};
type Props = {
  data: Row;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => Promise<void>;
  onEditUser: (user: Row) => void;
};
export default function AccessManagement({ data, request, onChanged, onEditUser }: Props) {
  const [directory, setDirectory] = useState<Row | null>(null),
    [tab, setTab] = useState('users'),
    [selected, setSelected] = useState(''),
    [draft, setDraft] = useState<Row | null>(null),
    [search, setSearch] = useState(''),
    [permissionSearch, setPermissionSearch] = useState(''),
    [reason, setReason] = useState(''),
    [error, setError] = useState(''),
    [message, setMessage] = useState(''),
    [busy, setBusy] = useState(false);
  async function refresh() {
    try {
      setDirectory(await request('access'));
      setError('');
    } catch (e) {
      setError((e as Error).message);
    }
  }
  useEffect(() => {
    refresh();
  }, [
    data.user.id,
    data.permissions.join('|'),
    JSON.stringify(data.users.map((u: Row) => [u.id, u.role, u.owners, u.warehouses, u.active])),
  ]);
  function selectUser(u: Row) {
    setTab('users');
    setSelected(u.id);
    setDraft({ ...u.policy });
    setReason('');
    setMessage('');
    setError('');
  }
  function selectTemplate(t: Row) {
    setTab('templates');
    setSelected(t.id);
    setDraft({ ...t, permissions: [...t.permissions] });
    setReason('');
    setMessage('');
    setError('');
  }
  function newTemplate(copy?: Row) {
    const client = ['owner', 'client_operator', 'client_viewer'].includes(data.user.role);
    const role = directory?.roles.find(
      (r: Row) => r.id === (client ? 'client_viewer' : 'receiver'),
    );
    setTab('templates');
    setSelected('new');
    setDraft({
      name: copy ? copy.name + ' — копия' : '',
      description: copy?.description || '',
      audience: copy?.audience || (client ? 'client' : 'internal'),
      owner_id: copy?.owner_id || (client ? data.owners[0]?.id : ''),
      permissions: [...(copy?.permissions || role?.permissions || [])],
      active: true,
      version: 0,
    });
    setReason('');
    setMessage('');
    setError('');
  }
  const person = directory?.users.find((u: Row) => u.id === selected);
  const template = directory?.templates.find((t: Row) => t.id === draft?.template_id);
  const base: string[] =
    template?.permissions ||
    directory?.roles.find((r: Row) => r.id === person?.role)?.permissions ||
    [];
  const preview = new Set<string>(
    tab === 'templates' ? draft?.permissions || [] : [...base, ...(draft?.grants || [])],
  );
  if (tab === 'users') for (const p of draft?.denies || []) preview.delete(p);
  const grantable = new Set(directory?.grantable || []);
  const canManage = !!directory?.can_manage;
  const clientRights = new Set<string>(
    (directory?.roles || [])
      .filter((r: Row) => ['owner', 'client_operator', 'client_viewer'].includes(r.id))
      .flatMap((r: Row) => r.permissions),
  );
  const clientDraft =
    tab === 'templates'
      ? draft?.audience === 'client'
      : ['owner', 'client_operator', 'client_viewer'].includes(person?.role);
  const visiblePermissions = (directory?.permissions || []).filter(
    (p: Row) =>
      (!clientDraft || clientRights.has(p.id)) &&
      (!permissionSearch ||
        (p.label + ' ' + p.id + ' ' + groups[p.group])
          .toLocaleLowerCase()
          .includes(permissionSearch.toLocaleLowerCase())),
  );
  function override(id: string, value: string) {
    if (!draft) return;
    setDraft({
      ...draft,
      grants: [...draft.grants.filter((p: string) => p !== id), ...(value === 'allow' ? [id] : [])],
      denies: [...draft.denies.filter((p: string) => p !== id), ...(value === 'deny' ? [id] : [])],
    });
  }
  async function save() {
    if (!draft) return;
    setBusy(true);
    setError('');
    setMessage('');
    try {
      const r = await request('command', {
        action: tab === 'templates' ? 'access.template.save' : 'access.user.save',
        command_id: crypto.randomUUID(),
        ...(tab === 'templates' ? draft : { ...draft, user_id: selected }),
        reason,
      });
      await onChanged();
      const next = await request('access');
      setDirectory(next);
      if (tab === 'templates') {
        const t = next.templates.find((t: Row) => t.id === r.id);
        setSelected(r.id);
        setDraft(t);
      } else {
        setDraft(next.users.find((u: Row) => u.id === selected).policy);
      }
      setReason('');
      setMessage(
        r.held_tasks.length
          ? 'Права сохранены. Задания остановлены до подтверждения передачи: ' + r.held_tasks.length
          : 'Права сохранены. Действуют со следующего запроса, включая открытые сессии.',
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  if (!directory) return <div className="notice">{error || 'Загружаем права доступа…'}</div>;
  return (
    <div className="access-workspace">
      <div className="access-intro">
        <ShieldCheck size={28} />
        <div>
          <b>Кто, что и на каком складе может делать</b>
          <p>
            Роль задаёт стандартные права. Шаблон заменяет их; персональный запрет имеет приоритет.
            Владельцы и склады ограничивают доступ к данным.
          </p>
        </div>
        <button className="icon-button" aria-label="Обновить доступы" onClick={refresh}>
          <RefreshCw size={18} />
        </button>
      </div>
      <div className="filter-tabs">
        <button
          className={tab === 'users' ? 'active' : ''}
          onClick={() => {
            setTab('users');
            setSelected('');
            setDraft(null);
          }}
        >
          <Users size={16} /> Сотрудники <span>{directory.users.length}</span>
        </button>
        <button
          className={tab === 'templates' ? 'active' : ''}
          onClick={() => {
            setTab('templates');
            setSelected('');
            setDraft(null);
          }}
        >
          <Copy size={16} /> Шаблоны <span>{directory.templates.length}</span>
        </button>
      </div>
      <div className="access-layout">
        <aside className="card access-list">
          <label className="storage-search">
            <Search size={16} />
            <input
              aria-label="Найти сотрудника или шаблон"
              placeholder="Поиск…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </label>
          {tab === 'templates' && canManage && (
            <button className="button" onClick={() => newTemplate()}>
              <Plus size={16} /> Создать шаблон
            </button>
          )}
          {(tab === 'users' ? directory.users : directory.templates)
            .filter((r: Row) =>
              (r.name + ' ' + (r.username || ''))
                .toLocaleLowerCase()
                .includes(search.toLocaleLowerCase()),
            )
            .map((r: Row) => (
              <button
                key={r.id}
                className={'access-list-item ' + (selected === r.id ? 'selected' : '')}
                onClick={() => (tab === 'users' ? selectUser(r) : selectTemplate(r))}
              >
                <span>{tab === 'users' ? <Users size={17} /> : <ShieldCheck size={17} />}</span>
                <div>
                  <b>{r.name}</b>
                  <small>
                    {tab === 'users'
                      ? data.roles[r.role] + ' · ' + r.username
                      : (r.audience === 'client' ? 'Клиентский' : 'Внутренний') +
                        ' · ' +
                        r.assigned +
                        ' назначений'}
                  </small>
                  {tab === 'users' && r.policy.template_id && <small>По шаблону</small>}
                </div>
                {!r.active && <Lock size={15} />}
              </button>
            ))}
        </aside>
        <section className="card access-editor">
          {!draft ? (
            <div className="empty">
              <ShieldCheck size={35} />
              <h3>Выберите сотрудника или шаблон</h3>
              <p>Просмотрите действующие права и настройте разрешения отдельных операций.</p>
            </div>
          ) : (
            <>
              <div className="access-editor-head">
                <div>
                  <span className="eyebrow">
                    {tab === 'users' ? 'ПЕРСОНАЛЬНЫЙ ДОСТУП' : 'ШАБЛОН ПРАВ'}
                  </span>
                  <h2>{tab === 'users' ? person?.name : draft.name || 'Новый шаблон'}</h2>
                  <small>
                    {preview.size} разрешений · версия {draft.version}
                  </small>
                </div>
                {tab === 'users'
                  ? data.permissions.includes('user.write') &&
                    person && (
                      <button className="button" onClick={() => onEditUser(person)}>
                        Роль, склады и пароль
                      </button>
                    )
                  : canManage && (
                      <button className="button" onClick={() => newTemplate(draft)}>
                        <Copy size={15} /> Копировать
                      </button>
                    )}
              </div>
              {tab === 'users' ? (
                <>
                  <div className="access-scope">
                    <div>
                      <small>Владельцы</small>
                      <b>
                        {person?.owners.length
                          ? person.owners
                              .map(
                                (id: string) =>
                                  data.owners.find((o: Row) => o.id === id)?.name || id,
                              )
                              .join(', ')
                          : 'Все владельцы'}
                      </b>
                    </div>
                    <div>
                      <small>Склады</small>
                      <b>
                        {person?.warehouses.length
                          ? person.warehouses
                              .map(
                                (id: string) =>
                                  data.warehouses.find((w: Row) => w.id === id)?.name || id,
                              )
                              .join(', ')
                          : 'Все склады'}
                      </b>
                    </div>
                  </div>
                  <label>
                    Основа прав
                    <select
                      aria-label="Основа прав"
                      disabled={!canManage}
                      value={draft.template_id || ''}
                      onChange={(e) => setDraft({ ...draft, template_id: e.target.value || null })}
                    >
                      <option value="">Стандартная роль: {data.roles[person?.role]}</option>
                      {directory.templates
                        .filter(
                          (t: Row) =>
                            t.active &&
                            (t.audience === 'client') ===
                              ['owner', 'client_operator', 'client_viewer'].includes(
                                person?.role,
                              ) &&
                            (t.audience !== 'client' ||
                              person.owners.every((o: string) => o === t.owner_id)),
                        )
                        .map((t: Row) => (
                          <option key={t.id} value={t.id}>
                            {t.name}
                          </option>
                        ))}
                    </select>
                  </label>
                </>
              ) : (
                <div className="dossier-form">
                  <label>
                    Название
                    <input
                      aria-label="Название шаблона"
                      disabled={!canManage}
                      value={draft.name}
                      maxLength={120}
                      onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                    />
                  </label>
                  <label>
                    Тип шаблона
                    <select
                      disabled={!!draft.id || !canManage}
                      value={draft.audience}
                      onChange={(e) =>
                        setDraft({
                          ...draft,
                          audience: e.target.value,
                          owner_id: e.target.value === 'client' ? data.owners[0]?.id : '',
                          permissions: [],
                        })
                      }
                    >
                      {directory.can_internal_template && (
                        <option value="internal">Сотрудники склада</option>
                      )}
                      <option value="client">Клиентский кабинет</option>
                    </select>
                  </label>
                  {draft.audience === 'client' && (
                    <label>
                      Владелец
                      <select
                        disabled={!!draft.id || !canManage}
                        value={draft.owner_id || ''}
                        onChange={(e) => setDraft({ ...draft, owner_id: e.target.value })}
                      >
                        {data.owners.map((o: Row) => (
                          <option key={o.id} value={o.id}>
                            {o.name}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}
                  <label>
                    Скопировать права роли
                    <select
                      aria-label="Скопировать права роли"
                      disabled={!canManage}
                      defaultValue=""
                      onChange={(e) => {
                        const r = directory.roles.find((r: Row) => r.id === e.target.value);
                        if (r) setDraft({ ...draft, permissions: r.permissions });
                      }}
                    >
                      <option value="">Выберите роль…</option>
                      {directory.roles
                        .filter(
                          (r: Row) =>
                            ['owner', 'client_operator', 'client_viewer'].includes(r.id) ===
                            (draft.audience === 'client'),
                        )
                        .map((r: Row) => (
                          <option key={r.id} value={r.id}>
                            {r.name}
                          </option>
                        ))}
                    </select>
                  </label>
                  <label>
                    Описание
                    <textarea
                      disabled={!canManage}
                      value={draft.description}
                      maxLength={2000}
                      onChange={(e) => setDraft({ ...draft, description: e.target.value })}
                    />
                  </label>
                  <label className="check-label">
                    <input
                      type="checkbox"
                      disabled={!canManage}
                      checked={!!draft.active}
                      onChange={(e) => setDraft({ ...draft, active: e.target.checked })}
                    />{' '}
                    Шаблон активен
                  </label>
                </div>
              )}
              <div className="access-rights-heading">
                <h3>Разрешения операций</h3>
                <label className="storage-search">
                  <Search size={15} />
                  <input
                    aria-label="Найти разрешение"
                    placeholder="Найти операцию…"
                    value={permissionSearch}
                    onChange={(e) => setPermissionSearch(e.target.value)}
                  />
                </label>
              </div>
              {tab === 'users' && (
                <p className="access-help">
                  «По основе» наследует роль или шаблон. «Разрешить» добавляет право; «Запретить»
                  блокирует его даже при изменении шаблона.
                </p>
              )}
              {Object.keys(groups).map((group) => {
                const items = visiblePermissions.filter((p: Row) => p.group === group);
                if (!items.length) return null;
                return (
                  <fieldset className="access-permission-group" key={group}>
                    <legend>{groups[group]}</legend>
                    {items.map((p: Row) => (
                      <div className="access-permission" key={p.id}>
                        <span className={'access-check ' + (preview.has(p.id) ? 'enabled' : '')}>
                          {preview.has(p.id) ? <Check size={14} /> : <Lock size={12} />}
                        </span>
                        <label htmlFor={'acl-' + p.id}>
                          <b>{p.label}</b>
                          <small>{p.id}</small>
                        </label>
                        {tab === 'templates' ? (
                          <input
                            id={'acl-' + p.id}
                            type="checkbox"
                            disabled={!canManage || !grantable.has(p.id)}
                            checked={draft.permissions.includes(p.id)}
                            onChange={(e) =>
                              setDraft({
                                ...draft,
                                permissions: e.target.checked
                                  ? [...draft.permissions, p.id]
                                  : draft.permissions.filter((id: string) => id !== p.id),
                              })
                            }
                          />
                        ) : (
                          <select
                            id={'acl-' + p.id}
                            aria-label={p.label}
                            disabled={!canManage}
                            value={
                              draft.denies.includes(p.id)
                                ? 'deny'
                                : draft.grants.includes(p.id)
                                  ? 'allow'
                                  : 'inherit'
                            }
                            onChange={(e) => override(p.id, e.target.value)}
                          >
                            <option value="inherit">
                              По основе: {base.includes(p.id) ? 'да' : 'нет'}
                            </option>
                            <option value="allow" disabled={!grantable.has(p.id)}>
                              Разрешить
                            </option>
                            <option value="deny">Запретить</option>
                          </select>
                        )}
                      </div>
                    ))}
                  </fieldset>
                );
              })}
              {error && (
                <div className="error" role="alert">
                  {error}
                </div>
              )}
              {message && (
                <div className="notice" role="status">
                  <Check size={18} />
                  {message}
                </div>
              )}
              {canManage && (
                <div className="access-save">
                  <label>
                    Основание изменения
                    <textarea
                      aria-label="Основание изменения прав"
                      placeholder="Например: перевод на участок приёмки"
                      maxLength={1000}
                      value={reason}
                      onChange={(e) => setReason(e.target.value)}
                    />
                  </label>
                  <div>
                    <span>
                      <AlertTriangle size={16} /> При отзыве прав активное задание потребует
                      подтверждения передачи начальником смены.
                    </span>
                    <button
                      className="button primary"
                      disabled={busy || reason.trim().length < 3}
                      onClick={save}
                    >
                      <Save size={17} />
                      {busy ? 'Сохраняем…' : 'Сохранить права'}
                    </button>
                  </div>
                </div>
              )}
            </>
          )}
        </section>
      </div>
    </div>
  );
}
