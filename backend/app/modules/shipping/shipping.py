"""Outbound transport units and scan-confirmed loading.

Pallet membership never creates a second stock balance. Stock is deducted only
by the existing shipment transaction after the complete trip is checked.
"""

import hashlib, json, secrets
from html import escape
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


def body(row):
    if isinstance(row.get("body"), str):
        row["body"] = json.loads(row["body"])
    return row


def trip_access(s, u, row):
    s.scope(u, warehouse=row["warehouse_id"])
    owners = body(row)["body"]["owner_ids"]
    need(
        not u["owners"] or set(owners) <= set(u["owners"]),
        "Рейс содержит клиентов вне вашей области доступа",
        403,
        "FORBIDDEN_CONTEXT",
    )
    return row


def trip(s, c, u, ident, version=None, mutable=False):
    row = one(c, "SELECT * FROM shipping_trips WHERE id=?", (ident,))
    need(row, "Рейс не найден", 404)
    trip_access(s, u, row)
    if version is not None:
        need(
            row["version"] == int(version),
            "Рейс изменился: обновите данные",
            409,
            "VERSION_CONFLICT",
        )
    if mutable:
        need(
            row["status"] == "loading",
            "Рейс уже завершён или отменён",
            409,
            "TRIP_CLOSED",
        )
    return row


def pallet(s, c, u, d, mutable=True):
    row = one(c, "SELECT * FROM shipping_pallets WHERE id=?", (d.get("id"),))
    need(row, "Паллета не найдена", 404)
    t = trip(s, c, u, row["trip_id"], mutable=mutable)
    body(row)
    need(
        row["version"] == int(d.get("version", -1)),
        "Паллета изменилась: обновите данные",
        409,
        "VERSION_CONFLICT",
    )
    need(
        d.get("pallet_barcode") == row["barcode"],
        "Сканируйте ярлык выбранной паллеты",
        409,
        "WRONG_PALLET_BARCODE",
    )
    return row, t


def members(c, ident):
    return records(
        c,
        "SELECT m.*,p.barcode,p.weight_g,p.status AS parcel_status,p.boxes,p.body AS parcel_body,d.number AS order_number,d.status AS order_status FROM shipping_members m JOIN parcels p ON p.id=m.parcel_id JOIN documents d ON d.id=m.order_id WHERE m.pallet_id=? AND m.active=1 ORDER BY p.barcode",
        (ident,),
    )


def snapshot(c, p, t):
    rows = members(c, p["id"])
    places = []
    for r in rows:
        composition = json.loads(r["parcel_body"])
        if "contents" not in composition:
            from app.modules.integration.exchange import actual_stock

            composition["contents"] = [
                actual_stock(c, stock, stock["reserved_qty"])
                for stock in records(
                    c,
                    "SELECT s.*,r.quantity AS reserved_qty FROM reservations r JOIN stock s ON s.id=r.stock_id WHERE r.order_id=? ORDER BY s.id",
                    (r["order_id"],),
                )
            ]
        places.append(
            {
                "parcel_id": r["parcel_id"],
                "barcode": r["barcode"],
                "order_id": r["order_id"],
                "order_number": r["order_number"],
                "owner_id": r["owner_id"],
                "weight_g": r["weight_g"],
                "composition": composition,
            }
        )
    return {
        "schema_version": 1,
        "pallet_id": p["id"],
        "barcode": p["barcode"],
        "trip_id": t["id"],
        "trip_number": t["number"],
        "warehouse_id": p["warehouse_id"],
        "location_id": p["location_id"],
        "composition_version": p["body"]["composition_version"],
        "tare_weight_g": p["body"]["tare_weight_g"],
        "places": places,
    }


def digest(value):
    return hashlib.sha256(dumps(value).encode()).hexdigest()


def update_pallet(c, p, status=None):
    c.execute(
        "UPDATE shipping_pallets SET body=?,status=?,updated=?,version=version+1 WHERE id=?",
        (dumps(p["body"]), status or p["status"], now(), p["id"]),
    )


def touch_trip(c, t):
    c.execute(
        "UPDATE shipping_trips SET updated=?,version=version+1 WHERE id=?",
        (now(), t["id"]),
    )


def reason(d):
    value = str(d.get("reason", "")).strip()
    need(3 <= len(value) <= 1000, "Укажите основание от 3 до 1000 символов")
    return value


