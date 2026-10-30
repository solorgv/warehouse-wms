import { useEffect, useState, FormEvent } from 'react';
import { Plus, RefreshCw, Settings2 } from 'lucide-react';
import { Row } from '../../shared/lib/model';
import { useOperationCommand } from '../../shared/hooks/useOperationCommand';
import '../../styles/workspaces.css';
import LaborNormEditor from '../workforce/LaborNormEditor';
type Props = {
  data: Row;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => void | Promise<void>;
};
const names: Record<string, string> = {
    quality: 'Контроль качества',
    packing: 'Упаковка и расходники',
    fields: 'Дополнительные поля',
    instructions: 'Услуги и печать',
  },
  actions: Record<string, string> = {
    quality: 'quality.profile.publish',
    packing: 'packing.profile.publish',
    fields: 'catalog.fields.publish',
    instructions: 'instruction.profile.publish',
  };
const defaults: Record<string, Row> = {
  quality: {
    stages: ['inbound'],
    sampling: { mode: 'all', value: '1' },
    max_age_minutes: 1440,
    photo_on_failure: true,
    independent_inspector: false,
    strict_serial_pool: false,
    qualifications: [],
    checklist: [
      {
        code: 'appearance',
        label: 'Внешний вид соответствует',
        type: 'boolean',
        expected: true,
        photo_required: false,
      },
    ],
  },
  packing: {
    materials: [],
    norms: [],
    tolerance: { absolute_g: '5', percent: '3' },
    max_fill_ratio: '1',
    allow_unknown_weight: false,
    allow_unknown_dimensions: false,
  },
  fields: { entity: 'product', fields: [] },
  instructions: { stages: ['packing'], steps: [] },
};
export default function OperatingProfiles({ data, request, onChanged }: Props) {
  const [view, setView] = useState<Row | null>(null),
    [kind, setKind] = useState('quality'),
    [form, setForm] = useState<Row | null>(null),
    [selected, setSelected] = useState<Row | null>(null);
  async function load() {
    const result = await request('operating-profiles');
    setView(result);
    if (!result.kinds.includes(kind)) setKind(result.kinds[0]);
    return result;
  }
  const op = useOperationCommand(data.user.id, 'profiles', request, async () => {
    await load();
    await onChanged();
  });
  useEffect(() => {
    load().catch((e) => op.setError(e.message));
  }, [data.user.id, data.device.server_time]);
  function create() {
    setSelected(null);
    setForm({
      code: '',
      name: '',
      owner_id: data.user.owners[0] || '',
      warehouse_id: data.user.warehouses[0] || '',
      category: '',
      channel: '',
      priority: 0,
      active: true,
      reason: '',
      body: structuredClone(defaults[kind]),
    });
  }
  function edit(row: Row) {
    setSelected(row);
    setForm({ ...row.current.snapshot, reason: '', version: row.version, id: row.id });
  }
  const body = form?.body || {},
    packs = data.products.filter((x: Row) => x.type === 'pack'),
    patch = (key: string, value: any) => setForm((old) => (old ? { ...old, [key]: value } : old)),
    change = (key: string, value: any) => patch('body', { ...body, [key]: value });
  function line(key: string, index: number, values: Row) {
    change(
      key,
      body[key].map((x: Row, i: number) => (i === index ? { ...x, ...values } : x)),
    );
  }
  function remove(key: string, index: number) {
    change(
      key,
      body[key].filter((_: Row, i: number) => i !== index),
    );
  }
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!form) return;
    try {
      const result = await op.run(actions[kind], form);
      if (result) setForm(null);
    } catch {}
  }
  const productSelect = (value: string, changed: (id: string) => void, packOnly = true) => (
    <select required value={value} onChange={(e) => changed(e.target.value)}>
      <option value="">Выберите SKU</option>
      {(packOnly ? packs : data.products)
        .filter((x: Row) => !form?.owner_id || x.owner_id === form.owner_id)
        .map((x: Row) => (
          <option key={x.id} value={x.id}>
            {x.sku} · {x.name}
          </option>
        ))}
    </select>
  );
  return (
    <div className="department-workspace">
      <div className="work-welcome">
        <div>
          <span className="work-kicker">ТЕХНОЛОГИЯ СКЛАДА</span>
          <h2>Правила обработки товаров</h2>
          <p>
            Каждая публикация создаёт новую неизменяемую версию. Открытые документы сохраняют
            назначенные им правила.
          </p>
        </div>
        <button className="button" onClick={() => load().catch((e) => op.setError(e.message))}>
          <RefreshCw size={17} />
          Обновить
        </button>
      </div>
      {op.error && (
        <div className="error" role="alert">
          {op.error}
        </div>
      )}
      {op.message && <div className="work-success">{op.message}</div>}
      {op.pending && !op.busy && (
        <div className="work-attention">
          Подтвердите результат предыдущей публикации.
          <button className="button" onClick={() => op.retry().catch(() => {})}>
            Проверить результат
          </button>
        </div>
      )}
      <div className="work-tabs">
        {view?.kinds.map((id: string) => (
          <button
            key={id}
            className={kind === id ? 'active' : ''}
            onClick={() => {
              setKind(id);
              setForm(null);
            }}
          >
            {names[id]}
          </button>
        ))}
      </div>
      <div className="work-section-title">
        <h3>{names[kind]}</h3>
        {view?.can_publish[kind] && (
          <button className="button primary" onClick={create}>
            <Plus size={17} />
            Создать профиль
          </button>
        )}
      </div>
      <div className="work-job-grid">
        {view?.items
          .filter((x: Row) => x.kind === kind)
          .map((row: Row) => (
            <article className="work-job" key={row.id}>
              <span className={'work-status ' + (row.active ? 'green' : 'amber')}>
                {row.active ? 'Действует' : 'Отключён'} · версия {row.current_revision}
              </span>
              <h4>{row.name}</h4>
              <code>{row.code}</code>
              <p>
                {data.owners.find((x: Row) => x.id === row.owner_id)?.name || 'Все клиенты'} ·{' '}
                {data.warehouses.find((x: Row) => x.id === row.warehouse_id)?.name || 'Все склады'}
              </p>
              <small>
                {row.category || 'Любая категория'} · {row.channel || 'Любой канал'} · приоритет{' '}
                {row.priority}
              </small>
              <small className="work-hash">SHA-256: {row.current.sha256}</small>
              <button className="button" onClick={() => edit(row)}>
                {view?.can_publish[kind]
                  ? 'Открыть / выпустить новую версию'
                  : 'Посмотреть правила'}
              </button>
            </article>
          ))}
      </div>
      {!view?.items.some((x: Row) => x.kind === kind) && (
        <div className="work-empty">
          <Settings2 size={32} />
          <h3>Профили ещё не опубликованы</h3>
          <p>
            Создайте правила для клиента, категории и склада. Совпадающие профили нужно различать
            контекстом или приоритетом.
          </p>
        </div>
      )}
      {form && (
        <div className="modal-overlay">
          <form className="modal work-editor policy-editor" onSubmit={submit}>
            <div className="modal-head">
              <h2>
                {selected ? 'Версия ' + (selected.current_revision + 1) : 'Новый профиль'} ·{' '}
                {names[kind]}
              </h2>
              <button className="button" type="button" onClick={() => setForm(null)}>
                Закрыть
              </button>
            </div>
            <fieldset disabled={!view?.can_publish[kind] || op.busy || !!op.pending}>
              <div className="work-field-row">
                <label>
                  Код
                  <input
                    required
                    minLength={2}
                    pattern="[a-zA-Z0-9_-]{2,80}"
                    value={form.code}
                    onChange={(e) => patch('code', e.target.value)}
                  />
                </label>
                <label>
                  Название
                  <input
                    required
                    minLength={2}
                    value={form.name}
                    onChange={(e) => patch('name', e.target.value)}
                  />
                </label>
              </div>
              <div className="work-field-row">
                <label>
                  Клиент
                  <select
                    disabled={!!selected}
                    value={form.owner_id || ''}
                    onChange={(e) => patch('owner_id', e.target.value)}
                  >
                    {!data.user.owners.length && <option value="">Все клиенты</option>}
                    {data.owners.map((x: Row) => (
                      <option key={x.id} value={x.id}>
                        {x.name}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Склад
                  <select
                    disabled={!!selected}
                    value={form.warehouse_id || ''}
                    onChange={(e) => patch('warehouse_id', e.target.value)}
                  >
                    {!data.user.warehouses.length && <option value="">Все склады</option>}
                    {data.warehouses.map((x: Row) => (
                      <option key={x.id} value={x.id}>
                        {x.name}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              <div className="work-field-row">
                <label>
                  Категория · пусто = любая
                  <input
                    value={form.category}
                    onChange={(e) => patch('category', e.target.value)}
                  />
                </label>
                <label>
                  Канал · пусто = любой
                  <input value={form.channel} onChange={(e) => patch('channel', e.target.value)} />
                </label>
                <label>
                  Приоритет от −100 до 100
                  <input
                    type="number"
                    min={-100}
                    max={100}
                    value={form.priority}
                    onChange={(e) => patch('priority', Number(e.target.value))}
                  />
                </label>
              </div>
              {kind === 'quality' && (
                <>
                  <fieldset>
                    <legend>Этапы контроля</legend>
                    {[
                      ['inbound', 'Приёмка'],
                      ['return', 'Возврат'],
                      ['packing', 'Перед упаковкой'],
                    ].map(([id, name]) => (
                      <label className="work-checkbox" key={id}>
                        <input
                          type="checkbox"
                          checked={body.stages.includes(id)}
                          onChange={(e) =>
                            change(
                              'stages',
                              e.target.checked
                                ? [...body.stages, id]
                                : body.stages.filter((x: string) => x !== id),
                            )
                          }
                        />
                        {name}
                      </label>
                    ))}
                  </fieldset>
                  <div className="work-field-row">
                    <label>
                      Выборка
                      <select
                        value={body.sampling.mode}
                        onChange={(e) =>
                          change('sampling', { ...body.sampling, mode: e.target.value })
                        }
                      >
                        <option value="all">Все единицы</option>
                        <option value="fixed">Не более заданного количества</option>
                        <option value="percent">Процент от количества</option>
                      </select>
                    </label>
                    {body.sampling.mode !== 'all' && (
                      <label>
                        {body.sampling.mode === 'percent' ? 'Процент' : 'Количество образцов'}
                        <input
                          type="number"
                          min="0.000001"
                          max={body.sampling.mode === 'percent' ? 100 : undefined}
                          step="any"
                          value={body.sampling.value}
                          onChange={(e) =>
                            change('sampling', { ...body.sampling, value: e.target.value })
                          }
                        />
                      </label>
                    )}
                    <label>
                      Срок действия акта, мин
                      <input
                        type="number"
                        min={1}
                        max={43200}
                        value={body.max_age_minutes}
                        onChange={(e) => change('max_age_minutes', Number(e.target.value))}
                      />
                    </label>
                  </div>
                  {[
                    ['photo_on_failure', 'Фото при несоответствии'],
                    ['independent_inspector', 'Контролёр не выполнял исходную операцию'],
                    ['strict_serial_pool', 'Только экземпляры из объявленного пула'],
                  ].map(([id, label]) => (
                    <label key={id} className="work-checkbox">
                      <input
                        type="checkbox"
                        checked={body[id]}
                        onChange={(e) => change(id, e.target.checked)}
                      />
                      {label}
                    </label>
                  ))}
                  <label>
                    Допуски контролёра через запятую
                    <input
                      value={body.qualifications.join(', ')}
                      onChange={(e) =>
                        change(
                          'qualifications',
                          e.target.value
                            .split(',')
                            .map((x) => x.trim())
                            .filter(Boolean),
                        )
                      }
                    />
                  </label>
                  <h3>Проверки</h3>
                  {body.checklist.map((check: Row, i: number) => (
                    <section className="policy-line" key={i}>
                      <div className="work-field-row">
                        <label>
                          Код
                          <input
                            required
                            value={check.code}
                            onChange={(e) => line('checklist', i, { code: e.target.value })}
                          />
                        </label>
                        <label>
                          Название
                          <input
                            required
                            value={check.label}
                            onChange={(e) => line('checklist', i, { label: e.target.value })}
                          />
                        </label>
                        <label>
                          Тип
                          <select
                            value={check.type}
                            onChange={(e) =>
                              line('checklist', i, {
                                type: e.target.value,
                                expected: e.target.value === 'boolean' ? true : null,
                                options: [],
                              })
                            }
                          >
                            <option value="boolean">Да / нет</option>
                            <option value="decimal">Число</option>
                            <option value="text">Описание</option>
                            <option value="choice">Вариант</option>
                          </select>
                        </label>
                      </div>
                      {check.type === 'boolean' && (
                        <label>
                          Ожидаемый ответ
                          <select
                            value={String(check.expected)}
                            onChange={(e) =>
                              line('checklist', i, { expected: e.target.value === 'true' })
                            }
                          >
                            <option value="true">Да</option>
                            <option value="false">Нет</option>
                          </select>
                        </label>
                      )}
                      {check.type === 'decimal' && (
                        <div className="work-field-row">
                          <label>
                            Минимум
                            <input
                              type="number"
                              step="any"
                              value={check.min ?? ''}
                              onChange={(e) =>
                                line('checklist', i, {
                                  min: e.target.value === '' ? undefined : e.target.value,
                                })
                              }
                            />
                          </label>
                          <label>
                            Максимум
                            <input
                              type="number"
                              step="any"
                              value={check.max ?? ''}
                              onChange={(e) =>
                                line('checklist', i, {
                                  max: e.target.value === '' ? undefined : e.target.value,
                                })
                              }
                            />
                          </label>
                        </div>
                      )}
                      {check.type === 'choice' && (
                        <>
                          <label>
                            Варианты через точку с запятой
                            <input
                              value={(check.options || []).join(';')}
                              onChange={(e) =>
                                line('checklist', i, { options: e.target.value.split(';') })
                              }
                            />
                          </label>
                          <label>
                            Годный результат
                            <select
                              value={check.expected || ''}
                              onChange={(e) =>
                                line('checklist', i, { expected: e.target.value || null })
                              }
                            >
                              <option value="">Любой из вариантов</option>
                              {check.options.map((x: string) => (
                                <option key={x}>{x}</option>
                              ))}
                            </select>
                          </label>
                        </>
                      )}
                      <label className="work-checkbox">
                        <input
                          type="checkbox"
                          checked={check.photo_required}
                          onChange={(e) =>
                            line('checklist', i, { photo_required: e.target.checked })
                          }
                        />
                        Обязательно фото
                      </label>
                      <button
                        type="button"
                        className="button"
                        onClick={() => remove('checklist', i)}
                      >
                        Убрать проверку
                      </button>
                    </section>
                  ))}
                  <button
                    type="button"
                    className="button"
                    onClick={() =>
                      change('checklist', [
                        ...body.checklist,
                        {
                          code: 'check_' + (body.checklist.length + 1),
                          label: 'Новая проверка',
                          type: 'boolean',
                          expected: true,
                          photo_required: false,
                        },
                      ])
                    }
                  >
                    Добавить проверку
                  </button>
                </>
              )}
              {kind === 'fields' && (
                <>
                  <label>
                    Объект
                    <select value={body.entity} onChange={(e) => change('entity', e.target.value)}>
                      <option value="product">Товар</option>
                      <option value="receipt">Поставка</option>
                      <option value="order">Заказ</option>
                    </select>
                  </label>
                  {body.fields.map((field: Row, i: number) => (
                    <section className="policy-line" key={i}>
                      <div className="work-field-row">
                        <label>
                          Код
                          <input
                            required
                            value={field.code}
                            onChange={(e) => line('fields', i, { code: e.target.value })}
                          />
                        </label>
                        <label>
                          Название
                          <input
                            required
                            value={field.label}
                            onChange={(e) => line('fields', i, { label: e.target.value })}
                          />
                        </label>
                        <label>
                          Тип
                          <select
                            value={field.type}
                            onChange={(e) =>
                              line('fields', i, { type: e.target.value, options: [] })
                            }
                          >
                            {[
                              ['text', 'Текст'],
                              ['decimal', 'Дробное число'],
                              ['integer', 'Целое число'],
                              ['boolean', 'Да / нет'],
                              ['date', 'Дата'],
                              ['choice', 'Один вариант'],
                              ['multi_choice', 'Несколько вариантов'],
                            ].map(([id, name]) => (
                              <option key={id} value={id}>
                                {name}
                              </option>
                            ))}
                          </select>
                        </label>
                      </div>
                      {['choice', 'multi_choice'].includes(field.type) && (
                        <label>
                          Варианты через точку с запятой
                          <input
                            value={(field.options || []).join(';')}
                            onChange={(e) =>
                              line('fields', i, { options: e.target.value.split(';') })
                            }
                          />
                        </label>
                      )}
                      {['decimal', 'integer'].includes(field.type) && (
                        <div className="work-field-row">
                          <label>
                            Минимум
                            <input
                              type="number"
                              step="any"
                              value={field.min ?? ''}
                              onChange={(e) =>
                                line('fields', i, {
                                  min: e.target.value === '' ? undefined : e.target.value,
                                })
                              }
                            />
                          </label>
                          <label>
                            Максимум
                            <input
                              type="number"
                              step="any"
                              value={field.max ?? ''}
                              onChange={(e) =>
                                line('fields', i, {
                                  max: e.target.value === '' ? undefined : e.target.value,
                                })
                              }
                            />
                          </label>
                        </div>
                      )}
                      <label className="work-checkbox">
                        <input
                          type="checkbox"
                          checked={field.required}
                          onChange={(e) => line('fields', i, { required: e.target.checked })}
                        />
                        Обязательно при сохранении
                      </label>
                      <button type="button" className="button" onClick={() => remove('fields', i)}>
                        Убрать поле
                      </button>
                    </section>
                  ))}
                  <button
                    type="button"
                    className="button"
                    onClick={() =>
                      change('fields', [
                        ...body.fields,
                        {
                          code: 'field_' + (body.fields.length + 1),
                          label: 'Новое поле',
                          type: 'text',
                          required: false,
                        },
                      ])
                    }
                  >
                    Добавить поле
                  </button>
                </>
              )}
              {kind === 'packing' && (
                <>
                  <h3>Разрешённые упаковки</h3>
                  <p>
                    Масса тары — собранная пустая упаковка с обычными расходниками. Габариты —
                    внутренние, в миллиметрах.
                  </p>
                  {body.materials.map((material: Row, i: number) => (
                    <section className="policy-line" key={i}>
                      <label>
                        Упаковочный материал
                        {productSelect(material.product_id, (id) =>
                          line('materials', i, { product_id: id }),
                        )}
                      </label>
                      <div className="work-field-row">
                        {[
                          ['inner_length_mm', 'Длина, мм'],
                          ['inner_width_mm', 'Ширина, мм'],
                          ['inner_height_mm', 'Высота, мм'],
                          ['tare_g', 'Тара, г'],
                          ['max_weight_g', 'Предельный брутто, г'],
                        ].map(([key, label]) => (
                          <label key={key}>
                            {label}
                            <input
                              required
                              type="number"
                              min={key === 'tare_g' ? 0 : 1}
                              value={material[key]}
                              onChange={(e) => line('materials', i, { [key]: e.target.value })}
                            />
                          </label>
                        ))}
                      </div>
                      <button
                        type="button"
                        className="button"
                        onClick={() => remove('materials', i)}
                      >
                        Убрать упаковку
                      </button>
                    </section>
                  ))}
                  <button
                    type="button"
                    className="button"
                    onClick={() =>
                      change('materials', [
                        ...body.materials,
                        {
                          product_id: '',
                          inner_length_mm: 300,
                          inner_width_mm: 200,
                          inner_height_mm: 150,
                          tare_g: '80',
                          max_weight_g: '10000',
                        },
                      ])
                    }
                  >
                    Добавить упаковку
                  </button>
                  <div className="work-field-row">
                    <label>
                      Допуск веса, г
                      <input
                        type="number"
                        min={0}
                        value={body.tolerance.absolute_g}
                        onChange={(e) =>
                          change('tolerance', { ...body.tolerance, absolute_g: e.target.value })
                        }
                      />
                    </label>
                    <label>
                      Допуск, %
                      <input
                        type="number"
                        min={0}
                        max={100}
                        step="any"
                        value={body.tolerance.percent}
                        onChange={(e) =>
                          change('tolerance', { ...body.tolerance, percent: e.target.value })
                        }
                      />
                    </label>
                    <label>
                      Коэффициент заполнения
                      <input
                        type="number"
                        min="0.01"
                        max={1}
                        step="0.01"
                        value={body.max_fill_ratio}
                        onChange={(e) => change('max_fill_ratio', e.target.value)}
                      />
                    </label>
                  </div>
                  {[
                    [
                      'allow_unknown_weight',
                      'Разрешить товар без каталожного веса (предельный брутто всё равно проверяется)',
                    ],
                    ['allow_unknown_dimensions', 'Разрешить товар без каталожных габаритов'],
                  ].map(([key, label]) => (
                    <label className="work-checkbox" key={key}>
                      <input
                        type="checkbox"
                        checked={body[key]}
                        onChange={(e) => change(key, e.target.checked)}
                      />
                      {label}
                    </label>
                  ))}
                  <h3>Дополнительные расходники</h3>
                  {body.norms.map((norm: Row, i: number) => (
                    <section className="policy-line" key={i}>
                      {productSelect(norm.product_id, (id) => line('norms', i, { product_id: id }))}
                      <div className="work-field-row">
                        <label>
                          Расход
                          <select
                            value={norm.mode}
                            onChange={(e) => line('norms', i, { mode: e.target.value })}
                          >
                            <option value="norm">Автосписание по норме</option>
                            <option value="fact">Фактический скан</option>
                          </select>
                        </label>
                        <label>
                          Основание
                          <select
                            value={norm.basis}
                            onChange={(e) => line('norms', i, { basis: e.target.value })}
                          >
                            <option value="per_place">На коробку</option>
                            <option value="per_item">На единицу товара</option>
                          </select>
                        </label>
                        <label>
                          Количество
                          <input
                            type="number"
                            min="0.000001"
                            step="any"
                            value={norm.quantity}
                            onChange={(e) => line('norms', i, { quantity: e.target.value })}
                          />
                        </label>
                      </div>
                      <button type="button" className="button" onClick={() => remove('norms', i)}>
                        Убрать расходник
                      </button>
                    </section>
                  ))}
                  <button
                    type="button"
                    className="button"
                    onClick={() =>
                      change('norms', [
                        ...body.norms,
                        { product_id: '', basis: 'per_place', mode: 'norm', quantity: '1' },
                      ])
                    }
                  >
                    Добавить расходник
                  </button>
                </>
              )}
              {kind === 'instructions' && (
                <>
                  <p>
                    Этап: упаковка. Обязательные шаги проверяются перед закрытием места или заказа.
                  </p>
                  {body.steps.map((step: Row, i: number) => (
                    <section className="policy-line" key={i}>
                      <div className="work-field-row">
                        <label>
                          Код
                          <input
                            required
                            value={step.code}
                            onChange={(e) => line('steps', i, { code: e.target.value })}
                          />
                        </label>
                        <label>
                          Название
                          <input
                            required
                            value={step.name}
                            onChange={(e) => line('steps', i, { name: e.target.value })}
                          />
                        </label>
                        <label>
                          Операция
                          <select
                            value={step.kind}
                            onChange={(e) => line('steps', i, { kind: e.target.value })}
                          >
                            <option value="service">Услуга / действие</option>
                            <option value="print">Персональная печать</option>
                            <option value="advertising">Рекламное вложение</option>
                          </select>
                        </label>
                        <label>
                          На что выполнять
                          <select
                            value={step.scope}
                            onChange={(e) => line('steps', i, { scope: e.target.value })}
                          >
                            <option value="order">Один раз на заказ</option>
                            <option value="product">На товарную позицию</option>
                            <option value="place">На каждую коробку</option>
                          </select>
                        </label>
                      </div>
                      <label>
                        Инструкция
                        <textarea
                          required
                          minLength={3}
                          value={step.sop}
                          onChange={(e) => line('steps', i, { sop: e.target.value })}
                        />
                      </label>
                      {step.kind === 'print' && (
                        <label>
                          Текст печати · переменные:{' '}
                          {'{order_number}, {recipient}, {sku}, {product_name}'}
                          <textarea
                            required
                            value={step.template || ''}
                            onChange={(e) => line('steps', i, { template: e.target.value })}
                          />
                        </label>
                      )}
                      {step.kind === 'advertising' && (
                        <>
                          <label>
                            SKU вложения
                            {productSelect(
                              step.product_id || '',
                              (id) => line('steps', i, { product_id: id }),
                              false,
                            )}
                          </label>
                          <label>
                            Количество
                            <input
                              type="number"
                              min="0.000001"
                              step="any"
                              value={step.quantity || '1'}
                              onChange={(e) => line('steps', i, { quantity: e.target.value })}
                            />
                          </label>
                        </>
                      )}
                      {[
                        ['required', 'Обязательное выполнение'],
                        ['photo_required', 'Обязательно фото результата'],
                      ].map(([key, label]) => (
                        <label className="work-checkbox" key={key}>
                          <input
                            type="checkbox"
                            checked={step[key]}
                            onChange={(e) => line('steps', i, { [key]: e.target.checked })}
                          />
                          {label}
                        </label>
                      ))}
                      <button type="button" className="button" onClick={() => remove('steps', i)}>
                        Убрать шаг
                      </button>
                    </section>
                  ))}
                  <button
                    type="button"
                    className="button"
                    onClick={() =>
                      change('steps', [
                        ...body.steps,
                        {
                          code: 'step_' + (body.steps.length + 1),
                          name: 'Новая операция',
                          kind: 'service',
                          scope: 'order',
                          required: true,
                          photo_required: false,
                          sop: '',
                        },
                      ])
                    }
                  >
                    Добавить операцию
                  </button>
                </>
              )}
              <label className="work-checkbox">
                <input
                  type="checkbox"
                  checked={form.active}
                  onChange={(e) => patch('active', e.target.checked)}
                />
                Профиль действует для новых документов
              </label>
              <label>
                Основание публикации
                <input
                  required
                  minLength={3}
                  value={form.reason}
                  onChange={(e) => patch('reason', e.target.value)}
                />
              </label>
              <button className="button primary">
                Опубликовать версию {selected ? selected.current_revision + 1 : 1}
              </button>
            </fieldset>
          </form>
        </div>
      )}
      {data.permissions.includes('labor.norm.manage') && (
        <LaborNormEditor data={data} request={request} onChanged={onChanged} />
      )}
    </div>
  );
}
