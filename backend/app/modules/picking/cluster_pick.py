import json, secrets
from app.infrastructure.persistence.sqlite import (
    one,
    records,
    uid,
    now,
    dumps,
    dec,
    qty,
)
from app.shared.errors import need
from app.modules.picking.cluster import (
    load,
    members,
    member,
    custody,
    rawscan,
    product_profile,
    factor,
    take_reservation,
    add_reservation,
    PocketPermit,
    capacity,
    DELEGATE,
    add_items,
)


def current_item(c, doc):
    rows = records(
        c,
        "SELECT i.*,m.order_id,m.stage,m.position AS order_position,sl.barcode AS slot_barcode,sl.location_id AS destination_id,l.code AS source_code FROM pick_cluster_items i JOIN pick_cluster_members m ON m.id=i.member_id JOIN pick_slots sl ON sl.id=m.slot_id JOIN stock st ON st.id=i.source_stock_id JOIN locations l ON l.id=st.location_id WHERE m.cluster_id=? AND m.active=1",
        (doc["id"],),
    )
    pending = next((x for x in rows if dec(x["pending"]) > 0), None)
    if pending:
        return pending
    rows = [
        x
        for x in rows
        if x["stage"] in ("reserved", "picking")
        and x["status"] == "open"
        and dec(x["deposited"]) < dec(x["target_quantity"])
    ]
    rows.sort(
        key=(lambda x: (x["order_position"], x["source_code"], x["position"]))
        if doc["body"]["mode"] == "by_order"
        else (
            lambda x: (
                x["source_code"],
                x["product_id"],
                x["order_position"],
                x["position"],
            )
        )
    )
    return rows[0] if rows else None


def reverse_task(c, cluster_id):
    return one(
        c,
        "SELECT t.*,m.id AS member_id,m.slot_id FROM tasks t JOIN pick_cluster_members m ON m.order_id=t.document_id WHERE m.cluster_id=? AND m.stage='returning'AND t.kind='reverse'AND t.status NOT IN('completed','canceled') ORDER BY t.created,t.id LIMIT 1",
        (cluster_id,),
    )


def cursor(s, c, u, doc, run):
    if doc["status"] == "queued":
        return {"step": "claim"}
    if doc["status"] == "preparing":
        slots = records(
            c,
            "SELECT * FROM pick_slots WHERE cart_id=? ORDER BY position",
            (run["cart_id"],),
        )
        remaining = [x for x in slots if x["id"] not in doc["body"]["verified_slots"]]
        return {"step": "verify_empty_slots", "remaining": remaining}
    reverse = reverse_task(c, doc["id"])
    if reverse:
        line = next((x for x in json.loads(reverse["body"])["lines"] if not x.get("done")), None)
        if line:
            stock = s.get(c, "stock", line["stock_id"], u)
            p = s.product(c, u, stock["product_id"])
            source = s.get(c, "locations", stock["location_id"], u)
            target = s.get(c, "locations", line["destination_id"], u)
            return {
                "step": "reverse",
                "task_id": reverse["id"],
                "task_version": reverse["version"],
                "task_lease": reverse["lease"],
                "member_id": reverse["member_id"],
                "line": line,
                "stock": stock,
                "product": p,
                "expected": source["code"]
                if not line.get("source_verified")
                else p["name"]
                if dec(line.get("confirmed", 0)) < dec(line["quantity"])
                else target["code"],
                "source_code": source["code"],
                "destination_code": target["code"],
            }
    if doc["status"] == "shortage":
        return {"step": "shortage"}
    item = current_item(c, doc)
    if item:
        stock = s.get(c, "stock", item["source_stock_id"], u)
        p = s.product(c, u, item["product_id"])
        loc = s.get(c, "locations", stock["location_id"], u)
        step = (
            "return_pending"
            if item["stage"] == "awaiting_pending_return"
            else "slot"
            if dec(item["pending"]) > 0
            else "source"
            if doc["body"].get("source_location_id") != loc["id"]
            or doc["body"].get("source_code") != loc["code"]
            else "item"
        )
        return {
            "step": step,
            "item": item,
            "stock": stock,
            "product": p,
            "source_code": loc["code"],
            "slot_barcode": item["slot_barcode"],
            "remaining": qty(dec(item["target_quantity"]) - dec(item["deposited"])),
        }
    return {
        "step": "offer"
        if doc["status"] == "ready_handoff"
        else "receive"
        if doc["status"] == "offered"
        else "packing_or_empty"
        if doc["status"] == "at_station"
        else "closed"
    }