def order_guard(c, ident):
    linked = one(
        c,
        "SELECT a.trip_id FROM shipping_trip_orders a JOIN shipping_trips t ON t.id=a.trip_id WHERE a.order_id=? AND a.active=1 AND t.status='loading'",
        (ident,),
    )
    need(
        not linked,
        "Сначала извлеките места из паллет и снимите заказ с рейса",
        409,
        "ORDER_ON_TRIP",
    )


def guard_command(s, c, u, a, d):
    if a in ("order.cancel", "order.repack", "order.lines.replace"):
        doc = s.get(c, "documents", d.get("id"), u)
        order_guard(c, doc["id"])
    elif a == "order.change.approve":
        change = one(c, "SELECT order_id FROM order_changes WHERE id=?", (d.get("id"),))
        if change:
            doc = s.get(c, "documents", change["order_id"], u)
            order_guard(c, doc["id"])


def command(s, c, u, a, d):
    if a == "trip.create":
        wh = d.get("warehouse_id")
        s.scope(u, warehouse=wh)
        need(one(c, "SELECT id FROM warehouses WHERE id=?", (wh,)), "Выберите склад")
        owners = d.get("owner_ids", [])
        need(
            isinstance(owners, list)
            and 0 < len(owners) <= 500
            and all(isinstance(x, str) for x in owners),
            "Укажите от 1 до 500 клиентов",
        )
        owners = sorted(set(owners))
        for owner in owners:
            s.scope(u, owner)
            need(one(c, "SELECT id FROM owners WHERE id=?", (owner,)), "Клиент не найден")
        value = {
            "owner_ids": owners,
            "loading_code": "RYS-" + secrets.token_hex(10).upper(),
            "allow_mixed_owners": d.get("allow_mixed_owners") is True,
        }
        for key, label in [
            ("carrier", "перевозчика"),
            ("route", "направление"),
            ("vehicle", "машину"),
            ("dock", "ворота"),
        ]:
            value[key] = str(d.get(key, "")).strip()
            need(1 <= len(value[key]) <= 200, "Укажите " + label + " (до 200 символов)")
        for key in ("driver", "window_start", "window_end", "notes"):
            value[key] = str(d.get(key, "")).strip()
            need(len(value[key]) <= 1000, "Слишком длинное поле " + key)
        if value["window_start"] or value["window_end"]:
            from datetime import datetime

            try:
                start = datetime.fromisoformat(value["window_start"])
                end = datetime.fromisoformat(value["window_end"])
                need(
                    start.tzinfo and end.tzinfo and end > start,
                    "Окно загрузки задаётся с часовым поясом; конец должен быть позже начала",
                )
            except ValueError:
                need(False, "Проверьте даты окна загрузки")
        ident = uid("trip_")
        number = s.number(c, "РС")
        c.execute(
            "INSERT INTO shipping_trips(id,number,warehouse_id,status,body,created_by,created,updated)VALUES(?,?,?,?,?,?,?,?)",
            (ident, number, wh, "loading", dumps(value), u["id"], now(), now()),
        )
        for owner in owners:
            c.execute("INSERT INTO shipping_trip_clients VALUES(?,?)", (ident, owner))
        s.event(
            c,
            u,
            a,
            ident,
            "",
            wh,
            {
                "number": number,
                "owners": owners,
                "carrier": value["carrier"],
                "route": value["route"],
            },
        )
        return {"id": ident, "number": number}
    if a in ("trip.assign", "trip.unassign", "trip.cancel", "trip.dispatch"):
        t = trip(s, c, u, d.get("id"), d.get("version", -1), True)
        if a == "trip.assign":
            doc = s.get(c, "documents", d.get("order_id"), u)
            need(
                not json.loads(doc["body"]).get("handover_control"),
                "Этот заказ передаётся по месту через протокол перевозчика",
                409,
                "CARRIER_PROTOCOL_REQUIRED",
            )
            need(
                doc["kind"] == "order"
                and doc["warehouse_id"] == t["warehouse_id"]
                and doc["owner_id"] in t["body"]["owner_ids"],
                "Заказ не подходит рейсу",
            )
            need(
                doc["status"] == "packed",
                "Заказ должен быть полностью упакован и получить FBO-данные",
                409,
                "ORDER_NOT_READY",
            )
            places = records(
                c,
                "SELECT * FROM parcels WHERE order_id=? AND status<>'invalid'",
                (doc["id"],),
            )
            need(
                places and all(p["status"] == "verified" and p["boxes"] == 1 for p in places),
                "Проверьте каждый отдельный короб. Агрегированный ярлык на несколько мест требует переоформления.",
                409,
                "PLACES_NOT_READY",
            )
            need(
                not one(
                    c,
                    "SELECT id FROM shipping_trip_orders WHERE order_id=? AND active=1",
                    (doc["id"],),
                ),
                "Заказ уже назначен в рейс",
                409,
                "ORDER_ON_TRIP",
            )
            c.execute(
                "INSERT INTO shipping_trip_orders(id,trip_id,order_id,active,created)VALUES(?,?,?,?,?)",
                (uid("to_"), t["id"], doc["id"], 1, now()),
            )
            touch_trip(c, t)
            s.event(
                c,
                u,
                a,
                t["id"],
                doc["owner_id"],
                t["warehouse_id"],
                {"order_id": doc["id"]},
            )
            return {"id": t["id"], "order_id": doc["id"]}
        if a == "trip.unassign":
            doc = s.get(c, "documents", d.get("order_id"), u)
            link = one(
                c,
                "SELECT * FROM shipping_trip_orders WHERE trip_id=? AND order_id=? AND active=1",
                (t["id"], doc["id"]),
            )
            need(link, "Заказ не назначен этому рейсу", 404)
            need(
                not one(
                    c,
                    "SELECT id FROM shipping_members WHERE order_id=? AND active=1",
                    (doc["id"],),
                ),
                "Сначала физически извлеките все места из паллет",
                409,
                "ORDER_ON_PALLET",
            )
            why = reason(d)
            c.execute(
                "UPDATE shipping_trip_orders SET active=0,removed_at=?,removed_by=?,reason=? WHERE id=?",
                (now(), u["id"], why, link["id"]),
            )
            touch_trip(c, t)
            s.event(
                c,
                u,
                a,
                t["id"],
                doc["owner_id"],
                t["warehouse_id"],
                {"order_id": doc["id"], "reason": why},
            )
            return {"id": t["id"]}
        if a == "trip.cancel":
            why = reason(d)
            need(
                not one(
                    c,
                    "SELECT id FROM shipping_trip_orders WHERE trip_id=? AND active=1",
                    (t["id"],),
                ),
                "Сначала снимите все заказы с рейса",
                409,
            )
            need(
                not one(
                    c,
                    "SELECT id FROM shipping_pallets WHERE trip_id=? AND status<>'canceled'",
                    (t["id"],),
                ),
                "Сначала отмените пустые паллеты",
                409,
            )
            c.execute(
                "UPDATE shipping_trips SET status='canceled',updated=?,version=version+1 WHERE id=?",
                (now(), t["id"]),
            )
            s.event(c, u, a, t["id"], "", t["warehouse_id"], {"reason": why})
            return {"id": t["id"], "status": "canceled"}
        return dispatch(s, c, u, t, d)
    if a == "pallet.create":
        t = trip(s, c, u, d.get("trip_id"), d.get("trip_version", -1), True)
        loc = s.get(c, "locations", d.get("location_id"), u)
        need(
            loc["warehouse_id"] == t["warehouse_id"]
            and not loc["blocked"]
            and loc["kind"] != "virtual",
            "Выберите доступный физический адрес этого склада",
        )
        need(
            d.get("location_barcode") == loc["code"],
            "Сканируйте адрес сборки паллеты",
            409,
            "WRONG_BARCODE",
        )
        capacity = int(d.get("max_places", 200))
        need(1 <= capacity <= 10000, "Вместимость от 1 до 10 000 мест")
        max_weight = dec(d.get("max_weight_g", "1000000"))
        tare = dec(d.get("tare_weight_g", "0"))
        need(
            max_weight > 0 and 0 <= tare < max_weight,
            "Проверьте грузоподъёмность и массу тары",
        )
        value = {
            "max_places": capacity,
            "max_weight_g": qty(max_weight),
            "tare_weight_g": qty(tare),
            "close_scans": [],
            "composition_version": 1,
        }
        ident = uid("plt_")
        code = "PLT-" + secrets.token_hex(10).upper()
        c.execute(
            "INSERT INTO shipping_pallets(id,barcode,trip_id,warehouse_id,location_id,status,body,created_by,created,updated)VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                code,
                t["id"],
                t["warehouse_id"],
                loc["id"],
                "open",
                dumps(value),
                u["id"],
                now(),
                now(),
            ),
        )
        touch_trip(c, t)
        s.event(
            c,
            u,
            a,
            ident,
            "",
            t["warehouse_id"],
            {
                "trip_id": t["id"],
                "location_id": loc["id"],
                "location_barcode": loc["code"],
            },
        )
        return {"id": ident, "barcode": code}
    p, t = pallet(s, c, u, d)
    rows = members(c, p["id"])
    value = p["body"]
    details = {"trip_id": t["id"], "pallet_barcode": p["barcode"]}
    if a == "pallet.add":
        need(
            p["status"] == "open",
            "Сначала вскройте закрытую паллету",
            409,
            "PALLET_CLOSED",
        )
        parcel = one(
            c,
            "SELECT * FROM parcels WHERE barcode=?",
            (str(d.get("barcode", "")).strip(),),
        )
        need(parcel, "Место не найдено", 404)
        doc = s.get(c, "documents", parcel["order_id"], u)
        need(
            doc["status"] == "packed" and parcel["status"] == "verified" and parcel["boxes"] == 1,
            "Место ещё не готово или ярлык устарел",
            409,
            "PLACE_NOT_READY",
        )
        need(
            one(
                c,
                "SELECT id FROM shipping_trip_orders WHERE trip_id=? AND order_id=? AND active=1",
                (t["id"], doc["id"]),
            ),
            "Заказ этого места не включён в выбранный рейс",
            409,
            "WRONG_TRIP",
        )
        need(
            not one(
                c,
                "SELECT id FROM handling_unit_members WHERE parcel_id=? AND active=1",
                (parcel["id"],),
            ),
            "Сначала снимите короб с оборотной тары",
            409,
            "PARCEL_IN_CONTAINER",
        )
        need(
            not one(
                c,
                "SELECT id FROM shipping_members WHERE parcel_id=? AND active=1",
                (parcel["id"],),
            ),
            "Место уже находится на паллете",
            409,
            "PLACE_ALREADY_PALLETIZED",
        )
        need(
            t["body"]["allow_mixed_owners"]
            or not rows
            or all(r["owner_id"] == doc["owner_id"] for r in rows),
            "Смешивание клиентов на паллете отключено для рейса",
            409,
            "PALLET_OWNER_CONFLICT",
        )
        need(
            len(rows) < value["max_places"],
            "Достигнута вместимость паллеты",
            409,
            "PALLET_CAPACITY",
        )
        need(
            dec(value["tare_weight_g"])
            + sum((dec(r["weight_g"]) for r in rows), dec(0))
            + dec(parcel["weight_g"])
            <= dec(value["max_weight_g"]),
            "Превышена грузоподъёмность паллеты",
            409,
            "PALLET_CAPACITY",
        )
        c.execute(
            "INSERT INTO shipping_members(id,pallet_id,parcel_id,order_id,owner_id,active,added_by,added_at)VALUES(?,?,?,?,?,?,?,?)",
            (
                uid("pm_"),
                p["id"],
                parcel["id"],
                doc["id"],
                doc["owner_id"],
                1,
                u["id"],
                now(),
            ),
        )
        value["close_scans"] = []
        value["composition_version"] += 1
        details.update(parcel_id=parcel["id"], barcode=parcel["barcode"], order_id=doc["id"])
    elif a == "pallet.close_scan":
        need(p["status"] == "open", "Паллета уже закрыта", 409, "PALLET_CLOSED")
        code = str(d.get("barcode", "")).strip()
        need(
            any(r["barcode"] == code for r in rows),
            "Этот короб не входит в паллету",
            409,
            "WRONG_BARCODE",
        )
        need(
            code not in value["close_scans"],
            "Этот короб уже проверен",
            409,
            "DUPLICATE_SCAN",
        )
        value["close_scans"].append(code)
        details["barcode"] = code
    elif a == "pallet.close":
        need(
            p["status"] == "open" and rows,
            "Нельзя закрыть пустую или уже закрытую паллету",
            409,
        )
        need(
            set(value["close_scans"]) == {r["barcode"] for r in rows},
            "Перед закрытием пересканируйте все вложенные места",
            409,
            "PALLET_INCOMPLETE",
        )
        need(
            all(r["order_status"] == "packed" and r["parcel_status"] == "verified" for r in rows),
            "Состав изменился: проверьте готовность заказов",
            409,
            "PLACE_NOT_READY",
        )
        snap = snapshot(c, p, t)
        ident = uid("manifest_")
        hash_ = digest(snap)
        c.execute(
            "INSERT INTO shipping_manifests(id,pallet_id,composition_version,snapshot,sha256,status,created_by,created)VALUES(?,?,?,?,?,?,?,?)",
            (
                ident,
                p["id"],
                value["composition_version"],
                dumps(snap),
                hash_,
                "valid",
                u["id"],
                now(),
            ),
        )
        value["manifest_id"] = ident
        details.update(manifest_id=ident, sha256=hash_, places=len(rows))
        p["status"] = "closed"
    elif a == "pallet.reopen":
        need(
            p["status"] == "closed",
            "Разгрузите загруженную паллету перед вскрытием",
            409,
            "PALLET_NOT_CLOSED",
        )
        why = reason(d)
        c.execute(
            "UPDATE shipping_manifests SET status='invalid',invalidated_by=?,invalidated_at=?,reason=? WHERE pallet_id=? AND status='valid'",
            (u["id"], now(), why, p["id"]),
        )
        value["close_scans"] = []
        value.pop("manifest_id", None)
        value["composition_version"] += 1
        p["status"] = "open"
        details["reason"] = why
    elif a == "pallet.remove":
        need(
            p["status"] == "open",
            "Сначала разгрузите и вскройте паллету",
            409,
            "PALLET_CLOSED",
        )
        why = reason(d)
        item = next((r for r in rows if r["barcode"] == str(d.get("barcode", "")).strip()), None)
        need(item, "Место отсутствует в паллете", 409, "WRONG_BARCODE")
        c.execute(
            "UPDATE shipping_members SET active=0,removed_by=?,removed_at=?,reason=? WHERE id=?",
            (u["id"], now(), why, item["id"]),
        )
        value["close_scans"] = []
        value["composition_version"] += 1
        details.update(
            parcel_id=item["parcel_id"],
            order_id=item["order_id"],
            barcode=item["barcode"],
            reason=why,
        )
    elif a in ("pallet.load", "pallet.unload"):
        need(
            d.get("loading_code") == t["body"]["loading_code"],
            "Сканируйте код загрузки выбранной машины / рейса",
            409,
            "WRONG_TRIP_BARCODE",
        )
        if a == "pallet.load":
            need(
                p["status"] == "closed",
                "Загружать можно только закрытую паллету",
                409,
                "PALLET_NOT_CLOSED",
            )
            m = one(
                c,
                "SELECT * FROM shipping_manifests WHERE id=? AND status='valid'",
                (value.get("manifest_id"),),
            )
            need(
                m and m["sha256"] == digest(snapshot(c, p, t)),
                "Опись устарела: сформируйте её повторно",
                409,
                "MANIFEST_CHANGED",
            )
            need(
                all(
                    r["order_status"] == "packed" and r["parcel_status"] == "verified" for r in rows
                ),
                "Заказы не готовы к погрузке",
                409,
            )
            value["loading"] = {
                "user_id": u["id"],
                "at": now(),
                "loading_code": d["loading_code"],
                "vehicle": t["body"]["vehicle"],
                "manifest_id": m["id"],
                "sha256": m["sha256"],
            }
            p["status"] = "loaded"
            details["manifest_id"] = m["id"]
        else:
            need(p["status"] == "loaded", "Паллета не загружена", 409)
            details["reason"] = reason(d)
            details["previous_loading"] = value.pop("loading", None)
            p["status"] = "closed"
    elif a == "pallet.cancel":
        need(
            p["status"] == "open" and not rows,
            "Отменять можно только пустую открытую паллету",
            409,
        )
        details["reason"] = reason(d)
        p["status"] = "canceled"
    else:
        need(False, "Неизвестная операция паллеты")
    update_pallet(c, p)
    touch_trip(c, t)
    s.event(c, u, a, p["id"], "", p["warehouse_id"], details)
    return {"id": p["id"], "status": p["status"], "version": p["version"] + 1}


