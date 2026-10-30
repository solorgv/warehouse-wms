import { useEffect, useState } from 'react';
import { Row, date } from '../../shared/lib/model';
import '../../styles/workspaces.css';
type Props = {
  session: Row;
  place?: Row;
  data: Row;
  request: (path: string, body?: Row) => Promise<any>;
  execute: (payload: Row) => Promise<any>;
  disabled: boolean;
};
export default function PackingInstructions({
  session,
  place,
  data,
  request,
  execute,
  disabled,
}: Props) {
  const [view, setView] = useState<Row | null>(null),
    [error, setError] = useState(''),
    [drafts, setDrafts] = useState<Record<string, Row>>({}),
    [photos, setPhotos] = useState<Row[]>([]),
    [refreshKey, setRefreshKey] = useState(0),
    [uploadBusy, setUploadBusy] = useState(false);
  useEffect(() => {
    let current = true;
    request(
      'instructions?document_id=' +
        encodeURIComponent(session.document_id) +
        '&session_id=' +
        encodeURIComponent(session.id) +
        (place ? '&place_id=' + encodeURIComponent(place.id) : ''),
    )
      .then((result) => {
        if (current) setView(result);
      })
      .catch((e) => {
        if (current) setError(e.message);
      });
    if (data.permissions.includes('media.read'))
      request('media?entity_type=document&entity_id=' + encodeURIComponent(session.document_id))
        .then((result) => {
          if (current) setPhotos(result.items || []);
        })
        .catch((e) => {
          if (current) setError(e.message);
        });
    return () => {
      current = false;
    };
  }, [session.id, session.version, place?.id, request, refreshKey]);
  function key(req: Row) {
    return req.profile.version_id + ':' + req.step.code + ':' + req.scope_key;
  }
  function change(req: Row, values: Row) {
    setDrafts((old) => ({ ...old, [key(req)]: { ...(old[key(req)] || {}), ...values } }));
  }
  async function run(req: Row, action: string, extra: Row = {}) {
    const draft = drafts[key(req)] || {};
    const result = await execute({
      action,
      id: session.id,
      document_id: session.document_id,
      session_id: session.id,
      session_version: session.version,
      ...(place ? { place_id: place.id } : {}),
      profile_version_id: req.profile.version_id,
      code: req.step.code,
      scope_key: req.scope_key,
      ...draft,
      ...extra,
    });
    if (result) {
      setRefreshKey((value) => value + 1);
      if (action === 'instruction.print.prepare' && result.id) change(req, { job_id: result.id });
    }
    if (result && action !== 'instruction.print.prepare')
      change(req, { physical_confirmed: false, barcode: '', reason: '' });
    return result;
  }
  async function upload(req: Row, file: File) {
    if (file.size > 8000000) {
      setError('Фото должно быть не больше 8 МБ');
      return;
    }
    setUploadBusy(true);
    try {
      const content = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(',')[1]);
        reader.onerror = reject;
        reader.readAsDataURL(file);
      });
      const result = await execute({
        action: 'media.upload',
        id: session.id,
        entity_type: 'document',
        entity_id: session.document_id,
        category: 'photo',
        name: file.name,
        caption: 'Результат операции: ' + req.step.name,
        data: content,
      });
      if (result?.id) {
        change(req, {
          photo_ids: [...new Set([...(drafts[key(req)]?.photo_ids || []), result.id])],
        });
        setRefreshKey((value) => value + 1);
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setUploadBusy(false);
    }
  }
  if (error)
    return (
      <div className="error" role="alert">
        {error}
      </div>
    );
  if (!view?.items.length) return null;
  const complete = (req: Row) =>
    req.step.kind === 'advertising'
      ? !!req.current_placements?.length || !!req.placed_elsewhere?.length
      : !!req.run;
  const next = view.items.find((req: Row) => !complete(req));
  return (
    <section className="card work-form packing-instructions">
      <h3>Обязательные операции и вложения</h3>
      <p>
        Печать подтверждается кодом на бумаге. Рекламные вложения списываются по фактическому скану
        и закрепляются за выбранной коробкой.
      </p>
      {view.items.map((req: Row) => {
        const draft = drafts[key(req)] || {},
          step = req.step,
          stocks = (view.stocks || []).filter((x: Row) => x.product_id === step.product_id),
          isAd = step.kind === 'advertising',
          done =
            (!!req.run && !isAd) ||
            (isAd && !!req.placed_elsewhere?.length && !req.current_placements?.length);
        return (
          <details
            className="instruction-disclosure"
            key={key(req)}
            open={!!next && key(next) === key(req)}
          >
            <summary>
              <b>{step.name}</b>
              <span className={'work-status ' + (complete(req) ? 'green' : 'amber')}>
                {complete(req)
                  ? 'Выполнено'
                  : next && key(next) === key(req)
                    ? 'Следующий шаг'
                    : 'Ожидает выполнения'}
              </span>
            </summary>
            <fieldset className="policy-line" disabled={disabled || uploadBusy}>
              <legend>
                {step.name} · {step.required ? 'Обязательно' : 'По необходимости'}
              </legend>
              <small>
                {req.profile_name} · v{req.profile.revision} ·{' '}
                {step.scope === 'order'
                  ? 'На заказ'
                  : step.scope === 'place'
                    ? 'На эту коробку'
                    : 'На товарную позицию'}
              </small>
              <p className="instruction-sop">{step.sop}</p>
              {done ? (
                <div className="work-success">
                  {isAd
                    ? 'Вложение уже подтверждено в коробке ' + req.placed_elsewhere[0].barcode
                    : 'Выполнено · ' + date(req.run.created) + ' · ' + req.run.created_by}
                </div>
              ) : (
                <>
                  {step.kind === 'print' && (
                    <>
                      <button
                        type="button"
                        className="button"
                        onClick={() => run(req, 'instruction.print.prepare')}
                      >
                        Подготовить персональную печатную форму
                      </button>
                      {req.print_jobs
                        .filter((x: Row) => !x.confirmed_run_id)
                        .map((job: Row) => (
                          <div className="work-device" key={job.id}>
                            <a
                              className="button"
                              href={'/api/instructions/print/' + job.id}
                              target="_blank"
                              rel="noreferrer"
                            >
                              Открыть форму и распечатать
                            </a>
                            <label className="work-checkbox">
                              <input
                                type="radio"
                                name={'job-' + key(req)}
                                checked={draft.job_id === job.id}
                                onChange={() => change(req, { job_id: job.id })}
                              />
                              Подтверждаю этот документ
                            </label>
                            <small>{job.barcode}</small>
                          </div>
                        ))}
                      <label>
                        Скан кода с напечатанного документа
                        <input
                          aria-label={'Скан печати ' + step.name}
                          autoComplete="off"
                          value={draft.barcode || ''}
                          onChange={(e) => change(req, { barcode: e.target.value })}
                        />
                      </label>
                    </>
                  )}
                  {isAd && (
                    <>
                      <label>
                        Источник вложения
                        <select
                          value={draft.run_id ? 'reusable:' + draft.run_id : draft.stock_id || ''}
                          onChange={(e) => {
                            const value = e.target.value;
                            change(
                              req,
                              value.startsWith('reusable:')
                                ? { run_id: value.slice(9), stock_id: '' }
                                : { stock_id: value, run_id: '' },
                            );
                          }}
                        >
                          <option value="">Выберите остаток или ранее выданное вложение</option>
                          {stocks.map((x: Row) => (
                            <option key={x.id} value={x.id}>
                              Со склада: {x.code} · {x.lot || 'без партии'} · доступно {x.available}
                            </option>
                          ))}
                          {req.reusable_runs.map((x: Row) => (
                            <option key={x.id} value={'reusable:' + x.id}>
                              Ранее выдано: {x.snapshot.issued.sku} · {x.snapshot.issued.quantity} ·{' '}
                              {date(x.created)}
                            </option>
                          ))}
                        </select>
                      </label>
                      <small>
                        По инструкции:{' '}
                        {data.products.find((x: Row) => x.id === step.product_id)?.name ||
                          step.product_id}{' '}
                        · {step.quantity} шт.
                      </small>
                      <div className="work-field-row">
                        <label>
                          Фактический скан вложения
                          <input
                            autoComplete="off"
                            value={draft.barcode || ''}
                            onChange={(e) => change(req, { barcode: e.target.value })}
                          />
                        </label>
                        {!draft.run_id && (
                          <label>
                            Скан адреса источника
                            <input
                              autoComplete="off"
                              value={draft.location_barcode || ''}
                              onChange={(e) => change(req, { location_barcode: e.target.value })}
                            />
                          </label>
                        )}
                      </div>
                      {req.current_placements?.map((x: Row) => (
                        <div className="work-success" key={x.id}>
                          <b>Вложение подтверждено в этой коробке</b>
                          <button
                            type="button"
                            className="button"
                            disabled={!draft.physical_confirmed || !draft.barcode || !draft.reason}
                            onClick={() => run(req, 'instruction.unplace', { run_id: x.run_id })}
                          >
                            Изъять по скану без возврата в складской остаток
                          </button>
                        </div>
                      ))}
                      {!place && (
                        <div className="work-attention">
                          Выберите коробку и отсканируйте её состав, чтобы закрепить вложение.
                        </div>
                      )}
                    </>
                  )}
                  {step.photo_required && (
                    <>
                      <label>
                        Новое фото результата
                        <input
                          type="file"
                          accept="image/jpeg,image/png,image/webp"
                          onChange={(e) => {
                            const file = e.target.files?.[0];
                            if (file) upload(req, file);
                            e.target.value = '';
                          }}
                        />
                      </label>
                      {photos.map((photo) => (
                        <label className="work-checkbox" key={photo.id}>
                          <input
                            type="checkbox"
                            checked={(draft.photo_ids || []).includes(photo.id)}
                            onChange={(e) =>
                              change(req, {
                                photo_ids: e.target.checked
                                  ? [...(draft.photo_ids || []), photo.id]
                                  : (draft.photo_ids || []).filter((id: string) => id !== photo.id),
                              })
                            }
                          />
                          {photo.name}
                        </label>
                      ))}
                    </>
                  )}
                  <label>
                    Результат / основание
                    <input
                      value={draft.reason || ''}
                      onChange={(e) => change(req, { reason: e.target.value })}
                    />
                  </label>
                  <label className="work-checkbox">
                    <input
                      type="checkbox"
                      checked={draft.physical_confirmed || false}
                      onChange={(e) => change(req, { physical_confirmed: e.target.checked })}
                    />
                    {isAd
                      ? 'Вложение физически находится в выбранной коробке'
                      : step.kind === 'print'
                        ? 'Документ напечатан и вложен в заказ'
                        : 'Операция фактически выполнена по инструкции'}
                  </label>
                  <button
                    type="button"
                    className="button primary"
                    disabled={
                      !draft.physical_confirmed ||
                      !draft.reason ||
                      (isAd && (!place || !draft.barcode)) ||
                      (step.kind === 'print' && (!draft.job_id || !draft.barcode))
                    }
                    onClick={() =>
                      run(req, isAd && draft.run_id ? 'instruction.place' : 'instruction.complete')
                    }
                  >
                    {isAd && draft.run_id
                      ? 'Подтвердить перенос выданного вложения'
                      : 'Подтвердить фактическое выполнение'}
                  </button>
                </>
              )}
            </fieldset>
          </details>
        );
      })}
    </section>
  );
}
