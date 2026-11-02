import React, { useEffect, useRef, useState } from 'react';
import { ArrowRight, CheckCircle2, Clock, Download, FileText, RefreshCw, X } from 'lucide-react';
import { Row, date, num } from '../../shared/lib/model';

type Props = {
  data: Row;
  owner: string;
  warehouse: string;
  request: (url: string, body?: Row) => Promise<any>;
};
const tables = [
  ['stock_summary', 'Сводка остатков и резервов по ячейкам', 'stock.read'],
  ['order_summary', 'Заказы по этапам и возраст ожидания', 'order.read'],
  ['billing_summary', 'Сверка начислений по услугам и месяцам', 'billing.read'],
  ['stock', 'Остатки по аналитикам', 'stock.read'],
  ['documents', 'Реестр документов', ''],
  ['movements', 'Движения товаров', 'stock.read'],
  ['charges', 'Начисления', 'billing.read'],
  ['products', 'Каталог товаров', 'products.read'],
  ['tasks', 'Задания склада', 'task.read'],
  ['events', 'Журнал событий', 'audit.read'],
];
const documents = [
  ['order', 'Заказы', 'order.read'],
  ['receipt', 'Приёмка', 'receipt.read'],
  ['return', 'Возвраты', 'return.read'],
  ['inventory', 'Инвентаризация', 'inventory.read'],
  ['claim', 'Претензии', 'claim.read'],
  ['service', 'Дополнительные услуги', 'task.read'],
  ['transfer', 'Перемещения', 'stock.read'],
  ['trip', 'Рейсы', 'shipment.read'],
];
const states: Record<string, string> = {
  queued: 'Ожидает выполнения',
  running: 'Формируется',
  retry_wait: 'Ожидает повторной попытки',
  succeeded: 'Готов к скачиванию',
  failed: 'Не удалось сформировать',
  canceled: 'Отменён',
};
const errors: Record<string, string> = {
  EXPORT_ACCESS_REVOKED: 'Доступ к реестру отозван.',
  FORBIDDEN_CONTEXT: 'Область доступа сотрудника изменилась.',
  LEASE_EXHAUSTED: 'Превышено число попыток после остановок обработчика.',
  EXPORT_ROW_LIMIT: 'Слишком много строк в одной выгрузке.',
  EXPORT_SIZE_LIMIT: 'Превышен размер одного файла.',
  EXPORT_CELL_LIMIT: 'Слишком длинная ячейка для Excel. Выберите CSV или уточните отбор.',
  EXPORT_TEMPORARY_FAILURE: 'Временная ошибка формирования файла.',
};

