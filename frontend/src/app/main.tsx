import React, { useEffect, useState, useRef, FormEvent } from 'react';
import { createRoot } from 'react-dom/client';
import {
  LayoutDashboard,
  Package,
  Boxes,
  ArrowDownToLine,
  ShoppingBag,
  ListChecks,
  ScanLine,
  Truck,
  Undo2,
  ClipboardCheck,
  MapPin,
  Layers,
  Sparkles,
  MessageSquare,
  Wallet,
  Users,
  Plug,
  BarChart3,
  ShieldCheck,
  Settings,
  Search,
  Plus,
  ChevronRight,
  ChevronDown,
  ArrowUpRight,
  ArrowRight,
  Check,
  CheckCircle2,
  Clock,
  AlertTriangle,
  X,
  LogOut,
  Menu,
  Download,
  RefreshCw,
  Printer,
  Lock,
  Wifi,
  Command,
  Activity,
  MoveRight,
  MoreHorizontal,
  CheckCheck,
  FileText,
} from 'lucide-react';
import JsBarcode from 'jsbarcode';
import {
  Row,
  status,
  kind,
  tracking,
  quality,
  stockState,
  fieldNames,
  money,
  num,
  date,
} from '../shared/lib/model';
import '../styles/style.css';
import ReportExports from '../features/reports/ReportExports';
import ProductDossier from '../features/catalog/ProductDossier';
import { TypedFields } from '../features/catalog/ProductGovernance';
import OrderPartialSummary from '../features/orders/OrderPartialSummary';
import PartialSupply from '../features/orders/PartialSupply';
import AutomaticPlanning from '../features/storage/AutomaticPlanning';
import DocumentFields from '../shared/forms/DocumentFields';
import GuideRoleEntry, { readGuideContext } from '../shared/navigation/GuideRoleEntry';
import OrderContents from '../features/orders/OrderContents';
import StorageExplorer from '../features/storage/StorageExplorer';
import UnknownWorkspace from '../features/inbound/UnknownWorkspace';
import AccessManagement from '../features/access/AccessManagement';
import TsdSessions from '../features/devices/TsdSessions';
import ScanSimulator, { ScannerContext, ScannerMode } from '../features/devices/ScanSimulator';
import { productCodes } from '../features/devices/scanSimulation';
import WorkspaceNavigation from '../shared/navigation/WorkspaceNavigation';
import SavedView from '../shared/navigation/SavedView';
import OrderBatchRelease from '../features/orders/OrderBatchRelease';
import StoragePlanning from '../features/storage/StoragePlanning';
import BillingWorkspace from '../features/billing/BillingWorkspace';
import ProcessHint from '../shared/navigation/ProcessHint';
import InboundWorkspace from '../features/inbound/InboundWorkspace';
import ReceiptDetails from '../features/inbound/ReceiptDetails';
import ReceiptForm from '../features/inbound/ReceiptForm';
import Counterparties from '../features/catalog/Counterparties';
import PackingPlaces from '../features/packing/PackingPlaces';
import CommerceDetails from '../features/orders/CommerceDetails';
import ReturnsWorkspace from '../features/returns/ReturnsWorkspace';
import PickIncidents from '../features/picking/PickIncidents';
const CarrierHandover = React.lazy(() => import('../features/shipping/CarrierHandover'));
const UnitInventoryWorkspace = React.lazy(
  () => import('../features/inventory/UnitInventoryWorkspace'),
);
const ContainerWorkspace = React.lazy(() => import('../features/containers/ContainerWorkspace'));
const Workbench = React.lazy(() => import('./Workbench'));
const StaffWorkspace = React.lazy(() => import('../features/workforce/StaffWorkspace'));
const QualityWorkspace = React.lazy(() => import('../features/quality/QualityWorkspace'));
const OperatingProfiles = React.lazy(() => import('../features/catalog/OperatingProfiles'));
const ClusterWorkspace = React.lazy(() => import('../features/picking/ClusterWorkspace'));
const VerificationCenter = React.lazy(() => import('../features/verification/VerificationCenter'));
const ShippingWorkspace = React.lazy(() => import('../features/shipping/ShippingWorkspace'));
const ReturnDisposition = React.lazy(() => import('../features/returns/ReturnDisposition'));
const InventoryWorkspace = React.lazy(() => import('../features/inventory/InventoryWorkspace'));

let csrf = '';
async function api(url: string, body?: Row) {
  let r: Response;
  try {
    r = await fetch('/api/' + url, {
      credentials: 'same-origin',
      headers: body ? { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf } : {},
      ...(body ? { method: 'POST', body: JSON.stringify(body) } : {}),
    });
    window.dispatchEvent(new CustomEvent('wos:connection', { detail: true }));
  } catch (error) {
    window.dispatchEvent(new CustomEvent('wos:connection', { detail: false }));
    throw error;
  }
  const d = await r.json();
  if (!r.ok)
    throw Object.assign(new Error(d.error || 'Ошибка запроса'), { status: r.status, code: d.code });
  return d;
}
const nav = [
  ['work', 'Моя работа', ListChecks, 'work.read'],
  ['handover', 'Передача перевозчику', Truck, 'shipping.handover'],
  ['containers', 'Грузовые единицы', Boxes, 'container.read'],
  ['quality', 'Контроль качества', ShieldCheck, 'quality.read'],
  ['staff', 'Команда и смены', Users, 'staff.read'],
  ['policies', 'Правила обработки', Settings, 'ops.read'],
  ['dashboard', 'Обзор', LayoutDashboard, 'dashboard.read'],
  ['orders', 'Заказы', ShoppingBag, 'order.read'],
  ['tasks', 'Задания', ListChecks, 'task.read'],
  ['clusters', 'Отбор на тележках', Boxes, 'cluster.read'],
  ['stock', 'Остатки', Boxes, 'stock.read'],
  ['receipts', 'Поставки', ArrowDownToLine, 'receipt.read'],
  ['packing', 'Упаковка', Package, 'pack.write'],
  ['shipments', 'Отгрузка', Truck, 'shipment.read'],
  ['shipping', 'Рейсы и паллеты', Truck, 'shipment.read'],
  ['returns', 'Возвраты', Undo2, 'return.read'],
  ['disposition', 'Решения по возвратам', ShieldCheck, 'return.read'],
  ['inventory', 'Инвентаризация', ClipboardCheck, 'inventory.read'],
  ['unit-inventory', 'Пересчёт тары', ClipboardCheck, 'inventory.read'],
  ['products', 'Товары', Package, 'products.read'],
  ['parties', 'Импортёры и поставщики', Truck, 'party.read'],
  ['locations', 'Зоны и ячейки', MapPin, 'location.read'],
  ['unknown', 'Идентификация', Search, 'unknown.read'],
  ['kits', 'Комплекты', Layers, 'products.read'],
  ['services', 'Доп. услуги', Sparkles, 'task.read'],
  ['claims', 'Претензии', MessageSquare, 'claim.read'],
  ['billing', 'Финансы', Wallet, 'billing.read'],
  ['reports', 'Отчёты', BarChart3, 'report.read'],
  ['users', 'Пользователи', Users, 'user.read'],
  ['access', 'Права доступа', ShieldCheck, 'access.read'],
  ['integrations', 'Интеграции', Plug, 'integration.read'],
  ['audit', 'Журнал событий', ShieldCheck, 'audit.read'],
  ['settings', 'Настройки', Settings, 'settings.read'],
  ['verification', 'Проверка системы', ClipboardCheck, 'dashboard.read'],
] as const;
const titles: Record<string, string> = {
  'unit-inventory': 'Пересчёт тары и содержимого',
  handover: 'Передача перевозчику',
  containers: 'Грузовые единицы и оборотная тара',
  work: 'Моя работа',
  quality: 'Контроль качества',
  staff: 'Команда и смены',
  policies: 'Правила обработки',
  clusters: 'Отбор на тележках',
  disposition: 'Решения по товарам возврата',
  dashboard: 'Центр управления складом',
  tasks: 'Задания склада',
  stock: 'Остатки и доступность',
  parties: 'Импортёры и поставщики',
  receipts: 'Приёмка поставок',
  orders: 'Заказы',
  packing: 'Рабочее место упаковки',
  shipping: 'Рейсы и паллеты',
  shipments: 'Передача в доставку',
  returns: 'Возвраты',
  inventory: 'Контроль остатков',
  products: 'Каталог товаров',
  locations: 'Зоны и ячейки',
  unknown: 'Идентификация товара',
  kits: 'Комплекты и наборы',
  services: 'Дополнительные услуги',
  claims: 'Претензии',
  billing: 'Начисления и тарифы',
  reports: 'Отчёты',
  access: 'Права доступа и шаблоны',
  users: 'Команда и доступы',
  integrations: 'Центр интеграций',
  audit: 'Журнал событий',
  settings: 'Настройки системы',
  tsd: 'Рабочее место ТСД',
  verification: 'Проверка всей системы',
};
const desc: Record<string, string> = {
  clusters: 'Физический маршрут, отдельные карманы заказов и получение на упаковку',
  dashboard: 'Всё, что требует внимания, в одном месте',
  orders: 'От заказа клиента до передачи перевозчику',
  stock: 'Один источник правды о каждом товаре',
  tasks: 'Очередь работ и контроль выполнения',
  products: 'Профили учёта, единицы, штрихкоды и характеристики',
  parties: 'Реквизиты контрагентов с разделением по клиентам',
  receipts: 'План, прибытие, товары, импортёры и контроль качества',
  locations: 'От зоны и ячейки к заказу, фотографиям и составу',
  unknown: 'Необъявленные поступления, фото и согласование SKU',
  packing: 'Проверка состава, взвешивание и контроль ярлыка',
  shipping: 'Состав паллет, контроль коробов, загрузка и фактическая передача',
  shipments: 'Готовность мест и фиксация фактической передачи',
  inventory: 'Слепой пересчёт с независимым утверждением',
  access: 'Шаблоны, персональные разрешения и запреты, отзыв доступа в открытой сессии',
  users: 'Роли, персональные права и область владельцев и складов',
  integrations: 'Очередь обмена и параметры внешних систем',
  settings: 'Справочники и правила складских процессов',
  verification: 'Порядок проверки, роли, требования ТЗ и личный протокол результатов',
  billing: 'Фактические услуги, ставки, месячная сверка и сохранённая история',
};
const btn = (label: string, click: () => void, primary = false, disabled = false) => (
  <button className={primary ? 'button primary' : 'button'} onClick={click} disabled={disabled}>
    {label}
  </button>
);
function Badge({ value }: { value: string }) {
  return (
    <span
      className={
        'badge ' +
        (['completed', 'shipped', 'packed', 'verified', 'useful'].includes(value)
          ? 'green'
          : [
                'waiting',
                'partial',
                'waiting_fbo',
                'review',
                'not_configured',
                'cancel_requested',
                'held',
              ].includes(value)
            ? 'amber'
            : ['canceled', 'defective', 'invalid'].includes(value)
              ? 'red'
              : ['picking', 'in_progress', 'picked'].includes(value)
                ? 'blue'
                : '')
      }
    >
      {status[value] || quality[value] || stockState[value] || value}
    </span>
  );
}
function Empty({
  text = 'Здесь пока нет данных',
  action,
}: {
  text?: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="empty">
      <Boxes size={32} />
      <h3>{text}</h3>
      <p>Записи появятся после первой операции в этом разделе.</p>
      {action}
    </div>
  );
}
function Label({ parcel, order }: { parcel: Row; order: Row }) {
  const ref = useRef<SVGSVGElement>(null);
  useEffect(() => {
    if (ref.current)
      JsBarcode(ref.current, parcel.barcode, {
        format: 'CODE128',
        height: 65,
        width: 2,
        fontSize: 16,
        margin: 12,
      });
  }, [parcel.barcode]);
  return (
    <div className="label-card">
      <b>СкладOS · {order.number}</b>
      <p>
        {order.body.channel || order.body.model} · {parcel.boxes} мест · {num(parcel.weight_g)} г
      </p>
      <svg ref={ref} />
      <small>Внутренний складской ярлык</small>
    </div>
  );
}

function Login({
  boot,
  onLogin,
  suggestedRole,
}: {
  boot: Row;
  onLogin: () => void;
  suggestedRole?: string;
}) {
  const [user, setUser] = useState(() =>
      boot.demo && boot.demo_roles?.some((r: Row) => r.username === suggestedRole)
        ? suggestedRole!
        : 'admin',
    ),
    [manualUser, setManualUser] = useState(false),
    [password, setPassword] = useState(boot.demo ? 'WarehouseDemo26!' : ''),
    [name, setName] = useState('Администратор'),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('');
  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError('');
    try {
      if (boot.setup) await api('setup', { username: user, password, name });
      const r = await api('login', { username: user, password });
      csrf = r.csrf;
      onLogin();
    } catch (e) {
      setError(String((e as Error).message));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="login-layout">
      <section className="login-brand">
        <div className="brand">
          <span className="brand-icon">
            <Boxes size={23} />
          </span>
          Склад<span>OS</span>
        </div>
        <div>
          <span className="eyebrow light">РАБОТА СКЛАДА ПОД КОНТРОЛЕМ</span>
          <h1>
            Каждый товар.
            <br />
            Каждая операция.
            <br />
            <em>Всё на своих местах.</em>
          </h1>
          <p>
            Единое пространство для команды склада,
            <br />
            клиентов и управления фулфилментом.
          </p>
          <div className="login-features">
            <span>
              <ScanLine /> Работа с ТСД
            </span>
            <span>
              <ShieldCheck /> Доступ по ролям
            </span>
            <span>
              <Boxes /> Адресный учёт
            </span>
          </div>
        </div>
        <small>Локальная WMS · версия 1.0</small>
        <div className="orbit" />
      </section>
      <section className="login-form">
        <form onSubmit={submit}>
          <div className="welcome-icon">
            <Package size={28} />
          </div>
          <h2>{boot.setup ? 'Настройте рабочее пространство' : 'С возвращением'}</h2>
          <p>
            {boot.setup
              ? 'Создайте учётную запись администратора'
              : 'Войдите, чтобы продолжить работу'}
          </p>
          {boot.demo && (
            <div className="notice">
              <Sparkles size={18} />
              <span>Демонстрационная база. Все товары и заказы учебные.</span>
            </div>
          )}
          {boot.setup && (
            <label>
              Имя
              <input value={name} onChange={(e) => setName(e.target.value)} required />
            </label>
          )}
          <label>
            Логин
            {boot.demo && !manualUser ? (
              <select
                aria-label="Роль для учебного входа"
                value={user}
                onChange={(e) => {
                  if (e.target.value === '__manual') {
                    setManualUser(true);
                    setUser('');
                  } else setUser(e.target.value);
                }}
              >
                <option value="__manual">Другой сотрудник…</option>
                {(boot.demo_roles || []).map((r: Row) => (
                  <option key={r.username} value={r.username}>
                    {r.name}
                  </option>
                ))}
              </select>
            ) : (
              <input
                autoComplete="username"
                value={user}
                onChange={(e) => setUser(e.target.value)}
                required
              />
            )}
          </label>
          <label>
            Пароль
            <input
              type="password"
              autoComplete={boot.setup ? 'new-password' : 'current-password'}
              minLength={boot.setup ? 12 : 1}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
          </label>
          {error && <div className="error">{error}</div>}
          <button className="button primary login-button" disabled={busy}>
            {busy ? 'Выполняется…' : boot.setup ? 'Создать и войти' : 'Войти в систему'}
            <ArrowRight size={18} />
          </button>
          {boot.demo && (
            <small>
              Выберите роль для проверки доступов.
              <br />
              Пароль для всех демо-ролей: <b>WarehouseDemo26!</b>
            </small>
          )}
        </form>
      </section>
    </div>
  );
}

