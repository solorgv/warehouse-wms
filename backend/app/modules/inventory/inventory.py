"""Scoped, blind inventory rounds and independently approved adjustments.

Expected quantities and other counters' results never enter document.body.
Draft scans are evidence, not stock movements. Locks are checked by stock and
parcel writers in the same transaction that changes the warehouse state.
"""

import hashlib, json
from datetime import datetime, timezone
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
from app.shared.validation import positive
from app.modules.identity.roles import ROLE_NAMES

ATTRS = ("product_id", "lot", "expiry", "serial", "mark_raw", "quality", "state", "lpn")


class InventoryPermit:
    __slots__ = ("id",)

    def __init__(self, ident):
        self.id = ident


def permit_id(value):
    return value.id if isinstance(value, InventoryPermit) else None


def hash_(value):
    return hashlib.sha256(dumps(value).encode()).hexdigest()


def key(location, attrs):
    return dumps([location] + [attrs.get(k, "") for k in ATTRS])


def identity(attrs):
    return tuple(attrs.get(k, "") for k in ATTRS)


def why(d):
    value = str(d.get("reason", "")).strip()
    need(3 <= len(value) <= 1000, "Укажите основание от 3 до 1000 символов")
    return value


def unlocked(c, owner, location, inventory_id=None):
    sql = "SELECT inventory_id FROM inventory_locks WHERE location_id=?"
    args = [location]
    if owner:
        sql += " AND owner_id=?"
        args.append(owner)
    rows = records(c, sql, args)
    need(
        all(r["inventory_id"] == permit_id(inventory_id) for r in rows),
        "Адрес заблокирован для инвентаризации: сначала завершите или отмените пересчёт",
        409,
        "INVENTORY_LOCKED",
    )


def in_profile(row, profile):
    return (
        (not profile.get("product_ids") or row["product_id"] in profile["product_ids"])
        and (not profile.get("lot_filter") or row["lot"] == profile["lot_filter"])
        and (not profile.get("serial_filter") or row["serial"] == profile["serial_filter"])
    )


def fingerprint(c, owner, location, profile=None):
    return [
        {k: r[k] for k in ("id", "version", "quantity", "location_id", *ATTRS)}
        for r in records(
            c,
            "SELECT * FROM stock WHERE owner_id=? AND location_id=? ORDER BY id",
            (owner, location),
        )
        if in_profile(r, profile or {})
    ]


def valid_snapshot(c, doc):
    for scope in records(c, "SELECT * FROM inventory_scopes WHERE inventory_id=?", (doc["id"],)):
        need(
            hash_(fingerprint(c, doc["owner_id"], scope["location_id"], doc["body"]))
            == scope["sha256"],
            "После снимка в области пересчёта были движения. Отмените задание и создайте новый снимок.",
            409,
            "INVENTORY_SNAPSHOT_CHANGED",
        )


def document(s, c, u, ident, version=None):
    doc = s.get(c, "documents", ident, u)
    need(doc["kind"] == "inventory", "Это не инвентаризация")
    doc["body"] = json.loads(doc["body"])
    need(
        doc["body"].get("inventory_v2"),
        "Используйте карточку старого пересчёта",
        409,
        "LEGACY_INVENTORY",
    )
    if version is not None:
        need(
            doc["version"] == int(version),
            "Инвентаризация изменилась: обновите данные",
            409,
            "VERSION_CONFLICT",
        )
    return doc


def current_round(c, doc):
    row = one(
        c,
        "SELECT * FROM inventory_rounds WHERE inventory_id=? AND number=?",
        (doc["id"], doc["body"]["round"]),
    )
    need(row, "Раунд не найден", 409)
    return row


def owned(s, c, u, doc):
    need(
        doc["status"] == "counting",
        "Раунд не открыт для ввода",
        409,
        "INVENTORY_ROUND_CLOSED",
    )
    r = current_round(c, doc)
    need(
        r["status"] == "counting" and r["operator_id"] == u["id"],
        "Сначала получите этот раунд на себя",
        409,
        "INVENTORY_CUSTODY",
    )
    return r


def new_round(c, doc, number, actor, reason):
    ident = uid("ir_")
    c.execute(
        "INSERT INTO inventory_rounds(id,inventory_id,number,status,created_by,created,reason)VALUES(?,?,?,?,?,?,?)",
        (ident, doc["id"], number, "counting", actor, now(), reason),
    )
    for scope in records(
        c, "SELECT location_id FROM inventory_scopes WHERE inventory_id=?", (doc["id"],)
    ):
        c.execute(
            "INSERT INTO inventory_round_locations(round_id,location_id,status)VALUES(?,?,?)",
            (ident, scope["location_id"], "pending"),
        )
    return ident