def dispatch(s, c, u, t, d):
    need(
        d.get("loading_code") == t["body"]["loading_code"],
        "Сканируйте код загрузки рейса",
        409,
        "WRONG_TRIP_BARCODE",
    )
    why = reason(d)
    orders = records(
        c,
        "SELECT d.* FROM shipping_trip_orders a JOIN documents d ON d.id=a.order_id WHERE a.trip_id=? AND a.active=1 ORDER BY d.id",
        (t["id"],),
    )
    need(orders, "В рейсе нет заказов", 409)
    pallets = [
        body(r)
        for r in records(
            c,
            "SELECT * FROM shipping_pallets WHERE trip_id=? AND status<>'canceled' ORDER BY barcode",
            (t["id"],),
        )
    ]
    need(
        pallets and all(p["status"] == "loaded" for p in pallets),
        "Не все паллеты загружены в машину",
        409,
        "TRIP_INCOMPLETE",
    )
    manifests = []
    for p in pallets:
        m = one(
            c,
            "SELECT * FROM shipping_manifests WHERE id=? AND status='valid'",
            (p["body"].get("manifest_id"),),
        )
        need(
            m and m["sha256"] == digest(snapshot(c, p, t)),
            "Опись паллеты изменилась",
            409,
            "MANIFEST_CHANGED",
        )
        manifests.append(
            {
                "id": m["id"],
                "sha256": m["sha256"],
                "snapshot": json.loads(m["snapshot"]),
                "loading": p["body"].get("loading"),
            }
        )
    expected = {
        r["id"]
        for doc in orders
        for r in records(
            c,
            "SELECT id FROM parcels WHERE order_id=? AND status<>'invalid'",
            (doc["id"],),
        )
    }
    actual = {r["parcel_id"] for p in pallets for r in members(c, p["id"])}
    need(
        expected and actual == expected,
        "На паллетах должны находиться все места каждого заказа и только места этого рейса",
        409,
        "TRIP_INCOMPLETE",
    )
    need(
        all(doc["status"] == "packed" for doc in orders),
        "В рейсе есть неготовый заказ",
        409,
        "ORDER_NOT_READY",
    )
    snap = {
        "schema_version": 1,
        "trip_id": t["id"],
        "number": t["number"],
        "warehouse_id": t["warehouse_id"],
        "trip": t["body"],
        "orders": [
            {
                "id": doc["id"],
                "number": doc["number"],
                "owner_id": doc["owner_id"],
                "version": doc["version"],
            }
            for doc in orders
        ],
        "manifests": manifests,
        "dispatched_by": u["id"],
        "dispatched_at": now(),
        "reason": why,
    }
    ident = uid("dispatch_")
    hash_ = digest(snap)
    for doc in orders:
        s.ship(
            c,
            u,
            {"id": doc["id"], "trip": t["number"]},
            shipping_trip_id=t["id"],
            shipping_dispatch_id=ident,
        )
    c.execute(
        "INSERT INTO shipping_dispatches VALUES(?,?,?,?,?,?)",
        (ident, t["id"], dumps(snap), hash_, u["id"], now()),
    )
    c.execute(
        "UPDATE shipping_pallets SET status='dispatched',updated=?,version=version+1 WHERE trip_id=? AND status='loaded'",
        (now(), t["id"]),
    )
    c.execute(
        "UPDATE shipping_trips SET status='dispatched',updated=?,version=version+1 WHERE id=?",
        (now(), t["id"]),
    )
    s.event(
        c,
        u,
        "trip.dispatch",
        t["id"],
        "",
        t["warehouse_id"],
        {
            "dispatch_id": ident,
            "sha256": hash_,
            "orders": [doc["id"] for doc in orders],
            "places": len(actual),
            "reason": why,
        },
    )
    return {
        "id": t["id"],
        "status": "dispatched",
        "dispatch_id": ident,
        "sha256": hash_,
        "orders": len(orders),
        "places": len(actual),
    }