export default function ReportExports({ data, owner, warehouse, request }: Props) {
  const can = (p: string) => data.permissions.includes(p);
  const docOptions = documents.filter(([, , p]) => can(p));
  const options = tables.filter(([key, , p]) =>
    key === 'documents' ? docOptions.length > 0 : can(p),
  );
  const [selectedOwner, setOwner] = useState(owner || data.owners[0]?.id || '');
  const [selectedWarehouse, setWarehouse] = useState(warehouse || data.warehouses[0]?.id || '');
  const [table, setTable] = useState(options[0]?.[0] || '');
  const [documentKind, setKind] = useState(docOptions[0]?.[0] || 'order');
  const [format, setFormat] = useState('xlsx'),
    [period, setPeriod] = useState('');
  const [jobs, setJobs] = useState<Row[]>([]),
    [error, setError] = useState(''),
    [busy, setBusy] = useState(false);
  const [next, setNext] = useState<string | null>(null),
    [reason, setReason] = useState(''),
    [control, setControl] = useState<Row | null>(null);
  const pending = useRef<{ key: string; payload: Row } | null>(null),
    expanded = useRef(false);
  useEffect(() => {
    if (owner) setOwner(owner);
  }, [owner]);
  useEffect(() => {
    if (warehouse) setWarehouse(warehouse);
  }, [warehouse]);
  const query =
    'jobs?owner_id=' +
    encodeURIComponent(selectedOwner) +
    '&warehouse_id=' +
    encodeURIComponent(selectedWarehouse);
  async function load(before?: string) {
    try {
      const result = await request(query + (before ? '&before=' + encodeURIComponent(before) : ''));
      expanded.current = !!before;
      setJobs((old) => (before ? [...old, ...result.items] : result.items));
      setNext(result.next);
      setError('');
    } catch (e) {
      setError((e as Error).message);
    }
  }
  useEffect(() => {
    let live = true;
    expanded.current = false;
    const fetchJobs = async () => {
      if (expanded.current) return;
      try {
        const result = await request(query);
        if (live) {
          setJobs(result.items);
          setNext(result.next);
        }
      } catch (e) {
        if (live) setError((e as Error).message);
      }
    };
    fetchJobs();
    const timer = setInterval(fetchJobs, 5000);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [query]);
  async function create() {
    setBusy(true);
    setError('');
    const payload = {
      owner_id: selectedOwner,
      warehouse_id: selectedWarehouse,
      table,
      format,
      ...(['charges', 'billing_summary'].includes(table) && period ? { period } : {}),
      ...(table === 'documents' ? { document_kind: documentKind } : {}),
    };
    const key = JSON.stringify(payload);
    if (pending.current?.key !== key)
      pending.current = {
        key,
        payload: {
          ...payload,
          action: 'job.export',
          command_id: crypto.randomUUID(),
          request_key: crypto.randomUUID(),
        },
      };
    try {
      await request('command', pending.current!.payload);
      pending.current = null;
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function execute() {
    if (!control) return;
    setBusy(true);
    setError('');
    try {
      await request('command', {
        action: 'job.' + control.action,
        id: control.id,
        reason,
        command_id: crypto.randomUUID(),
      });
      setControl(null);
      setReason('');
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const names = Object.fromEntries(tables.map(([id, title]) => [id, title]));
  return (
    <>
      <section className="card export-builder">
        <div className="card-title">
          <div>
            <h3>Создать выгрузку</h3>
            <p>Файл формируется в фоне. Можно продолжать работу и вернуться к нему позже.</p>
          </div>
          <FileText size={25} />
        </div>
        <div className="export-fields">
          <label>
            Формат
            <select
              aria-label="Формат отчёта"
              value={format}
              onChange={(e) => setFormat(e.target.value)}
            >
              <option value="xlsx">Excel · XLSX</option>
              <option value="csv">CSV</option>
            </select>
          </label>
          {['charges', 'billing_summary'].includes(table) && (
            <label>
              Расчётный месяц
              <input
                aria-label="Месяц начислений в отчёте"
                type="month"
                value={period}
                onChange={(e) => setPeriod(e.target.value)}
                onInput={(e) => setPeriod(e.currentTarget.value)}
              />
              <small>Пустое поле — все периоды</small>
            </label>
          )}
          <label>
            Владелец
            <select
              aria-label="Владелец"
              value={selectedOwner}
              onChange={(e) => setOwner(e.target.value)}
            >
              {data.owners.map((o: Row) => (
                <option value={o.id} key={o.id}>
                  {o.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            Склад
            <select
              aria-label="Склад"
              value={selectedWarehouse}
              onChange={(e) => setWarehouse(e.target.value)}
            >
              {data.warehouses.map((w: Row) => (
                <option value={w.id} key={w.id}>
                  {w.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            Реестр
            <select aria-label="Реестр" value={table} onChange={(e) => setTable(e.target.value)}>
              {options.map(([id, title]) => (
                <option value={id} key={id}>
                  {title}
                </option>
              ))}
            </select>
          </label>
          {table === 'documents' && (
            <label>
              Вид документов
              <select
                aria-label="Вид документов"
                value={documentKind}
                onChange={(e) => setKind(e.target.value)}
              >
                {docOptions.map(([id, title]) => (
                  <option value={id} key={id}>
                    {title}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
        <div className="export-create">
          <small>
            {format.toUpperCase()} · выбранные владелец и склад · доступ проверяется при скачивании
          </small>
          <button
            className="button primary"
            onClick={create}
            disabled={busy || !table || !selectedOwner || !selectedWarehouse}
          >
            {busy ? 'Сохраняем…' : 'Сформировать файл'}
            <ArrowRight size={17} />
          </button>
        </div>
      </section>
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      <div className="toolbar">
        <div>
          <h3>Файлы и задания</h3>
          <small className="muted">Обновляются автоматически каждые 5 секунд</small>
        </div>
        <button className="button" onClick={() => load()}>
          <RefreshCw size={16} />
          Обновить
        </button>
      </div>
      <div className="export-jobs">
        {jobs.map((job) => (
          <article className="card export-job" key={job.id}>
            <div className={'export-job-icon ' + job.status}>
              {job.status === 'succeeded' ? <CheckCircle2 size={23} /> : <Clock size={23} />}
            </div>
            <div className="export-job-main">
              <b>
                {names[job.table] || 'Выгрузка'}
                {job.document_kind
                  ? ' · ' +
                    (documents.find(([id]) => id === job.document_kind)?.[1] || job.document_kind)
                  : ''}
              </b>
              <small>
                {date(job.created)} · {(job.format || 'csv').toUpperCase()}{' '}
                {job.period ? ' · ' + job.period : ''} · {states[job.status] || job.status}
                {job.status === 'succeeded' ? ' · ' + num(job.rows || 0) + ' строк' : ''}
                {job.status === 'running' && job.progress
                  ? ' · ' + num(job.progress) + ' обработано'
                  : ''}
              </small>
              {job.error_code && (
                <span className="export-error">
                  {errors[job.error_code] ||
                    'Задание требует проверки. Можно повторить формирование.'}
                </span>
              )}
            </div>
            <div className="export-job-actions">
              {job.downloadable && (
                <a className="button primary" href={job.download_url}>
                  <Download size={16} />
                  Скачать {(job.format || 'csv').toUpperCase()}
                </a>
              )}
              {job.status === 'failed' && (
                <button
                  className="button"
                  onClick={() => {
                    setControl({ ...job, action: 'retry' });
                    setReason('');
                  }}
                >
                  <RefreshCw size={16} />
                  Повторить
                </button>
              )}
              {['queued', 'running', 'retry_wait'].includes(job.status) && (
                <button
                  className="icon-button"
                  aria-label="Отменить выгрузку"
                  onClick={() => {
                    setControl({ ...job, action: 'cancel' });
                    setReason('');
                  }}
                >
                  <X size={17} />
                </button>
              )}
            </div>
          </article>
        ))}
      </div>
      {!jobs.length && (
        <div className="empty">
          <FileText size={30} />
          <h3>Выгрузок пока нет</h3>
          <p>Выберите реестр и сформируйте первый файл.</p>
        </div>
      )}
      {next && (
        <button className="button" onClick={() => load(next)}>
          Показать более ранние
        </button>
      )}
      {control && (
        <div className="modal-overlay">
          <section className="modal">
            <div className="modal-head">
              <h2>{control.action === 'retry' ? 'Повторить формирование' : 'Отменить выгрузку'}</h2>
              <button className="icon-button" onClick={() => setControl(null)} aria-label="Закрыть">
                <X />
              </button>
            </div>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                execute();
              }}
            >
              <div className="form-body">
                <label>
                  Основание
                  <textarea
                    required
                    maxLength={1000}
                    value={reason}
                    onChange={(e) => setReason(e.target.value)}
                  />
                </label>
              </div>
              <div className="modal-foot">
                <button type="button" className="button" onClick={() => setControl(null)}>
                  Вернуться
                </button>
                <button className="button primary" disabled={busy || !reason.trim()}>
                  Подтвердить
                </button>
              </div>
            </form>
          </section>
        </div>
      )}
    </>
  );
}
