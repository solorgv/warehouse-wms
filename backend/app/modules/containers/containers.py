"""Scanned reusable handling units with a bounded physical hierarchy.

Container location records custody of already packed parcels. It never creates
stock or silently relocates reserved stock analytics. Shipment and empty asset
return are separate audited facts.
"""

import json
from app.infrastructure.persistence.sqlite import one, records, dumps, uid, now
from app.shared.errors import need
from app.modules.workforce.staff import checked_version, guard_location, fresh

KINDS = {
    "tote": "Оборотный ящик",
    "cage": "Ролл-контейнер",
    "pallet": "Оборотная паллета",
    "carton": "Многоразовый короб",
}


def unit(s, c, u, ident, version=None):
    row = one(c, "SELECT * FROM handling_units WHERE id=?", (ident,))
    need(row, "Грузовая единица не найдена", 404)
    s.scope(u, row["owner_id"], row["warehouse_id"])
    need(
        row["owner_id"] or not u["owners"],
        "Общая тара содержит область нескольких клиентов",
        403,
    )
    guard_location(c, u, row["location_id"])
    if version is not None:
        need(
            row["version"] == checked_version(version),
            "Грузовая единица изменилась",
            409,
            "VERSION_CONFLICT",
        )
    return row


def subtree(c, ident):
    result = []
    todo = [ident]
    seen = set()
    while todo:
        current = todo.pop()
        need(current not in seen, "Циклическая структура тары", 409)
        seen.add(current)
        need(len(seen) <= 500, "В иерархии не более 500 единиц")
        row = one(c, "SELECT * FROM handling_units WHERE id=?", (current,))
        need(row, "Повреждена структура тары", 409)
        result.append(row)
        todo.extend(
            x["id"]
            for x in records(c, "SELECT id FROM handling_units WHERE parent_id=?", (current,))
        )
    return result


def members(c, nodes):
    result = []
    for node in nodes:
        result.extend(
            records(
                c,
                "SELECT m.*,p.order_id,p.barcode,p.status,p.body,p.boxes,p.weight_g FROM handling_unit_members m JOIN parcels p ON p.id=m.parcel_id WHERE m.unit_id=? AND m.active=1",
                (node["id"],),
            )
        )
    return result


def full_scope(s, c, u, nodes):
    for row in nodes:
        unit(s, c, u, row["id"])
    for member in members(c, nodes):
        s.get(c, "documents", member["order_id"], u)


from app.modules.containers.capacity import touch


def parcel_locations(c, parcel):
    body = json.loads(parcel["body"]) if isinstance(parcel["body"], str) else parcel["body"]
    locations = {x["location_id"] for x in body.get("contents", []) if x.get("location_id")}
    if not locations:
        locations = {
            x["location_id"]
            for x in records(
                c,
                "SELECT s.location_id FROM reservations r JOIN stock s ON s.id=r.stock_id WHERE r.order_id=?",
                (parcel["order_id"],),
            )
        }
    return locations


def busy_locations(c, owner, warehouse):
    """Sealed units are separate physical custody, never a second stock balance."""
    result = {}
    for parcel in records(
        c,
        "SELECT p.body,p.order_id,h.location_id FROM handling_unit_members m JOIN handling_units h ON h.id=m.unit_id JOIN parcels p ON p.id=m.parcel_id JOIN documents d ON d.id=p.order_id WHERE m.active=1 AND p.status IN('printed','verified')AND d.owner_id=? AND d.warehouse_id=?",
        (owner, warehouse),
    ):
        for ident in parcel_locations(c, parcel) | {parcel["location_id"]}:
            result[ident] = "закрытые коробки в грузовой единице"
    return result


def unlocked_units(c, nodes):
    from app.modules.inventory.inventory import unlocked

    for node in nodes:
        unlocked(c, node["owner_id"], node["location_id"])
    for parcel in members(c, nodes):
        if parcel["status"] in ("printed", "verified"):
            doc = one(c, "SELECT owner_id FROM documents WHERE id=?", (parcel["order_id"],))
            for ident in parcel_locations(c, parcel):
                unlocked(c, doc["owner_id"], ident)


