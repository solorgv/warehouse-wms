import { createContext, useContext, useState } from 'react';
import { ScanLine } from 'lucide-react';
import { uniqueCodes, type ScanChoice } from './scanSimulation';
import './scan-simulator.css';

export const ScannerContext = createContext(true);

export function ScannerMode({
  simulated,
  onChange,
}: {
  simulated: boolean;
  onChange: (value: boolean) => void;
}) {
  return (
    <section className="scanner-mode" aria-label="Способ ввода сканера">
      <ScanLine size={23} />
      <div>
        <b>{simulated ? 'ТСД на экране' : 'Сканер с клавиатурным вводом'}</b>
        <p>
          {simulated
            ? 'Выберите код рядом с полем и нажмите «Ввести код». Затем подтвердите операцию обычной кнопкой. Данные сохраняются в этой базе.'
            : 'Введите код или используйте сканер с завершением Enter. Сервер проверяет каждую операцию.'}{' '}
          <a href="/help/screen-tsd.html" target="warehouse-guide">
            Порядок действий
          </a>
        </p>
      </div>
      <button className="button" onClick={() => onChange(!simulated)} type="button">
        {simulated ? 'Ввод с клавиатуры' : 'Включить ТСД на экране'}
      </button>
    </section>
  );
}

/** Supplies input only. Never posts commands, invents stock or skips a process step. */
export default function ScanSimulator({
  label,
  choices,
  onScan,
  disabled = false,
}: {
  label: string;
  choices: ScanChoice[];
  onScan: (code: string) => void;
  disabled?: boolean;
}) {
  const simulated = useContext(ScannerContext);
  const [selected, setSelected] = useState('');
  if (!simulated) return null;
  const codes = uniqueCodes(choices);
  const code = codes.some((c) => c.code === selected) ? selected : codes[0]?.code || '';
  return (
    <span className="scan-simulator">
      <span className="scan-simulator-label">
        <ScanLine size={14} /> ТСД на экране
      </span>
      {codes.length ? (
        <span className="scan-simulator-controls">
          <select
            aria-label={'Код для симуляции: ' + label}
            value={code}
            disabled={disabled}
            onChange={(e) => setSelected(e.target.value)}
          >
            {codes.map((choice) => (
              <option value={choice.code} key={choice.code}>
                {choice.label}
              </option>
            ))}
          </select>
          <button
            className="button"
            type="button"
            disabled={disabled || !code}
            onClick={() => onScan(code)}
          >
            Ввести код
          </button>
        </span>
      ) : (
        <small>Нет доступных кодов. Введите фактический код в поле выше.</small>
      )}
    </span>
  );
}
