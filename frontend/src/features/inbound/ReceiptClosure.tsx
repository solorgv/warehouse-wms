import { useRef, useState } from 'react';
import {
  ClipboardCheck,
  FileText,
  Download,
  CheckCircle2,
  X,
  AlertTriangle,
  RotateCcw,
} from 'lucide-react';
import { Row, num, date } from '../../shared/lib/model';
type Props = {
  record: Row;
  data: Row;
  request: (url: string, body?: Row) => Promise<any>;
  onChanged: () => Promise<void>;
};
const titles: Row = {
  request: 'Завершить с недостачей',
  approve: 'Согласовать завершение',
  reject: 'Отклонить запрос',
  withdraw: 'Отозвать запрос',
};
const labels: Row = {
  pending: 'Ожидает решения',
  approved: 'Согласован',
  rejected: 'Отклонён',
  withdrawn: 'Отозван',
};
export default function ReceiptClosure({ record, data, request, onChanged }: Props) {
  const [action, setAction] = useState(''),
    [reason, setReason] = useState(''),
    [confirmed, setConfirmed] = useState(false),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false),
    [pending, setPending] = useState<Row | null>(null);
  const commandId = useRef(crypto.randomUUID());
  const history = record.closures?.items || [],
    current =
      history.find((r: Row) => r.status === 'pending') ||
      history.find((r: Row) => r.status === 'approved'),
    can = (p: string) => data.permissions.includes(p),
    same = current?.requested_by === data.user.id;
  const totals: Row = {};
  for (const line of record.lines)
    totals[line.product_id] = (totals[line.product_id] || 0) + Number(line.quantity);
  const shortage = Object.entries(totals).some(
      ([id, value]) => Number(record.posted[id] || 0) < Number(value),
    ),
    physical = Object.values(record.posted).some((q) => Number(q) > 0),
    canRequest =
      can('receipt.close.request') &&
      ['receiving', 'identification'].includes(record.stage) &&
      shortage &&
      physical;
  function open(value: string) {
    commandId.current = crypto.randomUUID();
    setAction(value);
    setReason('');
    setConfirmed(false);
    setError('');
    setPending(null);
  }
  async function send(command: Row) {
    setBusy(true);
    setError('');
    try {
      await request('command', command);
      setPending(null);
      setAction('');
      try {
        await onChanged();
      } catch {
        setError('Решение сохранено. Обновите карточку, чтобы получить актуальный статус.');
      }
    } catch (e) {
      const err = e as Error & { status?: number };
      if (err.status) setPending(null);
      setError(err.message || 'Ответ не получен. Повторите ту же команду.');
    } finally {
      setBusy(false);
    }
  }
  function submit() {
    const command = {
      action: 'receipt.close.' + action,
      command_id: commandId.current,
      id: record.id,
      version: record.version,
      reason,
      ...(action === 'request'
        ? { physical_confirmed: confirmed }
        : { closure_id: current?.id, closure_version: current?.version }),
    };
    setPending(command);
    send(command);
  }
  return (
    <section className="receipt-closure">
      <div className="toolbar">
        <h3>
          <ClipboardCheck size={18} /> Завершение и акт расхождений
        </h3>
        {current && (
          <span className={'badge ' + (current.status === 'approved' ? 'green' : 'amber')}>
            {labels[current.status]}
          </span>
        )}
      </div>
      {current?.status === 'approved' ? (
        <div className="notice">
          <CheckCircle2 size={21} />
          <span>
            Приёмка завершена с согласованной недостачей. План и фактическое количество сохранены
            отдельно; товарные остатки не увеличивались.
          </span>
        </div>
      ) : current?.status === 'pending' ? (
        <div className="notice">
          <AlertTriangle size={21} />
          <span>
            Работы по поставке остановлены до решения. Запросил {current.requested_name} ·{' '}
            {date(current.requested_at)}. Решение принимает другой уполномоченный сотрудник.
          </span>
        </div>
      ) : (
        <p>
          Если часть товара не приехала, приёмщик подтверждает завершение физических работ. Акт
          формируется из плана, движений и решений товароведа; недостача не превращается в приход.
        </p>
      )}
      {canRequest && (
        <button className="button" onClick={() => open('request')}>
          <ClipboardCheck size={16} /> Завершить с недостачей
        </button>
      )}
      {current?.status === 'pending' && (
        <div className="receipt-closure-actions">
          {can('receipt.close.approve') && !same && (
            <>
              <button className="button primary" onClick={() => open('approve')}>
                Согласовать завершение
              </button>
              <button className="button" onClick={() => open('reject')}>
                Отклонить запрос
              </button>
            </>
          )}
          {can('receipt.close.request') && same && (
            <button className="button" onClick={() => open('withdraw')}>
              <RotateCcw size={15} /> Отозвать запрос
            </button>
          )}
          {same && <small>Согласовать собственный запрос нельзя.</small>}
        </div>
      )}
      {history.map((act: Row) => (
        <details className="receipt-closure-act" key={act.id} open={act.id === current?.id}>
          <summary>
            <FileText size={17} />
            <b>{labels[act.status]}</b>
            <span>{date(act.requested_at)}</span>
          </summary>
          <div>
            <p>
              <b>Основание:</b> {act.reason}
            </p>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Товар / ед.</th>
                    <th>План</th>
                    <th>Принято</th>
                    <th>Недостача</th>
                    <th>Годный</th>
                    <th>Брак</th>
                    <th>Излишек</th>
                  </tr>
                </thead>
                <tbody>
                  {act.snapshot.lines.map((line: Row) => (
                    <tr key={line.product_id}>
                      <td>
                        <b>{line.product.name}</b>
                        <small>
                          {line.product.sku} · {line.product.unit}
                        </small>
                      </td>
                      {['planned', 'received', 'shortage', 'useful', 'defective', 'surplus'].map(
                        (field) => (
                          <td key={field}>{num(line[field])}</td>
                        ),
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {act.decided_at && (
              <p>
                <b>{labels[act.status]}:</b> {act.decided_name} · {date(act.decided_at)}
                <br />
                {act.decision_reason}
              </p>
            )}
            <div className="receipt-closure-links">
              <a
                className="button small"
                href={'/api/receipt-closure/' + act.id + '/act'}
                target="_blank"
                rel="noreferrer"
              >
                <FileText size={15} /> Открыть акт для печати
              </a>
              <a className="button small" href={'/api/receipt-closure/' + act.id + '/snapshot'}>
                <Download size={15} /> Снимок JSON
              </a>
            </div>
            <small className="receipt-closure-hash">SHA-256 снимка: {act.sha256}</small>
          </div>
        </details>
      ))}
      {record.closures?.truncated && <p>Показаны последние 50 запросов по поставке.</p>}
      {error && !action && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      {action && (
        <div className="modal-overlay receipt-operation-overlay">
          <section className="modal">
            <div className="modal-head">
              <h2>{titles[action]}</h2>
              <button
                className="icon-button"
                aria-label="Закрыть согласование завершения"
                disabled={busy || !!pending}
                onClick={() => setAction('')}
              >
                <X />
              </button>
            </div>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                submit();
              }}
            >
              <div className="form-body">
                <div className="notice">
                  {action === 'request'
                    ? 'Система зафиксирует план, реальный приход, качество и недостачу. После отправки новые поступления остановятся до решения.'
                    : action === 'approve'
                      ? 'Согласование завершает документ по акту. Оно не добавляет недостающий товар в остатки.'
                      : 'Запрос будет снят с согласования, приёмка возобновится. Товарные факты и история акта сохранятся.'}
                </div>
                <label>
                  Основание
                  <textarea
                    aria-label="Основание завершения приёмки"
                    required
                    minLength={3}
                    maxLength={1000}
                    disabled={busy || !!pending}
                    value={reason}
                    onChange={(e) => setReason(e.target.value)}
                  />
                </label>
                {action === 'request' && (
                  <label className="check-label">
                    <input
                      aria-label="Физические работы по поставке завершены"
                      type="checkbox"
                      checked={confirmed}
                      disabled={busy || !!pending}
                      required
                      onChange={(e) => setConfirmed(e.target.checked)}
                    />
                    Все физические товары обработаны; непроведённых сканов и неразобранных вложений
                    нет.
                  </label>
                )}
                {error && (
                  <div className="error" role="alert">
                    {error}
                  </div>
                )}
                {pending && !busy && (
                  <button type="button" className="button primary" onClick={() => send(pending)}>
                    Повторить неподтверждённую команду
                  </button>
                )}
              </div>
              <div className="modal-foot">
                <button
                  type="button"
                  className="button"
                  disabled={busy || !!pending}
                  onClick={() => setAction('')}
                >
                  Отмена
                </button>
                <button
                  className="button primary"
                  disabled={busy || !!pending || (action === 'request' && !confirmed)}
                >
                  {busy ? 'Сохраняем…' : 'Подтвердить решение'}
                </button>
              </div>
            </form>
          </section>
        </div>
      )}
    </section>
  );
}