def create(s, c, u, d):
    owner = d.get("owner_id")
    wh = d.get("warehouse_id")
    s.scope(u, owner, wh)
    need(
        one(c, "SELECT id FROM owners WHERE id=?", (owner,))
        and one(c, "SELECT id FROM warehouses WHERE id=?", (wh,)),
        "Выберите клиента и склад",
    )
    mode = d.get("mode", "blocking")
    need(mode in ("blocking", "control"), "Выберите блокирующий или контрольный режим")
    ids = d.get("location_ids", [])
    zone = str(d.get("zone", "")).strip()
    need(not (ids and zone), "Выберите зону либо явный список адресов")
    if zone:
        ids = [
            r["id"]
            for r in records(
                c,
                "SELECT id FROM locations WHERE warehouse_id=? AND zone=? AND kind<>'virtual' ORDER BY code LIMIT 501",
                (wh, zone),
            )
        ]
    need(
        isinstance(ids, list) and 0 < len(ids) <= 500 and all(isinstance(x, str) for x in ids),
        "Выберите от 1 до 500 физических адресов",
    )
    ids = list(dict.fromkeys(ids))
    threshold = dec(d.get("recount_threshold", "0"))
    need(threshold >= 0, "Порог повторного пересчёта не может быть отрицательным")
    scopes = []
    total = 0
    profile = {
        "product_ids": d.get("product_ids", []),
        "lot_filter": str(d.get("lot_filter", "")).strip(),
        "serial_filter": str(d.get("serial_filter", "")).strip(),
    }
    need(
        isinstance(profile["product_ids"], list)
        and len(profile["product_ids"]) <= 500
        and all(isinstance(x, str) for x in profile["product_ids"]),
        "Выберите до 500 SKU",
    )
    need(
        len(profile["lot_filter"]) <= 2000 and len(profile["serial_filter"]) <= 2000,
        "Слишком длинный фильтр партии или экземпляра",
    )
    for pid in profile["product_ids"]:
        need(s.product(c, u, pid)["owner_id"] == owner, "SKU принадлежит другому клиенту")
    from app.modules.returns.disposition import busy_locations

    busy = busy_locations(c, owner, wh)
    from app.modules.picking.cluster import busy_locations as cart_busy

    cart_locations = cart_busy(c, owner, wh)
    busy.update(cart_locations)
    from app.modules.containers.containers import busy_locations as container_busy

    container_locations = container_busy(c, owner, wh)
    for ident in ids:
        loc = s.get(c, "locations", ident, u)
        need(
            loc["kind"] != "cart_slot",
            "Подвижный карман проверяется через передачу и закрытие тележки",
            409,
            "CART_INVENTORY_PROTOCOL",
        )
        need(
            loc["warehouse_id"] == wh
            and loc["kind"] not in ("virtual", "cart_slot")
            and not loc["blocked"],
            "В области есть заблокированный, виртуальный или чужой адрес",
        )
        unlocked(c, owner, ident)
        need(
            not one(
                c,
                "SELECT id FROM unknown_items WHERE location_id=? AND (owner_id=? OR owner_id IS NULL)AND status IN('awaiting_identification','identified')",
                (ident, owner),
            ),
            "Перед пересчётом завершите идентификацию неизвестного товара в выбранной области",
            409,
            "UNKNOWN_GOODS_PENDING",
        )
        need(
            not one(
                c,
                "SELECT id FROM incoming_parcels WHERE location_id=? AND owner_id=? AND status IN('stored','picked')",
                (ident, owner),
            ),
            "В области есть входящие посылки: их состав сверяется отдельным процессом",
            409,
            "PARCEL_INVENTORY_REQUIRED",
        )
        need(
            ident not in busy,
            "Адрес занят физической складской обработкой "
            + busy.get(ident, "")
            + ". Завершите её или проведите отдельную сверку.",
            409,
            "CLUSTER_LOCATION_BUSY" if ident in cart_locations else "DISPOSITION_LOCATION_BUSY",
        )
        need(
            ident not in container_locations,
            "В области есть закрытые коробки в грузовой единице. Завершите отгрузку либо верните тару на упаковку и физически снимите коробки перед пересчётом.",
            409,
            "CONTAINER_INVENTORY_PROTOCOL",
        )
        rows = fingerprint(c, owner, ident, profile)
        total += len(rows)
        need(
            total <= 20000,
            "В одном задании не более 20 000 строк остатков: разделите область",
        )
        if mode == "blocking":
            need(
                not one(
                    c,
                    "SELECT r.id FROM reservations r JOIN stock st ON st.id=r.stock_id WHERE st.owner_id=? AND st.location_id=?",
                    (owner, ident),
                ),
                "Блокирующий пересчёт нельзя начать с открытым резервом или перемещением",
                409,
                "INVENTORY_RESERVATIONS",
            )
        scopes.append((ident, rows))
    value = {
        "inventory_v2": True,
        "mode": mode,
        "location_ids": ids,
        "zone": zone,
        "round": 1,
        "recount_threshold": qty(threshold),
        "reason": why(d),
        "lines": [],
        **profile,
    }
    doc = s.newdoc(c, u, "inventory", {"owner_id": owner, "warehouse_id": wh, **value}, "counting")
    for ident, rows in scopes:
        snapshot = {
            "location": {
                k: one(c, "SELECT * FROM locations WHERE id=?", (ident,))[k]
                for k in ("id", "code", "zone")
            },
            "stock": rows,
            "products": {
                r["product_id"]: product_snapshot(c, r["product_id"])
                for r in rows
                if dec(r["quantity"]) > 0
            },
        }
        c.execute(
            "INSERT INTO inventory_scopes VALUES(?,?,?,?,?)",
            (doc["id"], ident, dumps(snapshot), hash_(rows), now()),
        )
        if mode == "blocking":
            c.execute(
                "INSERT INTO inventory_locks VALUES(?,?,?,?)",
                (owner, ident, doc["id"], now()),
            )
    doc["body"] = value
    round_id = new_round(c, doc, 1, u["id"], "Первичный пересчёт")
    s.event(
        c,
        u,
        "inventory.plan",
        doc["id"],
        owner,
        wh,
        {"mode": mode, "locations": ids, "round_id": round_id},
    )
    return {"id": doc["id"], "round_id": round_id}


def product_snapshot(c, ident):
    from app.modules.catalog.catalog import product_data

    return product_data(one(c, "SELECT * FROM products WHERE id=?", (ident,)))


def scans(c, r):
    return [
        dict(
            row,
            analytics=json.loads(row["analytics"]),
            product_snapshot=json.loads(row["product_snapshot"]),
        )
        for row in records(
            c,
            "SELECT * FROM inventory_scans WHERE round_id=? ORDER BY created,id",
            (r["id"],),
        )
    ]


def aggregate(rows):
    result = {}
    for row in rows:
        if row["voided"]:
            continue
        k = row["stock_key"]
        if k not in result:
            result[k] = {
                "key": k,
                "location_id": row["location_id"],
                "analytics": row["analytics"],
                "quantity": dec(0),
                "product_snapshot": row["product_snapshot"],
            }
        result[k]["quantity"] += dec(row["quantity"])
    return result


