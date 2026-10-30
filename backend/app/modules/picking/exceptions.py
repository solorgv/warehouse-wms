"""Partial picking, controlled shortage recount and deterministic replenishment."""

import json
from app.infrastructure.persistence.sqlite import (
    one,
    records,
    uid,
    now,
    dumps,
    dec,
    qty,
)
from app.shared.errors import need, AppError

OPEN = ("awaiting_count", "awaiting_replenishment")


def guard(s, c, u, a, d):
    if a in ("task.claim", "task.assign", "task.scan"):
        s.get(c, "tasks", d.get("id"), u)
        need(
            not one(
                c,
                "SELECT id FROM pick_incidents WHERE task_id=? AND status IN('awaiting_count','awaiting_replenishment')",
                (d.get("id"),),
            ),
            "Недостача не разрешена: завершите независимый пересчёт и добор",
            409,
            "PICK_SHORTAGE_PENDING",
        )
    if a == "inventory.cancel":
        s.get(c, "documents", d.get("id"), u)
        need(
            not one(
                c,
                "SELECT id FROM pick_incidents WHERE inventory_id=? AND status IN('awaiting_count','awaiting_replenishment')",
                (d.get("id"),),
            ),
            "Проверка адреса создана по недостаче отбора и должна быть завершена",
            409,
            "PICK_COUNT_REQUIRED",
        )


