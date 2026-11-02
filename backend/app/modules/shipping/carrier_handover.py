"""Explicit per-parcel physical acceptance/refusal with exact stock deductions."""

import json, hashlib
from app.infrastructure.persistence.sqlite import (
    one,
    records,
    dumps,
    uid,
    now,
    dec,
    qty,
)
from app.shared.errors import need
from app.modules.workforce.staff import fresh, checked_version


def unresolved(c, parcel_id):
    return one(
        c,
        "SELECT d.id,d.handover_id,d.snapshot FROM carrier_decisions d LEFT JOIN carrier_refusal_resolutions r ON r.decision_id=d.id WHERE d.parcel_id=? AND d.decision='refused'AND r.id IS NULL",
        (parcel_id,),
    )


def active(c, order_id):
    return one(
        c,
        "SELECT h.id FROM carrier_handovers h JOIN carrier_handover_items i ON i.handover_id=h.id WHERE i.order_id=? AND h.status='open'",
        (order_id,),
    )


def guard(s, c, u, a, d):
    if a not in (
        "order.cancel",
        "order.repack",
        "order.lines.replace",
        "order.change.request",
    ):
        return
    doc = s.get(c, "documents", d.get("id"), u)
    need(
        not active(c, doc["id"]),
        "Сначала закончите или отмените активную передачу перевозчику",
        409,
        "ORDER_ON_HANDOVER",
    )
    if a in ("order.lines.replace", "order.change.request"):
        need(
            not json.loads(doc["body"]).get("shipped_lines"),
            "После частичной передачи новый состав оформляется дополнительным заказом",
            409,
            "PARTIAL_ORDER_AMENDMENT",
        )
    if a in ("order.cancel", "order.repack"):
        need(
            not one(
                c,
                "SELECT m.id FROM handling_unit_members m JOIN parcels p ON p.id=m.parcel_id WHERE p.order_id=? AND p.status<>'shipped'AND m.active=1",
                (doc["id"],),
            ),
            "Сначала физически снимите оставшиеся коробки с оборотной тары",
            409,
            "ORDER_IN_CONTAINER",
        )


def load(s, c, u, ident, version=None, write=False):
    row = one(c, "SELECT * FROM carrier_handovers WHERE id=?", (ident,))
    need(row, "Передача не найдена", 404)
    s.scope(u, row["owner_id"], row["warehouse_id"])
    if version is not None:
        need(
            row["version"] == checked_version(version),
            "Передача изменена. Обновите карточку.",
            409,
            "VERSION_CONFLICT",
        )
    if write:
        need(row["status"] == "open", "Передача уже закрыта", 409)
        need(
            row["assigned_to"] == u["id"],
            "Продолжает назначенный сотрудник; сначала оформите физическую передачу работы",
            403,
            "CARRIER_CUSTODY",
        )
    return row


def parcel_ready(s, c, u, parcel):
    from app.modules.containers.capacity import validate

    member = one(
        c,
        "SELECT unit_id FROM handling_unit_members WHERE parcel_id=? AND active=1",
        (parcel["id"],),
    )
    if member:
        validate(s, c, u, member["unit_id"])
    doc = s.get(c, "documents", parcel["order_id"], u)
    need(
        doc["status"] in ("packed", "partially_shipped")
        and parcel["status"] == "verified"
        and parcel["boxes"] == 1,
        "Нужна готовая коробка с проверенным ярлыком",
        409,
        "PLACE_NOT_READY",
    )
    need(
        not one(
            c,
            "SELECT id FROM shipping_members WHERE parcel_id=? AND active=1",
            (parcel["id"],),
        ),
        "Сначала снимите место с отгрузочной паллеты",
        409,
        "PARCEL_ON_PALLET",
    )
    need(
        not one(
            c,
            "SELECT a.order_id FROM shipping_trip_orders a JOIN shipping_trips t ON t.id=a.trip_id WHERE a.order_id=? AND a.active=1 AND t.status='loading'",
            (doc["id"],),
        ),
        "Заказ закреплён за рейсом; используйте процедуру рейса",
        409,
        "ORDER_ON_TRIP",
    )
    from app.modules.picking.cluster import before_ship

    before_ship(s, c, u, doc)
    unit = one(
        c,
        "SELECT unit_id FROM handling_unit_members WHERE parcel_id=? AND active=1",
        (parcel["id"],),
    )
    if unit:
        from app.modules.containers.containers import unit as get_unit

        get_unit(s, c, u, unit["unit_id"])
    return doc


