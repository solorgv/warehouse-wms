import React, { useEffect, useState } from 'react';
import {
  ArrowLeft,
  ArrowRight,
  Boxes,
  ChevronRight,
  Layers,
  MapPin,
  Package,
  Search,
  ShoppingBag,
} from 'lucide-react';
import { Row, num, status, kind } from '../../shared/lib/model';
type Props = {
  data: Row;
  owner: string;
  warehouse: string;
  request: (url: string, body?: Row) => Promise<any>;
  onOrder: (id: string) => void;
  onProduct: (id: string) => void;
  onEditLocation: (row: Row) => void;
  onUnknown: () => void;
};
export default function StorageExplorer({
  data,
  owner,
  warehouse,
  request,
  onOrder,
  onProduct,
  onEditLocation,
  onUnknown,
}: Props) {
  const [zone, setZone] = useState(''),
    [zoneWarehouse, setZoneWarehouse] = useState(''),
    [cell, setCell] = useState(''),
    [record, setRecord] = useState<Row | null>(null),
    [error, setError] = useState(''),
    [search, setSearch] = useState(''),
    [after, setAfter] = useState('');
  useEffect(() => {
    setCell('');
    setZone('');
    setZoneWarehouse('');
    setAfter('');
  }, [owner, warehouse]);
  const query = new URLSearchParams();
  if (owner) query.set('owner_id', owner);
  if (warehouse || zoneWarehouse) query.set('warehouse_id', warehouse || zoneWarehouse);
  if (zone) query.set('zone', zone);
  if (cell) query.set('cell_id', cell);
  if (after) query.set('after', after);
  if (search) query.set('search', search);
  const url = 'storage?' + query;
  useEffect(() => {
    let alive = true;
    const timer = setTimeout(() => {
      request(url)
        .then((result) => {
          if (alive) {
            setRecord(result);
            setError('');
          }
        })
        .catch((e) => {
          if (alive) setError(e.message);
        });
    }, 150);
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [url]);
  const selected = record?.cells.find((c: Row) => c.id === cell),
    groups = Object.values(
      (record?.zones || []).reduce((r: Row, z: Row) => {
        const key = z.warehouse_id + '|' + z.zone;
        if (!r[key]) r[key] = { ...z, cells: 0, kinds: [] };
        r[key].cells += z.cells;
        r[key].kinds.push(kind[z.kind] || z.kind);
        return r;
      }, {}),
    ) as Row[];
  const whName = (id: string) => data.warehouses.find((w: Row) => w.id === id)?.name || id;
  return (
    <div className="storage-explorer">
      <div className="storage-intro">
        <MapPin size={24} />
        <div>
          <b>Зона → ячейка → заказ → товар</b>
          <p>
            Заказы связаны с адресом через резерв, входящую посылку или закрытую коробку в грузовой
            единице.
          </p>
        </div>
      </div>
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      {!cell && (
        <div className="zone-grid">
          {groups.map((group) => (
            <button
              className={
                'zone-card ' +
                (zone === group.zone && zoneWarehouse === group.warehouse_id ? 'selected' : '')
              }
              key={group.warehouse_id + '|' + group.zone}
              onClick={() => {
                setZone(group.zone);
                setZoneWarehouse(group.warehouse_id);
                setCell('');
                setAfter('');
              }}
            >
              <Layers size={24} />
              <div>
                <b>{group.zone}</b>
                <small>{whName(group.warehouse_id)}</small>
              </div>
              <strong>
                {group.cells}
                <small>ячеек</small>
              </strong>
            </button>
          ))}
        </div>
      )}
      <div className="storage-breadcrumbs">
        {(cell || zone) && (
          <button
            className="text-button"
            onClick={() => {
              if (cell) setCell('');
              else {
                setZone('');
                setZoneWarehouse('');
              }
              setAfter('');
            }}
          >
            <ArrowLeft size={15} />
            {cell ? 'К ячейкам зоны' : 'Все зоны'}
          </button>
        )}
        <b>{selected ? selected.zone + ' / ' + selected.code : zone || 'Ячейки хранения'}</b>
        <label className="storage-search">
          <Search size={16} />
          <input
            aria-label="Найти товар или заказ в зоне"
            placeholder="Артикул, товар, партия, серия…"
            value={search}
            onChange={(e) => {
              setSearch(e.target.value);
              setAfter('');
            }}
          />
        </label>
      </div>
      {!cell && (
        <div className="location-grid">
          {record?.cells.map((location: Row) => (
            <button
              className={'location-card ' + (location.blocked ? 'blocked' : '')}
              key={location.id}
              onClick={() => {
                setCell(location.id);
                setAfter('');
              }}
            >
              <div>
                <MapPin size={20} />
                <span className="pill">{kind[location.kind] || location.kind}</span>
              </div>
              <h3 className="mono">{location.code}</h3>
              <p>{location.zone}</p>
              <div className="location-stats">
                <span>
                  {location.stock_positions === null
                    ? 'Адрес'
                    : location.stock_positions + ' позиций'}
                </span>
                <span>{location.orders === null ? '' : location.orders + ' заказов'}</span>
              </div>
              {!!location.container_parcels && (
                <small>{location.container_parcels} коробок в таре</small>
              )}
              {!!location.unknown_count && <small>{location.unknown_count} на идентификации</small>}
              {!!location.blocked && <span className="badge red">Заблокирована</span>}
            </button>
          ))}
        </div>
      )}
      {record?.next && !cell && (
        <button className="button" onClick={() => setAfter(record.next)}>
          Следующая страница ячеек <ArrowRight size={16} />
        </button>
      )}
      {cell && selected && (
        <div className="storage-cell-info card">
          <div>
            <span className="eyebrow">ЯЧЕЙКА</span>
            <h2 className="mono">{selected.code}</h2>
            <p>
              {whName(selected.warehouse_id)} · {kind[selected.kind] || selected.kind}
            </p>
          </div>
          <div>
            <small>Ограничения</small>
            <b>
              {Number(selected.max_weight) > 0
                ? num(selected.max_weight) + ' кг'
                : 'Вес без заданного лимита'}
            </b>
            <span>
              {Number(selected.max_volume) > 0
                ? num(selected.max_volume) + ' м³'
                : 'Объём без заданного лимита'}
            </span>
          </div>
          {data.permissions.includes('location.write') && (
            <button className="button" onClick={() => onEditLocation(selected)}>
              Настроить ячейку
            </button>
          )}
        </div>
      )}
      {record?.can_view_stock && (
        <>
          <div className="toolbar">
            <div>
              <h3>Заказы в выбранных ячейках</h3>
              <small className="muted">
                В списке только заказы с фактической связью с показанными адресами
              </small>
            </div>
            <span className="pill">{record.orders.length}</span>
          </div>
          <div className="storage-order-grid">
            {record.orders.map((order: Row) => (
              <button
                className="card storage-order-card"
                key={order.order_id}
                onClick={() => onOrder(order.order_id)}
              >
                <div>
                  <ShoppingBag size={21} />
                  <b className="mono">{order.number}</b>
                  <ChevronRight size={17} />
                </div>
                <span className="badge">{status[order.status] || order.status}</span>
                <ul>
                  {order.items.slice(0, 4).map((item: Row, i: number) => (
                    <li key={i}>
                      <span>
                        {item.product_name || 'Входящая посылка ' + item.barcode}
                        {item.physical_container && (
                          <small>
                            В таре {item.unit_barcode} · коробка {item.barcode}
                          </small>
                        )}
                      </span>
                      <b>{item.quantity ? num(item.quantity) + ' ' + item.unit : '1 место'}</b>
                    </li>
                  ))}
                </ul>
                {order.items.length > 4 && (
                  <small>Ещё {order.items.length - 4} связей с товаром / посылками</small>
                )}
                <span className="text-button">
                  Открыть состав заказа <ArrowRight size={15} />
                </span>
              </button>
            ))}
          </div>
          {!record.orders.length && (
            <div className="storage-empty">
              <ShoppingBag size={25} />
              <p>Заказов с резервом, посылками или закрытыми коробками в этих ячейках нет.</p>
            </div>
          )}
          <div className="toolbar">
            <h3>Учётные остатки</h3>
            <small className="muted">
              Резерв хранит учётный адрес до отгрузки; физический адрес закрытой коробки показан в
              составе заказа выше
            </small>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Товар</th>
                  <th>Адрес</th>
                  <th>Количество</th>
                  <th>Партия / серия</th>
                  <th>Фонд</th>
                </tr>
              </thead>
              <tbody>
                {record.stock.map((stock: Row) => (
                  <tr
                    className="clickable"
                    key={stock.id}
                    onClick={() => onProduct(stock.product_id)}
                  >
                    <td>
                      <b>{stock.product_name}</b>
                      <small className="mono">{stock.sku}</small>
                    </td>
                    <td>{record.cells.find((l: Row) => l.id === stock.location_id)?.code}</td>
                    <td>
                      {num(stock.quantity)} {stock.unit}
                    </td>
                    <td>
                      {stock.lot || stock.serial || '—'}
                      <small>{stock.expiry || ''}</small>
                    </td>
                    <td>
                      {stock.state === 'stock'
                        ? 'Основной'
                        : stock.state === 'quarantine'
                          ? 'Карантин'
                          : stock.state === 'long_storage'
                            ? 'Длительное хранение'
                            : stock.state}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      {!!record?.unknown.length && (
        <div className="card storage-unknown">
          <Boxes size={25} />
          <div>
            <h3>Товары на идентификации: {record.unknown.length}</h3>
            <p>
              {record.unknown
                .slice(0, 3)
                .map((row: Row) => row.number)
                .join(' · ')}
            </p>
          </div>
          <button className="button" onClick={onUnknown}>
            Открыть идентификацию <ArrowRight size={15} />
          </button>
        </div>
      )}
      {record?.truncated && (
        <div className="notice">
          Показаны первые 500 связей. Выберите отдельную ячейку или уточните поиск.
        </div>
      )}
    </div>
  );
}