def report(s, c, u, d):
    task = s.get(c, "tasks", d.get("id"), u)
    need(
        task["kind"] == "pick"
        and task["status"] == "in_progress"
        and task["assignee"] == u["id"]
        and task["lease"] == d.get("lease"),
        "Получите актуальное задание отбора на себя",
        409,
        "TASK_LEASE_EXPIRED",
    )
    need(
        task["version"] == int(d.get("version", -1)),
        "Задание изменилось",
        409,
        "VERSION_CONFLICT",
    )
    need(s.permitted(u, "task.pick"), "Нет права на отбор", 403)
    doc = s.get(c, "documents", task["document_id"], u)
    need(doc["status"] == "picking", "Заказ уже остановлен", 409)
    body = json.loads(task["body"])
    line = next((x for x in body["lines"] if not x.get("done")), None)
    need(line and line.get("source_verified"), "Сначала сканируйте исходный адрес")
    confirmed = dec(line.get("confirmed", 0))
    expected = dec(line["quantity"])
    missing = expected - confirmed
    need(missing > 0, "Вся строка уже подтверждена: отсканируйте назначение")
    reason = str(d.get("reason", "")).strip()
    need(
        3 <= len(reason) <= 1000 and d.get("physical_checked") is True,
        "Нужны причина и подтверждение физической проверки адреса",
    )
    stock = s.get(c, "stock", line["stock_id"], u)
    location = s.get(c, "locations", stock["location_id"], u)
    need(
        d.get("source_barcode") == location["code"],
        "Повторно сканируйте адрес недостачи",
        409,
        "WRONG_SOURCE",
    )
    target = s.get(c, "locations", line["destination_id"], u)
    if confirmed:
        need(
            d.get("destination_barcode") == target["code"],
            "Подтвердите доставку уже собранного товара в назначение",
            409,
            "WRONG_DESTINATION",
        )
    reservations = records(
        c,
        "SELECT * FROM reservations WHERE order_id=? AND stock_id=? ORDER BY id",
        (doc["id"], stock["id"]),
    )
    need(
        sum((dec(x["quantity"]) for x in reservations), dec(0)) >= expected,
        "Резерв строки изменился",
        409,
    )
    ident = uid("pickexc_")
    eid = s.event(
        c,
        u,
        "task.shortage",
        task["id"],
        task["owner_id"],
        task["warehouse_id"],
        {
            "incident_id": ident,
            "source_location": location["code"],
            "confirmed": qty(confirmed),
            "missing": qty(missing),
            "reason": reason,
        },
    )
    # Only the actually scanned portion may leave the source address. The missing
    # quantity is not removed from ownership and cannot complete the order.
    left = expected
    for reservation in reservations:
        if left <= 0:
            break
        taken = min(left, dec(reservation["quantity"]))
        remaining = dec(reservation["quantity"]) - taken
        left -= taken
        if remaining:
            c.execute(
                "UPDATE reservations SET quantity=? WHERE id=?",
                (qty(remaining), reservation["id"]),
            )
        else:
            c.execute("DELETE FROM reservations WHERE id=?", (reservation["id"],))
    if confirmed:
        moved = s.relocate(
            c,
            u,
            stock["id"],
            confirmed,
            target["id"],
            eid,
            "Частичный отбор перед разбором недостачи",
            doc["id"],
        )
        existing = one(
            c,
            "SELECT * FROM reservations WHERE order_id=? AND stock_id=?",
            (doc["id"], moved),
        )
        if existing:
            c.execute(
                "UPDATE reservations SET quantity=? WHERE id=?",
                (qty(dec(existing["quantity"]) + confirmed), existing["id"]),
            )
        else:
            c.execute(
                "INSERT INTO reservations VALUES(?,?,?,?,?)",
                (uid("rsv_"), doc["id"], moved, qty(confirmed), "ready"),
            )
        line["result_stock_id"] = moved
    line.update(
        original_quantity=qty(expected),
        quantity=qty(confirmed),
        confirmed=qty(confirmed),
        done=True,
        pick_shortage_id=ident,
    )
    body["pick_shortage_id"] = ident
    # A shortage may coexist with other orders' reservations. Freeze the address
    # and retain those reservations; approval will refuse an unresolved conflict.
    from app.modules.inventory.inventory import create

    inventory = create(
        s,
        c,
        u,
        {
            "owner_id": task["owner_id"],
            "warehouse_id": task["warehouse_id"],
            "location_ids": [location["id"]],
            "product_ids": [stock["product_id"]],
            "mode": "control",
            "recount_threshold": "0",
            "reason": "Недостача при отборе " + doc["number"] + ": " + reason,
        },
    )["id"]
    inv = s.get(c, "documents", inventory, u)
    invbody = json.loads(inv["body"])
    invbody.update(mode="blocking", pick_incident_id=ident)
    s.save_doc(c, inv, invbody)
    c.execute(
        "INSERT INTO inventory_locks VALUES(?,?,?,?)",
        (task["owner_id"], location["id"], inventory, now()),
    )
    c.execute(
        "INSERT INTO pick_incidents(id,task_id,order_id,owner_id,warehouse_id,product_id,stock_id,location_id,destination_id,expected,confirmed,missing,inventory_id,status,reason,created_by,created)VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            ident,
            task["id"],
            doc["id"],
            task["owner_id"],
            task["warehouse_id"],
            stock["product_id"],
            stock["id"],
            location["id"],
            target["id"],
            qty(expected),
            qty(confirmed),
            qty(missing),
            inventory,
            "awaiting_count",
            reason,
            u["id"],
            now(),
        ),
    )
    c.execute(
        "UPDATE tasks SET body=?,status='held',lease='',updated=?,version=version+1 WHERE id=?",
        (dumps(body), now(), task["id"]),
    )
    document = json.loads(doc["body"])
    document["pick_shortage_id"] = ident
    s.save_doc(c, doc, document, "picking_exception")
    return {
        "id": ident,
        "inventory_id": inventory,
        "status": "awaiting_count",
        "confirmed_preserved": qty(confirmed),
        "missing": qty(missing),
    }