def expected(c, doc):
    result = {}
    for row in records(
        c,
        "SELECT * FROM inventory_scopes WHERE inventory_id=? ORDER BY location_id",
        (doc["id"],),
    ):
        snap = json.loads(row["snapshot"])
        for stock in snap["stock"]:
            if dec(stock["quantity"]) <= 0:
                continue
            k = key(row["location_id"], stock)
            result[k] = {
                "key": k,
                "location_id": row["location_id"],
                "stock_id": stock["id"],
                "analytics": {f: stock[f] for f in ATTRS},
                "quantity": dec(stock["quantity"]),
                "product_snapshot": snap["products"][stock["product_id"]],
            }
    return result


def compare(c, doc, r):
    plan = expected(c, doc)
    actual = aggregate(scans(c, r))
    result = []
    for k in sorted(set(plan) | set(actual)):
        p = plan.get(k)
        a = actual.get(k)
        base = p or a
        result.append(
            {
                **base,
                "expected": qty(p["quantity"] if p else 0),
                "actual": qty(a["quantity"] if a else 0),
                "delta": qty((a["quantity"] if a else dec(0)) - (p["quantity"] if p else dec(0))),
            }
        )
    return [{k: v for k, v in row.items() if k != "quantity"} for row in result]


def independent(c, doc, target, r):
    need(
        not one(
            c,
            "SELECT p.user_id FROM inventory_participants p JOIN inventory_rounds r ON r.id=p.round_id WHERE r.inventory_id=? AND r.number<? AND p.user_id=?",
            (doc["id"], r["number"], target["id"]),
        ),
        "Повторный пересчёт должен выполнить другой сотрудник, не участвовавший в предыдущих раундах",
        409,
        "RECOUNT_NOT_INDEPENDENT",
    )
    need(
        not one(
            c,
            "SELECT user_id FROM inventory_disclosures WHERE inventory_id=? AND round_number<? AND user_id=?",
            (doc["id"], r["number"], target["id"]),
        ),
        "Сотрудник уже видел предыдущий результат: выберите независимого инвентаризатора",
        409,
        "RECOUNT_RESULT_DISCLOSED",
    )


