"""Auditable SQL summaries, always filtered by the export's owner and warehouse."""

REPORTS = {
    "stock_summary": "SELECT st.product_id||'|'||st.location_id||'|'||st.quality||'|'||st.state AS id,st.owner_id,st.warehouse_id,st.product_id,p.sku,p.name,p.unit,l.code AS location,st.quality,st.state,CAST(SUM(CAST(st.quantity AS NUMERIC)) AS TEXT) AS quantity,CAST(SUM(COALESCE(r.reserved,0)) AS TEXT) AS reserved_quantity FROM stock st JOIN products p ON p.id=st.product_id JOIN locations l ON l.id=st.location_id LEFT JOIN (SELECT stock_id,SUM(CAST(quantity AS NUMERIC)) AS reserved FROM reservations GROUP BY stock_id) r ON r.stock_id=st.id GROUP BY st.owner_id,st.warehouse_id,st.product_id,p.sku,p.name,p.unit,l.code,st.location_id,st.quality,st.state",
    "order_summary": "SELECT status AS id,owner_id,warehouse_id,status,COUNT(*) AS order_count,MIN(created) AS oldest_created,MAX(updated) AS last_updated FROM documents WHERE kind='order' GROUP BY owner_id,warehouse_id,status",
    "billing_summary": "SELECT service||'|'||period||'|'||status AS id,owner_id,warehouse_id,service,period,status,COUNT(*) AS operation_count,CAST(SUM(CAST(amount AS NUMERIC)) AS TEXT) AS amount FROM charges GROUP BY owner_id,warehouse_id,service,period,status",
}

LABELS = {
    "id": "Ключ строки",
    "owner_id": "Клиент ID",
    "warehouse_id": "Склад ID",
    "product_id": "Товар ID",
    "sku": "Артикул",
    "name": "Товар",
    "unit": "Единица",
    "location": "Ячейка",
    "quality": "Качество",
    "state": "Состояние",
    "quantity": "Количество",
    "reserved_quantity": "Резерв заданий",
    "status": "Статус",
    "order_count": "Заказов",
    "oldest_created": "Самый ранний заказ UTC",
    "last_updated": "Последнее изменение UTC",
    "service": "Код услуги",
    "period": "Период",
    "operation_count": "Начислений",
    "amount": "Сумма, ₽",
}


def sql(table, kind):
    query = REPORTS[table]
    if kind == "sqlite":
        for column in ("st.quantity", "quantity", "amount"):
            query = query.replace(
                "SUM(CAST(" + column + " AS NUMERIC))", "decimal_sum(" + column + ")"
            )
        query = query.replace("SUM(COALESCE(r.reserved,0))", "decimal_sum(COALESCE(r.reserved,0))")
    return query
