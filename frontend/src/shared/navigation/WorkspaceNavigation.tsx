import { useState, type ElementType } from 'react';
import { Search, ScanLine, ArrowUpRight, BookOpen } from 'lucide-react';
import './workspace-navigation.css';

type Item = readonly [string, string, ElementType, string];
const groups = [
  {
    title: 'Ежедневная работа',
    pages: [
      'work',
      'dashboard',
      'receipts',
      'orders',
      'tasks',
      'clusters',
      'packing',
      'handover',
      'shipments',
      'shipping',
    ],
  },
  {
    title: 'Товары и хранение',
    pages: ['products', 'stock', 'locations', 'containers', 'parties', 'kits'],
  },
  {
    title: 'Проверки и исключения',
    pages: [
      'quality',
      'unknown',
      'returns',
      'disposition',
      'inventory',
      'unit-inventory',
      'claims',
      'services',
    ],
  },
  {
    title: 'Управление',
    pages: [
      'staff',
      'reports',
      'billing',
      'policies',
      'users',
      'access',
      'integrations',
      'audit',
      'settings',
      'verification',
    ],
  },
];
export default function WorkspaceNavigation({
  items,
  page,
  navigate,
  badgeCount,
  canScan,
}: {
  items: readonly Item[];
  page: string;
  navigate: (page: string) => void;
  badgeCount: (page: string) => number;
  canScan: boolean;
}) {
  const [search, setSearch] = useState('');
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const filtered = items.filter(([, label]) =>
    label.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()),
  );
  const button = ([id, label, Icon]: Item) => (
    <button
      key={id}
      className={page === id ? 'active' : ''}
      aria-current={page === id ? 'page' : undefined}
      onClick={() => navigate(id)}
    >
      <Icon size={18} />
      <span>{label}</span>
      {badgeCount(id) > 0 && <span className="nav-count">{badgeCount(id)}</span>}
    </button>
  );
  return (
    <>
      {items.length > 8 && (
        <label className="nav-search">
          <Search size={15} />
          <input
            aria-label="Найти раздел меню"
            placeholder="Найти раздел…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </label>
      )}
      <nav aria-label="Разделы моего рабочего места">
        {items.length <= 8
          ? filtered.map(button)
          : groups.map((group, index) => {
              const members = filtered.filter(([id]) => group.pages.includes(id));
              if (!members.length) return null;
              const active = members.some(([id]) => id === page);
              const open = !!search.trim() || (expanded[group.title] ?? (active || index === 0));
              return (
                <section className="nav-group" key={group.title}>
                  <button
                    className="nav-group-toggle"
                    aria-expanded={open}
                    onClick={() => setExpanded((old) => ({ ...old, [group.title]: !open }))}
                  >
                    <span>{group.title}</span>
                    <span>{open ? '−' : '+'}</span>
                  </button>
                  {(open ? members : members.filter(([id]) => id === page)).map(button)}
                </section>
              );
            })}
        {items.length > 8 &&
          filtered.filter(([id]) => !groups.some((group) => group.pages.includes(id))).map(button)}
        {!filtered.length && <p className="nav-empty">Раздел не найден</p>}
      </nav>
      {canScan && (
        <button
          className={'tsd-entry ' + (page === 'tsd' ? 'active' : '')}
          onClick={() => navigate('tsd')}
        >
          <ScanLine size={22} />
          <span>
            ТСД на экране<small>Операции моего участка</small>
          </span>
          <ArrowUpRight size={16} />
        </button>
      )}
      <a className="workspace-guide" href="/help/system-walkthrough.html" target="warehouse-guide">
        <BookOpen size={18} />
        Как пройти процесс
      </a>
    </>
  );
}