def parcel_contents(c, doc, parcel):
    body = json.loads(parcel["body"])
    if body.get("schema") == "multi-place-v1":
        return body["contents"]
    remaining = records(
        c,
        "SELECT id FROM parcels WHERE order_id=? AND status NOT IN('invalid','shipped')",
        (doc["id"],),
    )
    need(
        len(remaining) == 1 and not json.loads(doc["body"]).get("shipped_lines"),
        "У этой упаковки нет точного состава коробки; оформите переупаковку",
        409,
        "PARCEL_COMPOSITION_REQUIRED",
    )
    from app.modules.integration.exchange import actual_stock

    return [
        actual_stock(c, row, row["reserved_qty"])
        for row in records(
            c,
            "SELECT st.*,r.quantity AS reserved_qty FROM reservations r JOIN stock st ON st.id=r.stock_id WHERE r.order_id=?",
            (doc["id"],),
        )
    ]


def command(s, c, u, a, d):
    if a == "shipment.refusal.resolve":
        parcel = one(c, "SELECT * FROM parcels WHERE id=?", (d.get("parcel_id"),))
        need(parcel, "Место не найдено", 404)
        doc = s.get(c, "documents", parcel["order_id"], u)
        need(not active(c, doc["id"]), "Сначала закройте текущую передачу", 409)
        refusal = unresolved(c, parcel["id"])
        need(refusal, "Неразобранного отказа нет", 409)
        need(
            d.get("barcode") == parcel["barcode"] and d.get("physical_goods_secured") is True,
            "Сканируйте место и подтвердите сохранность товара",
            409,
        )
        why = str(d.get("reason", "")).strip()
        need(
            10 <= len(why) <= 2000,
            "Опишите устранение причины и план повторной передачи",
        )
        eid = s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {
                "decision_id": refusal["id"],
                "parcel_id": parcel["id"],
                "reason": why,
                "stock_changed": False,
            },
        )
        ident = uid("refres_")
        c.execute(
            "INSERT INTO carrier_refusal_resolutions VALUES(?,?,?,?,?,?,?)",
            (ident, refusal["id"], parcel["id"], why, eid, u["id"], now()),
        )
        return {"id": ident, "stock_changed": False}
    if a == "shipment.handover.open":
        ids = d.get("parcel_ids", [])
        need(
            isinstance(ids, list) and 1 <= len(ids) <= 1000 and len(ids) == len(set(ids)),
            "Выберите от 1 до 1000 разных мест",
        )
        carrier = str(d.get("carrier", "")).strip()
        reference = str(d.get("reference", "")).strip()
        need(2 <= len(carrier) <= 200 and len(reference) <= 300, "Укажите перевозчика")
        parcels = []
        orders = {}
        owner = None
        warehouse = None
        for ident in ids:
            parcel = one(c, "SELECT * FROM parcels WHERE id=?", (ident,))
            need(parcel, "Место не найдено", 404)
            doc = parcel_ready(s, c, u, parcel)
            need(
                not unresolved(c, ident),
                "Сначала оформите разбор отказа по месту",
                409,
                "CARRIER_REFUSAL_UNRESOLVED",
            )
            need(
                not active(c, doc["id"]),
                "Заказ уже находится в другой передаче",
                409,
                "ORDER_ON_HANDOVER",
            )
            need(
                not owner or owner == doc["owner_id"] and warehouse == doc["warehouse_id"],
                "Одна передача относится к одному клиенту и складу",
            )
            parcel_contents(c, doc, parcel)
            owner = doc["owner_id"]
            warehouse = doc["warehouse_id"]
            parcels.append(parcel)
            orders[doc["id"]] = doc
        ident = uid("handover_")
        number = s.number(c, "ПР")
        c.execute(
            "INSERT INTO carrier_handovers(id,number,owner_id,warehouse_id,carrier,reference,assigned_to,created_by,created)VALUES(?,?,?,?,?,?,?,?,?)",
            (
                ident,
                number,
                owner,
                warehouse,
                carrier,
                reference,
                u["id"],
                u["id"],
                now(),
            ),
        )
        for parcel in parcels:
            c.execute(
                "INSERT INTO carrier_handover_items(id,handover_id,parcel_id,order_id,created)VALUES(?,?,?,?,?)",
                (uid("hitem_"), ident, parcel["id"], parcel["order_id"], now()),
            )
        for doc in orders.values():
            body = json.loads(doc["body"])
            body["handover_control"] = True
            s.save_doc(c, doc, body)
        s.event(
            c,
            u,
            a,
            ident,
            owner,
            warehouse,
            {"carrier": carrier, "parcel_ids": ids, "stock_changed": False},
        )
        return {"id": ident, "number": number}
    handover = load(
        s,
        c,
        u,
        d.get("id"),
        d.get("version", -1),
        write=a != "shipment.handover.transfer",
    )
    if a == "shipment.handover.transfer":
        need(
            handover["status"] == "open"
            and (handover["assigned_to"] == u["id"] or s.permitted(u, "tsd.supervise")),
            "Передачу оформляет исполнитель или начальник смены",
            403,
        )
        person = s.parse_user(
            one(c, "SELECT * FROM users WHERE id=? AND active=1", (d.get("user_id"),))
        )
        need(
            person and s.permitted(person, "shipping.handover") and s.visible(person, handover),
            "Получатель не имеет доступа",
            403,
        )
        need(
            d.get("physical_confirmed") is True and len(str(d.get("reason", "")).strip()) >= 3,
            "Подтвердите физическую передачу и основание",
        )
        c.execute(
            "UPDATE carrier_handovers SET assigned_to=?,version=version+1 WHERE id=?",
            (person["id"], handover["id"]),
        )
        s.event(
            c,
            u,
            a,
            handover["id"],
            handover["owner_id"],
            handover["warehouse_id"],
            {
                "previous_assignee": handover["assigned_to"],
                "assignee": person["id"],
                "reason": d["reason"],
            },
        )
        return {"id": handover["id"]}
    if a == "shipment.handover.scan":
        barcode = str(d.get("barcode", "")).rstrip("\r\n")
        item = one(
            c,
            "SELECT i.*,p.body,p.barcode,p.boxes,p.status AS parcel_status,p.weight_g FROM carrier_handover_items i JOIN parcels p ON p.id=i.parcel_id WHERE i.handover_id=? AND p.barcode=?",
            (handover["id"], barcode),
        )
        need(
            item and item["status"] == "expected",
            "Место не относится к передаче или уже обработано",
            409,
            "CARRIER_WRONG_PLACE",
        )
        parcel = {
            "id": item["parcel_id"],
            "order_id": item["order_id"],
            "body": item["body"],
            "barcode": item["barcode"],
            "boxes": item["boxes"],
            "status": item["parcel_status"],
            "weight_g": item["weight_g"],
        }
        doc = parcel_ready(s, c, u, parcel)
        decision = d.get("decision")
        need(
            decision in ("accepted", "refused") and d.get("physical_confirmed") is True,
            "Подтвердите фактическое решение перевозчика",
        )
        reason = str(d.get("reason", "")).strip()
        need(3 <= len(reason) <= 2000, "Укажите основание передачи или отказа")
        contents = parcel_contents(c, doc, parcel)
        body = json.loads(doc["body"])
        eid = s.event(
            c,
            u,
            "order.ship" if decision == "accepted" else "shipment.carrier.refused",
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {
                "handover_id": handover["id"],
                "parcel_id": parcel["id"],
                "carrier": handover["carrier"],
                "decision": decision,
                "reason": reason,
                "partial_protocol": True,
            },
        )
        snapshot = {
            "handover_id": handover["id"],
            "order_id": doc["id"],
            "order_number": doc["number"],
            "parcel_id": parcel["id"],
            "barcode": barcode,
            "carrier": handover["carrier"],
            "decision": decision,
            "reason": reason,
            "contents": contents,
            "operator": u["id"],
            "at": now(),
            "carrier_api_confirmed": False,
            "physical_confirmed": True,
        }
        if decision == "accepted":
            for line in contents:
                reservation = one(
                    c,
                    "SELECT * FROM reservations WHERE order_id=? AND stock_id=?",
                    (doc["id"], line["stock_id"]),
                )
                need(
                    reservation and dec(reservation["quantity"]) >= dec(line["quantity"]),
                    "Фактический состав места не покрыт резервом",
                    409,
                    "SHIPMENT_COMPOSITION_CHANGED",
                )
                stock = s.get(c, "stock", line["stock_id"], u)
                need(
                    all(
                        str(stock[k]) == str(line[k])
                        for k in (
                            "product_id",
                            "location_id",
                            "lot",
                            "expiry",
                            "serial",
                            "mark_raw",
                            "quality",
                            "state",
                            "lpn",
                        )
                    ),
                    "Аналитика места изменилась после упаковки",
                    409,
                    "SHIPMENT_COMPOSITION_CHANGED",
                )
                s.stock_remove(
                    c,
                    u,
                    stock["id"],
                    line["quantity"],
                    eid,
                    "Фактическая передача места перевозчику",
                    doc["id"],
                )
                left = dec(reservation["quantity"]) - dec(line["quantity"])
                if left:
                    c.execute(
                        "UPDATE reservations SET quantity=? WHERE id=?",
                        (qty(left), reservation["id"]),
                    )
                else:
                    c.execute("DELETE FROM reservations WHERE id=?", (reservation["id"],))
            c.execute("UPDATE parcels SET status='shipped'WHERE id=?", (parcel["id"],))
            body.setdefault("shipped_lines", []).extend(contents)
            body.setdefault("shipped_parcels", []).append(parcel["id"])
            body["last_handover_id"] = handover["id"]
            remaining = one(c, "SELECT id FROM reservations WHERE order_id=?", (doc["id"],))
            if body.get("partial_supply"):
                from app.modules.orders.supply import remaining as outstanding

                remaining = remaining or bool(outstanding(body))
            status = "partially_shipped" if remaining else "shipped"
            s.save_doc(c, doc, body, status)
            s.charge(c, eid, doc["owner_id"], doc["warehouse_id"], "ship", 1)
            s.emit(
                c,
                eid,
                doc["owner_id"],
                "orders_shipment",
                {
                    "order_id": doc["id"],
                    "number": doc["number"],
                    "handover_id": handover["id"],
                    "carrier": handover["carrier"],
                    "partial": bool(remaining),
                    "status": status,
                    "lines": contents,
                    "parcels": [
                        {
                            "id": parcel["id"],
                            "barcode": barcode,
                            "weight_g": parcel["weight_g"],
                        }
                    ],
                    "all_shipped_lines": body["shipped_lines"],
                    "operator_confirmed": True,
                    "carrier_api_confirmed": False,
                },
            )
        ident = uid("cdec_")
        serialized = dumps(snapshot)
        digest = hashlib.sha256(serialized.encode()).hexdigest()
        c.execute(
            "INSERT INTO carrier_decisions VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                item["id"],
                handover["id"],
                parcel["id"],
                doc["id"],
                decision,
                serialized,
                digest,
                eid,
                u["id"],
                now(),
            ),
        )
        c.execute(
            "UPDATE carrier_handover_items SET status=? WHERE id=?",
            (decision, item["id"]),
        )
        c.execute(
            "UPDATE carrier_handovers SET version=version+1 WHERE id=?",
            (handover["id"],),
        )
        return {
            "id": handover["id"],
            "decision_id": ident,
            "decision": decision,
            "stock_changed": decision == "accepted",
        }
    need(
        a in ("shipment.handover.close", "shipment.handover.cancel"),
        "Неизвестная операция передачи",
    )
    items = records(
        c,
        "SELECT * FROM carrier_handover_items WHERE handover_id=? ORDER BY id",
        (handover["id"],),
    )
    why = str(d.get("reason", "")).strip()
    need(
        3 <= len(why) <= 2000 and d.get("physical_confirmed") is True,
        "Подтвердите фактический результат и основание",
    )
    if a.endswith("close"):
        need(
            all(x["status"] != "expected" for x in items),
            "Обработайте каждое место или оформите завершение неполной передачи",
            409,
            "CARRIER_PLACES_PENDING",
        )
    else:
        need(
            d.get("remaining_goods_secured") is True,
            "Подтвердите сохранность непринятых мест",
            409,
        )
    decisions = records(
        c,
        "SELECT * FROM carrier_decisions WHERE handover_id=? ORDER BY created,id",
        (handover["id"],),
    )
    snapshot = {
        "schema": "carrier-handover-act-v1",
        "handover": handover,
        "items": items,
        "decisions": [dict(x, snapshot=json.loads(x["snapshot"])) for x in decisions],
        "reason": why,
        "operator": u["id"],
        "at": now(),
        "unfinished_closed_with_goods_secured": a.endswith("cancel"),
        "carrier_api_confirmed": False,
    }
    serialized = dumps(snapshot)
    digest = hashlib.sha256(serialized.encode()).hexdigest()
    eid = s.event(
        c,
        u,
        a,
        handover["id"],
        handover["owner_id"],
        handover["warehouse_id"],
        {
            "sha256": digest,
            "accepted": sum(x["status"] == "accepted" for x in items),
            "refused": sum(x["status"] == "refused" for x in items),
            "unprocessed": sum(x["status"] == "expected" for x in items),
            "stock_changed": False,
        },
    )
    ident = uid("hact_")
    c.execute(
        "INSERT INTO carrier_handover_acts VALUES(?,?,?,?,?,?,?)",
        (ident, handover["id"], serialized, digest, eid, u["id"], now()),
    )
    c.execute(
        "UPDATE carrier_handovers SET status='closed',closed=?,act_id=?,version=version+1 WHERE id=?",
        (now(), ident, handover["id"]),
    )
    return {"id": handover["id"], "act_id": ident, "sha256": digest}


