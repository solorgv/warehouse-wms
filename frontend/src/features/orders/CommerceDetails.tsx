import { Row, money } from '../../shared/lib/model';
export default function CommerceDetails({ document }: { document: Row }) {
  const c = document.body?.commerce;
  if (!c) return null;
  const rows = [
    ['Номер покупателя', c.checkout_id],
    ['Стоимость заказа продавца', money(Number(c.amount_minor) / 100)],
    ['Доставка в стоимости', money(Number(c.delivery_minor || 0) / 100)],
    [
      'Онлайн-оплата',
      c.payment_status === 'not_connected'
        ? 'Не подключена'
        : c.payment_status === 'paid'
          ? 'Подтверждена серверным адаптером'
          : 'Ожидается отдельное подтверждение',
    ],
  ];
  return (
    <section className="card" style={{ margin: '18px 0', padding: 20 }}>
      <h3>Заказ маркетплейса</h3>
      <dl className="detail-list">
        {rows.map(([label, value]) => (
          <div className="detail-item" key={label}>
            <dt>{label}</dt>
            <dd>
              <b>{value}</b>
            </dd>
          </div>
        ))}
      </dl>
      {c.payment_policy === 'offline' && (
        <p className="muted">
          Заказ выпущен без онлайн-оплаты. Отбор, упаковка и отгрузка учитываются по обычному
          складскому процессу. Денежная оплата здесь не подтверждается.
        </p>
      )}
    </section>
  );
}