def browse(s, u, query):
    with s.db.connect() as c:
        u = s.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (u["id"],)))
        need(s.permitted(u, "shipment.read"), "Нет доступа к отгрузкам", 403)
        items = []
        limit = 100
        where = []
        params = []
        if query.get("warehouse_id"):
            s.scope(u, warehouse=query["warehouse_id"])
            where.append("t.warehouse_id=?")
            params.append(query["warehouse_id"])
        elif u["warehouses"]:
            where.append("t.warehouse_id IN(" + ",".join("?" for _ in u["warehouses"]) + ")")
            params.extend(u["warehouses"])
        if u["owners"]:
            where.append(
                "NOT EXISTS(SELECT 1 FROM shipping_trip_clients tc WHERE tc.trip_id=t.id AND tc.owner_id NOT IN("
                + ",".join("?" for _ in u["owners"])
                + "))"
            )
            params.extend(u["owners"])
        if query.get("owner_id"):
            s.scope(u, query["owner_id"])
            where.append(
                "EXISTS(SELECT 1 FROM shipping_trip_clients tc WHERE tc.trip_id=t.id AND tc.owner_id=?)"
            )
            params.append(query["owner_id"])
        if query.get("status"):
            need(
                query["status"] in ("loading", "dispatched", "canceled"),
                "Неверный статус",
            )
            where.append("status=?")
            params.append(query["status"])
        if query.get("search"):
            where.append("(lower(number) LIKE ? OR lower(body) LIKE ?)")
            params.extend(["%" + str(query["search"]).casefold() + "%"] * 2)
        for row in records(
            c,
            "SELECT t.* FROM shipping_trips t"
            + (" WHERE " + " AND ".join(where) if where else "")
            + " ORDER BY created DESC,id DESC LIMIT 101",
            params,
        ):
            body(row)
            row["orders"] = one(
                c,
                "SELECT count(*)AS n FROM shipping_trip_orders WHERE trip_id=? AND active=1",
                (row["id"],),
            )["n"]
            row["pallets"] = records(
                c,
                "SELECT status,count(*)AS n FROM shipping_pallets WHERE trip_id=? AND status<>'canceled' GROUP BY status",
                (row["id"],),
            )
            items.append(row)
            if len(items) > limit:
                break
        return {"items": items[:limit], "truncated": len(items) > limit, "limit": limit}