function App() {
  const [simulatedScanner, setSimulatedScanner] = useState(true);
  const [clientReturnDecisions, setClientReturnDecisions] = useState(false);
  const [guideContext, setGuideContext] = useState(() =>
    readGuideContext([...nav.map((n) => n[0]), 'tsd']),
  );
  const [tsdActive, setTsdActive] = useState(false),
    [connected, setConnected] = useState(navigator.onLine);
  const [boot, setBoot] = useState<Row | null>(null),
    [dataState, setData] = useState<Row | null>(null),
    [page, setPage] = useState(
      location.pathname === '/tsd'
        ? 'tsd'
        : nav.some(([id]) => id === location.hash.slice(1))
          ? location.hash.slice(1)
          : 'dashboard',
    ),
    [owner, setOwner] = useState(''),
    [warehouse, setWarehouse] = useState(''),
    [search, setSearch] = useState(''),
    [filter, setFilter] = useState('all'),
    [modal, setModal] = useState<Row | null>(null),
    [detail, setDetail] = useState<Row | null>(null),
    [toast, setToast] = useState<Row | null>(null),
    [busy, setBusy] = useState(false),
    [side, setSide] = useState(false),
    [error, setError] = useState(''),
    [print, setPrint] = useState<Row | null>(null),
    [dossier, setDossier] = useState<Row | null>(null);
  const pending = useRef<Record<string, string>>({});
  const load = async () => {
    try {
      const s = await api('state');
      setData(s);
      setError('');
    } catch (e) {
      setError((e as Error).message);
    }
  };
  useEffect(() => {
    const change = (event: Event) => setConnected(!!(event as CustomEvent).detail),
      offline = () => setConnected(false);
    window.addEventListener('wos:connection', change);
    window.addEventListener('offline', offline);
    return () => {
      window.removeEventListener('wos:connection', change);
      window.removeEventListener('offline', offline);
    };
  }, []);
  useEffect(() => {
    api('bootstrap')
      .then((b) => {
        setBoot(b);
        csrf = b.csrf || '';
        if (b.authenticated) load();
      })
      .catch((e) => setError(e.message));
  }, []);
  useEffect(() => {
    if (!dataState) return;
    const t = setInterval(load, 20000);
    return () => clearInterval(t);
  }, [!!dataState]);
  const lastUser = useRef('');
  useEffect(() => {
    if (!dataState) return;
    const changed = lastUser.current !== dataState.user.id,
      wasSignedIn = !!lastUser.current;
    lastUser.current = dataState.user.id;
    const allowed = (target: string) =>
      target === 'tsd'
        ? dataState.permissions.includes('tsd.use')
        : !!nav.find(
            ([id, p, icon, permission]) =>
              id === target && dataState.permissions.includes(permission),
          ) &&
          (!dataState.work?.pages || dataState.work.pages.includes(target));
    if (changed) {
      setClientReturnDecisions(false);
      setModal(null);
      setDetail(null);
      setDossier(null);
      setPrint(null);
      setOwner('');
      setWarehouse('');
      setSearch('');
      setFilter('all');
      setToast(null);
      pending.current = {};
    }
    if (guideContext) {
      if (!dataState.roles[guideContext.role]) {
        setGuideContext(null);
      } else if (dataState.user.role !== guideContext.role || !allowed(guideContext.section)) {
        return;
      } else {
        setPage(guideContext.section);
        history.replaceState(
          null,
          '',
          guideContext.section === 'tsd' ? '/tsd' : '/#' + guideContext.section,
        );
        setGuideContext(null);
        return;
      }
    }
    if (
      !allowed(page) ||
      (changed && (wasSignedIn || (!location.hash && location.pathname !== '/tsd')))
    ) {
      const home = dataState.work?.home || 'dashboard';
      setPage(home);
      history.replaceState(null, '', '/#' + home);
    }
  }, [
    dataState?.user.id,
    dataState?.permissions.join('|'),
    JSON.stringify(dataState?.work?.pages),
    page,
    guideContext,
  ]);
  useEffect(() => {
    const route = () => {
      setClientReturnDecisions(false);
      const target = location.pathname === '/tsd' ? 'tsd' : location.hash.slice(1);
      setPage(target === 'tsd' || nav.some(([id]) => id === target) ? target : 'dashboard');
      setDetail(null);
      setModal(null);
      setDossier(null);
    };
    window.addEventListener('hashchange', route);
    window.addEventListener('popstate', route);
    return () => {
      window.removeEventListener('hashchange', route);
      window.removeEventListener('popstate', route);
    };
  }, []);
  useEffect(() => {
    if (toast) {
      const t = setTimeout(() => setToast(null), 5000);
      return () => clearTimeout(t);
    }
  }, [toast]);
  useEffect(() => {
    function key(e: KeyboardEvent) {
      if (e.key === 'Escape') {
        setModal(null);
        setDetail(null);
      }
      if ((e.ctrlKey || e.metaKey) && e.key === 'k') {
        e.preventDefault();
        document.querySelector<HTMLInputElement>('.global-search input')?.focus();
      }
    }
    window.addEventListener('keydown', key);
    return () => window.removeEventListener('keydown', key);
  }, []);
  async function run(action: string, payload: Row = {}, close = true) {
    const key = JSON.stringify({ action, ...payload });
    const command_id = pending.current[key] || crypto.randomUUID();
    pending.current[key] = command_id;
    setBusy(true);
    try {
      const r = await api('command', { action, command_id, ...payload });
      delete pending.current[key];
      await load();
      if (close) setModal(null);
      setToast({ text: r.message || 'Операция выполнена', ok: true });
      if (navigator.vibrate) navigator.vibrate(50);
      return r;
    } catch (e) {
      setToast({ text: (e as Error).message, ok: false });
      throw e;
    } finally {
      setBusy(false);
    }
  }
  if (!boot)
    return (
      <div className="loading">
        <Boxes size={32} />
        {error || 'Загружаем рабочее пространство…'}
      </div>
    );
  if (!dataState) return <Login boot={boot} onLogin={load} suggestedRole={guideContext?.role} />;
  const data: Row = dataState;
  const guideAllowed =
    guideContext &&
    (guideContext.section === 'tsd'
      ? data.permissions.includes('tsd.use')
      : nav.some(
          ([id, , , permission]) =>
            id === guideContext.section && data.permissions.includes(permission),
        ) &&
        (!data.work?.pages || data.work.pages.includes(guideContext.section)));
  if (
    guideContext &&
    data.roles[guideContext.role] &&
    (data.user.role !== guideContext.role || !guideAllowed)
  )
    return (
      <GuideRoleEntry
        expectedRole={data.roles[guideContext.role]}
        currentRole={data.roles[data.user.role]}
        section={titles[guideContext.section] || guideContext.section}
        sameRole={data.user.role === guideContext.role}
        scenario={guideContext.scenario}
        busy={busy}
        error={error}
        onSwitch={async () => {
          setBusy(true);
          setError('');
          try {
            await api('logout', {});
            setData(null);
            setBoot({ ...boot, authenticated: false });
          } catch (e) {
            setError((e as Error).message);
          } finally {
            setBusy(false);
          }
        }}
        onStay={() => {
          setGuideContext(null);
          const home = data.work?.home || 'dashboard';
          setPage(home);
          history.replaceState(null, '', '/#' + home);
        }}
      />
    );
  const can = (p: string) => data.permissions.includes(p);
  const visibleNav = nav
    .filter((n) => can(n[3]) && (!data.work?.pages || data.work.pages.includes(n[0])))
    .sort((a, b) =>
      data.work?.pages ? data.work.pages.indexOf(a[0]) - data.work.pages.indexOf(b[0]) : 0,
    );
  const scope = (r: Row) =>
    (!owner || !r.owner_id || r.owner_id === owner) &&
    (!warehouse || !r.warehouse_id || r.warehouse_id === warehouse);
  const rows = (key: string) => (data[key] || []).filter(scope);
  const products = rows('products'),
    stocks = rows('stock').filter((s: Row) => Number(s.quantity) > 0),
    docs = rows('documents'),
    tasks = rows('tasks');
  const product = (id: string) =>
    data.products.find((p: Row) => p.id === id) || { name: 'Товар', sku: id, unit: 'шт' };
  const loc = (id: string) => data.locations.find((l: Row) => l.id === id)?.code || '—';
  const ownerName = (id: string) =>
    data.owners.find((o: Row) => o.id === id)?.name || 'Общий тариф';
  const whName = (id: string) => data.warehouses.find((w: Row) => w.id === id)?.name || '—';
  const docBy = (id: string) => data.documents.find((d: Row) => d.id === id);
  const orderDocs = docs.filter((d: Row) => d.kind === 'order');
  const eligible = (r: Row) => {
    const q = search.toLocaleLowerCase();
    return (
      !q ||
      JSON.stringify(r).toLocaleLowerCase().includes(q) ||
      ('product_id' in r && product(r.product_id).name.toLocaleLowerCase().includes(q))
    );
  };
  const navigate = (p: string) => {
    setClientReturnDecisions(false);
    setPage(p);
    history.replaceState(null, '', p === 'tsd' ? '/tsd' : '/#' + p);
    setFilter('all');
    setSearch('');
    setDetail(null);
    setSide(false);
  };
  const context = {
    owner_id: owner || data.owners[0]?.id,
    warehouse_id: warehouse || data.warehouses[0]?.id,
  };
  const open = (type: string, initial: Row = {}) =>
    setModal({ type, initial: { ...context, ...initial } });
  const safe = (action: string, payload: Row = {}) => {
    run(action, payload).catch(() => {});
  };
  const upload = async (docid: string, file: File) => {
    try {
      if (file.size > 2000000) throw new Error('Вложение должно быть не больше 2 МБ');
      const reader = new FileReader();
      reader.onload = () =>
        run('file.attach', {
          document_id: docid,
          name: file.name,
          mime: file.type,
          data: String(reader.result).split(',')[1],
        }).catch(() => {});
      reader.readAsDataURL(file);
    } catch (e) {
      setToast({ ok: false, text: (e as Error).message });
    }
  };
  const docCreate = (type: string) =>
    open(type, {
      lines: [
        { product_id: products.find((p: Row) => p.type === 'good')?.id || '', quantity: '1' },
      ],
    });
  const showDoc = async (d: Row) => {
    try {
      const doc = await api('document/' + d.id);
      setData((state: Row | null) =>
        state
          ? { ...state, documents: [...state.documents.filter((x: Row) => x.id !== doc.id), doc] }
          : state,
      );
      setDetail({ type: 'document', id: doc.id, record: doc });
    } catch (e) {
      setToast({ ok: false, text: (e as Error).message });
    }
  };
  const showProduct = (id: string, item?: Row, orderId?: string) =>
    setDossier({ id, item, orderId });
  const refreshDetail = async () => {
    await load();
    if (detail?.type === 'document') {
      const doc = await api('document/' + detail.id);
      setDetail({ ...detail, record: doc });
      setData((state: Row | null) =>
        state
          ? { ...state, documents: [...state.documents.filter((x: Row) => x.id !== doc.id), doc] }
          : state,
      );
    }
  };
  const badgeCount = (p: string) =>
    p === 'tasks'
      ? tasks.filter((t: Row) => !['completed', 'canceled'].includes(t.status)).length
      : p === 'orders'
        ? orderDocs.filter((o: Row) => o.status === 'new').length
        : 0;
  const table = (
    columns: { label: string; render: (r: Row) => React.ReactNode }[],
    items: Row[],
    onClick?: (r: Row) => void,
  ) => (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            {columns.map((c, i) => (
              <th key={i}>{c.label}</th>
            ))}
            {onClick && <th />}
          </tr>
        </thead>
        <tbody>
          {items.map((r, i) => (
            <tr key={r.id || i} onClick={() => onClick?.(r)} className={onClick ? 'clickable' : ''}>
              {columns.map((c, j) => (
                <td key={j}>{c.render(r)}</td>
              ))}
              {onClick && (
                <td>
                  <ChevronRight size={16} />
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
      {items.length === 0 && <Empty text="Записей по выбранным условиям нет" />}
      <div className="table-foot">
        Показано {items.length} записей <span>Данные сохраняются в базе склада</span>
      </div>
    </div>
  );
  const docCols = [
    {
      label: 'Документ',
      render: (r: Row) => (
        <div>
          <b className="mono">{r.number}</b>
          <small>
            {r.body.commerce?.checkout_id || r.body.reference || r.body.title || kind[r.kind]}
          </small>
        </div>
      ),
    },
    { label: 'Владелец', render: (r: Row) => ownerName(r.owner_id) },
    {
      label: 'Схема / состав',
      render: (r: Row) => (
        <div>
          {r.body.model && <span className="pill">{r.body.model}</span>} {r.body.channel}
          {r.kind === 'service' ? (
            <>
              <b>{r.body.service_name || r.body.title || 'Дополнительная услуга'}</b>
              <small>
                {num(r.body.quantity || 1)} {r.body.service_unit || 'операций'}
              </small>
            </>
          ) : (
            <small>{r.body.lines?.length || 0} позиций</small>
          )}
        </div>
      ),
    },
    { label: 'Статус', render: (r: Row) => <Badge value={r.status} /> },
    { label: 'Создан', render: (r: Row) => date(r.created) },
  ];
  const listDocs = (type: string, arr?: Row[]) => {
    const list = (arr || docs.filter((d: Row) => d.kind === type)).filter(eligible);
    const statuses = [...new Set(list.map((d: Row) => d.status))] as string[];
    return (
      <>
        <div className="filter-tabs">
          <button className={filter === 'all' ? 'active' : ''} onClick={() => setFilter('all')}>
            Все <span>{list.length}</span>
          </button>
          {statuses.map((s) => (
            <button key={s} className={filter === s ? 'active' : ''} onClick={() => setFilter(s)}>
              {status[s] || s} <span>{list.filter((r: Row) => r.status === s).length}</span>
            </button>
          ))}
        </div>
        {table(
          docCols,
          list.filter((r: Row) => filter === 'all' || r.status === filter),
          showDoc,
        )}
      </>
    );
  };
  const actionButton = () => {
    const opts: Record<string, [string, string, () => void]> = {
      products: ['products.write', 'Добавить товар', () => open('product')],
      orders: ['order.write', 'Создать заказ', () => docCreate('order')],
      receipts: ['receipt.write', 'Новая поставка', () => docCreate('receipt')],
      returns: ['return.write', 'Оформить возврат', () => docCreate('return')],
      locations: ['location.write', 'Добавить ячейку', () => open('location')],
      users: ['user.write', 'Добавить сотрудника', () => open('user')],
      kits: ['kit.write', 'Собрать комплект', () => open('assemble')],
      services: ['service.write', 'Создать заявку', () => open('service')],
      claims: ['claim.write', 'Новая претензия', () => open('claim')],
      billing: ['billing.write', 'Новый тариф', () => open('tariff')],
      integrations: ['integration.write', 'Добавить подключение', () => open('connector')],
    };
    const opt = opts[page];
    return opt && can(opt[0]) ? (
      <button className="button primary" onClick={opt[2]}>
        <Plus size={17} />
        {opt[1]}
      </button>
    ) : null;
  };
  function renderDashboard() {
    const active = orderDocs.filter((o: Row) => !['canceled', 'shipped'].includes(o.status));
    const waiting = orderDocs.filter((o: Row) =>
      ['waiting', 'waiting_fbo', 'cancel_requested'].includes(o.status),
    );
    const job = tasks.filter((t: Row) => !['completed', 'canceled'].includes(t.status));
    const cards = [
      ['Заказы в работе', active.length, 'Весь активный поток', ShoppingBag, 'orders'],
      ['Задания к выполнению', job.length, 'Очередь склада', ListChecks, 'tasks'],
      ['Товарных позиций', stocks.length, 'Адреса и аналитики', Boxes, 'stock'],
      ['Требуют внимания', waiting.length, 'Ожидания и исключения', AlertTriangle, 'orders'],
    ] as const;
    return (
      <>
        <div className="welcome-banner">
          <div>
            <span className="eyebrow">ОПЕРАЦИОННЫЙ ОБЗОР</span>
            <h2>Хорошая смена начинается с ясности</h2>
            <p>Следите за потоком заказов и помогайте команде двигаться дальше.</p>
            <button
              className="button dark"
              onClick={() => navigate(can('task.read') ? 'tasks' : 'orders')}
            >
              К текущим операциям <ArrowRight size={16} />
            </button>
          </div>
          <div className="warehouse-art">
            <div className="art-top">
              <Boxes size={68} strokeWidth={1.1} />
              <span className="art-dot" />
            </div>
            <span className="art-caption">
              <span className="dot" /> Учёт в реальном времени
            </span>
          </div>
        </div>
        <div className="metrics">
          {cards.map(([title, note, caption, Icon, p]) => (
            <button key={p} className="metric" onClick={() => navigate(p)}>
              <div>
                <span className="metric-icon">
                  <Icon size={19} />
                </span>
                <ArrowUpRight size={17} />
              </div>
              <span>{title}</span>
              <strong>{num(note)}</strong>
              <small>{caption}</small>
            </button>
          ))}
        </div>
        <div className="dashboard-grid">
          <section className="card">
            <div className="card-title">
              <div>
                <h3>Поток заказов</h3>
                <p>Текущие этапы обработки</p>
              </div>
              <button className="text-button" onClick={() => navigate('orders')}>
                Все заказы <ArrowRight size={15} />
              </button>
            </div>
            <div className="pipeline">
              {['new', 'picking', 'picked', 'packed', 'shipped'].map((s, i) => (
                <button
                  key={s}
                  onClick={() => {
                    navigate('orders');
                    setFilter(s);
                  }}
                >
                  <span className={'stage s' + i}>
                    <span>{i + 1}</span>
                    {status[s]}
                  </span>
                  <strong>{orderDocs.filter((o: Row) => o.status === s).length}</strong>
                  <div className="bar">
                    <span
                      style={{
                        width:
                          Math.max(
                            5,
                            (orderDocs.filter((o: Row) => o.status === s).length /
                              Math.max(1, orderDocs.length)) *
                              100,
                          ) + '%',
                      }}
                    />
                  </div>
                </button>
              ))}
            </div>
            <div className="section-line">
              <span>
                <CheckCircle2 size={16} /> Все этапы связаны единым учётом
              </span>
              <small>От резерва до отгрузки</small>
            </div>
          </section>
          <section className="card attention">
            <div className="card-title">
              <div>
                <h3>Требует внимания</h3>
                <p>Исключения и незавершённые действия</p>
              </div>
              <span className="mini-count">{waiting.length}</span>
            </div>
            {waiting.length ? (
              waiting.slice(0, 3).map((d: Row) => (
                <button className="attention-item" key={d.id} onClick={() => showDoc(d)}>
                  <AlertTriangle size={18} />
                  <div>
                    <b>{d.number}</b>
                    <small>{d.body.wait_reason || status[d.status]}</small>
                  </div>
                  <ChevronRight size={16} />
                </button>
              ))
            ) : (
              <div className="all-clear">
                <CheckCircle2 size={34} />
                <b>Всё спокойно</b>
                <p>Критических ожиданий нет</p>
              </div>
            )}
          </section>
        </div>
        <div className="card">
          <div className="card-title">
            <div>
              <h3>Последние заказы</h3>
              <p>Откройте заказ, чтобы продолжить обработку</p>
            </div>
            {can('order.write') && btn('Создать заказ', () => docCreate('order'))}
          </div>
          {table(docCols, orderDocs.slice(0, 5), showDoc)}
        </div>
        <div className="quick-strip">
          <ScanLine size={24} />
          <div>
            <b>Работаете на складе?</b>
            <span>Крупные кнопки, фокус на сканировании и один следующий шаг</span>
          </div>
          <button className="button" onClick={() => navigate('tsd')}>
            Открыть режим ТСД <ArrowRight size={16} />
          </button>
        </div>
      </>
    );
  }
  function renderTasks() {
    const executable = (t: Row) =>
      can('task.execute') &&
      (!['pick', 'reverse', 'parcel_pick', 'parcel_reverse', 'amend_reverse'].includes(t.kind) ||
        can('task.pick')) &&
      (!['move', 'replenishment', 'putaway'].includes(t.kind) || can('task.move'));
    const visibleTasks = tasks
      .filter(eligible)
      .filter((t: Row) => can('task.assign') || executable(t) || t.assignee === data.user.id);
    const activeTasks = visibleTasks.filter((t: Row) => {
      const closed = ['completed', 'canceled'].includes(t.status);
      if (page === 'tsd') return !closed && (!t.assignee || t.assignee === data.user.id);
      if (filter === 'completed') return closed;
      if (filter === 'mine') return !closed && t.assignee === data.user.id;
      if (filter === 'held') return t.status === 'held';
      return !closed;
    });
    return (
      <>
        {page !== 'tsd' && (
          <div className="filter-tabs">
            {[
              ['all', 'В работе'],
              ['mine', 'Мои задания'],
              ['held', 'Требуют передачи'],
              ['completed', 'История'],
            ].map(([id, label]) => (
              <button
                key={id}
                className={filter === id ? 'active' : ''}
                onClick={() => setFilter(id)}
              >
                {label}
              </button>
            ))}
          </div>
        )}
        <div className="split-notice">
          <span>
            <ListChecks size={18} /> Задания выполняются с проверкой адреса, товара и назначения
          </span>
          <button className="text-button" onClick={() => navigate('tsd')}>
            Режим ТСД <ScanLine size={16} />
          </button>
        </div>
        <div className="task-cards">
          {activeTasks.map((t: Row) => (
            <div className="task-tile" key={t.id}>
              <div>
                <span className="pill">{kind[t.kind]}</span>
                <Badge value={t.status} />
              </div>
              <h3 className="mono">{t.number}</h3>
              <p>
                {docBy(t.document_id)?.number} · {t.body.lines.length} позиций
              </p>
              <progress
                value={t.body.lines.filter((l: Row) => l.done).length}
                max={t.body.lines.length}
              />
              {can('task.execute') &&
                (!['pick', 'reverse', 'parcel_pick', 'parcel_reverse', 'amend_reverse'].includes(
                  t.kind,
                ) ||
                  can('task.pick')) &&
                (!['move', 'replenishment', 'putaway'].includes(t.kind) || can('task.move')) &&
                !['completed', 'canceled', 'held'].includes(t.status) && (
                  <button
                    className="button primary"
                    onClick={async () => {
                      if (t.body.cluster_id || docBy(t.document_id)?.body.cluster?.id) {
                        location.href =
                          '/?cluster_id=' +
                          encodeURIComponent(
                            t.body.cluster_id || docBy(t.document_id)?.body.cluster?.id,
                          ) +
                          '#clusters';
                        return;
                      }
                      if (t.assignee !== data.user.id) {
                        try {
                          await run('task.claim', { id: t.id });
                        } catch {
                          return;
                        }
                      }
                      if (t.body.cluster_id || docBy(t.document_id)?.body.cluster?.id) {
                        location.href =
                          '/?cluster_id=' +
                          encodeURIComponent(
                            t.body.cluster_id || docBy(t.document_id)?.body.cluster?.id,
                          ) +
                          '#clusters';
                        return;
                      }
                      open('scan', { id: t.id });
                    }}
                  >
                    {t.assignee === data.user.id ? 'Продолжить задание' : 'Взять в работу'}
                    <ArrowRight size={18} />
                  </button>
                )}
            </div>
          ))}
        </div>
        <div className="task-table">
          {table(
            [
              {
                label: 'Задание',
                render: (t: Row) => (
                  <div>
                    <b className="mono">{t.number}</b>
                    <small>
                      {kind[t.kind]} · {docBy(t.document_id)?.number}
                    </small>
                  </div>
                ),
              },
              {
                label: 'Прогресс',
                render: (t: Row) => (
                  <div className="task-progress">
                    <span>
                      {t.body.lines.filter((l: Row) => l.done).length} / {t.body.lines.length} поз.
                    </span>
                    <progress
                      value={t.body.lines.filter((l: Row) => l.done).length}
                      max={t.body.lines.length}
                    />
                  </div>
                ),
              },
              {
                label: 'Исполнитель',
                render: (t: Row) =>
                  data.assignees.find((u: Row) => u.id === t.assignee)?.name ||
                  data.users.find((u: Row) => u.id === t.assignee)?.name ||
                  (t.assignee === data.user.id
                    ? data.user.name
                    : t.assignee
                      ? 'Назначен сотруднику'
                      : 'Свободно'),
              },
              { label: 'Статус', render: (t: Row) => <Badge value={t.status} /> },
              {
                label: 'Действие',
                render: (t: Row) => (
                  <div onClick={(e) => e.stopPropagation()}>
                    {can('task.execute') &&
                      (![
                        'pick',
                        'reverse',
                        'parcel_pick',
                        'parcel_reverse',
                        'amend_reverse',
                      ].includes(t.kind) ||
                        can('task.pick')) &&
                      (!['move', 'replenishment', 'putaway'].includes(t.kind) ||
                        can('task.move')) &&
                      !['completed', 'canceled', 'held'].includes(t.status) &&
                      btn(
                        t.assignee === data.user.id ? 'Продолжить' : 'Взять в работу',
                        async () => {
                          if (t.assignee !== data.user.id) {
                            try {
                              await run('task.claim', { id: t.id });
                            } catch {
                              return;
                            }
                          }
                          if (t.body.cluster_id || docBy(t.document_id)?.body.cluster?.id) {
                            location.href =
                              '/?cluster_id=' +
                              encodeURIComponent(
                                t.body.cluster_id || docBy(t.document_id)?.body.cluster?.id,
                              ) +
                              '#clusters';
                            return;
                          }
                          open('scan', { id: t.id });
                        },
                        t.assignee === data.user.id,
                      )}
                    {can('task.assign') && !['completed', 'canceled'].includes(t.status) && (
                      <button
                        className="icon-button"
                        aria-label="Назначить исполнителя"
                        onClick={() => open('assign', { id: t.id })}
                      >
                        <Users size={17} />
                      </button>
                    )}
                  </div>
                ),
              },
            ],
            activeTasks,
          )}
        </div>
      </>
    );
  }
  function renderTsd() {
    return (
      <div className="tsd-home">
        {!tsdActive && (
          <div className="tsd-welcome">
            <ScanLine size={36} />
            <h2>{simulatedScanner ? 'Работайте без физического ТСД' : 'Готовы к работе'}</h2>
            <p>
              {simulatedScanner
                ? 'Начните с документа или задания ниже. Коды можно выбирать прямо на экране.'
                : 'Сканер USB / Bluetooth в режиме клавиатуры. Завершение скана — Enter.'}
            </p>
            <span className="online">
              <span className="dot" />{' '}
              {connected ? 'Сервер доступен' : 'Связь с сервером не подтверждена'} ·{' '}
              {whName(context.warehouse_id)}
            </span>
          </div>
        )}
        <ScannerMode simulated={simulatedScanner} onChange={setSimulatedScanner} />
        <TsdSessions
          onActivity={setTsdActive}
          key={data.user.id}
          data={data}
          request={api}
          onChanged={load}
          onProduct={(id) => showProduct(id)}
          onDocument={(id) => showDoc({ id })}
        />
        {!tsdActive && (
          <>
            <div className="tsd-modules">
              {[
                ['quality', 'Контроль качества', ShieldCheck, 'quality.inspect'],
                ['handover', 'Передача перевозчику', Truck, 'shipping.handover'],
                ['containers', 'Грузовые единицы', Boxes, 'container.read'],
                ['clusters', 'Отбор на тележках', Boxes, 'cluster.read'],
                ['tasks', 'Отбор и размещение', ListChecks, 'task.execute'],
                ['receipts', 'Поставки', ArrowDownToLine, 'receipt.post'],
                ['packing', 'Упаковка', Package, 'pack.write'],
                ['inventory', 'Пересчёт', ClipboardCheck, 'inventory.count'],
                ['returns', 'Возвраты', Undo2, 'return.write'],
                ['stock', 'Поиск товара', Search, 'stock.read'],
              ]
                .filter((x) => can(x[3] as string) && visibleNav.some((n) => n[0] === x[0]))
                .map(([p, t, Icon]) => (
                  <button key={p as string} onClick={() => navigate(p as string)}>
                    {React.createElement(Icon as any, { size: 30 })}
                    <b>{t as string}</b>
                    <ChevronRight size={20} />
                  </button>
                ))}
            </div>
            {visibleNav.some(([id]) => id === 'tasks') && (
              <>
                <h3>Мои и свободные задания</h3>
                {renderTasks()}
              </>
            )}
            <div className="notice">
              При потере связи сканы не проводят движения. Восстановите связь и повторите
              незавершённую операцию.
            </div>
          </>
        )}
      </div>
    );
  }
  function renderStock() {
    return (
      <>
        <div className="stock-summary">
          <div>
            <span className="dot" /> Доступность учитывает резерв, качество и срок
          </div>
          <span>
            {stocks.length} записей · {new Set(stocks.map((s: Row) => s.product_id)).size} SKU
          </span>
        </div>
        {table(
          [
            {
              label: 'Товар',
              render: (s: Row) => (
                <div className="product-cell">
                  <span className="product-icon">
                    <Package size={20} />
                  </span>
                  <div>
                    <b>{product(s.product_id).name}</b>
                    <small className="mono">{product(s.product_id).sku}</small>
                  </div>
                </div>
              ),
            },
            {
              label: 'Адрес',
              render: (s: Row) => <span className="address">{loc(s.location_id)}</span>,
            },
            {
              label: 'Аналитика',
              render: (s: Row) => (
                <div>
                  {s.lot || s.serial || 'Без партии'}
                  <small>{s.expiry ? 'до ' + s.expiry : s.lpn || 'Количественный учёт'}</small>
                </div>
              ),
            },
            {
              label: 'Факт / доступно',
              render: (s: Row) => (
                <div>
                  <b>
                    {num(s.quantity)} <span className="muted">{product(s.product_id).unit}</span>
                  </b>
                  <small className={Number(s.available) > 0 ? 'green-text' : 'muted'}>
                    {num(s.available)} доступно
                  </small>
                </div>
              ),
            },
            {
              label: 'Качество / фонд',
              render: (s: Row) => (
                <div>
                  <Badge value={s.quality} />
                  <small>{stockState[s.state]}</small>
                </div>
              ),
            },
            { label: 'Владелец', render: (s: Row) => ownerName(s.owner_id) },
          ],
          stocks.filter(eligible),
          (s) => setDetail({ type: 'stock', id: s.id }),
        )}
      </>
    );
  }
  function renderProducts() {
    return (
      <>
        {can('products.write') && page === 'products' && (
          <div className="toolbar">
            <span className="muted">Карточки товаров и правила прослеживаемости</span>
            <button className="button" onClick={() => open('import')}>
              <ArrowDownToLine size={16} /> Импорт CSV
            </button>
          </div>
        )}
        {table(
          [
            {
              label: 'Товар',
              render: (p: Row) => (
                <div className="product-cell">
                  <span className="product-icon">
                    <Package size={21} />
                  </span>
                  <div>
                    <b>{p.name}</b>
                    <small className="mono">{p.sku}</small>
                  </div>
                </div>
              ),
            },
            {
              label: 'Тип и профиль',
              render: (p: Row) => (
                <div>
                  {kind[p.type]}
                  <small>{tracking[p.tracking]}</small>
                </div>
              ),
            },
            {
              label: 'Ед. / штрихкоды',
              render: (p: Row) => (
                <div>
                  {p.unit}
                  <small>{p.barcodes.length} штрихкодов</small>
                </div>
              ),
            },
            {
              label: 'Контроль',
              render: (p: Row) => (
                <div>
                  {p.expiry_required ? <span className="pill">Срок годности</span> : '—'}
                  <small>{p.min_days ? `Мин. ${p.min_days} дней` : ''}</small>
                </div>
              ),
            },
            { label: 'Владелец', render: (p: Row) => ownerName(p.owner_id) },
            {
              label: 'Статус',
              render: (p: Row) => <Badge value={p.active ? 'useful' : 'canceled'} />,
            },
          ],
          products.filter((p: Row) => (page !== 'kits' || p.type === 'kit') && eligible(p)),
          (p) => showProduct(p.id),
        )}
      </>
    );
  }
  function renderLocations() {
    return (
      <>
        {can('move.write') && can('stock.read') && (
          <AutomaticPlanning
            data={data}
            owner={owner}
            warehouse={warehouse}
            request={api}
            onChanged={load}
          />
        )}
        {can('move.write') && (
          <StoragePlanning
            data={data}
            owner={owner}
            warehouse={warehouse}
            request={api}
            onChanged={load}
            onTask={async (id) => {
              const task = data.tasks.find((t: Row) => t.id === id);
              if (task?.assignee !== data.user.id) await run('task.claim', { id }, false);
              navigate('tasks');
              open('scan', { id });
            }}
          />
        )}
        <StorageExplorer
          data={data}
          owner={owner}
          warehouse={warehouse}
          request={api}
          onOrder={(id) => showDoc({ id })}
          onProduct={(id) => showProduct(id)}
          onEditLocation={(row) => open('location', row)}
          onUnknown={() => navigate('unknown')}
        />
      </>
    );
  }
  function renderBilling() {
    return (
      <BillingWorkspace
        data={data}
        owner={owner}
        warehouse={warehouse}
        search={search}
        request={api}
        open={open}
      />
    );
  }
  function renderReports() {
    return <ReportExports data={data} owner={owner} warehouse={warehouse} request={api} />;
  }
  function renderUsers() {
    return (
      <>
        {can('access.read') && (
          <div className="storage-intro">
            <ShieldCheck size={23} />
            <div>
              <b>Персональные права и шаблоны</b>
              <p>Настройте разрешения операций отдельно от стандартной роли.</p>
            </div>
            <button className="button" onClick={() => navigate('access')}>
              Настроить права <ChevronRight size={16} />
            </button>
          </div>
        )}
        {table(
          [
            {
              label: 'Сотрудник',
              render: (u: Row) => (
                <div className="product-cell">
                  <span className="avatar">{u.name[0]}</span>
                  <div>
                    <b>{u.name}</b>
                    <small>{u.username}</small>
                  </div>
                </div>
              ),
            },
            {
              label: 'Роль',
              render: (u: Row) => <span className="pill">{data.roles[u.role]}</span>,
            },
            {
              label: 'Владельцы',
              render: (u: Row) =>
                u.owners.length ? u.owners.map(ownerName).join(', ') : 'Все владельцы',
            },
            {
              label: 'Склады',
              render: (u: Row) =>
                u.warehouses.length ? u.warehouses.map(whName).join(', ') : 'Все склады',
            },
            {
              label: 'Доступ',
              render: (u: Row) => <Badge value={u.active ? 'useful' : 'canceled'} />,
            },
          ],
          rows('users').filter(eligible),
          (u) => can('user.write') && open('user', u),
        )}
        <div className="notice">
          <Lock size={18} /> Пустая область означает все организации и склады только для внутренних
          ролей. Клиентские роли требуют явного выбора.
        </div>
      </>
    );
  }
  function renderIntegrations() {
    return (
      <>
        <div className="notice">
          <Plug size={18} /> Подключения требуют настройки реальных API. События операций уже
          сохраняются в исходящей очереди.
        </div>
        <div className="report-grid">
          {rows('connectors').map((c: Row) => (
            <button
              className="card report-card"
              key={c.id}
              onClick={() => can('integration.write') && open('connector', { ...c, ...c.body })}
            >
              <Plug size={27} />
              <h3>{c.name}</h3>
              <p>
                {c.kind} · {c.environment === 'test' ? 'Тестовая среда' : 'Рабочая среда'}
              </p>
              <Badge value={c.status} />
            </button>
          ))}
        </div>
        <h3 className="section-heading">Исходящие документы</h3>
        {table(
          [
            { label: 'Тип документа', render: (r: Row) => <b className="mono">{r.kind}</b> },
            { label: 'Владелец', render: (r: Row) => ownerName(r.owner_id) },
            { label: 'Создан', render: (r: Row) => date(r.created) },
            {
              label: 'Блокировки получателей',
              render: (r: Row) => r.locked_by.join(', ') || 'Нет',
            },
            { label: 'Статус', render: (r: Row) => <Badge value={r.status} /> },
          ],
          rows('outbox').filter(eligible),
          (r) => setDetail({ type: 'outbox', id: r.id }),
        )}
      </>
    );
  }
  function renderAudit() {
    return table(
      [
        { label: 'Событие', render: (r: Row) => <b className="mono">{r.action}</b> },
        { label: 'Объект', render: (r: Row) => <span className="mono">{r.object_id}</span> },
        {
          label: 'Сотрудник',
          render: (r: Row) => data.users.find((u: Row) => u.id === r.user_id)?.name || r.user_id,
        },
        { label: 'Время', render: (r: Row) => date(r.created) },
        { label: 'Контекст', render: (r: Row) => ownerName(r.owner_id) },
      ],
      rows('events').filter(eligible),
      (r) => setDetail({ type: 'event', id: r.id }),
    );
  }
  function renderSettings() {
    return (
      <>
        <div className="settings-grid">
          <section className="card pad">
            <h3>Организации и склады</h3>
            <p className="muted">Структура учёта и области доступа</p>
            {data.owners.map((o: Row) => (
              <div className="settings-row" key={o.id}>
                <Boxes size={19} />
                <b>{o.name}</b>
                <span className="mono">{o.code}</span>
              </div>
            ))}
            {can('organization.write') && btn('Добавить организацию', () => open('owner'))}
            {data.warehouses.map((w: Row) => (
              <div className="settings-row" key={w.id}>
                <MapPin size={19} />
                <b>{w.name}</b>
                <span className="mono">{w.code}</span>
              </div>
            ))}
            {can('organization.write') && btn('Добавить склад', () => open('warehouse'))}
          </section>
          <section className="card pad">
            <h3>Профили процессов</h3>
            <p className="muted">Сохраняемые параметры для дальнейшей настройки</p>
            {['workflow', 'company', 'packing', 'retention'].map((key) => (
              <button
                key={key}
                className="settings-row link"
                onClick={() => open('setting', { key, value: data.settings[key] || {} })}
              >
                <Settings size={19} />
                <b>
                  {
                    {
                      workflow: 'Правила процессов',
                      company: 'Реквизиты компании',
                      packing: 'Профиль упаковки',
                      retention: 'Политика хранения',
                    }[key]
                  }
                </b>
                <ChevronRight size={17} />
              </button>
            ))}
            <small>
              Параметры сохраняются как профили. Изменение алгоритмов требует реализации
              соответствующих правил.
            </small>
          </section>
          <section className="card pad">
            <ShieldCheck size={26} />
            <h3>Резервная копия</h3>
            <p>
              Согласованная копия SQLite включает документы, товарный учёт, пользователей и журнал.
            </p>
            {can('system.backup') && !data.user.owners.length && !data.user.warehouses.length && (
              <a className="button" href="/api/backup">
                <Download size={16} /> Скачать копию базы
              </a>
            )}
          </section>
          <section className="card pad">
            <Wifi size={26} />
            <h3>Подключение ТСД</h3>
            <p>
              Запустите сервер с доступом из локальной сети и откройте на терминале адрес сервера с
              путём <code>/tsd</code>.
            </p>
            <span className="pill">HID · Enter · онлайн</span>
            <p className="muted">Сканер и принтер проверяются на конкретном оборудовании.</p>
          </section>
        </div>
      </>
    );
  }
  const renderPage = () => {
    if (page === 'tsd' ? !can('tsd.use') : !visibleNav.some((n) => n[0] === page))
      return <div className="work-empty">Открываем ваше рабочее место…</div>;
    switch (page) {
      case 'handover':
        return (
          <React.Suspense fallback={<p>Загружаем передачу…</p>}>
            <CarrierHandover
              key={data.user.id}
              data={data}
              request={api}
              onChanged={load}
              onDocument={(id) => showDoc({ id })}
            />
          </React.Suspense>
        );
      case 'unit-inventory':
        return (
          <React.Suspense fallback={<p>Загружаем пересчёт тары…</p>}>
            <UnitInventoryWorkspace data={data} request={api} onChanged={load} />
          </React.Suspense>
        );
      case 'containers':
        return (
          <React.Suspense fallback={<p>Загружаем грузовые единицы…</p>}>
            <ContainerWorkspace
              key={data.user.id}
              data={data}
              request={api}
              onChanged={load}
              onDocument={(id) => showDoc({ id })}
              onProduct={(id) => showProduct(id)}
            />
          </React.Suspense>
        );
      case 'work':
        return (
          <React.Suspense fallback={<p>Загружаем мою работу…</p>}>
            <Workbench
              key={data.user.id}
              data={data}
              sections={visibleNav.map(([id, label]) => ({ id, label }))}
              request={api}
              onChanged={load}
              navigate={navigate}
              onDocument={(id) => showDoc({ id })}
            />
          </React.Suspense>
        );
      case 'staff':
        return (
          <React.Suspense fallback={<p>Загружаем команду…</p>}>
            <StaffWorkspace key={data.user.id} data={data} request={api} onChanged={load} />
          </React.Suspense>
        );
      case 'quality':
        return (
          <React.Suspense fallback={<p>Загружаем контроль…</p>}>
            <QualityWorkspace
              key={data.user.id}
              data={data}
              request={api}
              onChanged={load}
              navigate={navigate}
              onDocument={(id) => showDoc({ id })}
            />
          </React.Suspense>
        );
      case 'policies':
        return (
          <React.Suspense fallback={<p>Загружаем правила…</p>}>
            <OperatingProfiles key={data.user.id} data={data} request={api} onChanged={load} />
          </React.Suspense>
        );
      case 'clusters':
        return (
          <React.Suspense fallback={<p>Загружаем тележки…</p>}>
            <ClusterWorkspace
              key={data.user.id}
              data={data}
              owner={owner}
              warehouse={warehouse}
              search={search}
              request={api}
              onChanged={load}
              onDocument={(id) => showDoc({ id })}
            />
          </React.Suspense>
        );
      case 'verification':
        return (
          <React.Suspense fallback={<div className="notice">Загружаем программу проверки…</div>}>
            <VerificationCenter data={data} />
          </React.Suspense>
        );
      case 'dashboard':
        return renderDashboard();
      case 'tsd':
        return (
          <>
            {renderTsd()}
            {!tsdActive && visibleNav.some(([id]) => ['tasks', 'clusters'].includes(id)) && (
              <PickIncidents data={data} request={api} onChanged={load} />
            )}
          </>
        );
      case 'tasks':
        return (
          <>
            {renderTasks()}
            <PickIncidents data={data} request={api} onChanged={load} />
          </>
        );
      case 'stock':
        return renderStock();
      case 'products':
      case 'kits':
        return renderProducts();
      case 'orders':
        return (
          <>
            {can('order.reserve') && (
              <OrderBatchRelease
                key={data.user.id + ':' + owner + ':' + warehouse + ':' + search + ':' + filter}
                data={data}
                orders={orderDocs
                  .filter(eligible)
                  .filter((o: Row) => filter === 'all' || o.status === filter)}
                request={api}
                onChanged={load}
              />
            )}
            {listDocs('order')}
          </>
        );
      case 'receipts':
        return (
          <InboundWorkspace
            data={data}
            owner={owner}
            warehouse={warehouse}
            search={search}
            request={api}
            onDocument={(id) => showDoc({ id })}
            onParties={() => navigate('parties')}
          />
        );
      case 'parties':
        return <Counterparties data={data} owner={owner} request={api} onChanged={load} />;
      case 'disposition':
        return (
          <React.Suspense fallback={<p>Загружаем решения по товарам…</p>}>
            <ReturnDisposition
              key={data.user.id}
              data={data}
              owner={owner}
              warehouse={warehouse}
              request={api}
              onChanged={load}
            />
          </React.Suspense>
        );
      case 'returns':
        return (
          <>
            {['owner', 'client_operator'].includes(data.user.role) &&
              can('return.disposition.approve') && (
                <div className="toolbar" aria-label="Разделы возвратов клиента">
                  <button
                    className={'button' + (!clientReturnDecisions ? ' primary' : '')}
                    onClick={() => setClientReturnDecisions(false)}
                  >
                    Возвратные посылки
                  </button>
                  <button
                    className={'button' + (clientReturnDecisions ? ' primary' : '')}
                    onClick={() => setClientReturnDecisions(true)}
                  >
                    Решения по принятому товару
                  </button>
                </div>
              )}
            {clientReturnDecisions &&
            ['owner', 'client_operator'].includes(data.user.role) &&
            can('return.disposition.approve') ? (
              <React.Suspense fallback={<p>Загружаем решения по товарам…</p>}>
                <ReturnDisposition
                  key={data.user.id}
                  data={data}
                  owner={owner}
                  warehouse={warehouse}
                  request={api}
                  onChanged={load}
                  onReturnToParcels={() => setClientReturnDecisions(false)}
                />
              </React.Suspense>
            ) : (
              <ReturnsWorkspace
                data={data}
                owner={owner}
                warehouse={warehouse}
                search={search}
                request={api}
                onChanged={load}
                onOpenOrder={(id) => showDoc({ id })}
              />
            )}
          </>
        );
      case 'inventory':
        return (
          <React.Suspense fallback={<p>Загружаем пересчёт…</p>}>
            <InventoryWorkspace
              data={data}
              owner={owner}
              warehouse={warehouse}
              request={api}
              onChanged={load}
              onProduct={(id) => showProduct(id)}
              onDocument={(id) => showDoc({ id })}
            />
          </React.Suspense>
        );
      case 'packing':
        return listDocs(
          'order',
          orderDocs.filter((o: Row) =>
            ['picked', 'consolidated', 'waiting_fbo', 'packed'].includes(o.status),
          ),
        );
      case 'shipping':
        return (
          <React.Suspense fallback={<p>Загружаем рабочее место погрузки…</p>}>
            <ShippingWorkspace
              data={data}
              owner={owner}
              warehouse={warehouse}
              request={api}
              onChanged={load}
              onDocument={(id) => showDoc({ id })}
            />
          </React.Suspense>
        );
      case 'shipments':
        return listDocs(
          'order',
          orderDocs.filter((o: Row) =>
            ['packed', 'shipped', 'waiting_arrival', 'waiting_fbo'].includes(o.status),
          ),
        );
      case 'locations':
        return renderLocations();
      case 'unknown':
        return (
          <UnknownWorkspace
            data={data}
            owner={owner}
            warehouse={warehouse}
            request={api}
            onChanged={load}
            onProduct={(id) => showProduct(id)}
          />
        );
      case 'services':
        return listDocs('service');
      case 'claims':
        return listDocs('claim');
      case 'billing':
        return renderBilling();
      case 'reports':
        return renderReports();
      case 'users':
        return renderUsers();
      case 'access':
        return (
          <AccessManagement
            data={data}
            request={api}
            onChanged={load}
            onEditUser={(u) => open('user', u)}
          />
        );
      case 'integrations':
        return renderIntegrations();
      case 'audit':
        return renderAudit();
      case 'settings':
        return renderSettings();
      default:
        return <Empty />;
    }
  };
  const details = detail
    ? (
        (
          {
            document: data.documents,
            stock: data.stock,
            product: data.products,
            location: data.locations,
            outbox: data.outbox,
            event: data.events,
          } as Record<string, Row[]>
        )[detail.type] || []
      ).find((x: Row) => x.id === detail.id) || detail.record
    : null;
  function detailActions(r: Row) {
    const actions: React.ReactNode[] = [];
    if (detail?.type === 'document') {
      if (
        r.kind === 'receipt' &&
        ['expected', 'receiving', 'partial'].includes(r.status) &&
        can('receipt.post') &&
        r.body.inbound?.stage !== 'hold' &&
        (!r.body.inbound?.require_arrival ||
          ['receiving', 'identification'].includes(r.body.inbound?.stage))
      )
        actions.push(
          btn('Принять и разместить', () => open('receipt_post', { ...r, ...r.body }), true),
        );
      if (r.kind === 'order') {
        if (r.body.cluster && can('cluster.read'))
          actions.push(
            <a
              className="button"
              href={'/?cluster_id=' + encodeURIComponent(r.body.cluster.id) + '#clusters'}
            >
              Тележка · {r.body.cluster.slot_barcode}
            </a>,
          );
        if (r.status === 'picked' && can('pack.write') && can('tsd.use'))
          actions.push(
            <a className="button primary" href={'/tsd?order_id=' + encodeURIComponent(r.id)}>
              Упаковать по местам на ТСД
            </a>,
          );
        if (r.status === 'discrepancy_hold' && can('order.reserve'))
          actions.push(
            btn(
              'Восстановить оставшуюся комплектацию',
              () => {
                const reason = prompt(
                  'Основание повторного выпуска. Карантинный товар не будет зарезервирован до отдельного решения качества.',
                );
                if (reason)
                  safe('order.discrepancy.restart', { id: r.id, version: r.version, reason });
              },
              true,
            ),
          );
        if (['new', 'waiting'].includes(r.status) && can('order.reserve'))
          actions.push(btn('Выпустить в отбор', () => safe('order.reserve', { id: r.id }), true));
        if (
          [
            'picking',
            'consolidation_ready',
            'consolidating',
            'cancel_requested',
            'amending',
          ].includes(r.status) &&
          can('task.execute')
        )
          actions.push(
            btn(
              'Открыть задание',
              () => {
                setDetail(null);
                navigate('tasks');
              },
              true,
            ),
          );
        if (['picked', 'consolidated'].includes(r.status) && can('pack.write'))
          actions.push(
            btn(
              'Проверить и упаковать',
              () => open('pack', { id: r.id, lines: r.body.lines }),
              true,
            ),
          );
        if (r.status === 'waiting_fbo' && can('order.write'))
          actions.push(btn('Указать FBO-коды', () => open('fbo', { id: r.id }), true));
        const parcel = data.parcels.find((p: Row) => p.order_id === r.id && p.status !== 'invalid');
        if (parcel) {
          if (parcel.body?.schema !== 'multi-place-v1')
            actions.push(
              btn('Печатать ярлык', () => {
                setPrint({ parcel, order: r });
                setTimeout(() => window.print(), 200);
              }),
            );
          if (
            ['packed', 'waiting_fbo'].includes(r.status) &&
            can('pack.write') &&
            parcel.status !== 'verified' &&
            parcel.body?.schema !== 'multi-place-v1'
          )
            actions.push(
              btn('Проверить ярлык', () => open('verify', { id: parcel.id, barcode: '' })),
            );
          if (r.status === 'packed' && can('shipment.write'))
            actions.push(
              btn(
                'Передать в доставку',
                () => open('ship', { id: r.id }),
                true,
                !data.parcels
                  .filter((p: Row) => p.order_id === r.id && p.status !== 'invalid')
                  .every((p: Row) => p.status === 'verified'),
              ),
            );
        }
        if (r.status === 'waiting_arrival' && can('parcel.receive'))
          actions.push(
            btn(
              'Принять готовую посылку',
              () =>
                open('arrive', { id: r.id, owner_id: r.owner_id, warehouse_id: r.warehouse_id }),
              true,
            ),
          );
        if (
          !['canceled', 'cancel_requested', 'returned', 'amending'].includes(r.status) &&
          can('order.cancel')
        )
          actions.push(
            btn('Отменить / вернуть', () => open('cancel', { id: r.id, version: r.version })),
          );
      }
      if (r.kind === 'return' && can('return.read'))
        actions.push(
          btn(
            'Физическая приёмка возврата',
            () => {
              setModal(null);
              location.href =
                '/?' +
                (r.body.return_v2 ? 'return_id=' + encodeURIComponent(r.id) : '') +
                '#returns';
            },
            true,
          ),
        );
      if (r.kind === 'inventory' && r.body.inventory_v2)
        actions.push(
          <a
            className="button primary"
            href={'/?inventory_id=' + encodeURIComponent(r.id) + '#inventory'}
          >
            Открыть раунды инвентаризации
          </a>,
        );
      if (
        r.kind === 'inventory' &&
        !r.body.inventory_v2 &&
        r.status === 'counting' &&
        can('inventory.count')
      )
        actions.push(btn('Внести пересчёт', () => open('count', { ...r, ...r.body }), true));
      if (
        r.kind === 'inventory' &&
        !r.body.inventory_v2 &&
        r.status === 'review' &&
        can('inventory.approve')
      )
        actions.push(btn('Утвердить расхождения', () => open('approve', { id: r.id }), true));
      if (
        ['service', 'claim', 'wave', 'trip'].includes(r.kind) &&
        r.status !== 'completed' &&
        can(r.kind === 'claim' ? 'claim.write' : 'service.write')
      )
        actions.push(btn('Завершить', () => open('finish', { id: r.id, kind: r.kind }), true));
    } else if (detail?.type === 'product' && can('products.write'))
      actions.push(btn('Изменить карточку', () => open('product', r), true));
    else if (detail?.type === 'location' && can('location.write'))
      actions.push(btn('Изменить ячейку', () => open('location', r), true));
    else if (detail?.type === 'stock') {
      if (can('move.write'))
        actions.push(
          btn('Задание на перемещение', () => open('move_task', r)),
          btn('Переместить', () => open('move', r), true),
          btn(r.state === 'long_storage' ? 'Вернуть короб с ДХ' : 'Убрать короб на ДХ', () =>
            open(r.state === 'long_storage' ? 'restore' : 'long', r),
          ),
        );
      if (can('kit.write') && product(r.product_id).type === 'kit')
        actions.push(btn('Разобрать комплект', () => open('disassemble', r)));
      if (can('quality.write')) actions.push(btn('Качество / карантин', () => open('quality', r)));
    } else if (detail?.type === 'outbox' && can('integration.write'))
      actions.push(
        btn('Блокировать', () => open('lock', r)),
        btn('Разблокировать', () => open('unlock', r)),
      );
    return actions;
  }
  const fmt = (k: string, v: any): React.ReactNode => {
    if (k === 'role') return data.roles[v] || 'Неизвестная роль';
    if (k === 'role_name') return v;
    if (k === 'product_id') return product(v).name;
    if (k === 'location_id') return loc(v);
    if (k === 'owner_id') return ownerName(v);
    if (k === 'warehouse_id') return whName(v);
    if (k === 'status') return <Badge value={v} />;
    if (k === 'quality') return quality[v];
    if (k === 'state') return stockState[v];
    if (k === 'tracking') return tracking[v];
    if (k === 'kind' || k === 'type') return kind[v] || v;
    if (k === 'created' || k === 'updated') return date(v);
    if (typeof v === 'boolean') return v ? 'Да' : 'Нет';
    if (v === null || v === '' || v === undefined) return '—';
    if (typeof v === 'object')
      return (
        <pre>
          {JSON.stringify(
            v,
            (key, value) =>
              key === 'role' && typeof value === 'string' ? data.roles[value] || value : value,
            2,
          )}
        </pre>
      );
    return String(v);
  };
  function detailContent(r: Row) {
    const body = r.body || {};
    return (
      <>
        <div className="drawer-head">
          <span className="eyebrow">
            {detail?.type === 'document' ? kind[r.kind] : 'КАРТОЧКА ОБЪЕКТА'}
          </span>
          <button
            className="icon-button"
            onClick={() => setDetail(null)}
            aria-label="Закрыть карточку"
          >
            <X />
          </button>
          <h2>{r.number || r.name || r.code || product(r.product_id).name || r.kind}</h2>
          {r.status && <Badge value={r.status} />}
        </div>
        <div className="drawer-actions">{detailActions(r)}</div>
        {detail?.type === 'document' && can('files.read') && (
          <div className="attachments">
            <h3>Вложения</h3>
            {data.attachments
              .filter((f: Row) => f.document_id === r.id)
              .map((f: Row) => (
                <a key={f.id} href={'/api/attachment/' + f.id} className="file-item">
                  <FileText size={17} />
                  <span>
                    {f.name}
                    <small>{Math.ceil(f.size / 1024)} КБ</small>
                  </span>
                  <Download size={16} />
                </a>
              ))}
            {can('files.write') && (
              <label className="file-upload">
                <Plus size={16} /> Прикрепить документ / фото · до 2 МБ
                <input
                  type="file"
                  onChange={(e) => e.target.files?.[0] && upload(r.id, e.target.files[0])}
                />
              </label>
            )}
          </div>
        )}
        {r.kind === 'order' && (
          <div className="order-timeline">
            {['new', 'picking', 'picked', 'packed', 'shipped'].map((s) => (
              <span key={s} className={s === r.status ? 'current' : ''}>
                <CheckCircle2 size={16} />
                {status[s]}
              </span>
            ))}
          </div>
        )}
        {r.kind === 'receipt' && (
          <ReceiptDetails
            document={r}
            data={data}
            request={api}
            onChanged={refreshDetail}
            onProduct={(id) => showProduct(id)}
          />
        )}
        {r.kind === 'order' && (
          <>
            <PartialSupply
              key={'supply' + data.user.id + r.id}
              document={r}
              data={data}
              request={api}
              onChanged={refreshDetail}
            />
            <OrderPartialSummary
              key={data.user.id + r.id}
              document={r}
              data={data}
              request={api}
              onChanged={refreshDetail}
            />
          </>
        )}
        {['order', 'receipt'].includes(r.kind) && (
          <DocumentFields
            key={data.user.id + r.id + 'fields'}
            document={r}
            data={data}
            request={api}
            onChanged={refreshDetail}
          />
        )}
        {r.kind === 'order' && <CommerceDetails document={r} />}
        {r.kind === 'order' && detail?.type === 'document' && (
          <PackingPlaces
            document={r}
            data={data}
            request={api}
            onChanged={refreshDetail}
            onProduct={(id) => showProduct(id)}
          />
        )}
        <div className="detail-list">
          {Object.entries({ ...r, ...body })
            .filter(
              ([k]) =>
                ![
                  'id',
                  'body',
                  'lines',
                  'lease',
                  'version',
                  'barcodes',
                  'bom',
                  'attributes',
                  'inbound',
                  'commerce',
                ].includes(k),
            )
            .map(([k, v]) => (
              <div className="detail-item" key={k}>
                <dt>{fieldNames[k] || k}</dt>
                <dd>
                  {k === 'service_code'
                    ? body.service_name ||
                      data.tariffs?.find(
                        (t: Row) => t.service === v && (!t.owner_id || t.owner_id === r.owner_id),
                      )?.name ||
                      v
                    : fmt(k, v)}
                </dd>
              </div>
            ))}
        </div>
        {data.incoming_parcels?.some((x: Row) => x.order_id === r.id) && (
          <>
            <h3>Входящие посылки</h3>
            {table(
              [
                { label: 'Посылка', render: (x: Row) => <b className="mono">{x.barcode}</b> },
                { label: 'Адрес', render: (x: Row) => loc(x.location_id) },
                { label: 'Состояние', render: (x: Row) => <Badge value={x.status} /> },
              ],
              data.incoming_parcels.filter((x: Row) => x.order_id === r.id),
            )}
          </>
        )}
        {r.kind === 'order' && (
          <OrderContents
            order={r}
            data={data}
            request={api}
            onProduct={showProduct}
            onChanged={refreshDetail}
            onOpenOrder={(id) => showDoc({ id })}
          />
        )}
        {body.lines && !['order', 'receipt'].includes(r.kind) && (
          <>
            <h3>Состав документа</h3>
            {table(
              [
                {
                  label: 'Товар',
                  render: (l: Row) => (
                    <div>
                      <b>{product(l.product_id).name}</b>
                      <small>{product(l.product_id).sku}</small>
                    </div>
                  ),
                },
                {
                  label: 'Количество',
                  render: (l: Row) =>
                    l.quantity
                      ? num(l.quantity) + ' ' + product(l.product_id).unit
                      : (l.actual ?? 'Не пересчитано'),
                },
                { label: 'Партия / серия', render: (l: Row) => l.lot || l.serial || '—' },
              ],
              body.lines,
            )}
          </>
        )}
        {detail?.type === 'stock' && (
          <>
            <h3>История товара</h3>
            {table(
              [
                { label: 'Операция', render: (m: Row) => m.reason },
                { label: 'Количество', render: (m: Row) => num(m.quantity) },
                { label: 'Когда', render: (m: Row) => date(m.created) },
              ],
              data.movements.filter((m: Row) => m.from_id === r.id || m.to_id === r.id),
            )}
          </>
        )}
        {detail?.type === 'product' && (
          <>
            {['barcodes', 'bom', 'attributes'].map((key) => (
              <div key={key}>
                <h3>{fieldNames[key]}</h3>
                <pre>{JSON.stringify(r[key], null, 2)}</pre>
              </div>
            ))}
          </>
        )}
        {data.parcels
          .filter((p: Row) => p.order_id === r.id)
          .map((p: Row) => (
            <Label key={p.id} parcel={p} order={r} />
          ))}
      </>
    );
  }
  return (
    <ScannerContext.Provider value={simulatedScanner}>
      <div className={'app ' + (page === 'tsd' ? 'handheld' : '')}>
        <aside className={'sidebar ' + (side ? 'open' : '')}>
          <button className="brand" onClick={() => navigate(data.work?.home || 'dashboard')}>
            <span className="brand-icon">
              <Boxes size={23} />
            </span>
            Склад<span>OS</span>
          </button>
          <div className="workspace-label">{data.roles[data.user.role]}</div>
          <WorkspaceNavigation
            key={data.user.id}
            items={visibleNav}
            page={page}
            navigate={navigate}
            badgeCount={badgeCount}
            canScan={can('tsd.use')}
          />
          <div className="sidebar-bottom">
            <span className="dot" /> {data.demo ? 'Демонстрационная база' : 'Локальная база'}
            <small>СкладOS 1.0</small>
          </div>
        </aside>
        <div className="workspace">
          <header className="topbar">
            <button className="icon-button mobile-menu" onClick={() => setSide(!side)}>
              <Menu />
            </button>
            <div className="breadcrumbs">
              Рабочее пространство <ChevronRight size={14} /> <b>{titles[page]}</b>
            </div>
            <div className="topbar-right">
              <span className={'online ' + (!connected ? 'connection-offline' : '')}>
                <span className="dot" /> {connected ? 'Онлайн' : 'Нет связи'}
              </span>
              <button className="user-menu" onClick={() => open('account')}>
                <span className="avatar">{data.user.name[0]}</span>
                <span>
                  <b>{data.user.name}</b>
                  <small>{data.roles[data.user.role]}</small>
                </span>
                <ChevronDown size={15} />
              </button>
            </div>
          </header>
          <main>
            <div className="page-title">
              <div>
                <div className="eyebrow">{data.demo ? 'УЧЕБНЫЙ СКЛАД' : 'УПРАВЛЕНИЕ СКЛАДОМ'}</div>
                <h1>{titles[page]}</h1>
                <p>{desc[page] || 'Рабочие операции и контроль исполнения'}</p>
              </div>
              <div className="title-actions">
                {can('report.read') && !['dashboard', 'verification'].includes(page) && (
                  <button className="button" onClick={() => navigate('reports')}>
                    <Download size={16} /> Экспорт
                  </button>
                )}
                {actionButton()}
              </div>
            </div>
            {!(page === 'tsd' && tsdActive) &&
              ![
                'tsd',
                'verification',
                'work',
                'staff',
                'quality',
                'policies',
                'handover',
                'containers',
                'unit-inventory',
              ].includes(page) && (
                <div className="control-bar">
                  <label className="global-search">
                    <Search size={18} />
                    <input
                      placeholder="Найти по номеру, товару, партии…"
                      value={search}
                      onChange={(e) => setSearch(e.target.value)}
                    />
                    <kbd>Ctrl K</kbd>
                  </label>
                  <div className="context-select">
                    <Boxes size={16} />
                    <select
                      aria-label="Владелец"
                      value={owner}
                      onChange={(e) => setOwner(e.target.value)}
                    >
                      <option value="">Все владельцы</option>
                      {data.owners.map((o: Row) => (
                        <option key={o.id} value={o.id}>
                          {o.name}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="context-select">
                    <MapPin size={16} />
                    <select
                      aria-label="Склад"
                      value={warehouse}
                      onChange={(e) => setWarehouse(e.target.value)}
                    >
                      <option value="">Все склады</option>
                      {data.warehouses.map((w: Row) => (
                        <option key={w.id} value={w.id}>
                          {w.name}
                        </option>
                      ))}
                    </select>
                  </div>
                  <button className="icon-button" aria-label="Обновить данные" onClick={load}>
                    <RefreshCw size={17} />
                  </button>
                  <SavedView
                    key={data.user.id + ':' + page}
                    userId={data.user.id}
                    page={page}
                    value={{ owner, warehouse, search, filter }}
                    apply={(saved) => {
                      setOwner(
                        data.owners.some((o: Row) => o.id === saved.owner) ? saved.owner : '',
                      );
                      setWarehouse(
                        data.warehouses.some((w: Row) => w.id === saved.warehouse)
                          ? saved.warehouse
                          : '',
                      );
                      setSearch(typeof saved.search === 'string' ? saved.search.slice(0, 200) : '');
                      setFilter(
                        ['all', 'mine', 'held', 'completed', ...Object.keys(status)].includes(
                          saved.filter,
                        )
                          ? saved.filter
                          : 'all',
                      );
                    }}
                  />
                </div>
              )}
            <ProcessHint key={data.user.id + ':' + page} page={page} data={data} />
            {error && <div className="error">{error}</div>}
            {renderPage()}
            <footer>
              <span>
                <ShieldCheck size={14} /> {data.roles[data.user.role]} · область доступа проверяется
                сервером
              </span>
              <span>
                Синхронизировано{' '}
                {new Date(data.device.server_time).toLocaleTimeString('ru-RU', {
                  hour: '2-digit',
                  minute: '2-digit',
                })}
              </span>
            </footer>
          </main>
        </div>
        {detail && details && (
          <div
            className="drawer-overlay"
            onMouseDown={(e) => e.target === e.currentTarget && setDetail(null)}
          >
            <aside className="drawer">{detailContent(details)}</aside>
          </div>
        )}
        {modal?.type === 'receipt' && (
          <ReceiptForm
            data={data}
            initial={modal.initial}
            request={api}
            onClose={() => setModal(null)}
            onSaved={async (id) => {
              setModal(null);
              await load();
              await showDoc({ id });
            }}
          />
        )}
        {modal && modal.type !== 'receipt' && (
          <FormDialog
            modal={modal}
            data={data}
            busy={busy}
            onClose={() => setModal(null)}
            run={run}
            logout={async () => {
              await api('logout', {});
              setData(null);
              setBoot({ ...boot, authenticated: false });
            }}
          />
        )}
        {toast && (
          <div role="status" className={'toast ' + (toast.ok ? 'success' : 'failure')}>
            {toast.ok ? <CheckCircle2 size={20} /> : <AlertTriangle size={20} />}
            <span>{toast.text}</span>
            <button className="icon-button" onClick={() => setToast(null)}>
              <X size={16} />
            </button>
          </div>
        )}
        {dossier && (
          <ProductDossier
            id={dossier.id}
            item={dossier.item}
            orderId={dossier.orderId}
            data={data}
            request={api}
            onClose={() => setDossier(null)}
            onChanged={() => {
              load();
            }}
          />
        )}
        {print && (
          <div className="print-only">
            <Label {...(print as any)} />
          </div>
        )}
      </div>
    </ScannerContext.Provider>
  );
}

type Field = {
  key: string;
  label?: string;
  type?: string;
  options?: any[];
  required?: boolean;
  help?: string;
};
function FormDialog({
  modal,
  data,
  busy,
  onClose,
  run,
  logout,
}: {
  modal: Row;
  data: Row;
  busy: boolean;
  onClose: () => void;
  run: (a: string, d?: Row, c?: boolean) => Promise<Row>;
  logout: () => Promise<void>;
}) {
  const simulatedScanner = React.useContext(ScannerContext);
  const type = modal.type;
  const [v, setV] = useState<Row>({ ...modal.initial }),
    [error, setError] = useState(''),
    [scan, setScan] = useState(''),
    [fieldSchema, setFieldSchema] = useState<Row | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const [serviceChoices, setServiceChoices] = useState<Row[]>([]);
  useEffect(() => {
    if (type !== 'service' || !v.owner_id) return;
    let live = true;
    setServiceChoices([]);
    api('services/catalog?owner_id=' + encodeURIComponent(v.owner_id))
      .then((r) => {
        if (live) {
          setServiceChoices(r.items);
          setV((old: Row) => ({
            ...old,
            service_code: r.items.some((x: Row) => x.service === old.service_code)
              ? old.service_code
              : '',
          }));
        }
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [type, v.owner_id]);
  const change = (k: string, x: any) => setV((p: Row) => ({ ...p, [k]: x }));
  const can = (p: string) => data.permissions.includes(p);
  const owners = data.owners.map((o: Row) => [o.id, o.name]),
    warehouses = data.warehouses.map((o: Row) => [o.id, o.name]),
    locations = data.locations
      .filter((l: Row) => !v.warehouse_id || l.warehouse_id === v.warehouse_id)
      .map((l: Row) => [l.id, l.code + ' · ' + (kind[l.kind] || l.kind)]),
    products = data.products.filter((p: Row) => !v.owner_id || p.owner_id === v.owner_id);
  const F = (
    key: string,
    type = 'text',
    options?: any[],
    required = true,
    help?: string,
  ): Field => ({ key, type, options, required, help });
  const context = [F('owner_id', 'select', owners), F('warehouse_id', 'select', warehouses)];
  const locfield = F('location_id', 'select', locations);
  const prodfield = F(
    'product_id',
    'select',
    products.map((p: Row) => [p.id, p.sku + ' · ' + p.name]),
  );
  const defaults: Record<string, Row> = {
    product: {
      unit: 'шт',
      type: 'good',
      tracking: 'bulk',
      temperature: 'ambient',
      active: 1,
      barcodes: [],
      attributes: {},
      bom: [],
    },
    location: { kind: 'storage', temperature: 'ambient', blocked: 0 },
    order: { model: 'FBS' },
    user: { role: 'client_viewer', active: 1, owners: [], warehouses: [] },
    tariff: { service: 'receipt', unit: 'единица', owner_id: '', active: 1 },
    pack: { boxes: 1, material: 'Короб', scans: [] },
    quality: { quality: 'defective', state: 'quarantine' },
    connector: { kind: 'API', environment: 'test' },
    billing_close: { period: new Date().toISOString().slice(0, 7) },
  };
  useEffect(() => {
    setV({
      ...defaults[type],
      ...modal.initial,
      ...(type === 'receipt_post'
        ? {
            lines: modal.initial.lines
              .map((l: Row) => ({
                ...l,
                quantity: String(
                  Math.max(
                    0,
                    Number(l.quantity) - Number(modal.initial.posted?.[l.product_id] || 0),
                  ),
                ),
              }))
              .filter((l: Row) => Number(l.quantity) > 0),
          }
        : {}),
    });
    input.current?.focus();
  }, [modal]);
  useEffect(() => {
    if (!['product', 'order'].includes(type) || !v.owner_id) return;
    let alive = true;
    api(
      'field-schema?entity=' +
        type +
        '&owner_id=' +
        encodeURIComponent(v.owner_id) +
        (v.warehouse_id ? '&warehouse_id=' + encodeURIComponent(v.warehouse_id) : '') +
        '&category=' +
        encodeURIComponent(v.attributes?.category || ''),
    )
      .then((r) => {
        if (alive) setFieldSchema(r.schema);
      })
      .catch((e) => {
        if (alive) setError(e.message);
      });
    return () => {
      alive = false;
    };
  }, [type, v.owner_id, v.warehouse_id, v.attributes?.category]);
  const schemas: Record<string, Field[]> = {
    import: [
      F('owner_id', 'select', owners),
      {
        ...F('text', 'textarea'),
        label: 'Содержимое CSV',
        help: 'Первая строка — поля. Разделитель ; или ,. Пример: sku;name;tracking;unit;barcodes. Штрихкоды разделяются |. При совпадении артикула карточка обновляется.',
      },
    ],
    move_task: [locfield, F('quantity', 'number'), F('reason')],
    disassemble: [locfield, F('quantity', 'number'), F('reason')],
    product: [
      F('owner_id', 'select', owners),
      F('sku'),
      F('name'),
      F(
        'type',
        'select',
        Object.entries(kind).filter(([k]) =>
          ['good', 'kit', 'pack', 'service', 'flyer', 'advertising'].includes(k),
        ),
      ),
      F('tracking', 'select', Object.entries(tracking)),
      F('unit', 'select', ['шт', 'кг', 'г', 'л', 'м', 'м²', 'м³']),
      F('expiry_required', 'checkbox'),
      F('min_days', 'number', undefined, false),
      F('weight_g', 'number', undefined, false),
      F('length_mm', 'number', undefined, false),
      F('width_mm', 'number', undefined, false),
      F('height_mm', 'number', undefined, false),
      F('temperature', 'select', [
        ['ambient', 'Обычная'],
        ['cold', 'Холодная'],
        ['frozen', 'Морозильная'],
      ]),
      F('price', 'number', undefined, false),
      F(
        'barcodes',
        'json',
        undefined,
        false,
        'Массив строк или объектов {code, factor}. Коэффициент — количество в упаковке.',
      ),
      F(
        'attributes',
        'json',
        undefined,
        false,
        'Размер, цвет, опасность, правила совместимости и другие характеристики.',
      ),
      F(
        'bom',
        'json',
        undefined,
        false,
        'Состав: [{"product_id":"…","quantity":"1"}]. Идентификаторы есть в карточках и экспорте.',
      ),
      F('active', 'checkbox'),
    ],
    location: [
      F('warehouse_id', 'select', warehouses),
      F('code'),
      F('zone'),
      F(
        'kind',
        'select',
        ['storage', 'receiving', 'packing', 'returns', 'virtual', 'long'].map((k) => [k, kind[k]]),
      ),
      F('temperature', 'select', [
        ['ambient', 'Обычная'],
        ['cold', 'Холодная'],
        ['frozen', 'Морозильная'],
      ]),
      F('max_weight', 'number', undefined, false),
      F('max_volume', 'number', undefined, false),
      F('blocked', 'checkbox'),
    ],
    receipt: [...context, F('reference', 'text', undefined, false), F('allow_surplus', 'checkbox')],
    order: [
      ...context,
      F('reference', 'text', undefined, false),
      F('model', 'select', ['FBS', 'DBS', 'FBO', 'B2B', 'crossdock', 'cons', 'forward']),
      F('channel', 'text', undefined, false),
      F('customer', 'text', undefined, false),
      F('phone', 'text', undefined, false),
      F('address', 'text', undefined, false),
      F('not_before', 'date', undefined, false),
      F('is_fake_order', 'checkbox'),
      F(
        'incoming_parcels',
        'array',
        undefined,
        false,
        'Для cons / forward — по одному штрихкоду на строку.',
      ),
    ],
    return: [
      ...context,
      F(
        'order_id',
        'select',
        data.documents
          .filter(
            (d: Row) => d.kind === 'order' && ['shipped', 'return_requested'].includes(d.status),
          )
          .map((d: Row) => [d.id, d.number]),
      ),
      F('reason'),
    ],
    receipt_post: [locfield],
    return_post: [locfield],
    inventory: [...context, locfield],
    count: [],
    approve: [F('reason')],
    move: [locfield, F('quantity', 'number'), F('reason')],
    quality: [
      F('quantity', 'number'),
      F('quality', 'select', Object.entries(quality)),
      F('state', 'select', Object.entries(stockState)),
      F('reason'),
    ],
    long: [locfield, F('reason')],
    restore: [locfield, F('reason')],
    assemble: [
      ...context,
      {
        ...prodfield,
        options: products.filter((p: Row) => p.type === 'kit').map((p: Row) => [p.id, p.name]),
      },
      F('quantity', 'number'),
      locfield,
    ],
    pack: [
      F('weight_g', 'number'),
      F('boxes', 'number'),
      F('material'),
      F(
        'scans',
        'array',
        undefined,
        false,
        'Сканируйте каждую единицу отдельной строкой. Для упаковочного штрихкода применяется коэффициент.',
      ),
    ],
    verify: [F('barcode')],
    fbo: [F('codes', 'array')],
    ship: [F('trip')],
    arrive: [F('barcode'), locfield, F('location_barcode')],
    cancel: [F('reason')],
    assign: [
      F(
        'user_id',
        'select',
        data.assignees
          .filter((u: Row) => u.active)
          .map((u: Row) => [u.id, u.name + ' · ' + data.roles[u.role]]),
      ),
      F(
        'reason',
        'textarea',
        undefined,
        false,
        'При смене исполнителя активного задания или после отзыва прав укажите основание и подтвердите фактическую передачу товара.',
      ),
    ],
    service: [
      ...context,
      F('title'),
      F(
        'service_code',
        'select',
        serviceChoices.map((row: Row) => [row.service, row.name + ' · ' + row.unit]),
        true,
      ),
      F('description', 'textarea'),
      F('quantity', 'number'),
    ],
    claim: [...context, F('title'), F('description', 'textarea')],
    finish: [F('resolution', 'textarea')],
    tariff: [
      F('owner_id', 'select', [['', 'Общий тариф'], ...owners], false),
      F('service'),
      F('name'),
      F('rate', 'number'),
      F('unit'),
      F('active', 'checkbox'),
    ],
    adjustment: [...context, F('period', 'month'), F('amount', 'number'), F('reason')],
    billing_close: [...context, F('period', 'month')],
    user: [
      F('username'),
      F('name'),
      F(
        'password',
        'password',
        undefined,
        !v.id,
        'Не менее 12 символов. Для существующего пользователя оставьте пустым, чтобы сохранить пароль.',
      ),
      F(
        'role',
        'select',
        Object.entries(data.roles).filter(
          ([k]) =>
            !['owner', 'client_operator', 'client_viewer'].includes(data.user.role) ||
            ['owner', 'client_operator', 'client_viewer'].includes(k),
        ),
      ),
      F('owners', 'multi', owners, false),
      F('warehouses', 'multi', warehouses, false),
      F('active', 'checkbox'),
    ],
    connector: [
      F('owner_id', 'select', [['', 'Общий контур'], ...owners], false),
      F('name'),
      F('kind'),
      F('environment', 'select', [
        ['test', 'Тестовая'],
        ['production', 'Рабочая'],
      ]),
      F('endpoint', 'text', undefined, false),
      F('notes', 'textarea', undefined, false),
    ],
    lock: [F('consumer')],
    unlock: [F('consumer'), F('reason')],
    owner: [F('name'), F('code')],
    warehouse: [F('name'), F('code'), F('address', 'text', undefined, false)],
    setting: [F('value', 'json')],
  };
  const names: Record<string, string> = {
    import: 'Импорт каталога товаров',
    move_task: 'Задание на перемещение / пополнение',
    disassemble: 'Разукомплектация',
    product: 'Карточка товара',
    location: 'Ячейка хранения',
    receipt: 'Новая поставка',
    order: 'Новый заказ',
    return: 'Оформление возврата',
    receipt_post: 'Фактическая приёмка и размещение',
    return_post: 'Приём возврата',
    inventory: 'Новая инвентаризация',
    count: 'Слепой пересчёт',
    approve: 'Утверждение расхождений',
    move: 'Перемещение товара',
    quality: 'Качество и доступность',
    long: 'Передать целый короб на ДХ',
    restore: 'Вернуть целый короб с ДХ',
    assemble: 'Сборка комплекта',
    pack: 'Контроль и упаковка',
    verify: 'Физическая проверка ярлыка',
    fbo: 'Внешние коды FBO',
    ship: 'Передача перевозчику',
    arrive: 'Приём готовой посылки',
    cancel: 'Отмена и обратная логистика',
    assign: 'Назначение задания',
    service: 'Заявка на дополнительную услугу',
    claim: 'Новая претензия',
    finish: 'Завершение работы',
    tariff: 'Тариф на операцию',
    adjustment: 'Корректировка начислений',
    billing_close: 'Закрытие периода',
    user: 'Учётная запись и область доступа',
    connector: 'Параметры подключения',
    lock: 'Блокировка обмена',
    unlock: 'Разблокировка обмена',
    owner: 'Новая организация',
    warehouse: 'Новый склад',
    setting: 'Профиль настроек',
    scan: 'Выполнение задания',
    account: 'Ваше рабочее пространство',
  };
  async function submit(e: FormEvent) {
    e.preventDefault();
    setError('');
    try {
      const actions: Record<string, string> = {
        import: 'product.import',
        move_task: 'stock.task',
        disassemble: 'kit.disassemble',
        product: 'product.save',
        location: 'location.save',
        receipt: 'receipt.create',
        order: 'order.create',
        return: 'return.create',
        receipt_post: 'receipt.post',
        return_post: 'return.post',
        inventory: 'inventory.create',
        count: 'inventory.count',
        approve: 'inventory.approve',
        move: 'stock.move',
        quality: 'stock.quality',
        long: 'stock.long',
        restore: 'stock.restore',
        assemble: 'kit.assemble',
        pack: 'order.pack',
        verify: 'parcel.verify',
        fbo: 'fbo.complete',
        ship: 'order.ship',
        arrive: 'parcel.arrive',
        cancel: 'order.cancel',
        assign: 'task.assign',
        service: 'document.create',
        claim: 'claim.create',
        finish: v.kind === 'claim' ? 'claim.resolve' : 'document.finish',
        tariff: 'tariff.save',
        adjustment: 'billing.adjust',
        billing_close: 'billing.close',
        user: 'user.save',
        connector: 'connector.save',
        lock: 'outbox.lock',
        unlock: 'outbox.unlock',
        owner: 'owner.create',
        warehouse: 'warehouse.create',
        setting: 'settings.save',
      };
      await run(actions[type], { ...v, ...(type === 'service' ? { kind: 'service' } : {}) });
    } catch (e) {
      setError((e as Error).message);
    }
  }
  function field(f: Field) {
    if (type === 'product' && f.key === 'barcodes')
      return (
        <div className="wide work-form" key="barcodes">
          <h3>Штрихкоды и упаковочные коэффициенты</h3>
          {(v.barcodes || []).map((entry: any, i: number) => {
            const row = typeof entry === 'string' ? { code: entry, factor: '1' } : entry;
            return (
              <div className="work-field-row" key={i}>
                <label>
                  Код
                  <input
                    required
                    value={row.code}
                    onChange={(e) =>
                      change(
                        'barcodes',
                        v.barcodes.map((x: any, n: number) =>
                          n === i ? { ...row, code: e.target.value } : x,
                        ),
                      )
                    }
                  />
                </label>
                <label>
                  Единиц по коду
                  <input
                    required
                    type="number"
                    min="0.000001"
                    step="any"
                    value={row.factor}
                    onChange={(e) =>
                      change(
                        'barcodes',
                        v.barcodes.map((x: any, n: number) =>
                          n === i ? { ...row, factor: e.target.value } : x,
                        ),
                      )
                    }
                  />
                </label>
                <button
                  type="button"
                  className="button"
                  onClick={() =>
                    change(
                      'barcodes',
                      v.barcodes.filter((_: any, n: number) => n !== i),
                    )
                  }
                >
                  Убрать
                </button>
              </div>
            );
          })}
          <button
            type="button"
            className="button"
            onClick={() => change('barcodes', [...(v.barcodes || []), { code: '', factor: '1' }])}
          >
            Добавить штрихкод
          </button>
        </div>
      );
    if (type === 'product' && f.key === 'bom')
      return v.type === 'kit' ? (
        <div className="wide work-form" key="bom">
          <h3>Состав комплекта</h3>
          {(v.bom || []).map((row: Row, i: number) => (
            <div className="work-field-row" key={i}>
              <label>
                Компонент
                <select
                  required
                  value={row.product_id}
                  onChange={(e) =>
                    change(
                      'bom',
                      v.bom.map((x: Row, n: number) =>
                        n === i ? { ...x, product_id: e.target.value } : x,
                      ),
                    )
                  }
                >
                  <option value="">Выберите компонент</option>
                  {products
                    .filter((x: Row) => x.id !== v.id)
                    .map((x: Row) => (
                      <option key={x.id} value={x.id}>
                        {x.sku} · {x.name}
                      </option>
                    ))}
                </select>
              </label>
              <label>
                Количество
                <input
                  type="number"
                  min="0.000001"
                  step="any"
                  required
                  value={row.quantity}
                  onChange={(e) =>
                    change(
                      'bom',
                      v.bom.map((x: Row, n: number) =>
                        n === i ? { ...x, quantity: e.target.value } : x,
                      ),
                    )
                  }
                />
              </label>
              <button
                type="button"
                className="button"
                onClick={() =>
                  change(
                    'bom',
                    v.bom.filter((_: Row, n: number) => n !== i),
                  )
                }
              >
                Убрать
              </button>
            </div>
          ))}
          <button
            type="button"
            className="button"
            onClick={() => change('bom', [...(v.bom || []), { product_id: '', quantity: '1' }])}
          >
            Добавить компонент
          </button>
        </div>
      ) : null;
    if (type === 'product' && f.key === 'attributes')
      return (
        <div className="wide work-form" key="attributes">
          <label>
            Категория для технологических правил
            <input
              value={v.attributes?.category || ''}
              onChange={(e) =>
                change('attributes', { ...(v.attributes || {}), category: e.target.value })
              }
            />
          </label>
          <small>
            Категория определяет обязательные поля, контроль качества и упаковку по опубликованным
            профилям.
          </small>
          <details>
            <summary>Расширенные атрибуты</summary>
            <JsonInput value={v.attributes || {}} onChange={(x) => change('attributes', x)} />
          </details>
        </div>
      );
    const value = v[f.key] ?? '';
    const label = f.label || fieldNames[f.key] || f.key;
    return (
      <label
        className={['json', 'textarea', 'multi', 'array'].includes(f.type || '') ? 'wide' : ''}
        key={f.key}
      >
        {f.type === 'checkbox' ? (
          <span className="check-label">
            <input
              type="checkbox"
              checked={!!value}
              onChange={(e) => change(f.key, e.target.checked ? 1 : 0)}
            />
            {label}
          </span>
        ) : (
          <>
            {label}
            {f.required && <span className="required"> *</span>}
            {f.type === 'select' ? (
              <select
                aria-label={label}
                value={value}
                required={f.required}
                onChange={(e) => change(f.key, e.target.value)}
              >
                <option value="">Выберите…</option>
                {f.options?.map((o) => {
                  const [val, text] = Array.isArray(o) ? o : [o, o];
                  return (
                    <option key={val} value={val}>
                      {text}
                    </option>
                  );
                })}
              </select>
            ) : f.type === 'multi' ? (
              <div className="multi-options">
                {f.options?.map(([id, title]) => (
                  <label className="check-label" key={id}>
                    <input
                      type="checkbox"
                      checked={(v[f.key] || []).includes(id)}
                      onChange={(e) =>
                        change(
                          f.key,
                          e.target.checked
                            ? [...(v[f.key] || []), id]
                            : (v[f.key] || []).filter((x: string) => x !== id),
                        )
                      }
                    />
                    {title}
                  </label>
                ))}
              </div>
            ) : f.type === 'json' ? (
              <JsonInput value={value || {}} onChange={(x) => change(f.key, x)} />
            ) : ['textarea', 'array'].includes(f.type || '') ? (
              <textarea
                aria-label={label}
                rows={f.type === 'array' ? 5 : 3}
                value={
                  f.type === 'array' ? (Array.isArray(value) ? value.join('\n') : value) : value
                }
                onChange={(e) =>
                  change(
                    f.key,
                    f.type === 'array'
                      ? e.target.value.split('\n').filter(Boolean)
                      : e.target.value,
                  )
                }
                required={f.required}
              />
            ) : (
              <input
                aria-label={label}
                type={f.type || 'text'}
                step="any"
                value={value}
                autoComplete={f.type === 'password' ? 'new-password' : 'off'}
                required={f.required}
                onChange={(e) => change(f.key, e.target.value)}
              />
            )}
          </>
        )}
        {f.help && <small>{f.help}</small>}
      </label>
    );
  }
  function lineEditor() {
    if (
      !['receipt', 'order', 'return', 'receipt_post', 'return_post'].includes(type) ||
      ['cons', 'forward'].includes(v.model)
    )
      return null;
    const ls: Row[] = v.lines || [];
    function update(i: number, k: string, x: any) {
      change(
        'lines',
        ls.map((l, j) => (i === j ? { ...l, [k]: x } : l)),
      );
    }
    return (
      <div className="wide lines-editor">
        <div className="toolbar">
          <h3>Товары и аналитики</h3>
          <button
            type="button"
            className="button small"
            onClick={() => change('lines', [...ls, { product_id: products[0]?.id, quantity: '1' }])}
          >
            <Plus size={15} /> Позиция
          </button>
        </div>
        {ls.map((l, i) => {
          const p = products.find((p: Row) => p.id === l.product_id);
          return (
            <div className="line-card" key={i}>
              <div className="line-number">{i + 1}</div>
              <div className="line-fields">
                <label className="wide">
                  Товар
                  <select
                    required
                    value={l.product_id}
                    onChange={(e) => update(i, 'product_id', e.target.value)}
                  >
                    <option value="">Выберите товар</option>
                    {products.map((p: Row) => (
                      <option key={p.id} value={p.id}>
                        {p.sku} · {p.name}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Количество · {p?.unit || 'шт'}
                  <input
                    type="number"
                    step="any"
                    min="0.000001"
                    required
                    value={l.quantity}
                    onChange={(e) => update(i, 'quantity', e.target.value)}
                  />
                </label>
                {p?.tracking === 'lot' && type !== 'order' && (
                  <label>
                    Партия
                    <input
                      value={l.lot || ''}
                      required={['receipt_post', 'return_post'].includes(type)}
                      onChange={(e) => update(i, 'lot', e.target.value)}
                    />
                  </label>
                )}
                {p?.expiry_required === 1 && type !== 'order' && (
                  <label>
                    Годен до
                    <input
                      type="date"
                      value={l.expiry || ''}
                      required={['receipt_post', 'return_post'].includes(type)}
                      onChange={(e) => update(i, 'expiry', e.target.value)}
                    />
                  </label>
                )}
                {['receipt_post', 'return_post', 'receipt', 'return'].includes(type) && (
                  <>
                    <label>
                      Короб / LPN
                      <input
                        value={l.lpn || ''}
                        onChange={(e) => update(i, 'lpn', e.target.value)}
                      />
                    </label>
                    <label>
                      Качество
                      <select
                        value={l.quality || 'useful'}
                        onChange={(e) => update(i, 'quality', e.target.value)}
                      >
                        {Object.entries(quality).map(([k, n]) => (
                          <option key={k} value={k}>
                            {n}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      Фонд
                      <select
                        value={l.state || 'stock'}
                        onChange={(e) => update(i, 'state', e.target.value)}
                      >
                        {Object.entries(stockState).map(([k, n]) => (
                          <option key={k} value={k}>
                            {n}
                          </option>
                        ))}
                      </select>
                    </label>
                  </>
                )}
                {p && ['serial', 'marked'].includes(p.tracking) && type !== 'order' && (
                  <label className="wide">
                    {p.tracking === 'marked' ? 'Серии и полные коды маркировки' : 'Серийные номера'}
                    <textarea
                      rows={3}
                      value={(l.serials || [])
                        .map((x: any) =>
                          typeof x === 'string' ? x : x.serial + ' | ' + x.mark_raw,
                        )
                        .join('\n')}
                      placeholder={
                        p.tracking === 'marked'
                          ? 'Серия | полный DataMatrix — одна единица на строку'
                          : 'Один серийный номер на строку'
                      }
                      onChange={(e) =>
                        update(
                          i,
                          'serials',
                          e.target.value
                            .split('\n')
                            .filter(Boolean)
                            .map((x) =>
                              p.tracking === 'marked'
                                ? {
                                    serial: x.split(' | ')[0],
                                    mark_raw: x.split(' | ').slice(1).join(' | '),
                                  }
                                : x,
                            ),
                        )
                      }
                    />
                  </label>
                )}
              </div>
              <button
                type="button"
                className="icon-button"
                aria-label="Удалить позицию"
                onClick={() =>
                  change(
                    'lines',
                    ls.filter((_, j) => j !== i),
                  )
                }
              >
                <X size={16} />
              </button>
            </div>
          );
        })}
      </div>
    );
  }
  const task = data.tasks.find((t: Row) => t.id === v.id),
    line = task?.body.lines.find((l: Row) => !l.done),
    stock =
      data.stock.find((s: Row) => s.id === line?.stock_id) ||
      data.incoming_parcels?.find((s: Row) => s.id === line?.parcel_id),
    p = data.products.find((p: Row) => p.id === line?.product_id),
    src = data.locations.find((l: Row) => l.id === stock?.location_id),
    dest = data.locations.find((l: Row) => l.id === line?.destination_id);
  const phase = !line?.source_verified
    ? 'source'
    : Number(line?.confirmed || 0) < Number(line?.quantity)
      ? 'product'
      : 'destination';
  async function scanSubmit(e: FormEvent) {
    e.preventDefault();
    if (!scan || busy) return;
    setError('');
    try {
      await run(
        'task.scan',
        {
          id: task.id,
          lease: task.lease,
          version: task.version,
          barcode: scan,
          device: simulatedScanner ? 'browser-simulator' : 'web-tsd-hid',
          quantity: phase === 'product' ? v.scan_quantity || 1 : 1,
        },
        false,
      );
      setScan('');
      input.current?.focus();
    } catch (e) {
      setError((e as Error).message);
      input.current?.select();
    }
  }
  if (type === 'scan')
    return (
      <div className="modal-overlay">
        <section className="modal scan-modal">
          <div className="modal-head">
            <span className="eyebrow">
              {kind[task?.kind]} · {task?.number}
            </span>
            <button className="icon-button" onClick={onClose}>
              <X />
            </button>
          </div>
          {!line ? (
            <div className="scan-complete">
              <CheckCircle2 size={65} />
              <h2>Задание выполнено</h2>
              <p>Движения проведены. Можно перейти к следующему заданию.</p>
              <button className="button primary" onClick={onClose}>
                Вернуться к очереди
              </button>
            </div>
          ) : (
            <>
              <div className="scan-steps">
                {['source', 'product', 'destination'].map((x, i) => (
                  <span className={phase === x ? 'active' : ''} key={x}>
                    <b>{i + 1}</b>
                    {['Адрес', 'Товар', 'Назначение'][i]}
                  </span>
                ))}
              </div>
              <div className="scan-target">
                <ScanLine size={34} />
                <span>
                  {phase === 'source'
                    ? 'Сканируйте адрес хранения'
                    : phase === 'product'
                      ? 'Сканируйте товар / серию'
                      : 'Сканируйте адрес назначения'}
                </span>
                <h2 className={phase !== 'product' ? 'mono' : ''}>
                  {phase === 'source'
                    ? src?.code
                    : phase === 'product'
                      ? p?.name || 'Входящая посылка'
                      : dest?.code}
                </h2>
                <p>
                  {phase === 'product'
                    ? stock?.serial || stock?.lot || p?.sku || stock?.barcode
                    : phase === 'source'
                      ? src?.zone
                      : dest?.zone}
                </p>
              </div>
              <div className="scan-progress">
                <b>
                  {num(line.confirmed || 0)}{' '}
                  <span>
                    / {num(line.quantity)} {p?.unit || 'место'}
                  </span>
                </b>
                <progress value={Number(line.confirmed || 0)} max={Number(line.quantity)} />
              </div>
              <form onSubmit={scanSubmit}>
                <label>
                  Штрихкод
                  <input
                    ref={input}
                    aria-label="Штрихкод задания"
                    value={scan}
                    onChange={(e) => setScan(e.target.value)}
                    autoComplete="off"
                    autoFocus
                    placeholder="Сканер готов · Enter для подтверждения"
                  />
                  <ScanSimulator
                    label="Задание"
                    disabled={busy}
                    onScan={setScan}
                    choices={
                      phase === 'source'
                        ? [{ code: src?.code || '', label: src?.code || '' }]
                        : phase === 'destination'
                          ? [{ code: dest?.code || '', label: dest?.code || '' }]
                          : p?.tracking === 'marked'
                            ? [{ code: stock?.mark_raw || '', label: p.name + ' · маркировка' }]
                            : stock?.serial
                              ? [{ code: stock.serial, label: stock.serial }]
                              : p
                                ? productCodes([p])
                                : [{ code: stock?.barcode || '', label: stock?.barcode || '' }]
                    }
                  />
                </label>
                {phase === 'product' && p && (p.unit !== 'шт' || can('task.bulk_confirm')) && (
                  <label>
                    Количество за один скан
                    <input
                      type="number"
                      step="any"
                      min="0.000001"
                      value={v.scan_quantity || 1}
                      onChange={(e) => change('scan_quantity', e.target.value)}
                    />
                  </label>
                )}
                {error && <div className="error">{error}</div>}
                <button className="button primary" disabled={busy || !scan}>
                  {busy ? 'Проверяем…' : 'Подтвердить скан'}
                  <ArrowRight size={18} />
                </button>
              </form>
              {['putaway', 'replenishment'].includes(task.kind) &&
                line.source_verified &&
                can('task.move') && (
                  <details className="process-hint">
                    <summary>Нужно вернуть товар на источник</summary>
                    <p>
                      Физически верните уже взятые единицы. Подтвердите исходный адрес и
                      сохранность. Учётное перемещение ещё не проведено; резерв задания сохранится.
                    </p>
                    <form
                      onSubmit={async (e) => {
                        e.preventDefault();
                        try {
                          await run(
                            'storage.return_to_source',
                            {
                              id: task.document_id,
                              task_version: task.version,
                              lease: task.lease,
                              barcode: v.return_code,
                              reason: v.return_reason,
                              physical_returned: !!v.return_confirmed,
                            },
                            false,
                          );
                          setV((old: Row) => ({
                            ...old,
                            return_code: '',
                            return_reason: '',
                            return_confirmed: false,
                          }));
                        } catch (e) {
                          setError((e as Error).message);
                        }
                      }}
                    >
                      <label>
                        Исходная ячейка
                        <input
                          aria-label="Адрес возврата при размещении"
                          value={v.return_code || ''}
                          required
                          onChange={(e) => change('return_code', e.target.value)}
                        />
                        <ScanSimulator
                          label="Возврат на источник"
                          choices={[{ code: src?.code || '', label: src?.code || '' }]}
                          disabled={busy}
                          onScan={(code) => change('return_code', code)}
                        />
                      </label>
                      <label>
                        Основание
                        <input
                          aria-label="Основание возврата на источник"
                          value={v.return_reason || ''}
                          required
                          minLength={3}
                          onChange={(e) => change('return_reason', e.target.value)}
                        />
                      </label>
                      <label>
                        <input
                          type="checkbox"
                          required
                          checked={!!v.return_confirmed}
                          onChange={(e) => change('return_confirmed', e.target.checked)}
                        />
                        Все взятые по заданию единицы возвращены на источник
                      </label>
                      <button className="button" disabled={busy}>
                        Подтвердить возврат и сбросить сканы
                      </button>
                    </form>
                  </details>
                )}
              <small className="scan-footer">
                <Lock size={14} /> Сервер проверяет задание, права, адрес и товар
              </small>
            </>
          )}
        </section>
      </div>
    );
  if (type === 'account')
    return (
      <div className="modal-overlay">
        <section className="modal account-modal">
          <div className="modal-head">
            <h2>Ваше рабочее пространство</h2>
            <button className="icon-button" onClick={onClose}>
              <X />
            </button>
          </div>
          <div className="account-info">
            <span className="avatar large">{data.user.name[0]}</span>
            <h2>{data.user.name}</h2>
            <Badge value={data.roles[data.user.role]} />
            <p>
              {data.permissions.length} разрешений · {data.user.owners.length || 'Все'} владельцев
            </p>
          </div>
          <button
            className="button"
            onClick={() => {
              logout();
              onClose();
            }}
          >
            <LogOut size={17} /> Выйти из системы
          </button>
        </section>
      </div>
    );
  return (
    <div className="modal-overlay" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <section
        className={
          'modal ' +
          (['product', 'receipt', 'order', 'return', 'receipt_post', 'return_post'].includes(type)
            ? 'wide-modal'
            : '')
        }
      >
        <div className="modal-head">
          <div>
            <span className="eyebrow">{v.id ? 'РЕДАКТИРОВАНИЕ / ОПЕРАЦИЯ' : 'НОВАЯ ЗАПИСЬ'}</span>
            <h2>{names[type] || type}</h2>
          </div>
          <button className="icon-button" onClick={onClose} aria-label="Закрыть окно">
            <X />
          </button>
        </div>
        <form onSubmit={submit}>
          <div className="form-body">
            <div className="form-grid">
              {schemas[type]?.map(field)}
              {fieldSchema && (
                <div className="wide work-form">
                  <h3>Дополнительные поля</h3>
                  <TypedFields
                    fields={fieldSchema.fields}
                    values={type === 'product' ? v.attributes?.custom || {} : v.custom || {}}
                    onChange={(values) =>
                      type === 'product'
                        ? change('attributes', { ...(v.attributes || {}), custom: values })
                        : change('custom', values)
                    }
                  />
                </div>
              )}
              {lineEditor()}
              {type === 'count' && (
                <div className="wide">
                  {(v.lines || []).map((l: Row) => (
                    <label key={l.stock_id}>
                      {data.products.find((p: Row) => p.id === l.product_id)?.name}
                      <input
                        type="number"
                        min="0"
                        step="any"
                        required
                        value={v.counts?.[l.stock_id] ?? ''}
                        onChange={(e) =>
                          change('counts', { ...v.counts, [l.stock_id]: e.target.value })
                        }
                      />
                      <small className="mono">{l.stock_id}</small>
                    </label>
                  ))}
                </div>
              )}
              {type === 'pack' && can('pack.override') && (
                <label className="wide">
                  <span className="check-label">
                    <input
                      type="checkbox"
                      checked={!!v.verify_all}
                      onChange={(e) => change('verify_all', e.target.checked)}
                    />{' '}
                    Подтвердить состав вручную по специальному разрешению
                  </span>
                  <small>Для обычной роли упаковщика проверка сканированием обязательна.</small>
                </label>
              )}
            </div>
            {['long', 'restore'].includes(type) && (
              <div className="notice">
                Операция перемещает весь положительный остаток короба {v.lpn}. Частичный возврат с
                длительного хранения запрещён.
              </div>
            )}
            {type === 'approve' && (
              <div className="notice">
                Утверждение выполнит другой сотрудник. Если после начала пересчёта были движения,
                потребуется повторный пересчёт.
              </div>
            )}
            {type === 'import' && (
              <div className="notice">
                Все строки проходят серверную проверку. При ошибке весь импорт отменяется без
                частичного изменения каталога.
              </div>
            )}
            {type === 'connector' && (
              <div className="notice">
                Сохранение создаёт параметры подключения. Реальный обмен требует отдельного адаптера
                и учётных данных.
              </div>
            )}
            {type === 'billing_close' && (
              <div className="notice">
                Начисления периода станут закрытыми. Новые исправления оформляются отдельными
                корректировками.
              </div>
            )}
            {error && <div className="error">{error}</div>}
          </div>
          <div className="modal-foot">
            <button type="button" className="button" onClick={onClose}>
              Отмена
            </button>
            <button className="button primary" disabled={busy}>
              {busy
                ? 'Сохраняем…'
                : [
                      'receipt_post',
                      'return_post',
                      'move',
                      'quality',
                      'long',
                      'restore',
                      'assemble',
                      'pack',
                      'verify',
                      'ship',
                      'approve',
                      'billing_close',
                    ].includes(type)
                  ? 'Выполнить операцию'
                  : 'Сохранить'}
              <Check size={16} />
            </button>
          </div>
        </form>
      </section>
    </div>
  );
}
function JsonInput({ value, onChange }: { value: any; onChange: (x: any) => void }) {
  const [s, setS] = useState(JSON.stringify(value, null, 2)),
    [error, setError] = useState('');
  return (
    <>
      <textarea
        className="json-input"
        rows={5}
        value={s}
        onChange={(e) => {
          setS(e.target.value);
          try {
            onChange(JSON.parse(e.target.value));
            setError('');
          } catch {
            setError('Некорректный JSON');
          }
        }}
      />
      {error && <small className="red-text">{error}</small>}
      <input
        className="validation-proxy"
        required
        value={error ? '' : 'valid'}
        onChange={() => {}}
        tabIndex={-1}
      />
    </>
  );
}
createRoot(document.getElementById('root')!).render(<App />);