def page(s, user, ident=None):
    with s.db.connect() as c:
        u = fresh(s, c, user)
        need(s.permitted(u, "shipping.handover"), "Нет доступа к передаче мест", 403)
        if ident:
            row = load(s, c, u, ident)
            items = records(
                c,
                "SELECT i.*,p.barcode,p.weight_g,p.status AS parcel_status,d.number AS order_number FROM carrier_handover_items i JOIN parcels p ON p.id=i.parcel_id JOIN documents d ON d.id=i.order_id WHERE i.handover_id=? ORDER BY d.number,p.created,p.id",
                (ident,),
            )
            act = one(c, "SELECT * FROM carrier_handover_acts WHERE handover_id=?", (ident,))
            if act:
                need(
                    hashlib.sha256(act["snapshot"].encode()).hexdigest() == act["sha256"],
                    "Акт передачи изменён",
                    409,
                )
                act["snapshot"] = json.loads(act["snapshot"])
            assignees = []
            if row["assigned_to"] == u["id"] or s.permitted(u, "tsd.supervise"):
                for person in records(c, "SELECT * FROM users WHERE active=1 ORDER BY name"):
                    person = s.parse_user(person)
                    if (
                        person["id"] != row["assigned_to"]
                        and s.permitted(person, "shipping.handover")
                        and s.visible(person, row)
                    ):
                        assignees.append({"id": person["id"], "name": person["name"]})
            return {"handover": row, "items": items, "act": act, "assignees": assignees}
        items = [
            row
            for row in records(c, "SELECT * FROM carrier_handovers ORDER BY created DESC LIMIT 500")
            if s.visible(u, row)
        ]
        ready = []
        for row in records(
            c,
            "SELECT p.*,d.number,d.owner_id,d.warehouse_id FROM parcels p JOIN documents d ON d.id=p.order_id WHERE p.status='verified'AND d.status IN('packed','partially_shipped')ORDER BY d.number,p.created,p.id",
        ):
            if not s.visible(u, row):
                continue
            row["body"] = json.loads(row["body"])
            refusal = unresolved(c, row["id"])
            row["refusal"] = (
                {"id": refusal["id"], "snapshot": json.loads(refusal["snapshot"])}
                if refusal
                else None
            )
            row["active_handover"] = active(c, row["order_id"])
            ready.append(row)
        return {"items": items, "ready": ready, "carrier_api_connected": False}


