import React from 'react';
import './guide-role-entry.css';

export type GuideContext = { role: string; section: string; scenario: string };

export function readGuideContext(sections: readonly string[]): GuideContext | null {
  const params = new URLSearchParams(location.search);
  const role = params.get('guide_role') || '';
  const section = params.get('guide_section') || '';
  const scenario = params.get('guide_scenario') || '';
  if (!/^[a-z_]{2,40}$/.test(role) || !sections.includes(section)) return null;
  return { role, section, scenario: /^[a-z0-9-]{1,80}$/.test(scenario) ? scenario : '' };
}

export default function GuideRoleEntry({
  expectedRole,
  currentRole,
  section,
  sameRole,
  busy,
  error,
  scenario,
  onSwitch,
  onStay,
}: {
  expectedRole: string;
  currentRole: string;
  section: string;
  sameRole: boolean;
  busy: boolean;
  error: string;
  scenario: string;
  onSwitch: () => void;
  onStay: () => void;
}) {
  return (
    <main className="guide-role-entry">
      <section>
        <span className="eyebrow">Переход из инструкции</span>
        <h1>{sameRole ? 'Проверьте доступ к разделу' : 'Для этого шага нужна другая роль'}</h1>
        <p>
          Раздел: <strong>{section}</strong>
        </p>
        <dl>
          <div>
            <dt>Роль для шага</dt>
            <dd>{expectedRole}</dd>
          </div>
          <div>
            <dt>Сейчас вы вошли как</dt>
            <dd>{currentRole}</dd>
          </div>
        </dl>
        <p>
          {sameRole
            ? 'Название роли совпадает, но раздел ограничен вашим рабочим профилем или персональными правами. Попросите руководителя проверить назначение отдела, склада и прав.'
            : 'Нажмите «Выбрать нужную роль», затем подтвердите вход на обычном экране. После входа откроется выбранный раздел.'}
        </p>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <div className="guide-role-actions">
          {!sameRole && (
            <button className="button primary" disabled={busy} onClick={onSwitch}>
              {busy ? 'Открываем вход…' : 'Выбрать нужную роль'}
            </button>
          )}
          <button className="button" disabled={busy} onClick={onStay}>
            Остаться в текущем профиле
          </button>
          <a
            href={
              '/help/system-walkthrough.html' + (scenario ? '#' + encodeURIComponent(scenario) : '')
            }
          >
            Вернуться к инструкции
          </a>
        </div>
        <small>
          Ссылка не меняет ваши права и не выполняет складских операций. Вкладки WMS используют
          общий сеанс входа.
        </small>
      </section>
    </main>
  );
}