def sync_task(c, doc, m, current_first=None):
    task = one(c, "SELECT * FROM tasks WHERE id=?", (m["task_id"],))
    body = json.loads(task["body"])
    rows = records(
        c,
        "SELECT * FROM pick_cluster_items WHERE member_id=? ORDER BY position",
        (m["id"],),
    )
    done = []
    left = []
    for item in rows:
        base = {
            "stock_id": item["source_stock_id"],
            "product_id": item["product_id"],
            "destination_id": m["location_id"],
            "cluster_item_id": item["id"],
        }
        if dec(item["deposited"]) > 0:
            done.append(
                {
                    **base,
                    "quantity": item["deposited"],
                    "confirmed": item["deposited"],
                    "done": True,
                    "source_verified": True,
                    "result_stock_id": item["result_stock_id"],
                }
            )
        remainder = dec(item["target_quantity"]) - dec(item["deposited"])
        if item["status"] == "open" and remainder > 0:
            left.append(
                {
                    **base,
                    "quantity": qty(remainder),
                    "confirmed": "0",
                    "source_verified": doc["body"].get("source_location_id")
                    == json.loads(item["source_snapshot"])["location_id"],
                }
            )
    if current_first:
        left.sort(key=lambda x: x["cluster_item_id"] != current_first)
    body["lines"] = done + left
    body["cluster_id"] = doc["id"]
    c.execute(
        "UPDATE tasks SET body=?,updated=?,version=version+1 WHERE id=?",
        (dumps(body), now(), task["id"]),
    )


def update_phase(s, c, u, doc):
    ms = members(c, doc["id"])
    open_incident = one(
        c,
        "SELECT x.id FROM pick_incidents x JOIN pick_cluster_members m ON m.task_id=x.task_id WHERE m.cluster_id=? AND x.status IN('awaiting_count','awaiting_replenishment')",
        (doc["id"],),
    )
    stages = {x["stage"] for x in ms}
    phase = (
        ("at_station" if stages <= {"accepted", "canceled", "released"} else "offered")
        if doc["status"] in ("offered", "at_station")
        else (
            "shortage"
            if open_incident
            else "ready_handoff"
            if stages <= {"cart_ready", "canceled", "released"}
            else "picking"
        )
    )
    if doc["status"] in ("queued", "preparing"):
        phase = doc["status"]
    s.save_doc(c, doc, doc["body"], phase)
    return phase


def return_location(s, c, u, order, m, stock_id):
    stock = s.get(c, "stock", stock_id, u)
    product = s.product(c, u, stock["product_id"])
    origins = [
        json.loads(x["source_snapshot"])["location_id"]
        for x in records(
            c,
            "SELECT source_snapshot FROM pick_cluster_items WHERE member_id=? AND result_stock_id=? AND CAST(deposited AS NUMERIC)>0 ORDER BY position",
            (m["id"], stock_id),
        )
    ]
    locations = records(
        c,
        "SELECT * FROM locations WHERE warehouse_id=? AND temperature=? AND kind NOT IN('cart_slot','virtual') ORDER BY code",
        (order["warehouse_id"], product["temperature"]),
    )
    compatible = [x for x in locations if x["id"] in origins and not x["blocked"]] + [
        x for x in locations if x["kind"] == "storage" and not x["blocked"]
    ]
    need(
        compatible,
        "Нужен доступный адрес обратного размещения с температурным режимом товара",
        409,
        "CLUSTER_RETURN_LOCATION_REQUIRED",
    )
    return compatible[0]["id"]