def cancel_remaining(s, c, u, d):
    doc = s.get(c, "documents", d.get("id"), u)
    body = json.loads(doc["body"])
    if not body.get("shipped_lines") or doc["status"] in (
        "shipped",
        "return_requested",
        "returned",
    ):
        return None
    need(
        doc["version"] == checked_version(d.get("version", -1)),
        "Заказ изменён",
        409,
        "VERSION_CONFLICT",
    )
    need(
        doc["status"] not in ("cancel_requested", "partially_canceled"),
        "Остаток уже отменяется или отменён",
        409,
    )
    need(
        d.get("physical_goods_secured") is True
        and 10 <= len(str(d.get("reason", "")).strip()) <= 2000,
        "Подтвердите сохранность оставшегося товара и причину отмены",
    )
    need(not active(c, doc["id"]), "Сначала завершите передачу", 409, "ORDER_ON_HANDOVER")
    from app.modules.shipping.shipping import order_guard

    order_guard(c, doc["id"])
    from app.modules.picking.cluster import active_order

    need(
        not active_order(c, doc["id"]),
        "Сначала оформите физическое освобождение кармана тележки",
        409,
        "CLUSTER_EMPTY_REQUIRED",
    )
    rows = records(
        c,
        "SELECT r.*,st.product_id FROM reservations r JOIN stock st ON st.id=r.stock_id WHERE r.order_id=?",
        (doc["id"],),
    )
    if not rows and body.get("partial_supply"):
        body["remaining_cancel_reason"] = d["reason"]
        s.save_doc(c, doc, body, "partially_canceled")
        s.event(
            c,
            u,
            "order.remaining.cancel",
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {"reason": d["reason"], "remaining_physical_reverse_required": False},
        )
        return {"id": doc["id"], "status": "partially_canceled", "already_shipped_preserved": True}
    need(rows, "Нет оставшихся товаров для отмены", 409)
    destination = s.default_location(c, doc["warehouse_id"], "storage")
    lines = [
        {
            "stock_id": row["stock_id"],
            "product_id": row["product_id"],
            "quantity": row["quantity"],
            "confirmed": "0",
            "source_verified": False,
            "destination_id": destination,
        }
        for row in rows
    ]
    c.execute(
        "UPDATE tasks SET status='canceled',lease='',version=version+1 WHERE document_id=? AND status NOT IN('completed','canceled')",
        (doc["id"],),
    )
    task = s.newtask(c, doc, "reverse", lines)
    c.execute(
        "UPDATE parcels SET status='invalid'WHERE order_id=? AND status<>'shipped'",
        (doc["id"],),
    )
    c.execute(
        "UPDATE scan_sessions SET status='canceled',version=version+1,updated=? WHERE document_id=? AND status='open'",
        (now(), doc["id"]),
    )
    body["remaining_cancel_reason"] = d["reason"]
    s.save_doc(c, doc, body, "cancel_requested")
    s.event(
        c,
        u,
        "order.remaining.cancel",
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {
            "task_id": task,
            "reason": d["reason"],
            "already_shipped_preserved": body["shipped_parcels"],
            "remaining_physical_reverse_required": True,
        },
    )
    return {
        "id": doc["id"],
        "status": "cancel_requested",
        "task_id": task,
        "already_shipped_preserved": True,
    }


