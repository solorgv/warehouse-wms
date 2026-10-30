import { FormEvent, useEffect, useRef, useState } from 'react';
import { Factory, Plus, Search, X, Save } from 'lucide-react';
import { Row } from '../../shared/lib/model';
const partyLabels: Record<string, string> = {
  importer: 'Импортёр',
  supplier: 'Поставщик',
  carrier: 'Перевозчик',
};
type Props = {
  data: Row;
  owner: string;
  request: (url: string, body?: Row) => Promise<any>;
  onChanged: () => Promise<void>;
};
export default function Counterparties({ data, owner, request, onChanged }: Props) {
  const [items, setItems] = useState<Row[]>([]),
    [search, setSearch] = useState(''),
    [draft, setDraft] = useState<Row | null>(null),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false),
    [truncated, setTruncated] = useState(false);
  const command = useRef(crypto.randomUUID()),
    canWrite = data.permissions.includes('party.write');
  async function load() {
    const r = await request('counterparties?' + new URLSearchParams({ owner_id: owner, search }));
    setItems(r.items);
    setTruncated(r.truncated);
  }
  useEffect(() => {
    let active = true;
    const timer = setTimeout(
      () =>
        request('counterparties?' + new URLSearchParams({ owner_id: owner, search }))
          .then((r) => {
            if (active) {
              setItems(r.items);
              setTruncated(r.truncated);
              setError('');
            }
          })
          .catch((e) => {
            if (active) setError(e.message);
          }),
      130,
    );
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [owner, search]);
  function open(row?: Row) {
    command.current = crypto.randomUUID();
    setDraft(
      row
        ? { ...row, body: { ...row.body }, types: [...row.types] }
        : {
            owner_id: owner || data.owners[0]?.id,
            code: '',
            name: '',
            legal_name: '',
            country: 'RU',
            types: ['importer'],
            body: {
              tax_id: '',
              registration_id: '',
              address: '',
              contact: '',
              email: '',
              phone: '',
              notes: '',
            },
            active: true,
          },
    );
    setError('');
  }
  async function save(e: FormEvent) {
    e.preventDefault();
    if (!draft) return;
    setBusy(true);
    setError('');
    try {
      await request('command', {
        action: 'counterparty.save',
        command_id: command.current,
        ...draft,
      });
      setDraft(null);
      await load();
      await onChanged();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="parties-workspace">
      <div className="storage-intro">
        <Factory size={24} />
        <div>
          <b>Импортёры и поставщики клиента</b>
          <p>
            В поставке сохраняется снимок реквизитов. Изменения справочника не переписывают историю
            документов.
          </p>
        </div>
        {canWrite && (
          <button className="button primary" onClick={() => open()}>
            <Plus size={17} /> Добавить контрагента
          </button>
        )}
      </div>
      <label className="storage-search">
        <Search size={17} />
        <input
          aria-label="Поиск контрагента"
          value={search}
          placeholder="Название, код, юридическое наименование…"
          onChange={(e) => setSearch(e.target.value)}
        />
      </label>
      {error && !draft && <div className="error">{error}</div>}
      <div className="party-grid">
        {items.map((p) => (
          <button key={p.id} className="card party-card" onClick={() => open(p)}>
            <div>
              <Factory size={23} />
              <span className="pill">{p.country}</span>
            </div>
            <h3>{p.name}</h3>
            <p>{p.legal_name}</p>
            <small>
              {data.owners.find((o: Row) => o.id === p.owner_id)?.name} · {p.code}
            </small>
            <div className="party-types">
              {p.types.map((type: string) => (
                <span className="badge" key={type}>
                  {partyLabels[type]}
                </span>
              ))}
              {!p.active && <span className="badge red">Неактивен</span>}
            </div>
            <small>
              {p.body.contact || p.body.email || p.body.address || 'Контакты не заданы'}
            </small>
          </button>
        ))}
      </div>
      {truncated && (
        <div className="notice">
          Показаны первые 500 контрагентов. Выберите клиента или уточните поиск.
        </div>
      )}
      {draft && (
        <div className="modal-overlay">
          <section className="modal wide-modal">
            <div className="modal-head">
              <h2>{draft.id ? 'Карточка контрагента' : 'Новый контрагент'}</h2>
              <button
                className="icon-button"
                aria-label="Закрыть контрагента"
                onClick={() => setDraft(null)}
              >
                <X />
              </button>
            </div>
            <form onSubmit={save}>
              <div className="form-body">
                <div className="form-grid">
                  <label>
                    Клиент
                    <select
                      aria-label="Клиент контрагента"
                      disabled={!!draft.id || !canWrite}
                      value={draft.owner_id}
                      onChange={(e) => setDraft({ ...draft, owner_id: e.target.value })}
                    >
                      {data.owners.map((o: Row) => (
                        <option key={o.id} value={o.id}>
                          {o.name}
                        </option>
                      ))}
                    </select>
                  </label>
                  {[
                    ['code', 'Код'],
                    ['name', 'Краткое название'],
                    ['legal_name', 'Юридическое наименование'],
                    ['country', 'Страна, ISO'],
                  ].map(([key, label]) => (
                    <label key={key}>
                      {label}
                      <input
                        aria-label={'Контрагент: ' + label}
                        disabled={!canWrite}
                        required={key !== 'legal_name'}
                        maxLength={
                          key === 'country' ? 2 : key === 'code' ? 100 : key === 'name' ? 200 : 500
                        }
                        value={draft[key]}
                        onChange={(e) => setDraft({ ...draft, [key]: e.target.value })}
                      />
                    </label>
                  ))}
                  <div className="wide party-types">
                    {[
                      ['importer', 'Импортёр'],
                      ['supplier', 'Поставщик'],
                      ['carrier', 'Перевозчик'],
                    ].map(([type, label]) => (
                      <label className="check-label" key={type}>
                        <input
                          type="checkbox"
                          disabled={!canWrite}
                          checked={draft.types.includes(type)}
                          onChange={(e) =>
                            setDraft({
                              ...draft,
                              types: e.target.checked
                                ? [...draft.types, type]
                                : draft.types.filter((t: string) => t !== type),
                            })
                          }
                        />
                        {label}
                      </label>
                    ))}
                  </div>
                  {[
                    ['tax_id', 'Налоговый номер / ИНН'],
                    ['registration_id', 'Регистрационный номер'],
                    ['address', 'Юридический адрес'],
                    ['contact', 'Контактное лицо'],
                    ['email', 'Email'],
                    ['phone', 'Телефон'],
                    ['notes', 'Примечание'],
                  ].map(([key, label]) => (
                    <label key={key} className={['address', 'notes'].includes(key) ? 'wide' : ''}>
                      {label}
                      <input
                        aria-label={'Контрагент: ' + label}
                        disabled={!canWrite}
                        value={draft.body[key] || ''}
                        maxLength={2000}
                        onChange={(e) =>
                          setDraft({ ...draft, body: { ...draft.body, [key]: e.target.value } })
                        }
                      />
                    </label>
                  ))}
                  <label className="check-label">
                    <input
                      type="checkbox"
                      disabled={!canWrite}
                      checked={!!draft.active}
                      onChange={(e) => setDraft({ ...draft, active: e.target.checked })}
                    />{' '}
                    Активен для новых поставок
                  </label>
                </div>
                {error && (
                  <div className="error" role="alert">
                    {error}
                  </div>
                )}
              </div>
              <div className="modal-foot">
                <button type="button" className="button" onClick={() => setDraft(null)}>
                  Закрыть
                </button>
                {canWrite && (
                  <button className="button primary" disabled={busy}>
                    <Save size={17} />
                    {busy ? 'Сохраняем…' : 'Сохранить контрагента'}
                  </button>
                )}
              </div>
            </form>
          </section>
        </div>
      )}
    </div>
  );
}