def cancel_order(s, c, u, m, d):
    from app.modules.shipping.shipping import guard_command

    guard_command(s, c, u, "order.cancel", {"id": m["order_id"]})
    doc, run = load(s, c, u, m["cluster_id"])
    order = s.get(c, "documents", m["order_id"], u)
    body = json.loads(order["body"])
    reason = str(d.get("reason") or "Отмена заказа на тележке").strip()
    need(len(reason) >= 3, "Укажите причину отмены")
    need(
        order["status"] not in ("canceled", "shipped", "returned", "return_requested"),
        "Заказ уже завершён",
        409,
    )
    pending = one(
        c,
        "SELECT id FROM pick_cluster_items WHERE member_id=? AND CAST(pending AS NUMERIC)>0",
        (m["id"],),
    )
    if pending:
        body["cluster_cancel_reason"] = reason
        body["cluster_cancel_by"] = u["id"]
        s.save_doc(c, order, body, "cancel_requested")
        c.execute(
            "UPDATE pick_cluster_members SET stage='awaiting_pending_return'WHERE id=?",
            (m["id"],),
        )
        s.save_doc(c, doc, doc["body"])
        s.event(
            c,
            u,
            "cluster.cancel.request",
            order["id"],
            order["owner_id"],
            order["warehouse_id"],
            {
                "cluster_id": doc["id"],
                "pending_unit_must_return": True,
                "reason": reason,
            },
        )
        return {"status": "cancel_requested", "cluster_id": doc["id"]}
    lines = []
    for row in records(
        c,
        "SELECT r.*,st.location_id FROM reservations r JOIN stock st ON st.id=r.stock_id WHERE r.order_id=?",
        (order["id"],),
    ):
        if row["location_id"] == m["location_id"]:
            lines.append(
                {
                    "stock_id": row["stock_id"],
                    "product_id": s.get(c, "stock", row["stock_id"], u)["product_id"],
                    "quantity": row["quantity"],
                    "confirmed": "0",
                    "source_verified": False,
                    "destination_id": return_location(s, c, u, order, m, row["stock_id"]),
                }
            )
        else:
            c.execute("DELETE FROM reservations WHERE id=?", (row["id"],))
    c.execute(
        "UPDATE tasks SET status='canceled',lease='',version=version+1 WHERE id=?",
        (m["task_id"],),
    )
    c.execute("UPDATE parcels SET status='invalid'WHERE order_id=?", (order["id"],))
    if lines:
        s.newtask(c, order, "reverse", lines)
    status = "cancel_requested" if lines else "canceled"
    c.execute(
        "UPDATE pick_cluster_members SET stage=?,receipt_lease='',receipt_version=receipt_version+1 WHERE id=?",
        ("returning" if lines else "canceled", m["id"]),
    )
    body["cluster"]["stage"] = "returning" if lines else "canceled"
    s.save_doc(c, order, body, status)
    update_phase(s, c, u, doc)
    s.event(
        c,
        u,
        "cluster.cancel",
        order["id"],
        order["owner_id"],
        order["warehouse_id"],
        {
            "cluster_id": doc["id"],
            "actual_cart_goods_return_required": bool(lines),
            "unpicked_reservations_released": True,
            "reason": reason,
        },
    )
    return {"status": status, "cluster_id": doc["id"]}