def resolve_repacked(s, c, u, doc, session_body, new_parcel_ids, event_id):
    for place in session_body.get("places", []):
        previous = place.get("previous_parcel_id")
        if not previous or place.get("inherited_closed"):
            continue
        refusal = unresolved(c, previous)
        if refusal:
            reason = (
                "Место физически переупаковано и проверено; старый ярлык аннулирован. Новые места: "
                + ", ".join(new_parcel_ids)
            )
            c.execute(
                "INSERT INTO carrier_refusal_resolutions VALUES(?,?,?,?,?,?,?)",
                (
                    uid("refres_"),
                    refusal["id"],
                    previous,
                    reason,
                    event_id,
                    u["id"],
                    now(),
                ),
            )


def render_act(s, user, ident):
    from html import escape

    data = page(s, user, ident)
    act = data["act"]
    need(act, "Передача ещё не закрыта", 409)
    e = lambda x: escape(str(x))
    h = data["handover"]
    rows = "".join(
        "<tr><td>"
        + e(x["order_number"])
        + "</td><td>"
        + e(x["barcode"])
        + "</td><td>"
        + e(
            {
                "expected": "Не обработано",
                "accepted": "Фактически принято",
                "refused": "Отказ перевозчика",
            }[x["status"]]
        )
        + "</td></tr>"
        for x in data["items"]
    )
    return (
        '<!doctype html><html lang="ru"><meta charset="utf-8"><title>Акт передачи '
        + e(h["number"])
        + '</title><link rel="stylesheet" href="/help/act.css"><main><h1>Акт передачи '
        + e(h["number"])
        + "</h1><p>"
        + e(h["carrier"])
        + " · "
        + e(h["reference"])
        + "</p><table><thead><tr><th>Заказ</th><th>Коробка</th><th>Результат</th></tr></thead><tbody>"
        + rows
        + "</tbody></table><p>"
        + e(act["snapshot"]["reason"])
        + "</p><p>SHA-256: "
        + e(act["sha256"])
        + "</p><p>Факты подтверждены оператором склада; подтверждение API перевозчика не получено.</p></main></html>"
    )