def barcode_unused(c, code, exclude=None):
    for table, column in [
        ("handling_units", "barcode"),
        ("shipping_pallets", "barcode"),
        ("parcels", "barcode"),
    ]:
        row = one(c, "SELECT id FROM " + table + " WHERE " + column + "=?", (code,))
        need(
            not row or table == "handling_units" and row["id"] == exclude,
            "Этот код используется другой грузовой единицей",
            409,
            "CONTAINER_BARCODE_CONFLICT",
        )
    from app.modules.picking.cluster import equipment_code

    need(
        not equipment_code(c, code),
        "Код занят оборудованием склада",
        409,
        "CONTAINER_BARCODE_CONFLICT",
    )
    for p in records(c, "SELECT sku,barcodes FROM products"):
        need(
            p["sku"] != code and all(x["code"] != code for x in json.loads(p["barcodes"])),
            "Код занят товаром",
            409,
            "CONTAINER_BARCODE_CONFLICT",
        )


def command(s, c, u, a, d):
    from app.modules.inventory.unit_inventory import guard

    guard(s, c, u, a, d)
    if a in ("container.capacity.save", "container.parcel.measure"):
        from app.modules.containers.capacity import command as capacity_command

        return capacity_command(s, c, u, a, d)
    why = str(d.get("reason", "")).strip()
    need(3 <= len(why) <= 2000, "Укажите основание")
    need(
        d.get("physical_confirmed") is True,
        "Подтвердите физическую проверку",
        409,
        "CONTAINER_PHYSICAL_REQUIRED",
    )
    if a == "container.register":
        owner = d.get("owner_id") or None
        need(
            owner or not u["owners"],
            "Общую тару регистрирует сотрудник с областью всех клиентов",
            403,
        )
        loc = s.get(c, "locations", d.get("location_id"), u)
        need(
            loc["kind"] != "virtual" and not loc["blocked"],
            "Выберите доступный физический адрес",
        )
        s.scope(u, owner, loc["warehouse_id"])
        kind = d.get("kind")
        need(kind in KINDS, "Выберите вид тары")
        code = str(d.get("barcode", "")).strip()
        name = str(d.get("name", "")).strip()
        need(3 <= len(code) <= 100 and 2 <= len(name) <= 150, "Укажите код и название")
        barcode_unused(c, code)
        ident = uid("hu_")
        c.execute(
            "INSERT INTO handling_units(id,owner_id,warehouse_id,location_id,barcode,name,kind,status,created,updated)VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                owner,
                loc["warehouse_id"],
                loc["id"],
                code,
                name,
                kind,
                "available",
                now(),
                now(),
            ),
        )
        s.event(
            c,
            u,
            a,
            ident,
            owner or "",
            loc["warehouse_id"],
            {"reason": why, "physical_confirmed": True},
        )
        if "capacity" in d:
            from app.modules.containers.capacity import command as capacity_command

            capacity_command(s, c, u, "container.capacity.save", {**d, "id": ident, "version": 1})
        return {"id": ident}
    row = unit(s, c, u, d.get("id"), d.get("version", -1))
    need(
        str(d.get("barcode", "")).strip() == row["barcode"],
        "Сканируйте код выбранной тары",
        409,
        "CONTAINER_WRONG_BARCODE",
    )
    nodes = subtree(c, row["id"])
    full_scope(s, c, u, nodes)
    unlocked_units(c, nodes)
    before = {key: row[key] for key in ("status", "location_id", "parent_id")}
    need(row["status"] != "retired", "Тара выведена из эксплуатации", 409)
    if a == "container.attach":
        need(
            row["status"] in ("available", "in_use"),
            "Тара недоступна для заполнения",
            409,
        )
        parcel = one(c, "SELECT * FROM parcels WHERE barcode=?", (d.get("parcel_barcode"),))
        need(
            parcel and parcel["status"] in ("printed", "verified"),
            "Место не готово к помещению в тару",
            409,
        )
        doc = s.get(c, "documents", parcel["order_id"], u)
        need(
            doc["warehouse_id"] == row["warehouse_id"]
            and (not row["owner_id"] or row["owner_id"] == doc["owner_id"]),
            "Чужой склад или клиент тары",
            403,
        )
        need(
            not one(
                c,
                "SELECT id FROM handling_unit_members WHERE parcel_id=? AND active=1",
                (parcel["id"],),
            ),
            "Место уже находится в таре",
            409,
            "CONTAINER_PARCEL_IN_USE",
        )
        need(
            not one(
                c,
                "SELECT id FROM shipping_members WHERE parcel_id=? AND active=1",
                (parcel["id"],),
            ),
            "Место находится на отгрузочной паллете",
            409,
            "PARCEL_ON_PALLET",
        )
        need(
            not one(
                c,
                "SELECT a.order_id FROM shipping_trip_orders a JOIN shipping_trips t ON t.id=a.trip_id WHERE a.order_id=? AND a.active=1 AND t.status='loading'",
                (doc["id"],),
            ),
            "Заказ уже включён в погрузку рейса",
            409,
            "ORDER_ON_TRIP",
        )
        need(
            not one(
                c,
                "SELECT h.id FROM carrier_handover_items i JOIN carrier_handovers h ON h.id=i.handover_id WHERE i.parcel_id=? AND h.status='open'",
                (parcel["id"],),
            ),
            "Место ожидает передачи перевозчику",
            409,
            "PARCEL_ON_HANDOVER",
        )
        need(
            parcel_locations(c, parcel) == {row["location_id"]},
            "Помещайте коробку в тару на адресе упаковки; перемещение состава выполняется целой грузовой единицей",
            409,
            "CONTAINER_PACKING_LOCATION",
        )
        from app.modules.inventory.inventory import unlocked

        unlocked(c, doc["owner_id"], row["location_id"])
        ident = uid("hum_")
        c.execute(
            "INSERT INTO handling_unit_members(id,unit_id,parcel_id,created_by,created)VALUES(?,?,?,?,?)",
            (ident, row["id"], parcel["id"], u["id"], now()),
        )
        c.execute("UPDATE handling_units SET status='in_use'WHERE id=?", (row["id"],))
    elif a == "container.detach":
        member = one(
            c,
            "SELECT m.id,p.status,p.order_id,p.body FROM handling_unit_members m JOIN parcels p ON p.id=m.parcel_id WHERE m.unit_id=? AND p.barcode=? AND m.active=1",
            (row["id"], d.get("parcel_barcode")),
        )
        need(member, "В этой таре нет считанного места", 404)
        s.get(c, "documents", member["order_id"], u)
        need(
            row["status"] in ("available", "in_use") and member["status"] != "shipped",
            "Отгруженное место снимается только при подтверждённом пустом возврате тары",
            409,
        )
        need(
            parcel_locations(c, member) == {row["location_id"]},
            "Для снятия коробки верните тару на адрес упаковки, затем выполните сканы",
            409,
            "CONTAINER_PACKING_LOCATION",
        )
        c.execute(
            "UPDATE handling_unit_members SET active=0,ended_at=?,ended_by=?,reason=? WHERE id=?",
            (now(), u["id"], why, member["id"]),
        )
    elif a == "container.nest":
        need(
            not row["parent_id"] and all(x["status"] in ("available", "in_use") for x in nodes),
            "Сначала снимите тару с родителя или завершите её текущий этап",
            409,
        )
        parent = unit(s, c, u, d.get("parent_id"), d.get("parent_version", -1))
        need(
            d.get("parent_barcode") == parent["barcode"],
            "Сканируйте код родительской тары",
            409,
        )
        need(
            parent["id"] not in {x["id"] for x in nodes},
            "Нельзя создать цикл вложенности",
            409,
        )
        need(
            parent["warehouse_id"] == row["warehouse_id"]
            and parent["location_id"] == row["location_id"],
            "Для вложения тара должна физически находиться на одном адресе",
            409,
        )
        need(
            parent["status"] in ("available", "in_use")
            and (not parent["owner_id"] or all(x["owner_id"] == parent["owner_id"] for x in nodes)),
            "Родительская тара недоступна этому составу",
            403,
        )
        full_scope(s, c, u, subtree(c, parent["id"]))
        unlocked_units(c, subtree(c, parent["id"]))
        need(
            len(subtree(c, parent["id"])) + len(nodes) <= 500,
            "В иерархии не более 500 единиц",
        )
        c.execute(
            "UPDATE handling_units SET parent_id=? WHERE id=?",
            (parent["id"], row["id"]),
        )
        c.execute("UPDATE handling_units SET status='in_use'WHERE id=?", (parent["id"],))
        touch(c, parent["id"])
    elif a == "container.unnest":
        need(
            row["parent_id"] and row["status"] in ("available", "in_use"),
            "Тара не вложена или недоступна",
            409,
        )
        parent = unit(s, c, u, row["parent_id"])
        need(
            parent["status"] in ("available", "in_use"),
            "Родительская тара недоступна",
            409,
        )
        need(
            d.get("parent_barcode") == parent["barcode"],
            "Сканируйте родительскую тару",
            409,
        )
        c.execute("UPDATE handling_units SET parent_id=NULL WHERE id=?", (row["id"],))
        touch(c, parent["id"])
    elif a == "container.move":
        need(
            not row["parent_id"] and all(x["status"] in ("available", "in_use") for x in nodes),
            "Перемещается доступная корневая грузовая единица",
            409,
        )
        loc = s.get(c, "locations", d.get("location_id"), u)
        need(
            loc["warehouse_id"] == row["warehouse_id"]
            and not loc["blocked"]
            and loc["kind"] != "virtual"
            and d.get("location_barcode") == loc["code"],
            "Сканируйте допустимый физический адрес назначения",
            409,
        )
        from app.modules.inventory.inventory import unlocked

        unlocked(c, row["owner_id"], loc["id"])
        for node in nodes:
            c.execute(
                "UPDATE handling_units SET location_id=?,version=version+1,updated=? WHERE id=?",
                (loc["id"], now(), node["id"]),
            )
    elif a == "container.issue":
        need(
            not row["parent_id"] and all(x["status"] in ("available", "in_use") for x in nodes),
            "Передаётся корневая доступная тара",
            409,
        )
        parcels = members(c, nodes)
        need(
            parcels and all(x["status"] == "shipped" for x in parcels),
            "Сначала подтвердите фактическую отгрузку всех мест тары",
            409,
            "CONTAINER_UNSHIPPED_GOODS",
        )
        custodian = str(d.get("custodian", "")).strip()
        need(3 <= len(custodian) <= 300, "Укажите получателя тары")
        for node in nodes:
            c.execute(
                "UPDATE handling_units SET status='issued',custodian=?,version=version+1,updated=? WHERE id=?",
                (custodian, now(), node["id"]),
            )
    elif a == "container.return_empty":
        need(
            not row["parent_id"]
            and row["status"] == "issued"
            and all(x["status"] == "issued" for x in nodes),
            "Возврат оформляется для выданной корневой тары",
            409,
        )
        need(
            d.get("empty_checked") is True,
            "Проверьте отсутствие товаров во всей возвращаемой таре",
            409,
            "CONTAINER_EMPTY_REQUIRED",
        )
        loc = s.get(c, "locations", d.get("location_id"), u)
        need(
            loc["warehouse_id"] == row["warehouse_id"]
            and loc["kind"] != "virtual"
            and not loc["blocked"]
            and d.get("location_barcode") == loc["code"],
            "Сканируйте адрес возвращаемой пустой тары",
            409,
        )
        for node in nodes:
            c.execute(
                "UPDATE handling_unit_members SET active=0,ended_at=?,ended_by=?,reason=? WHERE unit_id=? AND active=1",
                (now(), u["id"], why, node["id"]),
            )
            c.execute(
                "UPDATE handling_units SET status='available',custodian='',location_id=?,version=version+1,updated=? WHERE id=?",
                (loc["id"], now(), node["id"]),
            )
    elif a in (
        "container.empty.confirm",
        "container.maintenance",
        "container.activate",
        "container.retire",
    ):
        need(
            not members(c, nodes)
            and all(x["status"] in ("available", "in_use", "maintenance") for x in nodes),
            "Сначала снимите физические места; выданная тара требует возврата",
            409,
        )
        need(not row["parent_id"], "Сначала снимите тару с родителя", 409)
        need(
            a == "container.empty.confirm" or len(nodes) == 1,
            "Сначала разберите вложенную тару",
            409,
        )
        status = {
            "container.empty.confirm": "available",
            "container.maintenance": "maintenance",
            "container.activate": "available",
            "container.retire": "retired",
        }[a]
        c.execute("UPDATE handling_units SET status=? WHERE id=?", (status, row["id"]))
    else:
        need(False, "Неизвестная операция с тарой")
    touch(c, row["id"])
    if a in ("container.attach", "container.nest", "container.issue"):
        from app.modules.containers.capacity import validate

        validate(s, c, u, row["id"])
    after = unit(s, c, u, row["id"])
    event = s.event(
        c,
        u,
        a,
        row["id"],
        row["owner_id"] or "",
        row["warehouse_id"],
        {
            "reason": why,
            "physical_confirmed": True,
            "before": before,
            "after": {key: after[key] for key in ("status", "location_id", "parent_id")},
            "stock_changed": False,
        },
    )
    snapshot = {
        "schema": "handling-unit-act-v1",
        "action": a,
        "unit_id": row["id"],
        "barcode": row["barcode"],
        "before": before,
        "after": {key: after[key] for key in ("status", "location_id", "parent_id", "custodian")},
        "reason": why,
        "actor": u["id"],
        "at": now(),
        "stock_changed": False,
    }
    c.execute(
        "INSERT INTO handling_unit_acts VALUES(?,?,?,?,?)",
        (uid("huact_"), row["id"], event, dumps(snapshot), now()),
    )
    return {"id": row["id"], "version": after["version"], "status": after["status"]}