def command(s, c, u, a, d):
    if a == "inventory.plan":
        return create(s, c, u, d)
    doc = document(s, c, u, d.get("id"), d.get("version", -1))
    r = current_round(c, doc)
    value = doc["body"]
    details = {"round_id": r["id"], "round_number": r["number"]}
    if a == "inventory.round.claim":
        need(
            doc["status"] == "counting" and r["status"] == "counting",
            "Раунд закрыт",
            409,
        )
        need(
            r["operator_id"] in (None, u["id"]),
            "Раунд выполняет другой сотрудник",
            409,
            "INVENTORY_CUSTODY",
        )
        independent(c, doc, u, r)
        c.execute("UPDATE inventory_rounds SET operator_id=? WHERE id=?", (u["id"], r["id"]))
        c.execute(
            "INSERT OR IGNORE INTO inventory_participants VALUES(?,?,?)",
            (r["id"], u["id"], now()),
        )
    elif a == "inventory.round.handover":
        need(
            doc["status"] == "counting" and r["status"] == "counting",
            "Раунд закрыт",
            409,
        )
        reason = why(d)
        need(
            d.get("physical_confirmed") is True,
            "Подтвердите передачу области и незавершённого пересчёта",
        )
        target = s.parse_user(
            one(c, "SELECT * FROM users WHERE id=? AND active=1", (d.get("user_id"),))
        )
        need(
            target and target["id"] != r["operator_id"],
            "Выберите другого активного сотрудника",
        )
        s.scope(target, doc["owner_id"], doc["warehouse_id"])
        need(
            s.permitted(target, "inventory.count") and s.permitted(target, "inventory.read"),
            "Сотруднику не разрешён пересчёт",
            403,
        )
        independent(c, doc, target, r)
        c.execute(
            "UPDATE inventory_rounds SET operator_id=? WHERE id=?",
            (target["id"], r["id"]),
        )
        c.execute(
            "INSERT OR IGNORE INTO inventory_participants VALUES(?,?,?)",
            (r["id"], target["id"], now()),
        )
        details.update(previous_user=r["operator_id"], next_user=target["id"], reason=reason)
    elif a == "inventory.location.select":
        r = owned(s, c, u, doc)
        code = str(d.get("barcode", "")).strip()
        loc = one(
            c,
            "SELECT l.* FROM inventory_round_locations q JOIN locations l ON l.id=q.location_id WHERE q.round_id=? AND l.code=?",
            (r["id"], code),
        )
        need(loc, "Этот адрес не входит в область пересчёта", 409, "WRONG_BARCODE")
        state = one(
            c,
            "SELECT status FROM inventory_round_locations WHERE round_id=? AND location_id=?",
            (r["id"], loc["id"]),
        )
        need(
            state["status"] != "done",
            "Адрес уже проверен. Для исправления сначала откройте его с основанием.",
            409,
            "LOCATION_COUNT_CLOSED",
        )
        c.execute(
            "UPDATE inventory_rounds SET active_location_id=? WHERE id=?",
            (loc["id"], r["id"]),
        )
        c.execute(
            "UPDATE inventory_round_locations SET status='counting',scanned_at=? WHERE round_id=? AND location_id=?",
            (now(), r["id"], loc["id"]),
        )
        details["location_id"] = loc["id"]
    elif a == "inventory.scan":
        r = owned(s, c, u, doc)
        loc = r["active_location_id"]
        need(loc, "Сначала сканируйте адрес")
        state = one(
            c,
            "SELECT status FROM inventory_round_locations WHERE round_id=? AND location_id=?",
            (r["id"], loc),
        )
        need(
            state and state["status"] == "counting",
            "Сначала откройте адрес для пересчёта",
            409,
        )
        need(
            one(
                c,
                "SELECT count(*)AS n FROM inventory_scans WHERE round_id=?",
                (r["id"],),
            )["n"]
            < 20000,
            "Не более 20 000 сканов в раунде",
        )
        p = s.product(c, u, d.get("product_id"))
        need(
            p["owner_id"] == doc["owner_id"] and p["active"] and p["type"] != "service",
            "Товар не подходит этому пересчёту",
        )
        from app.modules.devices.tsd import product_scan

        code = str(d.get("barcode", "")).rstrip("\r\n")
        factor = product_scan(p, code)
        need(
            factor > 0,
            "Сканируйте артикул или зарегистрированный код товара",
            409,
            "WRONG_BARCODE",
        )
        amount = positive(d.get("quantity", qty(factor)))
        need(
            p["unit"] != "шт" or amount == amount.to_integral(),
            "Штучный товар учитывается целыми единицами",
        )
        attrs = {k: str(d.get(k, "")).strip() for k in ("lot", "expiry", "serial", "lpn")}
        attrs.update(
            product_id=p["id"],
            quality=d.get("quality", "useful"),
            state=d.get("state", "stock"),
            mark_raw=str(d.get("mark_raw", "")).rstrip("\r\n"),
        )
        need(
            attrs["quality"] in ("useful", "defective")
            and attrs["state"] in ("stock", "quarantine", "long_storage", "transit"),
            "Неверное качество или фонд",
        )
        need(
            all(len(str(v)) <= 2000 for v in attrs.values()),
            "Слишком длинная аналитика",
        )
        if p["tracking"] == "lot":
            need(attrs["lot"], "Укажите партию")
        if p["expiry_required"]:
            need(attrs["expiry"], "Укажите срок годности")
        if attrs["expiry"]:
            from datetime import date

            try:
                date.fromisoformat(attrs["expiry"])
            except ValueError:
                need(False, "Дата годности в формате ГГГГ-ММ-ДД")
        serial_key = ""
        if p["tracking"] in ("serial", "marked"):
            need(
                amount == 1 and attrs["serial"],
                "Экземплярный товар сканируется по одной единице с серийным номером",
            )
            instance = attrs["mark_raw"] if p["tracking"] == "marked" else attrs["serial"]
            need(
                instance and d.get("serial_barcode") == instance,
                "Сканируйте полный код экземпляра",
                409,
                "WRONG_BARCODE",
            )
            serial_key = attrs["serial"]
            need(
                not one(
                    c,
                    "SELECT id FROM inventory_scans WHERE round_id=? AND serial_key=? AND voided=0",
                    (r["id"], serial_key),
                ),
                "Этот экземпляр уже посчитан в раунде",
                409,
                "DUPLICATE_SCAN",
            )
        else:
            need(
                not attrs["serial"] and not attrs["mark_raw"],
                "Карточка не поддерживает экземплярный учёт",
            )
        need(
            in_profile(attrs, value),
            "Товар, партия или экземпляр не входят в выборочную область задания",
            409,
            "INVENTORY_OUTSIDE_SELECTION",
        )
        ident = uid("is_")
        snapshot = product_snapshot(c, p["id"])
        c.execute(
            "INSERT INTO inventory_scans(id,round_id,location_id,product_id,stock_key,serial_key,quantity,analytics,barcode,serial_barcode,product_snapshot,created_by,created)VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                r["id"],
                loc,
                p["id"],
                key(loc, attrs),
                serial_key,
                qty(amount),
                dumps(attrs),
                code,
                str(d.get("serial_barcode", "")),
                dumps(snapshot),
                u["id"],
                datetime.now(timezone.utc).isoformat(timespec="microseconds"),
            ),
        )
        details.update(scan_id=ident, location_id=loc)
    elif a in ("inventory.photo", "inventory.photo.archive"):
        r = owned(s, c, u, doc)
        from app.modules.media.media import command as media_command

        if a == "inventory.photo":
            result = media_command(
                s,
                c,
                u,
                "media.upload",
                {
                    **d,
                    "entity_type": "inventory_round",
                    "entity_id": r["id"],
                    "category": "photo",
                },
            )
        else:
            media = one(
                c,
                "SELECT * FROM media WHERE id=? AND entity_type=? AND entity_id=?",
                (d.get("media_id"), "inventory_round", r["id"]),
            )
            need(media, "Фотография не найдена", 404)
            result = media_command(s, c, u, "media.archive", {"id": media["id"], "reason": why(d)})
        details["media_id"] = result["id"]
    elif a == "inventory.scan.void":
        r = owned(s, c, u, doc)
        row = one(
            c,
            "SELECT * FROM inventory_scans WHERE id=? AND round_id=?",
            (d.get("scan_id"), r["id"]),
        )
        need(row and not row["voided"], "Скан не найден или уже отменён", 404)
        state = one(
            c,
            "SELECT status FROM inventory_round_locations WHERE round_id=? AND location_id=?",
            (r["id"], row["location_id"]),
        )
        need(state["status"] != "done", "Сначала откройте адрес для исправления", 409)
        reason = why(d)
        c.execute(
            "UPDATE inventory_scans SET voided=1,voided_by=?,voided_at=?,reason=? WHERE id=?",
            (u["id"], now(), reason, row["id"]),
        )
        details.update(scan_id=row["id"], reason=reason)
    elif a == "inventory.location.finish":
        r = owned(s, c, u, doc)
        loc = r["active_location_id"]
        need(
            loc and d.get("physical_complete") is True,
            "Подтвердите, что весь адрес физически проверен, включая отсутствие товаров",
        )
        state = one(
            c,
            "SELECT status FROM inventory_round_locations WHERE round_id=? AND location_id=?",
            (r["id"], loc),
        )
        need(state and state["status"] == "counting", "Адрес не открыт")
        c.execute(
            "UPDATE inventory_round_locations SET status='done',finished_by=?,finished_at=? WHERE round_id=? AND location_id=?",
            (u["id"], now(), r["id"], loc),
        )
        c.execute("UPDATE inventory_rounds SET active_location_id=NULL WHERE id=?", (r["id"],))
        details["location_id"] = loc
    elif a == "inventory.location.reopen":
        r = owned(s, c, u, doc)
        loc = d.get("location_id")
        row = one(
            c,
            "SELECT * FROM inventory_round_locations WHERE round_id=? AND location_id=?",
            (r["id"], loc),
        )
        need(row and row["status"] == "done", "Адрес ещё не закрыт")
        reason = why(d)
        need(
            d.get("barcode") == s.get(c, "locations", loc, u)["code"],
            "Сканируйте адрес исправления",
            409,
            "WRONG_BARCODE",
        )
        c.execute(
            "UPDATE inventory_round_locations SET status='counting',finished_by=NULL,finished_at='' WHERE round_id=? AND location_id=?",
            (r["id"], loc),
        )
        c.execute(
            "UPDATE inventory_rounds SET active_location_id=? WHERE id=?",
            (loc, r["id"]),
        )
        details.update(location_id=loc, reason=reason)
    elif a == "inventory.round.submit":
        r = owned(s, c, u, doc)
        need(
            not one(
                c,
                "SELECT location_id FROM inventory_round_locations WHERE round_id=? AND status<>'done'",
                (r["id"],),
            ),
            "Завершите проверку всех адресов, в том числе пустых",
            409,
            "INVENTORY_INCOMPLETE",
        )
        valid_snapshot(c, doc)
        validate_products(c, r)
        c.execute(
            "UPDATE inventory_rounds SET status='submitted',submitted_at=?,active_location_id=NULL WHERE id=?",
            (now(), r["id"]),
        )
        s.save_doc(c, doc, value, "review")
        s.event(c, u, a, doc["id"], doc["owner_id"], doc["warehouse_id"], details)
        return {"id": doc["id"], "status": "review"}
    elif a == "inventory.recount":
        need(
            doc["status"] == "review" and r["status"] == "submitted",
            "Сначала завершите текущий раунд",
            409,
        )
        reason = why(d)
        valid_snapshot(c, doc)
        need(
            r["number"] < 5,
            "В одном задании не более пяти раундов. Разберите расхождения с руководителем.",
        )
        value["round"] = r["number"] + 1
        ident = new_round(c, doc, value["round"], u["id"], reason)
        s.save_doc(c, doc, value, "counting")
        s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {"previous_round": r["id"], "new_round": ident, "reason": reason},
        )
        return {"id": doc["id"], "round_id": ident, "status": "counting"}
    elif a == "inventory.cancel":
        need(doc["status"] in ("counting", "review"), "Инвентаризация уже завершена", 409)
        reason = why(d)
        c.execute(
            "UPDATE inventory_rounds SET status='canceled' WHERE inventory_id=? AND status='counting'",
            (doc["id"],),
        )
        c.execute("DELETE FROM inventory_locks WHERE inventory_id=?", (doc["id"],))
        value["cancel_reason"] = reason
        s.save_doc(c, doc, value, "canceled")
        s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {"reason": reason, "draft_evidence_retained": True},
        )
        return {"id": doc["id"], "status": "canceled"}
    elif a == "inventory.approve":
        return approve(s, c, u, doc, r, d)
    else:
        need(False, "Неизвестная операция инвентаризации")
    s.save_doc(c, doc, value)
    s.event(c, u, a, doc["id"], doc["owner_id"], doc["warehouse_id"], details)
    return {"id": doc["id"], "version": doc["version"] + 1, "round_id": r["id"]}