def command(s, c, u, a, d):
    doc, run = load(s, c, u, d.get("id"), d.get("version", -1))
    cart = one(c, "SELECT * FROM pick_carts WHERE id=?", (run["cart_id"],))
    body = doc["body"]
    reason = str(d.get("reason", "")).strip()
    if a == "cluster.claim":
        need(
            doc["status"] == "queued" and run["active"],
            "Тележка уже принята в работу",
            409,
        )
        need(
            d.get("barcode") == cart["barcode"] and d.get("physical_confirmed") is True,
            "Сканируйте тележку и подтвердите фактическое принятие",
            409,
        )
        need(
            s.permitted(u, "task.pick") and s.permitted(u, "task.execute"),
            "Нет права отбора",
            403,
        )
        other = one(
            c,
            "SELECT r.document_id FROM pick_clusters r JOIN documents dd ON dd.id=r.document_id WHERE r.assignee=? AND r.active=1 AND dd.status IN('preparing','picking','shortage','ready_handoff','offered')",
            (u["id"],),
        )
        need(
            not other,
            "У вас уже есть тележка в физическом маршруте",
            409,
            "CLUSTER_ALREADY_CARRYING",
        )
        lease = secrets.token_hex(20)
        c.execute(
            "UPDATE pick_clusters SET assignee=?,lease=? WHERE document_id=?",
            (u["id"], lease, doc["id"]),
        )
        for m in members(c, doc["id"]):
            if m["stage"] not in ("canceled", "released"):
                s.execute(
                    c,
                    u,
                    "task.claim",
                    {"id": m["task_id"], "_cluster_delegate": DELEGATE},
                )
        s.save_doc(c, doc, body, "preparing")
    elif a == "cluster.handover":
        need(
            run["active"]
            and doc["status"]
            in (
                "preparing",
                "picking",
                "shortage",
                "ready_handoff",
                "offered",
                "at_station",
            ),
            "Передача сейчас недоступна",
            409,
        )
        need(
            run["assignee"] == u["id"] or s.permitted(u, "tsd.supervise"),
            "Нет права передачи",
            403,
        )
        need(
            not one(
                c,
                "SELECT i.id FROM pick_cluster_items i JOIN pick_cluster_members m ON m.id=i.member_id WHERE m.cluster_id=? AND CAST(i.pending AS NUMERIC)>0",
                (doc["id"],),
            ),
            "Сначала положите считанную единицу в правильный карман или подтвердите её возврат на источник",
            409,
            "CLUSTER_UNPLACED_UNIT",
        )
        for reverse in records(
            c,
            "SELECT t.body FROM tasks t JOIN pick_cluster_members m ON m.order_id=t.document_id WHERE m.cluster_id=? AND t.kind='reverse'AND t.status NOT IN('completed','canceled')",
            (doc["id"],),
        ):
            need(
                not any(
                    not line.get("done") and dec(line.get("confirmed", 0)) > 0
                    for line in json.loads(reverse["body"])["lines"]
                ),
                "Сначала завершите физическое обратное размещение единиц из рук",
                409,
                "CLUSTER_UNPLACED_UNIT",
            )
        if run["station_id"]:
            station = s.get(c, "locations", run["station_id"], u)
            need(
                d.get("station_barcode") == station["code"],
                "Сканируйте закреплённое рабочее место при передаче припаркованной тележки",
                409,
                "WRONG_DESTINATION",
            )
        target = s.parse_user(
            one(c, "SELECT * FROM users WHERE id=? AND active=1", (d.get("user_id"),))
        )
        need(
            target
            and s.permitted(target, "cluster.execute")
            and s.permitted(target, "task.pick")
            and s.permitted(target, "task.execute"),
            "Получатель не имеет действующих прав отбора",
            403,
        )
        s.scope(target, doc["owner_id"], doc["warehouse_id"])
        need(
            not one(
                c,
                "SELECT r.document_id FROM pick_clusters r JOIN documents dd ON dd.id=r.document_id WHERE r.assignee=? AND r.active=1 AND r.document_id<>? AND dd.status IN('preparing','picking','shortage','ready_handoff','offered')",
                (target["id"], doc["id"]),
            ),
            "Получатель уже ведёт другую тележку",
            409,
            "CLUSTER_ALREADY_CARRYING",
        )
        need(
            d.get("barcode") == cart["barcode"]
            and d.get("physical_confirmed") is True
            and 3 <= len(reason) <= 1000,
            "Сканируйте тележку и подтвердите физическую передачу с основанием",
        )
        c.execute(
            "UPDATE pick_clusters SET assignee=?,lease=? WHERE document_id=?",
            (target["id"], secrets.token_hex(20), doc["id"]),
        )
        for m in members(c, doc["id"]):
            task = one(c, "SELECT * FROM tasks WHERE id=?", (m["task_id"],))
            if task["status"] not in ("completed", "canceled"):
                tb = json.loads(task["body"])
                tb.pop("access_hold", None)
                c.execute(
                    "UPDATE tasks SET assignee=?,lease=?,body=?,version=version+1 WHERE id=?",
                    (target["id"], secrets.token_hex(12), dumps(tb), task["id"]),
                )
        for task in records(
            c,
            "SELECT t.* FROM tasks t JOIN pick_cluster_members m ON m.order_id=t.document_id WHERE m.cluster_id=? AND t.kind='reverse'AND t.status NOT IN('completed','canceled')",
            (doc["id"],),
        ):
            tb = json.loads(task["body"])
            tb.pop("access_hold", None)
            for line in tb["lines"]:
                if not line.get("done"):
                    line["source_verified"] = False
            c.execute(
                "UPDATE tasks SET assignee=?,lease=?,body=?,version=version+1 WHERE id=?",
                (target["id"], secrets.token_hex(12), dumps(tb), task["id"]),
            )
        rawscan(
            s,
            c,
            u,
            doc,
            "handover",
            cart["barcode"],
            details={
                "previous_assignee": run["assignee"],
                "next_assignee": target["id"],
                "next_name": target["name"],
                "station_id": run["station_id"],
                "station_barcode": d.get("station_barcode", ""),
                "reason": reason,
                "physical_confirmed": True,
                "source_scan_reset": True,
            },
        )
        body.update(source_location_id=None, source_code="")
        s.save_doc(c, doc, body)
    elif a == "cluster.resume":
        need(doc["status"] == "shortage", "Нет ожидающего добора", 409)
        need(
            not one(
                c,
                "SELECT x.id FROM pick_incidents x JOIN pick_cluster_members m ON m.task_id=x.task_id WHERE m.cluster_id=? AND x.status IN('awaiting_count','awaiting_replenishment')",
                (doc["id"],),
            ),
            "Сначала завершите пересчёт и решение по всем недостачам",
            409,
            "PICK_SHORTAGE_PENDING",
        )
        target = s.parse_user(
            one(c, "SELECT * FROM users WHERE id=? AND active=1", (run["assignee"],))
        )
        need(
            target and s.permitted(target, "cluster.execute") and s.permitted(target, "task.pick"),
            "Сначала передайте тележку действующему комплектовщику",
            409,
            "CLUSTER_ASSIGNEE_INVALID",
        )
        for m in members(c, doc["id"]):
            if m["stage"] not in ("reserved", "picking"):
                continue
            task = s.get(c, "tasks", m["task_id"], u)
            tb = json.loads(task["body"])
            tb["lines"] = add_items(s, c, u, m, tb["lines"])
            c.execute(
                "UPDATE tasks SET body=?,assignee=?,lease=?,status='in_progress',version=version+1 WHERE id=?",
                (dumps(tb), target["id"], secrets.token_hex(12), task["id"]),
            )
            c.execute("UPDATE pick_cluster_members SET stage='picking'WHERE id=?", (m["id"],))
        body.update(source_location_id=None, source_code="")
        s.save_doc(c, doc, body, "picking")
    elif a == "cluster.reverse.scan":
        custody(
            s,
            c,
            u,
            doc,
            run,
            d,
            ("picking", "shortage", "ready_handoff", "offered", "at_station"),
        )
        task = reverse_task(c, doc["id"])
        need(task, "Нет ожидающего физического возврата", 409)
        if task["status"] != "in_progress":
            s.execute(c, u, "task.claim", {"id": task["id"], "_cluster_delegate": DELEGATE})
            task = reverse_task(c, doc["id"])
        line = next(x for x in json.loads(task["body"])["lines"] if not x.get("done"))
        kind = (
            "reverse_source"
            if not line.get("source_verified")
            else "reverse_item"
            if dec(line.get("confirmed", 0)) < dec(line["quantity"])
            else "reverse_putaway"
        )
        result = s.scan(
            c,
            u,
            {
                "id": task["id"],
                "version": task["version"],
                "lease": task["lease"],
                "barcode": d.get("barcode"),
                "quantity": d.get("quantity", "1"),
            },
        )
        after = one(c, "SELECT body FROM tasks WHERE id=?", (task["id"],))
        updated = json.loads(after["body"])["lines"]
        new_line = next(x for x in updated if x["stock_id"] == line["stock_id"])
        amount = (
            dec(new_line.get("confirmed", 0)) - dec(line.get("confirmed", 0))
            if kind == "reverse_item"
            else dec(0)
        )
        rawscan(
            s,
            c,
            u,
            doc,
            kind,
            str(d.get("barcode", "")),
            amount,
            member=task["member_id"],
        )
        if result["completed"]:
            c.execute(
                "UPDATE pick_cluster_members SET stage='canceled'WHERE id=?",
                (task["member_id"],),
            )
            finished = s.get(c, "documents", task["document_id"], u)
            ob = json.loads(finished["body"])
            ob["cluster"]["stage"] = "canceled"
            s.save_doc(c, finished, ob)
            update_phase(s, c, u, doc)
        else:
            s.save_doc(c, doc, body)
        return {"id": doc["id"], "reverse_completed": result["completed"]}
    elif a == "cluster.pending.return":
        need(
            run["active"]
            and (run["assignee"] == u["id"] or s.permitted(u, "tsd.supervise"))
            and s.permitted(u, "task.pick"),
            "Нет права сверки единицы в руках",
            403,
        )
        item = current_item(c, doc)
        need(item and dec(item["pending"]) > 0, "Нет незавершённой единицы", 409)
        stock = s.get(c, "stock", item["source_stock_id"], u)
        loc = s.get(c, "locations", stock["location_id"], u)
        need(
            d.get("source_barcode") == loc["code"]
            and d.get("product_barcode") == item["pending_barcode"]
            and d.get("physical_confirmed") is True
            and 3 <= len(reason) <= 1000,
            "Повторно сканируйте исходный адрес и считанный код, подтвердите фактический возврат",
            409,
        )
        rawscan(
            s,
            c,
            u,
            doc,
            "pending_return",
            item["pending_barcode"],
            item["pending"],
            item["member_id"],
            item["id"],
            {"source_barcode": loc["code"], "reason": reason},
        )
        c.execute(
            "UPDATE pick_cluster_items SET pending='0',pending_barcode=''WHERE id=?",
            (item["id"],),
        )
        body.update(source_location_id=None, source_code="")
        m = member(c, item["member_id"], doc["id"])
        if m["stage"] == "awaiting_pending_return":
            cancel_order(s, c, u, m, {"reason": reason})
            doc, _ = load(s, c, u, doc["id"])
            body = doc["body"]
        s.save_doc(c, doc, body)
    elif a == "cluster.shortage":
        custody(s, c, u, doc, run, d, ("picking",))
        item = current_item(c, doc)
        need(item and dec(item["pending"]) == 0, "Сначала завершите единицу в руках", 409)
        m = member(c, item["member_id"], doc["id"])
        stock = s.get(c, "stock", item["source_stock_id"], u)
        loc = s.get(c, "locations", stock["location_id"], u)
        need(
            d.get("source_barcode") == loc["code"]
            and d.get("physical_checked") is True
            and len(reason) >= 3,
            "Повторно проверьте источник и основание недостачи",
        )
        body.update(source_location_id=loc["id"], source_code=loc["code"])
        sync_task(c, doc, m, item["id"])
        task = s.get(c, "tasks", m["task_id"], u)
        from app.modules.picking.exceptions import report

        result = report(
            s,
            c,
            u,
            {
                "id": task["id"],
                "version": task["version"],
                "lease": task["lease"],
                "source_barcode": loc["code"],
                "reason": reason,
                "physical_checked": True,
            },
        )
        c.execute(
            "UPDATE pick_cluster_items SET target_quantity=deposited,status='shortage'WHERE id=?",
            (item["id"],),
        )
        body["incident_ids"] = body.get("incident_ids", []) + [result["id"]]
        s.save_doc(c, doc, body, "shortage")
        return {
            **result,
            "id": doc["id"],
            "incident_id": result["id"],
            "cluster_id": doc["id"],
        }
    elif a == "cluster.scan":
        custody(s, c, u, doc, run, d, ("preparing", "picking"))
        code = d.get("barcode")
        need(isinstance(code, str) and 1 <= len(code) <= 8192, "Сканируйте код")
        code = code.rstrip("\r\n")
        if doc["status"] == "preparing":
            slot = one(
                c,
                "SELECT * FROM pick_slots WHERE cart_id=? AND barcode=?",
                (cart["id"], code),
            )
            need(slot, "Сканируйте карман этой тележки", 409, "WRONG_CLUSTER_SLOT")
            need(
                d.get("physical_empty") is True,
                "Подтвердите физическую пустоту кармана",
            )
            need(
                not any(
                    dec(x["quantity"]) > 0
                    for x in records(
                        c,
                        "SELECT quantity FROM stock WHERE location_id=?",
                        (slot["location_id"],),
                    )
                ),
                "Карман содержит учтённый товар",
                409,
            )
            need(
                slot["id"] not in body["verified_slots"],
                "Пустота этого кармана уже проверена",
                409,
            )
            body["verified_slots"].append(slot["id"])
            rawscan(s, c, u, doc, "empty_before", code, details={"physical_empty": True})
            total = one(c, "SELECT count(*)AS n FROM pick_slots WHERE cart_id=?", (cart["id"],))[
                "n"
            ]
            s.save_doc(
                c,
                doc,
                body,
                "picking" if len(body["verified_slots"]) == total else "preparing",
            )
        else:
            item = current_item(c, doc)
            need(item, "Все строки уже завершены", 409)
            need(
                item["stage"] != "awaiting_pending_return",
                "Заказ отменён: верните единицу на источник",
                409,
                "ORDER_CANCEL_REQUESTED",
            )
            m = member(c, item["member_id"], doc["id"])
            stock = s.get(c, "stock", item["source_stock_id"], u)
            order = s.get(c, "documents", m["order_id"], u)
            need(
                order["status"] == "picking",
                "Заказ остановлен",
                409,
                "ORDER_CANCEL_REQUESTED",
            )
            order["body"] = json.loads(order["body"])
            p = product_profile(s, c, u, order, stock)
            loc = s.get(c, "locations", stock["location_id"], u)
            from app.modules.inventory.inventory import unlocked

            unlocked(c, doc["owner_id"], loc["id"])
            if dec(item["pending"]) > 0:
                need(
                    code == m["slot_barcode"],
                    "Считан соседний карман: товар предназначен " + m["slot_barcode"],
                    409,
                    "WRONG_CLUSTER_SLOT",
                )
                amount = dec(item["pending"])
                capacity(c, cart, p, amount)
                eid = s.event(
                    c,
                    u,
                    "cluster.deposit",
                    doc["id"],
                    doc["owner_id"],
                    doc["warehouse_id"],
                    {
                        "order_id": m["order_id"],
                        "slot": code,
                        "quantity": qty(amount),
                        "actual_barcode": item["pending_barcode"],
                    },
                )
                newid = s.relocate(
                    c,
                    u,
                    stock["id"],
                    amount,
                    m["location_id"],
                    eid,
                    "Кластерный отбор в карман",
                    m["order_id"],
                    lpn="",
                    cluster_permit=PocketPermit(m["id"]),
                )
                take_reservation(c, m["order_id"], stock["id"], amount)
                add_reservation(c, m["order_id"], newid, amount)
                deposited = dec(item["deposited"]) + amount
                c.execute(
                    "UPDATE pick_cluster_items SET deposited=?,pending='0',pending_barcode='',result_stock_id=?,status=? WHERE id=?",
                    (
                        qty(deposited),
                        newid,
                        "done" if deposited == dec(item["target_quantity"]) else "open",
                        item["id"],
                    ),
                )
                rawscan(
                    s,
                    c,
                    u,
                    doc,
                    "deposit",
                    code,
                    amount,
                    m["id"],
                    item["id"],
                    {
                        "event_id": eid,
                        "from_stock": stock["id"],
                        "to_stock": newid,
                        "product_barcode": item["pending_barcode"],
                    },
                )
                sync_task(c, doc, m)
                incomplete = one(
                    c,
                    "SELECT id FROM pick_cluster_items WHERE member_id=? AND status='open'AND CAST(deposited AS NUMERIC)<CAST(target_quantity AS NUMERIC)",
                    (m["id"],),
                )
                if not incomplete:
                    c.execute(
                        "UPDATE pick_cluster_members SET stage='cart_ready'WHERE id=?",
                        (m["id"],),
                    )
                    c.execute(
                        "UPDATE tasks SET status='completed',version=version+1 WHERE id=?",
                        (m["task_id"],),
                    )
                    ob = order["body"]
                    ob["cluster"]["stage"] = "awaiting_handoff"
                    s.save_doc(c, order, ob, "picking")
                    total = sum(
                        (
                            dec(x["deposited"])
                            for x in records(
                                c,
                                "SELECT deposited FROM pick_cluster_items WHERE member_id=?",
                                (m["id"],),
                            )
                        ),
                        dec(0),
                    )
                    s.charge(c, eid, doc["owner_id"], doc["warehouse_id"], "pick", total)
                update_phase(s, c, u, doc)
            elif (
                body.get("source_location_id") != loc["id"]
                or body.get("source_code") != loc["code"]
            ):
                need(
                    code == loc["code"],
                    "Сначала сканируйте источник " + loc["code"],
                    409,
                    "WRONG_SOURCE",
                )
                body.update(source_location_id=loc["id"], source_code=loc["code"])
                body["source_scan_id"] = rawscan(
                    s, c, u, doc, "source", code, member=m["id"], item=item["id"]
                )
                s.save_doc(c, doc, body)
            else:
                f = factor(p, stock, code)
                need(
                    f > 0,
                    "Считан другой товар или не полный код экземпляра",
                    409,
                    "WRONG_BARCODE",
                )
                mult = dec(d.get("quantity", "1"))
                need(
                    mult > 0 and (p["unit"] != "шт" or mult == 1),
                    "Каждая штука или упаковочная единица сканируется отдельно",
                )
                amount = f * mult
                need(
                    amount <= dec(item["target_quantity"]) - dec(item["deposited"]),
                    "Скан превышает остаток назначения",
                    409,
                    "CLUSTER_SCAN_EXCESS",
                )
                if p["tracking"] == "lot":
                    need(
                        d.get("lot") == stock["lot"] and d.get("expiry", "") == stock["expiry"],
                        "Подтвердите фактическую партию и срок источника",
                        409,
                        "WRONG_LOT",
                    )
                c.execute(
                    "UPDATE pick_cluster_items SET pending=?,pending_barcode=? WHERE id=?",
                    (qty(amount), code, item["id"]),
                )
                c.execute(
                    "UPDATE pick_cluster_members SET stage='picking'WHERE id=?",
                    (m["id"],),
                )
                rawscan(
                    s,
                    c,
                    u,
                    doc,
                    "item",
                    code,
                    amount,
                    m["id"],
                    item["id"],
                    {
                        "source_scan_id": body.get("source_scan_id"),
                        "source_location_id": loc["id"],
                    },
                )
                s.save_doc(c, doc, body)
    else:
        need(False, "Неизвестная операция отбора тележки")
    s.event(
        c,
        u,
        a,
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {"reason": reason, "cart_id": cart["id"]},
    )
    return {"id": doc["id"]}
