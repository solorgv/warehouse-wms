import { useEffect, useState } from 'react';
import { Row } from '../lib/model';
import { TypedFields } from '../../features/catalog/ProductGovernance';
import { useOperationCommand } from '../hooks/useOperationCommand';
type Props = {
  document: Row;
  data: Row;
  request: (path: string, body?: Row) => Promise<any>;
  onChanged: () => void | Promise<void>;
};
export default function DocumentFields({ document: doc, data, request, onChanged }: Props) {
  const [view, setView] = useState<Row | null>(null),
    [values, setValues] = useState<Row>({}),
    [editing, setEditing] = useState(false);
  async function load() {
    const result = await request('field-schema?document_id=' + encodeURIComponent(doc.id));
    setView(result);
    setValues(result.values || {});
  }
  const op = useOperationCommand(data.user.id, 'document-fields', request, async () => {
    await load();
    await onChanged();
  });
  useEffect(() => {
    load().catch((e) => op.setError(e.message));
  }, [doc.id, doc.version]);
  if (!view?.schema) return null;
  return (
    <section className="card work-form">
      <h3>Дополнительные поля документа · версия {view.reference.revision}</h3>
      {op.error && <div className="error">{op.error}</div>}
      {op.pending && !op.busy && (
        <button className="button" onClick={() => op.retry().catch(() => {})}>
          Подтвердить сохранённую операцию
        </button>
      )}
      <form
        className="work-form"
        onSubmit={async (e) => {
          e.preventDefault();
          try {
            const result = await op.run(doc.kind + '.fields.save', {
              id: doc.id,
              version: view.version,
              custom: values,
            });
            if (result) setEditing(false);
          } catch {}
        }}
      >
        <TypedFields
          fields={view.schema.fields}
          values={values}
          onChange={setValues}
          disabled={!editing || op.busy || !!op.pending}
        />
        {data.permissions.includes(doc.kind + '.write') &&
          !['completed', 'shipped', 'canceled', 'partially_canceled', 'partially_shipped'].includes(
            doc.status,
          ) &&
          (editing ? (
            <button className="button primary" disabled={op.busy || !!op.pending}>
              Сохранить поля документа
            </button>
          ) : (
            <button type="button" className="button" onClick={() => setEditing(true)}>
              Дополнить поля
            </button>
          ))}
      </form>
    </section>
  );
}
