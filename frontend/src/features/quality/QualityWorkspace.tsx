import { useEffect, useState, FormEvent, useRef } from 'react';
import { ArrowLeft, Camera, CheckCircle2, ClipboardCheck, RefreshCw, ScanLine } from 'lucide-react';
import { Row, date, num } from '../../shared/lib/model';
import { useOperationCommand } from '../../shared/hooks/useOperationCommand';
import '../../styles/workspaces.css';
type Props = {
  data: Row;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => void | Promise<void>;
  navigate: (page: string) => void;
  onDocument: (id: string) => void;
};
const stages: Record<string, string> = {
    inbound: 'Приёмка',
    return: 'Возврат',
    packing: 'Перед упаковкой',
  },
  statuses: Record<string, string> = {
    in_progress: 'В работе',
    completed: 'Акт оформлен',
    abandoned: 'Прервана',
    superseded: 'Назначен повтор',
  };
export default function QualityWorkspace({
  data,
  request,
  onChanged,
  navigate,
  onDocument,
}: Props) {
  const [view, setView] = useState<Row | null>(null),
    [selected, setSelected] = useState(
      new URLSearchParams(location.search).get('quality_case') || '',
    ),
    [record, setRecord] = useState<Row | null>(null),
    [tab, setTab] = useState('queue'),
    [stage, setStage] = useState('all'),
    [search, setSearch] = useState(''),
    [source, setSource] = useState(''),
    [barcode, setBarcode] = useState(''),
    [amount, setAmount] = useState('1'),
    [sampleLot, setSampleLot] = useState(''),
    [sampleExpiry, setSampleExpiry] = useState(''),
    [answers, setAnswers] = useState<Row>({}),
    [photos, setPhotos] = useState<Row[]>([]),
    [uploadBusy, setUploadBusy] = useState(false),
    [evidence, setEvidence] = useState<string[]>([]),
    [reason, setReason] = useState(''),
    [verdict, setVerdict] = useState('pass'),
    [handover, setHandover] = useState(''),
    [assignees, setAssignees] = useState<Row[]>([]),
    [physical, setPhysical] = useState(false),
    [legacy, setLegacy] = useState<Row | null>(null),
    [decision, setDecision] = useState('useful'),
    [releaseQty, setReleaseQty] = useState('1');
  const scanRef = useRef<HTMLInputElement>(null),
    loadEpoch = useRef(0),
    selection = useRef(selected);
  selection.current = selected;
  async function load() {
    const epoch = ++loadEpoch.current,
      requested = selected,
      result = await request('quality');
    let detail: Row | null = null,
      media: Row[] = [],
      people: Row[] = [];
    if (requested) {
      detail = await request('quality/' + requested);
      if (data.permissions.includes('media.read'))
        media =
          (
            await request(
              'media?entity_type=document&entity_id=' +
                encodeURIComponent(detail!.case.document_id),
            )
          ).items || [];
      if (
        detail!.case.status === 'in_progress' &&
        (detail!.case.assigned_to === data.user.id || result.can_manage)
      )
        people = (await request('quality/' + requested + '/assignees')).items;
    }
    if (epoch !== loadEpoch.current || selection.current !== requested) return result;
    setView(result);
    if (detail) {
      setRecord(detail);
      setPhotos(media);
      setSource((old) => old || detail!.case.snapshot.sources[0]?.id || '');
      const saved: Row = {};
      detail.answers.forEach((x: Row) => (saved[x.code] = x.value));
      setAnswers((old) =>
        detail!.case.assigned_to === data.user.id && detail!.case.status === 'in_progress'
          ? { ...saved, ...old }
          : saved,
      );
      setAssignees(people);
    }
    return result;
  }

  const op = useOperationCommand(data.user.id, 'quality', request, async () => {
    await load();
    await onChanged();
  });
  useEffect(() => {
    load().catch((e) => op.setError(e.message));
  }, [selected, data.user.id, data.device.server_time]);
  useEffect(() => {
    if (record?.case.status === 'in_progress') scanRef.current?.focus();
  }, [record?.samples.length, record?.case.id]);
  async function command(action: string, payload: Row = {}) {
    try {
      const result = await op.run(action, {
        ...(record
          ? { id: record.case.id, version: record.case.version, lease: record.case.lease }
          : {}),
        ...payload,
      });
      return result;
    } catch {
      return undefined;
    }
  }
  function open(id: string) {
    setSelected(id);
    setRecord(null);
    setEvidence([]);
    setReason('');
    setAnswers({});
    setSource('');
    setBarcode('');
    setPhysical(false);
    setAssignees([]);
  }
  async function start(item: Row) {
    if (item.legacy_decision) {
      setLegacy(item);
      setReleaseQty(item.quantity);
      setReason('');
      return;
    }
    const samplingReason = prompt(
      'Основание проверки / выборки (для выборки от 10 символов)',
      'Проверка по опубликованному профилю',
    );
    if (samplingReason === null) return;
    const result = await command('quality.inspection.open', {
      document_id: item.document_id,
      stage: item.stage,
      product_id: item.product_id,
      target_id: item.target_id,
      reason: samplingReason,
    });
    if (result?.id) open(result.id);
  }
  async function scan(e: FormEvent) {
    e.preventDefault();
    const actual = record?.case.snapshot.sources.find((x: Row) => x.id === source);
    const result = await command('quality.sample.scan', {
      source_id: source,
      barcode,
      quantity: amount,
      lot: sampleLot,
      expiry: sampleExpiry,
    });
    if (result) {
      setBarcode('');
      scanRef.current?.focus();
    }
  }
  async function upload(file: File) {
    if (file.size > 8000000) {
      op.setError('Фото должно быть не больше 8 МБ');
      return;
    }
    setUploadBusy(true);
    try {
      const value = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(',')[1]);
        reader.onerror = reject;
        reader.readAsDataURL(file);
      });
      const result = await command('media.upload', {
        entity_type: 'document',
        entity_id: record?.case.document_id,
        category: 'photo',
        caption: 'Материалы текущего контроля качества',
        name: file.name,
        data: value,
      });
      if (result?.id) setEvidence((old) => [...new Set([...old, result.id])]);
    } catch (e) {
      op.setError((e as Error).message);
    } finally {
      setUploadBusy(false);
    }
  }
  const c = record?.case,
    snapshot = c?.snapshot,
    own = c?.assigned_to === data.user.id,
    active = own && c?.status === 'in_progress',
    sampled = (record?.samples || []).reduce((sum: number, x: Row) => sum + Number(x.quantity), 0),
    blocked = op.busy || uploadBusy || !!op.pending,
    queue = (view?.queue || []).filter(
      (x: Row) =>
        (stage === 'all' || x.stage === stage) &&
        (!search ||
          (x.number + ' ' + x.product_name + ' ' + x.sku)
            .toLowerCase()
            .includes(search.toLowerCase())),
    );
  return (
    <div className="quality-workspace">
      <section className="work-welcome">
        <div>
          <span className="work-kicker">КОНТРОЛЬ КАЧЕСТВА</span>
          <h2>{record ? record.document.number : 'Фактический товар → проверка → решение'}</h2>
          <p>
            {record
              ? 'Проверка привязана к фактическому составу и опубликованной версии правил.'
              : 'Приёмка, возвраты и упаковка собраны в одной очереди контролёра.'}
          </p>
        </div>
        <button className="button" onClick={() => load().catch((e) => op.setError(e.message))}>
          <RefreshCw size={17} />
          Обновить
        </button>
      </section>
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
          <b>Есть неподтверждённая операция</b>
          <button className="button" onClick={() => op.retry().catch(() => {})}>
            Подтвердить результат
          </button>
        </div>
      )}
      {!selected ? (
        <>
          <div className="work-queue-toolbar">
            <div className="work-tabs">
              <button className={tab === 'queue' ? 'active' : ''} onClick={() => setTab('queue')}>
                Очередь · {queue.length}
              </button>
              <button
                className={tab === 'history' ? 'active' : ''}
                onClick={() => setTab('history')}
              >
                Протоколы · {view?.cases.length || 0}
              </button>
            </div>
            <select
              aria-label="Этап контроля"
              value={stage}
              onChange={(e) => setStage(e.target.value)}
            >
              <option value="all">Все этапы</option>
              {Object.entries(stages).map(([id, name]) => (
                <option key={id} value={id}>
                  {name}
                </option>
              ))}
            </select>
            <input
              className="work-search"
              aria-label="Поиск товара на контроле"
              placeholder="Заказ, товар или артикул"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
          {tab === 'queue' ? (
            <div className="work-job-grid">
              {queue.map((item: Row) => (
                <article className="work-job" key={item.document_id + item.target_id}>
                  <div className="work-job-top">
                    <span className="work-status">{stages[item.stage]}</span>
                    <ClipboardCheck size={20} />
                  </div>
                  <h4>{item.number}</h4>
                  <b>{item.product_name}</b>
                  <p>
                    {item.sku} · {num(item.quantity)} {item.unit}
                  </p>
                  <small>
                    {item.legacy_decision
                      ? 'Ранее созданная поставка: решение по карантинному остатку'
                      : item.inspection
                        ? statuses[item.inspection.status]
                        : 'Нужен протокол по профилю, версия ' + item.profile.revision}
                  </small>
                  {item.inspection ? (
                    <button className="button primary" onClick={() => open(item.inspection.id)}>
                      Открыть протокол
                    </button>
                  ) : (
                    view?.can_inspect && (
                      <button
                        className="button primary"
                        disabled={blocked}
                        onClick={() => start(item)}
                      >
                        {item.legacy_decision ? 'Оформить складское решение' : 'Начать проверку'}
                      </button>
                    )
                  )}
                  {item.inspection?.status === 'completed' && view?.can_inspect && (
                    <button className="button" disabled={blocked} onClick={() => start(item)}>
                      Проверка оставшегося количества
                    </button>
                  )}
                  <button
                    className="button"
                    onClick={() => {
                      navigate(
                        item.stage === 'inbound'
                          ? 'receipts'
                          : item.stage === 'return'
                            ? 'returns'
                            : 'orders',
                      );
                      onDocument(item.document_id);
                    }}
                  >
                    Открыть документ
                  </button>
                </article>
              ))}
            </div>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Документ / товар</th>
                    <th>Этап</th>
                    <th>Статус</th>
                    <th>Создан</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {view?.cases
                    .filter((x: Row) => stage === 'all' || x.stage === stage)
                    .map((item: Row) => (
                      <tr key={item.id}>
                        <td>
                          <b>
                            {data.documents.find((x: Row) => x.id === item.document_id)?.number ||
                              item.document_id}
                          </b>
                          <small>
                            {data.products.find((x: Row) => x.id === item.product_id)?.name}
                          </small>
                        </td>
                        <td>{stages[item.stage]}</td>
                        <td>{statuses[item.status]}</td>
                        <td>{date(item.created)}</td>
                        <td>
                          <button className="button" onClick={() => open(item.id)}>
                            Открыть
                          </button>
                        </td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
          )}
          {tab === 'queue' && !queue.length && (
            <div className="work-empty">
              <CheckCircle2 size={34} />
              <h3>В выбранной очереди нет товаров</h3>
              <p>
                Здесь появятся фактические поступления и заказы с назначенными правилами контроля.
              </p>
            </div>
          )}
        </>
      ) : !record ? (
        <div className="work-empty">Загружаем протокол…</div>
      ) : (
        <>
          <button
            className="button"
            onClick={() => {
              setSelected('');
              setRecord(null);
            }}
          >
            <ArrowLeft size={17} />К очереди
          </button>
          <div className="work-context-grid">
            <section className="work-context">
              <ClipboardCheck size={24} />
              <div>
                <b>{snapshot.product.name}</b>
                <small>
                  {snapshot.product.sku} · {stages[c!.stage]} · {statuses[c!.status]}
                </small>
              </div>
            </section>
            <section className="work-context">
              <ScanLine size={24} />
              <div>
                <b>
                  Выборка {num(sampled)} / {num(snapshot.required_sample)} {snapshot.product.unit}
                </b>
                <small>
                  Всего к решению: {num(snapshot.quantity)} · профиль v
                  {snapshot.policy_ref.revision}
                </small>
              </div>
            </section>
          </div>
          {active && (
            <form className="card work-form" onSubmit={scan}>
              <h3>1. Отсканируйте фактические образцы</h3>
              <label>
                Фактическая строка
                <select
                  disabled={blocked}
                  value={source}
                  onChange={(e) => setSource(e.target.value)}
                >
                  {snapshot.sources.map((x: Row) => (
                    <option key={x.id} value={x.id}>
                      {x.serial || x.lot || 'Количественный товар'} · {x.expiry || 'без срока'} ·{' '}
                      {x.quantity}
                    </option>
                  ))}
                </select>
              </label>
              <div className="work-field-row">
                <label>
                  Штрихкод или полный код экземпляра
                  <input
                    ref={scanRef}
                    aria-label="Штрихкод образца контроля"
                    disabled={blocked}
                    value={barcode}
                    onChange={(e) => setBarcode(e.target.value)}
                    required
                    autoComplete="off"
                  />
                </label>
                {snapshot.product.tracking === 'lot' && (
                  <>
                    <label>
                      Фактическая партия
                      <input
                        required
                        disabled={blocked}
                        value={sampleLot}
                        onChange={(e) => setSampleLot(e.target.value)}
                      />
                    </label>
                    <label>
                      Срок на образце
                      <input
                        type="date"
                        disabled={blocked}
                        value={sampleExpiry}
                        onChange={(e) => setSampleExpiry(e.target.value)}
                      />
                    </label>
                  </>
                )}
                {snapshot.product.unit !== 'шт' && (
                  <label>
                    Количество
                    <input
                      type="number"
                      step="0.000001"
                      min="0.000001"
                      disabled={blocked}
                      value={amount}
                      onChange={(e) => setAmount(e.target.value)}
                      required
                    />
                  </label>
                )}
              </div>
              <button className="button primary" disabled={blocked || !barcode}>
                Записать образец
              </button>
              <small>
                Серийный экземпляр учитывается один раз. Партия и срок сверяются с выбранной
                фактической строкой.
              </small>
            </form>
          )}
          <section className="card work-form">
            <h3>2. Чек-лист опубликованного профиля</h3>
            {snapshot.policy.checklist.map((check: Row) => (
              <div className="quality-check" key={check.code}>
                <label>
                  {check.label}
                  {check.photo_required && <small>Обязательно фото текущей проверки</small>}
                  {check.type === 'boolean' ? (
                    <select
                      disabled={!active || blocked}
                      aria-label={check.label}
                      value={answers[check.code] === undefined ? '' : String(answers[check.code])}
                      onChange={(e) =>
                        setAnswers({
                          ...answers,
                          [check.code]:
                            e.target.value === '' ? undefined : e.target.value === 'true',
                        })
                      }
                    >
                      <option value="">Выберите результат</option>
                      <option value="true">Да</option>
                      <option value="false">Нет</option>
                    </select>
                  ) : check.type === 'choice' ? (
                    <select
                      disabled={!active || blocked}
                      aria-label={check.label}
                      value={answers[check.code] || ''}
                      onChange={(e) => setAnswers({ ...answers, [check.code]: e.target.value })}
                    >
                      <option value="">Выберите результат</option>
                      {check.options.map((x: string) => (
                        <option key={x}>{x}</option>
                      ))}
                    </select>
                  ) : (
                    <input
                      disabled={!active || blocked}
                      aria-label={check.label}
                      type={check.type === 'decimal' ? 'number' : 'text'}
                      step="any"
                      value={answers[check.code] ?? ''}
                      onChange={(e) => setAnswers({ ...answers, [check.code]: e.target.value })}
                    />
                  )}
                </label>
                {check.type === 'decimal' && (
                  <small>
                    Допустимо: {check.min ?? 'без минимума'} … {check.max ?? 'без максимума'}
                  </small>
                )}
                {active && (
                  <button
                    className="button"
                    disabled={
                      blocked || answers[check.code] === undefined || answers[check.code] === ''
                    }
                    onClick={() =>
                      command('quality.inspection.answer', {
                        code: check.code,
                        value: answers[check.code],
                        photo_ids: evidence,
                      })
                    }
                  >
                    Сохранить ответ
                  </button>
                )}
              </div>
            ))}
          </section>
          <section className="card work-form">
            <h3>
              <Camera size={20} /> Материалы текущей проверки
            </h3>
            {(active || (view?.can_manage && c!.status === 'completed')) && (
              <label className="button">
                Добавить фото
                <input
                  aria-label="Добавить фото контроля"
                  type="file"
                  accept="image/jpeg,image/png,image/webp"
                  disabled={blocked}
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    if (file) upload(file);
                    e.target.value = '';
                  }}
                />
              </label>
            )}
            <div className="quality-photos">
              {photos.map((photo) => (
                <label key={photo.id}>
                  <img
                    src={'/api/media/' + photo.id + '/content'}
                    alt={photo.caption || photo.name}
                  />
                  <span>
                    <input
                      type="checkbox"
                      disabled={!active && !view?.can_manage}
                      checked={evidence.includes(photo.id)}
                      onChange={(e) =>
                        setEvidence(
                          e.target.checked
                            ? [...evidence, photo.id]
                            : evidence.filter((x) => x !== photo.id),
                        )
                      }
                    />
                    {photo.name}
                  </span>
                  <small>{date(photo.created)}</small>
                </label>
              ))}
            </div>
            <small>
              Материалы, добавленные до начала проверки, не заменяют новые обязательные фотографии.
            </small>
          </section>
          {active && (
            <form
              className="card work-form"
              onSubmit={(e) => {
                e.preventDefault();
                command('quality.inspection.complete', { verdict, reason, photo_ids: evidence });
              }}
            >
              <h3>3. Заключение контролёра</h3>
              <label>
                Решение
                <select value={verdict} onChange={(e) => setVerdict(e.target.value)}>
                  <option value="pass">Годность подтверждена</option>
                  <option value="fail">Обнаружено несоответствие</option>
                </select>
              </label>
              <label>
                Вывод
                <textarea
                  required
                  minLength={3}
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                />
              </label>
              <button
                className="button primary"
                disabled={blocked || sampled < Number(snapshot.required_sample)}
              >
                Оформить неизменяемый акт
              </button>
              <label className="work-checkbox">
                <input
                  type="checkbox"
                  checked={physical}
                  onChange={(e) => setPhysical(e.target.checked)}
                />
                При восстановлении просроченного контроля подтверждаю сохранность образцов
              </label>
              <button
                type="button"
                className="button"
                disabled={blocked}
                onClick={() =>
                  command('quality.inspection.renew', { physical_confirmed: physical, reason })
                }
              >
                Продлить время проверки на 30 минут
              </button>
              <small>
                Оформление акта не меняет остаток. Решение применяется при контроле поставки,
                приёмке возврата или закрытии коробки.
              </small>
            </form>
          )}
          {record.act && (
            <section className="card work-form">
              <span
                className={
                  'work-status ' + (record.act.snapshot.verdict === 'pass' ? 'green' : 'amber')
                }
              >
                {record.act.snapshot.verdict === 'pass'
                  ? 'Годность подтверждена'
                  : record.act.snapshot.verdict === 'fail'
                    ? 'Несоответствие'
                    : 'Проверка прервана'}
              </span>
              <h3>Акт {record.act.id}</h3>
              <p>{record.act.snapshot.reason}</p>
              <small className="work-hash">SHA-256: {record.act.sha256}</small>
              <a
                className="button"
                target="_blank"
                rel="noreferrer"
                href={'/api/quality/' + c!.id + '/act/print'}
              >
                Печатная форма
              </a>
              {c!.stage === 'inbound' && c!.status === 'completed' && (
                <button
                  className="button primary"
                  onClick={() => {
                    setLegacy({
                      document_id: c!.document_id,
                      document_version: record.document.version,
                      target_id: c!.target_id,
                      number: record.document.number,
                      quantity: snapshot.quantity,
                      act_id: record.act.id,
                    });
                    setReleaseQty(snapshot.quantity);
                    setDecision(record.act.snapshot.verdict === 'pass' ? 'useful' : 'defective');
                    setReason(record.act.snapshot.reason);
                  }}
                >
                  Применить к карантинному остатку
                </button>
              )}
              {c!.stage === 'return' && (
                <button className="button primary" onClick={() => navigate('returns')}>
                  К решению по возврату
                </button>
              )}
              {view?.can_manage && c!.status === 'completed' && (
                <details>
                  <summary>Назначить повтор после исправления</summary>
                  <label>
                    Основание
                    <textarea
                      value={reason}
                      onChange={(e) => setReason(e.target.value)}
                      minLength={10}
                    />
                  </label>
                  <label className="work-checkbox">
                    <input
                      type="checkbox"
                      checked={physical}
                      onChange={(e) => setPhysical(e.target.checked)}
                    />
                    Исправление фактически выполнено
                  </label>
                  <button
                    className="button"
                    disabled={blocked || !physical || reason.length < 10 || !evidence.length}
                    onClick={() =>
                      command('quality.inspection.recheck', {
                        corrective_action_confirmed: physical,
                        reason,
                        photo_ids: evidence,
                      })
                    }
                  >
                    Оформить назначение повторной проверки
                  </button>
                </details>
              )}
            </section>
          )}
          {c!.status === 'in_progress' && (own || view?.can_manage) && (
            <details className="card work-form">
              <summary>Передача проверки другому контролёру</summary>
              <label>
                Получатель
                <select value={handover} onChange={(e) => setHandover(e.target.value)}>
                  <option value="">Выберите контролёра с допуском</option>
                  {assignees
                    .filter((x) => x.id !== c!.assigned_to)
                    .map((x) => (
                      <option key={x.id} value={x.id}>
                        {x.name}
                      </option>
                    ))}
                </select>
              </label>
              <label>
                Основание
                <input value={reason} onChange={(e) => setReason(e.target.value)} />
              </label>
              <label className="work-checkbox">
                <input
                  type="checkbox"
                  checked={physical}
                  onChange={(e) => setPhysical(e.target.checked)}
                />
                Товары и материалы физически переданы получателю
              </label>
              <button
                className="button"
                disabled={blocked || !handover || !physical || reason.length < 3}
                onClick={() =>
                  command('quality.inspection.handover', {
                    user_id: handover,
                    reason,
                    physical_confirmed: physical,
                  })
                }
              >
                Передать проверку
              </button>
              {view?.can_manage && (
                <button
                  className="button"
                  disabled={blocked || !physical || reason.length < 10}
                  onClick={() =>
                    command('quality.inspection.abandon', {
                      reason,
                      physical_goods_secured: physical,
                    })
                  }
                >
                  Оформить прерывание с сохранением товаров
                </button>
              )}
            </details>
          )}
        </>
      )}
      {legacy && (
        <div className="modal-overlay">
          <form
            className="modal work-editor"
            onSubmit={async (e) => {
              e.preventDefault();
              const result = await command('receipt.qc', {
                id: legacy.document_id,
                version: legacy.document_version,
                reason,
                decisions: [
                  {
                    id: legacy.target_id,
                    quantity: releaseQty,
                    quality: decision,
                    state: decision === 'useful' ? 'stock' : 'quarantine',
                    ...(legacy.act_id ? { act_id: legacy.act_id } : {}),
                  },
                ],
              });
              if (result) setLegacy(null);
            }}
          >
            <h2>Решение по карантинному остатку</h2>
            <p>
              {legacy.number} · фактическое количество {legacy.quantity}
            </p>
            <label>
              Количество
              <input
                type="number"
                min="0.000001"
                max={legacy.quantity}
                step="0.000001"
                value={releaseQty}
                onChange={(e) => setReleaseQty(e.target.value)}
                required
              />
            </label>
            <label>
              Результат
              <select value={decision} onChange={(e) => setDecision(e.target.value)}>
                <option value="useful">Годный → складской фонд</option>
                <option value="defective">Брак → оставить в карантине</option>
              </select>
            </label>
            <label>
              Основание
              <textarea
                minLength={3}
                required
                value={reason}
                onChange={(e) => setReason(e.target.value)}
              />
            </label>
            <button className="button primary" disabled={blocked}>
              Применить складское решение
            </button>
            <button type="button" className="button" onClick={() => setLegacy(null)}>
              Закрыть
            </button>
          </form>
        </div>
      )}
    </div>
  );
}
