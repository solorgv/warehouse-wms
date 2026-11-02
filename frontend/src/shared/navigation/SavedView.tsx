import { useState } from 'react';
import { Row } from '../lib/model';

export default function SavedView({
  userId,
  page,
  value,
  apply,
}: {
  userId: string;
  page: string;
  value: Row;
  apply: (value: Row) => void;
}) {
  const key = 'wos:saved-view:v1:' + userId + ':' + page;
  const [message, setMessage] = useState('');
  function save() {
    try {
      localStorage.setItem(key, JSON.stringify(value));
      setMessage('Фильтры сохранены для этого раздела');
    } catch {
      setMessage('Браузер не разрешил сохранить фильтры');
    }
  }
  function restore() {
    try {
      const saved = JSON.parse(localStorage.getItem(key) || 'null');
      if (saved && typeof saved === 'object' && !Array.isArray(saved)) {
        apply(saved);
        setMessage('Фильтры восстановлены');
      } else setMessage('Сначала сохраните фильтры этого раздела');
    } catch {
      setMessage('Сохранённые фильтры недоступны');
    }
  }
  return (
    <div className="saved-view">
      <button type="button" className="text-button" onClick={save}>
        Сохранить поиск и область
      </button>
      <button type="button" className="text-button" onClick={restore}>
        Восстановить мой вид
      </button>
      {message && <small role="status">{message}</small>}
    </div>
  );
}