def validate_products(c, r):
    for row in scans(c, r):
        if row["voided"]:
            continue
        current = one(c, "SELECT version FROM products WHERE id=?", (row["product_id"],))
        need(
            current and current["version"] == row["product_snapshot"]["version"],
            "Карточка товара изменилась: отмените ошибочный скан и проверьте товар заново",
            409,
            "INVENTORY_PRODUCT_CHANGED",
        )


def approve(s, c, u, doc, r, d):
    need(
        doc["status"] == "review" and r["status"] == "submitted",
        "Раунд не представлен на утверждение",
        409,
    )
    reason = why(d)
    need(
        not one(
            c,
            "SELECT p.user_id FROM inventory_participants p JOIN inventory_rounds r ON r.id=p.round_id WHERE r.inventory_id=? AND p.user_id=?",
            (doc["id"], u["id"]),
        ),
        "Утверждение выполняет сотрудник, не участвовавший в пересчёте",
        409,
        "SEPARATION_OF_DUTIES",
    )
    valid_snapshot(c, doc)
    validate_products(c, r)
    comparison = compare(c, doc, r)
    if r["number"] == 1:
        need(
            not any(
                abs(dec(x["delta"])) > dec(doc["body"]["recount_threshold"]) for x in comparison
            ),
            "Расхождение превышает порог. Требуется независимый повторный пересчёт.",
            409,
            "INDEPENDENT_RECOUNT_REQUIRED",
        )
    eid = s.event(
        c,
        u,
        "inventory.approve",
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {"round_id": r["id"], "reason": reason},
    )
    negatives = [dict(x, left=-dec(x["delta"])) for x in comparison if dec(x["delta"]) < 0]
    positives = [dict(x, left=dec(x["delta"])) for x in comparison if dec(x["delta"]) > 0]
    actions = []
    permit = InventoryPermit(doc["id"])
    # First reconcile physically misplaced units within this exact counted scope.
    for dest in positives:
        for source in negatives:
            if (
                not dest["left"]
                or not source["left"]
                or identity(dest["analytics"]) != identity(source["analytics"])
            ):
                continue
            amount = min(dest["left"], source["left"])
            target = s.relocate(
                c,
                u,
                source["stock_id"],
                amount,
                dest["location_id"],
                eid,
                "Инвентаризация: найдено в другом адресе",
                inventory_id=permit,
            )
            source["left"] -= amount
            dest["left"] -= amount
            actions.append(
                {
                    "kind": "relocated",
                    "from_id": source["stock_id"],
                    "to_id": target,
                    "quantity": qty(amount),
                }
            )
    # Recover only recorded earlier missing ownership; no duplicate receipt.
    for dest in positives:
        for missing in records(
            c,
            "SELECT * FROM inventory_missing WHERE owner_id=? AND warehouse_id=? ORDER BY created,id",
            (doc["owner_id"], doc["warehouse_id"]),
        ):
            if not dest["left"]:
                break
            if dec(missing["remaining"]) <= 0:
                continue
            attrs = json.loads(missing["analytics"])
            matching = all(
                attrs.get(k, "") == dest["analytics"].get(k, "") for k in ATTRS if k != "state"
            )
            if not matching:
                continue
            amount = min(dest["left"], dec(missing["remaining"]))
            target = s.relocate(
                c,
                u,
                missing["stock_id"],
                amount,
                dest["location_id"],
                eid,
                "Инвентаризация: возврат ранее ненайденного",
                inventory_id=permit,
                state="quarantine",
            )
            c.execute(
                "UPDATE inventory_missing SET remaining=?,version=version+1 WHERE id=?",
                (qty(dec(missing["remaining"]) - amount), missing["id"]),
            )
            dest["left"] -= amount
            actions.append(
                {
                    "kind": "recovered_missing",
                    "missing_id": missing["id"],
                    "from_id": missing["stock_id"],
                    "to_id": target,
                    "quantity": qty(amount),
                    "physical_state": "quarantine",
                }
            )
        if dest["left"]:
            attrs = dest["analytics"]
            p = s.product(c, u, attrs["product_id"])
            target = s.stock_add(
                c,
                u,
                p,
                doc["warehouse_id"],
                dest["location_id"],
                dest["left"],
                eid,
                "Инвентаризация: подтверждённый излишек",
                inventory_id=permit,
                **{k: attrs[k] for k in ATTRS if k not in ("product_id", "state")},
                state="quarantine",
            )
            actions.append(
                {
                    "kind": "surplus_to_quarantine",
                    "to_id": target,
                    "quantity": qty(dest["left"]),
                }
            )
            dest["left"] = dec(0)
    for source in negatives:
        if not source["left"]:
            continue
        loc = s.default_location(c, doc["warehouse_id"], "virtual")
        target = s.relocate(
            c,
            u,
            source["stock_id"],
            source["left"],
            loc,
            eid,
            "Инвентаризация: ненайдено",
            inventory_id=permit,
            state="quarantine",
        )
        ident = uid("missing_")
        c.execute(
            "INSERT INTO inventory_missing(id,inventory_id,owner_id,warehouse_id,stock_id,analytics,quantity,remaining,created)VALUES(?,?,?,?,?,?,?,?,?)",
            (
                ident,
                doc["id"],
                doc["owner_id"],
                doc["warehouse_id"],
                target,
                dumps(source["analytics"]),
                qty(source["left"]),
                qty(source["left"]),
                now(),
            ),
        )
        actions.append(
            {
                "kind": "missing_to_virtual",
                "missing_id": ident,
                "from_id": source["stock_id"],
                "to_id": target,
                "quantity": qty(source["left"]),
                "physical_presence": "not_confirmed",
            }
        )
    for action in actions:
        for prefix in ("from", "to"):
            if action.get(prefix + "_id"):
                row = one(
                    c,
                    "SELECT st.product_id,l.code FROM stock st JOIN locations l ON l.id=st.location_id WHERE st.id=?",
                    (action[prefix + "_id"],),
                )
                action[prefix + "_location"] = row["code"]
                action["product_at_approval"] = product_snapshot(c, row["product_id"])
    rounds = []
    for row in records(
        c,
        "SELECT * FROM inventory_rounds WHERE inventory_id=? ORDER BY number",
        (doc["id"],),
    ):
        participants = records(
            c,
            "SELECT p.*,u.name AS name_at_approval,u.username,u.role AS role_at_approval FROM inventory_participants p JOIN users u ON u.id=p.user_id WHERE p.round_id=?",
            (row["id"],),
        )
        rounds.append(
            {
                **row,
                "participants": participants,
                "locations": records(
                    c,
                    "SELECT * FROM inventory_round_locations WHERE round_id=? ORDER BY location_id",
                    (row["id"],),
                ),
                "scans": scans(c, row),
                "photos": records(
                    c,
                    "SELECT id,name,caption,sha256,archived,created,created_by FROM media WHERE entity_type='inventory_round'AND entity_id=? ORDER BY created,id",
                    (row["id"],),
                ),
            }
        )
    snapshot = {
        "schema_version": 1,
        "inventory_id": doc["id"],
        "number": doc["number"],
        "owner_id": doc["owner_id"],
        "warehouse_id": doc["warehouse_id"],
        "profile": doc["body"],
        "scopes": [
            dict(x, snapshot=json.loads(x["snapshot"]))
            for x in records(
                c,
                "SELECT * FROM inventory_scopes WHERE inventory_id=? ORDER BY location_id",
                (doc["id"],),
            )
        ],
        "rounds": rounds,
        "chosen_round": r["number"],
        "comparison": comparison,
        "actions": actions,
        "approved_by": u["id"],
        "approved_at": now(),
        "reason": reason,
    }
    ident = uid("ia_")
    digest = hash_(snapshot)
    c.execute(
        "INSERT INTO inventory_acts VALUES(?,?,?,?,?,?,?)",
        (ident, doc["id"], dumps(snapshot), digest, u["id"], now(), eid),
    )
    c.execute("DELETE FROM inventory_locks WHERE inventory_id=?", (doc["id"],))
    value = doc["body"]
    value["act_id"] = ident
    value["act_sha256"] = digest
    s.save_doc(c, doc, value, "completed")
    s.emit(
        c,
        eid,
        doc["owner_id"],
        "inventory_adjustment",
        {
            "inventory_id": doc["id"],
            "act_id": ident,
            "sha256": digest,
            "chosen_round": r["number"],
            "actions": actions,
        },
    )
    return {"id": doc["id"], "status": "completed", "act_id": ident, "sha256": digest}