def detail(s, u, ident):
    with s.db.connect() as c:
        u = s.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (u["id"],)))
        need(s.permitted(u, "shipment.read"), "Нет доступа к отгрузкам", 403)
        t = trip(s, c, u, ident)
        orders = records(
            c,
            "SELECT d.id,d.number,d.owner_id,d.status,d.version FROM shipping_trip_orders a JOIN documents d ON d.id=a.order_id WHERE a.trip_id=? AND a.active=1 ORDER BY d.number",
            (ident,),
        )
        for order in orders:
            order["places"] = [
                {k: r[k] for k in ("id", "barcode", "weight_g", "status", "boxes")}
                for r in records(
                    c,
                    "SELECT * FROM parcels WHERE order_id=? AND status<>'invalid' ORDER BY barcode",
                    (order["id"],),
                )
            ]
        pallets = [
            body(p)
            for p in records(
                c,
                "SELECT * FROM shipping_pallets WHERE trip_id=? ORDER BY created,id",
                (ident,),
            )
        ]
        for p in pallets:
            p["members"] = [
                {k: v for k, v in r.items() if k != "parcel_body"} for r in members(c, p["id"])
            ]
            p["manifests"] = records(
                c,
                "SELECT id,composition_version,sha256,status,created,invalidated_at,reason FROM shipping_manifests WHERE pallet_id=? ORDER BY created DESC,id DESC",
                (p["id"],),
            )
        return {
            "trip": t,
            "orders": orders,
            "pallets": pallets,
            "dispatch": one(
                c,
                "SELECT id,sha256,created FROM shipping_dispatches WHERE trip_id=?",
                (ident,),
            ),
        }


