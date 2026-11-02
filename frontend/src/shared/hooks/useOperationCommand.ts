import { useEffect, useRef, useState } from 'react';
import { Row } from '../lib/model';
type Request = (path: string, body?: Row) => Promise<any>;
function read(key: string) {
  try {
    const value = JSON.parse(localStorage.getItem(key) || 'null');
    return value?.command_id && typeof value.action === 'string' ? value : null;
  } catch {
    return null;
  }
}
/** Exact durable requests; a lost response never turns into a new command. */
export function useOperationCommand(
  userId: string,
  namespace: string,
  request: Request,
  onChanged: () => void | Promise<void>,
) {
  const key = 'wos:operations:' + namespace + ':' + userId,
    [pending, setPending] = useState<Row | null>(() => read(key)),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(''),
    [message, setMessage] = useState('');
  const locked = useRef(false),
    identity = useRef(userId);
  identity.current = userId;
  useEffect(() => {
    setPending(read(key));
    setError('');
    setMessage('');
  }, [key]);
  useEffect(() => {
    const update = (event: StorageEvent) => {
      if (event.key === key) setPending(read(key));
    };
    window.addEventListener('storage', update);
    return () => window.removeEventListener('storage', update);
  }, [key]);
  function forget(command: Row) {
    if (read(key)?.command_id === command.command_id) localStorage.removeItem(key);
    if (identity.current === userId) setPending(null);
  }
  async function execute(command: Row) {
    if (locked.current) return;
    locked.current = true;
    setBusy(true);
    setError('');
    setMessage('');
    const operation = async () => {
      try {
        let result: Row;
        try {
          result = await request('command', command);
        } catch (e) {
          const failure = e as Error & { status?: number; code?: string };
          if (failure.status && failure.status < 500 && failure.code !== 'IDEMPOTENCY_CONFLICT') {
            // Revocation can hide the response to an already committed command. Only
            // the actor's recorded/not-recorded marker is exposed, never secret results.
            const status = await request(
              'command-status/' + encodeURIComponent(command.command_id),
            );
            forget(command);
            if (status.recorded) {
              setMessage(
                'Сервер уже записал операцию. Её результат обновлён без повторного исполнения.',
              );
              await onChanged();
              return { ok: true, recorded: true, limited_result: true, id: command.id };
            }
          }
          setError(failure.message);
          throw e;
        }
        forget(command);
        await onChanged();
        setMessage('Операция сохранена');
        return result;
      } catch (e) {
        setError((e as Error).message);
        throw e;
      }
    };
    try {
      const locks = (navigator as Navigator & { locks?: LockManager }).locks;
      if (locks)
        return await locks.request(
          'wos:operations:' + userId,
          { ifAvailable: true },
          async (lock) => {
            if (!lock) {
              setError(
                'В другой вкладке выполняется операция этого сотрудника. Дождитесь её завершения.',
              );
              return;
            }
            return operation();
          },
        );
      return await operation();
    } finally {
      locked.current = false;
      setBusy(false);
    }
  }
  async function run(action: string, payload: Row = {}) {
    if (locked.current || busy) return;
    const old = read(key);
    if (old) {
      setPending(old);
      setError('Сначала подтвердите результат сохранённой операции. Новая команда не отправлена.');
      return;
    }
    const command = { action, ...payload, command_id: crypto.randomUUID() };
    try {
      localStorage.setItem(key, JSON.stringify(command));
    } catch {
      setError('Не удалось сохранить команду на устройстве. Операция не отправлена.');
      return;
    }
    setPending(command);
    return execute(command);
  }
  return {
    run,
    retry: () => {
      const command = read(key);
      return command ? execute(command) : Promise.resolve(undefined);
    },
    pending,
    busy,
    error,
    message,
    setError,
    setMessage,
  };
}