def detail(s, u, ident):
    with s.db.connect() as c:
        u = s.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (u["id"],)))
        need(s.permitted(u, "inventory.read"), "Нет доступа к инвентаризации", 403)
        doc = document(s, c, u, ident)
        r = current_round(c, doc)
        participant = one(
            c,
            "SELECT user_id FROM inventory_participants WHERE round_id=? AND user_id=?",
            (r["id"], u["id"]),
        )
        may_compare = s.permitted(u, "inventory.approve") and not (
            r["status"] == "counting" and (r["operator_id"] == u["id"] or participant)
        )
        result = {
            "document": doc,
            "round": r,
            "locations": records(
                c,
                "SELECT l.id,l.code,l.zone,q.status,q.scanned_at,q.finished_at FROM inventory_round_locations q JOIN locations l ON l.id=q.location_id WHERE q.round_id=? ORDER BY l.code",
                (r["id"],),
            ),
            "scans": scans(c, r) if r["operator_id"] == u["id"] or may_compare else [],
            "comparison": None,
            "previous_rounds": [],
            "act": None,
        }
        if may_compare:
            result["comparison"] = compare(c, doc, r) if r["status"] != "counting" else None
            for old in records(
                c,
                "SELECT * FROM inventory_rounds WHERE inventory_id=? AND number<? ORDER BY number",
                (doc["id"], r["number"]),
            ):
                result["previous_rounds"].append({**old, "comparison": compare(c, doc, old)})
                c.execute(
                    "INSERT OR IGNORE INTO inventory_disclosures VALUES(?,?,?,?)",
                    (doc["id"], old["number"], u["id"], now()),
                )
            if doc["status"] != "canceled" and (r["status"] != "counting" or result["scans"]):
                c.execute(
                    "INSERT OR IGNORE INTO inventory_disclosures VALUES(?,?,?,?)",
                    (doc["id"], r["number"], u["id"], now()),
                )
            result["act"] = one(
                c,
                "SELECT id,sha256,created FROM inventory_acts WHERE inventory_id=?",
                (doc["id"],),
            )
        eligible = []
        if s.permitted(u, "inventory.manage"):
            for row in records(c, "SELECT * FROM users WHERE active=1 ORDER BY name,id"):
                candidate = s.parse_user(row)
                if not s.permitted(candidate, "inventory.count") or not s.permitted(
                    candidate, "inventory.read"
                ):
                    continue
                if (
                    candidate["owners"]
                    and doc["owner_id"] not in candidate["owners"]
                    or candidate["warehouses"]
                    and doc["warehouse_id"] not in candidate["warehouses"]
                ):
                    continue
                previous = one(
                    c,
                    "SELECT p.user_id FROM inventory_participants p JOIN inventory_rounds z ON z.id=p.round_id WHERE z.inventory_id=? AND z.number<? AND p.user_id=?",
                    (doc["id"], r["number"], candidate["id"]),
                )
                seen = one(
                    c,
                    "SELECT user_id FROM inventory_disclosures WHERE inventory_id=? AND round_number<? AND user_id=?",
                    (doc["id"], r["number"], candidate["id"]),
                )
                if not previous and not seen:
                    eligible.append(
                        {
                            "id": candidate["id"],
                            "name": candidate["name"],
                            "role_name": ROLE_NAMES[candidate["role"]],
                        }
                    )
        from app.modules.media.media import media_list

        result["photos"] = (
            media_list(s, c, u, "inventory_round", r["id"])
            if r["operator_id"] == u["id"] or may_compare
            else []
        )
        r["operator_name"] = (
            one(c, "SELECT name FROM users WHERE id=?", (r["operator_id"],))["name"]
            if r["operator_id"]
            else None
        )
        result["can_approve"] = s.permitted(u, "inventory.approve") and not one(
            c,
            "SELECT p.user_id FROM inventory_participants p JOIN inventory_rounds z ON z.id=p.round_id WHERE z.inventory_id=? AND p.user_id=?",
            (doc["id"], u["id"]),
        )
        result["eligible_assignees"] = eligible
        result["blind"] = not may_compare
        result["snapshot_current"] = all(
            hash_(fingerprint(c, doc["owner_id"], scope["location_id"], doc["body"]))
            == scope["sha256"]
            for scope in records(
                c,
                "SELECT location_id,sha256 FROM inventory_scopes WHERE inventory_id=?",
                (doc["id"],),
            )
        )
        return result