def artifact(s, u, kind, ident):
    need(kind in ("manifest", "dispatch"), "Неизвестный документ", 404)
    with s.db.connect() as c:
        u = s.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (u["id"],)))
        need(s.permitted(u, "shipment.read"), "Нет доступа к отгрузкам", 403)
        row = one(
            c,
            "SELECT * FROM "
            + ("shipping_manifests" if kind == "manifest" else "shipping_dispatches")
            + " WHERE id=?",
            (ident,),
        )
        need(row, "Документ не найден", 404)
        if kind == "manifest":
            p = one(
                c,
                "SELECT trip_id FROM shipping_pallets WHERE id=?",
                (row["pallet_id"],),
            )
            trip(s, c, u, p["trip_id"])
        else:
            trip(s, c, u, row["trip_id"])
        row["snapshot"] = json.loads(row["snapshot"])
        return row


def order_location(s, u, ident):
    with s.db.connect() as c:
        u = s.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (u["id"],)))
        need(
            s.permitted(u, "order.read") and s.permitted(u, "shipment.read"),
            "Нет доступа к размещению отправления",
            403,
        )
        doc = s.get(c, "documents", ident, u)
        need(doc["kind"] == "order", "Это не заказ")
        links = records(
            c,
            "SELECT t.* FROM shipping_trip_orders a JOIN shipping_trips t ON t.id=a.trip_id WHERE a.order_id=? AND a.active=1 AND t.status<>'canceled' ORDER BY t.created DESC,t.id",
            (ident,),
        )
        trips = []
        for t in links:
            body(t)
            allowed = not u["owners"] or set(t["body"]["owner_ids"]) <= set(u["owners"])
            trips.append(
                {
                    **{k: t[k] for k in ("id", "number", "status", "warehouse_id")},
                    **{k: t["body"][k] for k in ("carrier", "route", "vehicle", "dock")},
                    "can_open": allowed,
                }
            )
        places = records(
            c,
            "SELECT m.parcel_id,p.barcode AS pallet_barcode,p.id AS pallet_id,p.status AS pallet_status,p.location_id,p.trip_id,l.code AS location_code,l.zone FROM shipping_members m JOIN shipping_pallets p ON p.id=m.pallet_id JOIN locations l ON l.id=p.location_id WHERE m.order_id=? AND m.active=1 ORDER BY p.barcode,m.parcel_id",
            (ident,),
        )
        return {"order_id": ident, "trips": trips, "places": places}