def page(s, user, ident=None):
    with s.db.connect() as c:
        u = fresh(s, c, user)
        need(
            s.permitted(u, "container.read")
            or s.permitted(u, "container.handle")
            or s.permitted(u, "container.manage"),
            "Нет доступа к грузовым единицам",
            403,
        )
        items = []
        from app.modules.workforce.staff import location_allowed

        for row in records(
            c,
            "SELECT h.*,l.code AS location_code,l.zone FROM handling_units h JOIN locations l ON l.id=h.location_id ORDER BY h.name,h.id",
        ):
            if (
                (not row["owner_id"] and u["owners"])
                or not s.visible(u, row)
                or not location_allowed(u, row)
            ):
                continue
            if row["parent_id"] and one(
                c,
                "SELECT inventory_id FROM unit_inventory_locks WHERE unit_id=?",
                (row["id"],),
            ):
                continue
            items.append(row)
        if not ident:
            return {
                "items": items,
                "kinds": KINDS,
                "can_manage": s.permitted(u, "container.manage"),
                "can_handle": s.permitted(u, "container.handle"),
            }
        need(
            not (s.permitted(u, "inventory.count") and not s.permitted(u, "inventory.approve")),
            "Плановый состав тары скрыт для слепого счётчика",
            403,
            "BLIND_UNIT_COUNT",
        )
        from app.modules.inventory.unit_inventory import disclose_unit

        disclose_unit(s, c, u, ident)
        row = unit(s, c, u, ident)
        nodes = subtree(c, row["id"])
        full_scope(s, c, u, nodes)
        parcels = []
        for member in members(c, nodes):
            doc = s.get(c, "documents", member["order_id"], u)
            member["body"] = json.loads(member["body"])
            member["order_number"] = doc["number"]
            member["owner_id"] = doc["owner_id"]
            parcels.append(member)
        from app.modules.containers.capacity import inspect

        return {
            "capacity": inspect(s, c, u, ident),
            "unit": row,
            "nodes": nodes,
            "parcels": parcels,
            "acts": [
                dict(x, snapshot=json.loads(x["snapshot"]))
                for x in records(
                    c,
                    "SELECT * FROM handling_unit_acts WHERE unit_id=? ORDER BY created DESC LIMIT 100",
                    (ident,),
                )
            ],
            "can_manage": s.permitted(u, "container.manage"),
            "can_handle": s.permitted(u, "container.handle"),
        }


def label(s, user, ident):
    from html import escape

    data = page(s, user, ident)["unit"]
    e = lambda x: escape(str(x))
    return (
        '<!doctype html><html lang="ru"><meta charset="utf-8"><title>'
        + e(data["name"])
        + '</title><link rel="stylesheet" href="/help/act.css"><main><h1>'
        + e(data["name"])
        + "</h1><p>"
        + e(KINDS[data["kind"]])
        + '</p><svg id="job-barcode" data-barcode="'
        + e(data["barcode"])
        + '"></svg><p>'
        + e(data["barcode"])
        + '</p><small>Многооборотная грузовая единица склада</small></main><script src="/vendor/JsBarcode.all.min.js"></script><script src="/help/instruction-print.js"></script></html>'
    )