def resolve(s, c, u, d):
    row = one(c, "SELECT * FROM pick_incidents WHERE id=?", (d.get("id"),))
    need(row, "Инцидент не найден", 404)
    s.scope(u, row["owner_id"], row["warehouse_id"])
    need(
        row["version"] == int(d.get("version", -1)),
        "Инцидент уже изменился",
        409,
        "VERSION_CONFLICT",
    )
    need(row["status"] in OPEN, "Инцидент уже закрыт", 409)
    reason = str(d.get("reason", "")).strip()
    need(len(reason) >= 3, "Укажите основание добора")
    inventory = s.get(c, "documents", row["inventory_id"], u)
    need(
        inventory["status"] == "completed",
        "Сначала завершите и утвердите независимый пересчёт",
        409,
        "PICK_COUNT_REQUIRED",
    )
    doc = s.get(c, "documents", row["order_id"], u)
    if doc["status"] in ("canceled", "cancel_requested"):
        c.execute(
            "UPDATE pick_incidents SET status='cancelled',resolved_by=?,resolved_at=?,resolution=?,version=version+1 WHERE id=?",
            (u["id"], now(), reason, row["id"]),
        )
        s.event(
            c,
            u,
            "task.shortage.close_cancelled",
            row["task_id"],
            row["owner_id"],
            row["warehouse_id"],
            {"incident_id": row["id"], "reason": reason},
        )
        return {"id": row["id"], "status": "cancelled"}
    need(doc["status"] == "picking_exception", "Заказ уже изменил процесс", 409)
    task = s.get(c, "tasks", row["task_id"], u)
    try:
        allocations = s.alloc(
            c,
            u,
            row["product_id"],
            row["warehouse_id"],
            row["missing"],
            row["owner_id"],
        )
    except AppError as error:
        if error.code != "INSUFFICIENT_STOCK":
            raise
        c.execute(
            "UPDATE pick_incidents SET status='awaiting_replenishment',resolution=?,version=version+1 WHERE id=?",
            (reason, row["id"]),
        )
        s.event(
            c,
            u,
            "task.shortage.wait_replenishment",
            task["id"],
            row["owner_id"],
            row["warehouse_id"],
            {"incident_id": row["id"], "reason": reason},
        )
        return {
            "id": row["id"],
            "status": "awaiting_replenishment",
            "message": "Подтверждённого остатка для добора пока нет",
        }
    body = json.loads(task["body"])
    newlines = []
    for stock, amount in allocations:
        c.execute(
            "INSERT INTO reservations VALUES(?,?,?,?,?)",
            (uid("rsv_"), doc["id"], stock["id"], qty(amount), "picking"),
        )
        newlines.append(
            {
                "stock_id": stock["id"],
                "product_id": stock["product_id"],
                "quantity": qty(amount),
                "confirmed": "0",
                "source_verified": False,
                "destination_id": row["destination_id"],
                "pick_shortage_replacement": row["id"],
            }
        )
    body["lines"].extend(newlines)
    body.pop("pick_shortage_id", None)
    c.execute(
        "UPDATE tasks SET body=?,status='queued',assignee=NULL,lease='',updated=?,version=version+1 WHERE id=?",
        (dumps(body), now(), task["id"]),
    )
    c.execute(
        "UPDATE pick_incidents SET status='resolved',resolved_by=?,resolved_at=?,resolution=?,version=version+1 WHERE id=?",
        (u["id"], now(), reason, row["id"]),
    )
    document = json.loads(doc["body"])
    document.pop("pick_shortage_id", None)
    s.save_doc(c, doc, document, "picking")
    s.event(
        c,
        u,
        "task.shortage.resolve",
        task["id"],
        row["owner_id"],
        row["warehouse_id"],
        {
            "incident_id": row["id"],
            "replacement_lines": len(newlines),
            "inventory_id": inventory["id"],
            "reason": reason,
        },
    )
    return {
        "id": row["id"],
        "status": "resolved",
        "task_id": task["id"],
        "replacement_lines": len(newlines),
    }


def browse(s, u):
    with s.db.connect() as c:
        u = s.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (u["id"],)))
        need(s.permitted(u, "task.read"), "Нет доступа к заданиям", 403)
        result = []
        for row in records(
            c,
            "SELECT x.*,d.number AS order_number,d.status AS order_status,t.number AS task_number,i.number AS inventory_number,i.status AS inventory_status,p.name AS product_name,l.code AS source_code FROM pick_incidents x JOIN documents d ON d.id=x.order_id JOIN tasks t ON t.id=x.task_id JOIN documents i ON i.id=x.inventory_id JOIN products p ON p.id=x.product_id JOIN locations l ON l.id=x.location_id ORDER BY x.created DESC LIMIT 300",
        ):
            if s.visible(u, row):
                result.append(row)
        return {"items": result}