def render(record):
    snap = record["snapshot"]
    invalid = record.get("status") == "invalid"
    e = lambda x: escape(str(x or "—"))
    sections = []
    is_dispatch = "manifests" in snap
    pallets = [x["snapshot"] for x in snap["manifests"]] if is_dispatch else [snap]
    for p in pallets:
        rows = []
        for place in p["places"]:
            goods = []
            for line in place["composition"].get("contents", []):
                product = line.get("product_snapshot", {})
                profile = product.get("profile", {})
                facts = " · ".join(
                    k + ": " + e(line.get(key))
                    for key, k in [
                        ("lot", "Партия"),
                        ("expiry", "Годен до"),
                        ("serial", "Серия"),
                        ("mark_raw", "Маркировка"),
                        ("lpn", "LPN"),
                    ]
                    if line.get(key)
                )
                goods.append(
                    "<div><b>"
                    + e(product.get("sku") or line.get("product_id"))
                    + "</b> "
                    + e(product.get("name"))
                    + " — "
                    + e(line.get("quantity"))
                    + " "
                    + e(product.get("unit"))
                    + (
                        "<br>ТН ВЭД: " + e(profile["tnved_code"])
                        if profile.get("tnved_code")
                        else ""
                    )
                    + ("<br><small>" + facts + "</small>" if facts else "")
                    + "</div>"
                )
            rows.append(
                "<tr><td>"
                + e(place["barcode"])
                + "</td><td>"
                + e(place["order_number"])
                + "</td><td>"
                + e(place["weight_g"])
                + "</td><td>"
                + "".join(goods)
                + "</td></tr>"
            )
        sections.append(
            "<section><h2>Паллета "
            + e(p["barcode"])
            + "</h2><p>Версия состава "
            + e(p["composition_version"])
            + " · Мест: "
            + str(len(p["places"]))
            + " · Тара: "
            + e(p["tare_weight_g"])
            + " г</p><table><thead><tr><th>Короб</th><th>Заказ</th><th>Масса, г</th><th>Фактический состав</th></tr></thead><tbody>"
            + "".join(rows)
            + "</tbody></table></section>"
        )
    meta = snap.get("trip", {})
    header = "<p>Рейс " + e(snap.get("number") or snap.get("trip_number")) + "</p>"
    if is_dispatch:
        header += (
            "<p>"
            + e(meta.get("carrier"))
            + " · "
            + e(meta.get("vehicle"))
            + " · "
            + e(meta.get("route"))
            + " · "
            + e(meta.get("dock"))
            + "</p><p>Передача: "
            + e(snap.get("dispatched_at"))
            + " · "
            + e(snap.get("reason"))
            + "</p>"
        )
    return (
        '<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Опись / акт передачи</title><style>body{font:14px system-ui;max-width:1180px;margin:30px auto;padding:20px;color:#172842}h1{font-size:26px}h2{font-size:19px}table{border-collapse:collapse;width:100%;table-layout:fixed}td,th{border:1px solid #d8dfe8;padding:10px;text-align:left;vertical-align:top;overflow-wrap:anywhere}th{background:#eef3f9}td div+div{border-top:1px solid #e5e9ee;margin-top:8px;padding-top:8px}td:first-child{font-family:monospace}strong{color:#b42318}small{overflow-wrap:anywhere}section{margin:24px 0}th:nth-child(1){width:20%}th:nth-child(2){width:20%}th:nth-child(3){width:8%}@media print{body{margin:0;padding:0}tr{break-inside:avoid}thead{display:table-header-group}}</style><h1>'
        + (
            "Неактуальная опись"
            if invalid
            else "Акт фактической передачи"
            if is_dispatch
            else "Опись паллеты"
        )
        + "</h1>"
        + (
            "<strong>Состав изменён. Этот документ сохранён для истории и не разрешает погрузку.</strong>"
            if invalid
            else ""
        )
        + header
        + "<small>Документ: "
        + e(record["id"])
        + "<br>SHA-256: "
        + e(record["sha256"])
        + "</small>"
        + "".join(sections)
        + "</html>"
    )