def media_access(s, c, u, ident, write=False):
    r = one(c, "SELECT * FROM inventory_rounds WHERE id=?", (ident,))
    need(r, "Раунд не найден", 404)
    doc = document(s, c, u, r["inventory_id"])
    need(s.permitted(u, "inventory.read"), "Нет доступа к инвентаризации", 403)
    current = current_round(c, doc)
    if write:
        need(
            s.permitted(u, "inventory.count"),
            "Нет права вносить результат пересчёта",
            403,
        )
        owned(s, c, u, doc)
        need(r["id"] == current["id"], "Фото относится к другому раунду", 403)
    elif r["id"] == current["id"] and r["operator_id"] == u["id"]:
        pass
    else:
        participant = one(
            c,
            "SELECT user_id FROM inventory_participants WHERE round_id=? AND user_id=?",
            (current["id"], u["id"]),
        )
        need(
            s.permitted(u, "inventory.approve")
            and not (current["status"] == "counting" and participant),
            "Фотографии другого раунда скрыты до окончания независимого пересчёта",
            403,
            "BLIND_ROUND_PROTECTED",
        )
        c.execute(
            "INSERT OR IGNORE INTO inventory_disclosures VALUES(?,?,?,?)",
            (doc["id"], r["number"], u["id"], now()),
        )
    return doc


