import { useEffect, useRef, useState } from 'react';
import { X, Users, Search, RefreshCw } from 'lucide-react';
import { Row } from '../../shared/lib/model';
type Props = {
  session: Row;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => Promise<void>;
  onClose: () => void;
};
export default function TsdHandover({ session, request, onChanged, onClose }: Props) {
  const [items, setItems] = useState<Row[]>([]),
    [search, setSearch] = useState(''),
    [selected, setSelected] = useState(''),
    [reason, setReason] = useState(''),
    [confirmed, setConfirmed] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(''),
    [pending, setPending] = useState<Row | null>(null);
  const command = useRef(crypto.randomUUID());
  useEffect(() => {
    let active = true;
    const timer = setTimeout(
      () =>
        request('tsd/assignees?' + new URLSearchParams({ session_id: session.id, search }))
          .then((r) => {
            if (active) setItems(r.items);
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
  }, [session.id, search]);
  useEffect(() => setConfirmed(false), [session.version]);
  async function send(payload: Row) {
    setBusy(true);
    setError('');
    try {
      await request('command', payload);
      setPending(null);
      await onChanged();
      onClose();
    } catch (e) {
      const err = e as Error & { status?: number };
      if (err.status) setPending(null);
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }
  const lines =
    session.body.mode === 'multi'
      ? session.body.places.filter((p: Row) => p.status !== 'removed').length
      : session.kind === 'receipt'
        ? session.body.lines.length
        : session.body.scans.length;
  return (
    <div className="modal-overlay">
      <section className="modal">
        <div className="modal-head">
          <h2>Передача сессии ТСД</h2>
          <button
            className="icon-button"
            aria-label="Закрыть передачу сессии"
            disabled={busy || !!pending}
            onClick={onClose}
          >
            <X />
          </button>
        </div>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            const value = {
              action: 'tsd.handover',
              command_id: command.current,
              id: session.id,
              version: session.version,
              user_id: selected,
              reason,
              physical_confirmed: confirmed,
            };
            setPending(value);
            send(value);
          }}
        >
          <div className="form-body">
            <div className="notice">
              <Users size={21} />
              <span>
                Состав и подтверждённые сканы сохранятся. Прежний сотрудник потеряет право
                продолжать эту сессию. Передайте физический товар и тару выбранному сотруднику.
              </span>
            </div>
            <p>
              Версия {session.version} · {lines}{' '}
              {session.body.mode === 'multi' ? 'мест' : 'записей'}
            </p>
            <label>
              Поиск сотрудника
              <input
                aria-label="Поиск сотрудника для передачи ТСД"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                disabled={busy || !!pending}
              />
            </label>
            <label>
              Кому передать
              <select
                aria-label="Получатель сессии ТСД"
                value={selected}
                onChange={(e) => setSelected(e.target.value)}
                required
                disabled={busy || !!pending}
              >
                <option value="">Выберите сотрудника…</option>
                {items.map((u) => (
                  <option key={u.id} value={u.id}>
                    {u.name} · {u.role_name}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Основание
              <textarea
                aria-label="Основание передачи ТСД"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                minLength={3}
                maxLength={1000}
                required
                disabled={busy || !!pending}
              />
            </label>
            <label className="check-label">
              <input
                aria-label="Физическая передача товара и тары подтверждена"
                type="checkbox"
                required
                checked={confirmed}
                onChange={(e) => setConfirmed(e.target.checked)}
                disabled={busy || !!pending}
              />
              Физический товар, тара и текущий этап проверены и переданы.
            </label>
            {error && (
              <div className="error" role="alert">
                {error}
              </div>
            )}
            {pending && !busy && (
              <button className="button" type="button" onClick={() => send(pending)}>
                Повторить неподтверждённую передачу
              </button>
            )}
            <button
              className="button small"
              type="button"
              disabled={busy || !!pending}
              onClick={async () => {
                setConfirmed(false);
                await onChanged();
              }}
            >
              <RefreshCw size={15} /> Обновить состав перед передачей
            </button>
          </div>
          <div className="modal-foot">
            <button
              className="button primary"
              disabled={busy || !!pending || !selected || !confirmed}
            >
              Подтвердить передачу сессии
            </button>
          </div>
        </form>
      </section>
    </div>
  );
}
