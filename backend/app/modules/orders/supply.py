"""Sequential supply batches on one unchanged order; physical facts remain authoritative."""

from app.infrastructure.persistence.sqlite import one, dec
from app.shared.errors import need


def remaining(body):
    planned, shipped = {}, {}
    for row in body.get("lines", []):
        pid = row["product_id"]
        planned[pid] = planned.get(pid, dec(0)) + dec(row["quantity"])
    for row in body.get("shipped_lines", []):
        pid = row["product_id"]
        shipped[pid] = shipped.get(pid, dec(0)) + dec(row["quantity"])
    need(
        all(q <= planned.get(pid, dec(0)) for pid, q in shipped.items()),
        "Факт отгрузки превышает план: требуется разбор",
        409,
    )
    return {
        pid: q - shipped.get(pid, dec(0))
        for pid, q in planned.items()
        if q > shipped.get(pid, dec(0))
    }


def guard(c, doc, body):
    need(
        body.get("model") not in ("cons", "forward") and not body.get("unit_resolution_act_id"),
        "Для этого специального процесса используется отдельное восстановление",
        409,
    )
    for table, clause in (
        ("reservations", "order_id=?"),
        ("tasks", "document_id=? AND status NOT IN('completed','canceled')"),
        ("parcels", "order_id=? AND status NOT IN('invalid','shipped')"),
    ):
        need(
            not one(c, "SELECT id FROM " + table + " WHERE " + clause + " LIMIT 1", (doc["id"],)),
            "Сначала закончите текущую часть заказа: отбор, упаковку и передачу",
            409,
            "SUPPLY_BATCH_ACTIVE",
        )
    need(
        not one(
            c,
            "SELECT i.id FROM carrier_handover_items i JOIN carrier_handovers h ON h.id=i.handover_id WHERE i.order_id=? AND h.status='open'",
            (doc["id"],),
        ),
        "Сначала закройте передачу перевозчику",
        409,
    )
    need(
        not one(
            c, "SELECT id FROM pick_cluster_members WHERE order_id=? AND active=1", (doc["id"],)
        ),
        "Заказ на тележке: завершите отдельный процесс отбора",
        409,
    )


def command(s, c, u, d):
    doc = s.get(c, "documents", d.get("id"), u)
    need(
        doc["version"] == int(d.get("version", -1)),
        "Заказ изменился. Обновите карточку",
        409,
        "VERSION_CONFLICT",
    )
    reason = str(d.get("reason", "")).strip()
    need(5 <= len(reason) <= 1000, "Укажите основание частичного выпуска")
    result = s.reserve(c, u, doc["id"], allow_partial=True)
    s.event(
        c,
        u,
        "order.reserve.partial",
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {"reason": reason, "task_id": result.get("task_id")},
    )
    return result