def read_act(s, u, ident):
    with s.db.connect() as c:
        u = s.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (u["id"],)))
        need(
            s.permitted(u, "inventory.approve"),
            "Акт с учётными количествами доступен утверждающему сотруднику",
            403,
        )
        row = one(c, "SELECT * FROM inventory_acts WHERE id=?", (ident,))
        need(row, "Акт не найден", 404)
        doc = document(s, c, u, row["inventory_id"])
        row["snapshot"] = json.loads(row["snapshot"])
        need(
            hash_(row["snapshot"]) == row["sha256"],
            "Контрольная сумма акта не совпала",
            409,
        )
        return row


def render_act(record):
    snap = record["snapshot"]
    e = lambda v: escape(str(v) if v is not None and v != "" else "—")
    rows = []
    locations = {x["location_id"]: x["snapshot"]["location"]["code"] for x in snap["scopes"]}
    for row in snap["comparison"]:
        p = row["product_snapshot"]
        a = row["analytics"]
        facts = " · ".join(
            e(a[k]) for k in ("lot", "expiry", "serial", "mark_raw", "lpn") if a.get(k)
        )
        rows.append(
            "<tr>"
            + "".join(
                "<td>" + x + "</td>"
                for x in [
                    e(locations.get(row["location_id"], row["location_id"])),
                    e(p["sku"]) + "<br>" + e(p["name"]) + "<small>" + facts + "</small>",
                    e(row["expected"]),
                    e(row["actual"]),
                    e(row["delta"]) + " " + e(p["unit"]),
                ]
            )
            + "</tr>"
        )
    labels = {
        "relocated": "Найдено в другом адресе",
        "recovered_missing": "Возвращено ранее ненайденное имущество в физический карантин",
        "surplus_to_quarantine": "Подтверждённый излишек в физический карантин",
        "missing_to_virtual": "Ненайдено; учётный карантин, наличие не подтверждено",
    }
    actions = []
    for action in snap["actions"]:
        p = action.get("product_at_approval", {})
        actions.append(
            "<tr><td>"
            + e(labels.get(action["kind"], action["kind"]))
            + "</td><td>"
            + e(p.get("sku"))
            + " · "
            + e(p.get("name"))
            + "</td><td>"
            + e(action["quantity"])
            + " "
            + e(p.get("unit"))
            + "</td><td>"
            + e(action.get("from_location"))
            + " → "
            + e(action.get("to_location"))
            + "</td></tr>"
        )
    history = []
    for r in snap["rounds"]:
        names = ", ".join(
            e(x["name_at_approval"]) + " (" + e(x["username"]) + ")" for x in r["participants"]
        )
        photos = "".join(
            '<figure><img src="/api/media/'
            + e(m["id"])
            + '/thumbnail" alt="'
            + e(m["name"])
            + '"><figcaption>'
            + e(m["caption"] or m["name"])
            + "<small>SHA-256: "
            + e(m["sha256"])
            + "</small></figcaption></figure>"
            for m in r.get("photos", [])
            if not m["archived"]
        )
        history.append(
            "<section><h3>Раунд "
            + e(r["number"])
            + "</h3><p>Участники: "
            + (names or "—")
            + "<br>Представлен: "
            + e(r["submitted_at"])
            + "<br>Основание: "
            + e(r["reason"])
            + "</p><p>Сканы: "
            + str(len(r["scans"]))
            + " (включая отменённые с сохранением оригинала). Проверенные адреса: "
            + str(sum(x["status"] == "done" for x in r["locations"]))
            + '</p><div class="photos">'
            + photos
            + "</div></section>"
        )
    return (
        '<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Акт инвентаризации</title><style>body{font:14px/1.6 system-ui;max-width:1180px;margin:30px auto;padding:20px;color:#193247}table{width:100%;border-collapse:collapse;table-layout:fixed}td,th{border:1px solid #dbe3ea;padding:10px;vertical-align:top;text-align:left;overflow-wrap:anywhere}small{display:block;overflow-wrap:anywhere}h1{font-size:27px}.photos{display:flex;gap:16px;flex-wrap:wrap}figure{margin:0;max-width:240px}img{width:100%;height:180px;object-fit:contain}figcaption{font-size:12px}section{border-top:1px solid #dbe3ea;margin-top:20px;padding-top:12px}@media print{tr,figure{break-inside:avoid}thead{display:table-header-group}}</style><h1>Акт инвентаризации '
        + e(snap["number"])
        + "</h1><p>Утверждён раунд "
        + e(snap["chosen_round"])
        + " · "
        + e(snap["approved_at"])
        + "<br>Основание: "
        + e(snap["reason"])
        + "</p><small>Документ "
        + e(record["id"])
        + "<br>SHA-256: "
        + e(record["sha256"])
        + "</small><h2>Сверка утверждённого раунда</h2><table><thead><tr><th>Адрес</th><th>Товар / аналитики</th><th>Учёт</th><th>Факт</th><th>Отклонение</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table><h2>Проведённые решения</h2>"
        + (
            "<table><thead><tr><th>Решение</th><th>Товар</th><th>Количество</th><th>Источник → назначение</th></tr></thead><tbody>"
            + "".join(actions)
            + "</tbody></table>"
            if actions
            else "<p>Расхождений нет. Остатки не изменены.</p>"
        )
        + "<h2>История раундов и фотографии</h2>"
        + "".join(history)
        + "</html>"
    )
