"""Private commerce bridge: stock holds precede verified payment and picking.

Only a scoped server integration principal can submit payment facts. Public
buyers never call this command surface. Monetary facts never move goods.
"""

import hashlib, json
from datetime import datetime, timezone, timedelta
from decimal import ROUND_HALF_UP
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


def text(d, key, maximum, required=False):
    value = str(d.get(key, "")).strip()
    need(
        len(value) <= maximum and (not required or value),
        "Заполните корректно поле " + key,
    )
    return value


def load(s, c, u, d):
    row = one(c, "SELECT * FROM commerce_orders WHERE order_id=?", (d.get("id"),))
    need(row, "Заказ канала не найден", 404)
    s.scope(u, row["owner_id"], row["warehouse_id"])
    need(
        row["created_by"] == u["id"] or s.permitted(u, "commerce.manage"),
        "Заказ относится к другому подключению",
        403,
        "CHANNEL_MISMATCH",
    )
    doc = s.get(c, "documents", row["order_id"], u)
    doc["body"] = json.loads(doc["body"])
    return row, doc


def create(s, c, u, d):
    owner = d.get("owner_id")
    wh = d.get("warehouse_id")
    s.scope(u, owner, wh)
    source = text(d, "source", 100, True)
    external = text(d, "external_id", 200, True)
    checkout = text(d, "checkout_id", 200, True)
    currency = d.get("currency", "RUB")
    need(currency == "RUB", "Пока поддержана расчётная валюта RUB")
    lines = d.get("lines", [])
    s.lines(c, u, {"owner_id": owner, "lines": lines})
    need(len(lines) <= 200, "В одном заказе продавца не более 200 строк")
    seen = set()
    amount = 0
    for line in lines:
        need(
            line["product_id"] not in seen,
            "Объедините повторяющийся SKU перед передачей заказа",
        )
        seen.add(line["product_id"])
        price = line.get("unit_price_minor")
        need(
            isinstance(price, int) and not isinstance(price, bool) and 0 <= price <= 100000000000,
            "Цена передаётся целым числом копеек",
        )
        line["amount_minor"] = int(
            (dec(line["quantity"]) * price).quantize(dec(1), rounding=ROUND_HALF_UP)
        )
        amount += line["amount_minor"]
        p = s.product(c, u, line["product_id"])
        need(
            p["type"] != "service",
            "Услуги оформляются отдельным коммерческим процессом",
        )
    delivery_minor = d.get("delivery_minor", 0)
    need(
        isinstance(delivery_minor, int)
        and not isinstance(delivery_minor, bool)
        and 0 <= delivery_minor <= 100000000000,
        "Доставка задаётся копейками",
    )
    amount += delivery_minor
    need(
        isinstance(d.get("amount_minor"), int)
        and not isinstance(d.get("amount_minor"), bool)
        and 0 <= amount <= 100000000000
        and d["amount_minor"] == amount,
        "Сумма заказа не совпадает с составом",
    )
    customer = {
        key: text(d, key, 1000, key in ("customer", "phone", "address"))
        for key in ("customer", "phone", "email", "address")
    }
    payload = {
        "source": source,
        "external_id": external,
        "checkout_id": checkout,
        "owner_id": owner,
        "warehouse_id": wh,
        "currency": currency,
        "amount_minor": amount,
        "delivery_minor": delivery_minor,
        "lines": lines,
        **customer,
        "delivery": d.get("delivery", {}),
    }
    need(
        isinstance(payload["delivery"], dict) and len(dumps(payload["delivery"])) <= 10000,
        "Некорректные данные доставки",
    )
    policy = d.get("payment_policy", "online")
    need(policy in ("online", "offline"), "Неизвестный режим оплаты")
    need(
        policy != "offline" or s.permitted(u, "commerce.offline"),
        "Подключению не разрешён выпуск без онлайн-оплаты",
        403,
    )
    payload["payment_policy"] = policy
    fingerprint = hashlib.sha256(dumps(payload).encode()).hexdigest()
    old = one(
        c,
        "SELECT * FROM commerce_orders WHERE source=? AND external_id=?",
        (source, external),
    )
    if old:
        s.scope(u, old["owner_id"], old["warehouse_id"])
        need(
            old["created_by"] == u["id"] or s.permitted(u, "commerce.manage"),
            "Заказ другого подключения",
            403,
            "CHANNEL_MISMATCH",
        )
        need(
            old["fingerprint"] == fingerprint,
            "Внешний номер уже использован с другим составом",
            409,
            "EXTERNAL_ORDER_CONFLICT",
        )
        doc = s.get(c, "documents", old["order_id"], u)
        return {
            "id": doc["id"],
            "number": doc["number"],
            "status": doc["status"],
            "commerce_status": old["status"],
            "expires_at": old["expires_at"],
            "resumed": True,
        }
    policy = d.get("payment_policy", "online")
    need(policy in ("online", "offline"), "Неизвестный режим оплаты")
    need(
        policy != "offline" or s.permitted(u, "commerce.offline"),
        "Подключению не разрешён выпуск без онлайн-оплаты",
        403,
    )
    minutes = int(d.get("hold_minutes", 20))
    need(5 <= minutes <= 60, "Резерв канала от 5 до 60 минут")
    expires = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat(
        timespec="seconds"
    )
    result = s.execute(
        c,
        u,
        "order.create",
        {
            "owner_id": owner,
            "warehouse_id": wh,
            "model": "FBS",
            "channel": source,
            "reference": external,
            "lines": lines,
            **customer,
            "delivery": payload["delivery"],
            "commerce": {
                "source": source,
                "external_id": external,
                "checkout_id": checkout,
                "payment_status": "not_connected" if policy == "offline" else "awaiting_payment",
                "payment_policy": policy,
                "amount_minor": amount,
                "delivery_minor": delivery_minor,
                "currency": currency,
                "hold_until": expires,
            },
        },
    )
    doc = s.get(c, "documents", result["id"], u)
    body = json.loads(doc["body"])
    for line in body["lines"]:
        for stock, quantity in s.alloc(c, u, line["product_id"], wh, line["quantity"], owner):
            c.execute(
                "INSERT INTO reservations VALUES(?,?,?,?,?)",
                (uid("rsv_"), doc["id"], stock["id"], qty(quantity), "payment_hold"),
            )
    status = "channel_hold" if policy == "offline" else "awaiting_payment"
    s.save_doc(c, doc, body, status)
    c.execute(
        "INSERT INTO commerce_orders(order_id,source,external_id,checkout_id,owner_id,warehouse_id,amount_minor,currency,status,fingerprint,created_by,expires_at,created,updated)VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            doc["id"],
            source,
            external,
            checkout,
            owner,
            wh,
            amount,
            currency,
            status,
            fingerprint,
            u["id"],
            expires,
            now(),
            now(),
        ),
    )
    s.event(
        c,
        u,
        "commerce.order.hold",
        doc["id"],
        owner,
        wh,
        {
            "source": source,
            "external_id": external,
            "checkout_id": checkout,
            "expires_at": expires,
            "payment_policy": policy,
        },
    )
    return {
        "id": doc["id"],
        "number": doc["number"],
        "status": status,
        "expires_at": expires,
        "resumed": False,
    }


def command(s, c, u, a, d):
    if a == "commerce.order":
        return create(s, c, u, d)
    row, doc = load(s, c, u, d)
    body = doc["body"]
    commercial = body["commerce"]
    provider = text(d, "provider", 100) or "not_issued"
    payment_id = text(d, "payment_id", 200)
    reason = text(d, "reason", 1000)
    if a == "commerce.return.create":
        from app.modules.returns.receiving import register

        request_id = text(d, "request_id", 200, True)
        return register(
            s,
            c,
            u,
            {
                "owner_id": doc["owner_id"],
                "warehouse_id": doc["warehouse_id"],
                "order_id": doc["id"],
                "return_kind": d.get("return_kind", "partial"),
                "lines": d.get("lines", []),
                "reason": d.get("reason"),
                "parcel_barcode": d.get("parcel_barcode", ""),
            },
            row["source"],
            request_id,
        )
    if a == "commerce.return.cancel":
        from app.modules.returns.receiving import command

        request_id = text(d, "request_id", 200, True)
        target = one(
            c,
            "SELECT return_id FROM return_cases WHERE external_source=? AND external_id=? AND source_order=?",
            (row["source"], request_id, doc["id"]),
        )
        need(target, "Возврат этого подключения не найден", 404)
        r = s.get(c, "documents", target["return_id"], u)
        return command(
            s,
            c,
            u,
            "return.cancel",
            {"id": r["id"], "version": r["version"], "reason": d.get("reason")},
        )
    if a == "commerce.release.offline":
        need(
            s.permitted(u, "commerce.write"),
            "Подключение торгового канала отключено",
            403,
        )
        need(
            commercial.get("payment_policy") == "offline",
            "Заказ требует отдельного подтверждения онлайн-оплаты",
            409,
        )
        need(3 <= len(reason) <= 1000, "Укажите основание выпуска без онлайн-оплаты")
        if row["status"] == "released_unpaid":
            return {
                "id": doc["id"],
                "number": doc["number"],
                "status": doc["status"],
                "paid": False,
                "resumed": True,
            }
        need(
            row["status"] == "channel_hold" and doc["status"] == "channel_hold",
            "Заказ больше не ожидает подтверждения канала",
            409,
        )
        need(
            one(
                c,
                "SELECT id FROM reservations WHERE order_id=? AND stage='payment_hold'",
                (doc["id"],),
            ),
            "Резерв канала потерян",
            409,
        )
        c.execute("DELETE FROM reservations WHERE order_id=?", (doc["id"],))
        commercial["payment_status"] = "not_connected"
        s.save_doc(c, doc, body, "new")
        result = s.reserve(c, u, doc["id"])
        need(
            result["status"] == "picking",
            "Не удалось выпустить складской отбор",
            409,
            "PAYMENT_HOLD_LOST",
        )
        c.execute(
            "UPDATE commerce_orders SET status='released_unpaid',updated=?,version=version+1 WHERE order_id=?",
            (now(), doc["id"]),
        )
        eid = s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {"paid": False, "online_payment_connected": False, "reason": reason},
        )
        s.emit(
            c,
            eid,
            doc["owner_id"],
            "commerce_order_accepted",
            {
                "order_id": doc["id"],
                "checkout_id": row["checkout_id"],
                "online_payment_connected": False,
            },
        )
        return {
            "id": doc["id"],
            "number": doc["number"],
            "status": result["status"],
            "task_id": result["task_id"],
            "paid": False,
        }
    if a == "commerce.payment.confirm":
        need(
            commercial.get("payment_policy") != "offline",
            "Онлайн-оплата для этого заказа не подключена",
            409,
            "PAYMENTS_DISABLED",
        )
        need(
            provider != "not_issued" and payment_id,
            "Нужны провайдер и подтверждённый идентификатор платежа",
        )
        amount = d.get("amount_minor")
        need(
            isinstance(amount, int)
            and not isinstance(amount, bool)
            and amount == row["amount_minor"]
            and d.get("currency", "RUB") == row["currency"],
            "Сумма или валюта платежа не совпадает",
            409,
            "PAYMENT_AMOUNT_MISMATCH",
        )
        need(
            d.get("verified") is True,
            "Платёж должен быть проверен серверным адаптером",
            409,
            "PAYMENT_NOT_VERIFIED",
        )
        old = one(
            c,
            "SELECT * FROM commerce_payment_events WHERE order_id=? AND kind='captured'",
            (doc["id"],),
        )
        if old:
            need(
                old["provider"] == provider
                and old["provider_id"] == payment_id
                and old["amount_minor"] == amount,
                "Заказ уже связан с другим платежом",
                409,
                "PAYMENT_CONFLICT",
            )
            return {
                "id": doc["id"],
                "number": doc["number"],
                "status": doc["status"],
                "paid": True,
                "resumed": True,
            }
        need(
            row["status"] == "awaiting_payment" and doc["status"] == "awaiting_payment",
            "Заказ отменён или больше не ожидает оплаты. Требуется сверка / возврат платежа.",
            409,
            "PAYMENT_ORDER_CLOSED",
        )
        held = records(
            c,
            "SELECT * FROM reservations WHERE order_id=? AND stage='payment_hold'",
            (doc["id"],),
        )
        need(held, "Резерв оплаты отсутствует", 409, "PAYMENT_HOLD_LOST")
        commercial.update(
            payment_status="paid",
            payment_id=payment_id,
            provider=provider,
            test=d.get("test") is True,
        )
        c.execute("DELETE FROM reservations WHERE order_id=?", (doc["id"],))
        s.save_doc(c, doc, body, "new")
        result = s.reserve(c, u, doc["id"])
        need(
            result["status"] == "picking",
            "После оплаты не удалось выпустить отбор; требуется сверка",
            409,
            "PAYMENT_HOLD_LOST",
        )
        eid = s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {
                "provider": provider,
                "payment_id": payment_id,
                "amount_minor": amount,
                "test": commercial["test"],
            },
        )
        c.execute(
            "INSERT INTO commerce_payment_events VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                uid("cp_"),
                doc["id"],
                provider,
                payment_id,
                "captured",
                amount,
                row["currency"],
                u["id"],
                now(),
                eid,
            ),
        )
        c.execute(
            "UPDATE commerce_orders SET status='paid',updated=?,version=version+1 WHERE order_id=?",
            (now(), doc["id"]),
        )
        s.emit(
            c,
            eid,
            doc["owner_id"],
            "commerce_payment_confirmed",
            {
                "order_id": doc["id"],
                "checkout_id": row["checkout_id"],
                "provider": provider,
                "payment_id": payment_id,
                "amount_minor": amount,
                "currency": row["currency"],
                "test": commercial["test"],
            },
        )
        return {
            "id": doc["id"],
            "number": doc["number"],
            "status": result["status"],
            "task_id": result["task_id"],
            "paid": True,
        }
    if a == "commerce.cancel":
        need(3 <= len(reason) <= 1000, "Укажите основание отмены")
        need(
            doc["status"] not in ("shipped", "return_requested", "returned"),
            "Переданное отправление возвращается отдельным процессом",
            409,
            "RETURN_REQUIRED",
        )
        result = s.execute(
            c,
            u,
            "order.cancel",
            {"id": doc["id"], "version": doc["version"], "reason": reason},
        )
        c.execute(
            "UPDATE commerce_orders SET status='cancel_requested',updated=?,version=version+1 WHERE order_id=?",
            (now(), doc["id"]),
        )
        return {
            "id": doc["id"],
            **result,
            "payment_status": commercial["payment_status"],
        }
    if a == "commerce.expire":
        need(
            row["status"] in ("awaiting_payment", "channel_hold")
            and doc["status"] in ("awaiting_payment", "channel_hold"),
            "Резерв канала уже закрыт",
            409,
        )
        need(
            datetime.fromisoformat(row["expires_at"]) <= datetime.now(timezone.utc),
            "Срок резерва ещё не истёк",
            409,
            "PAYMENT_HOLD_ACTIVE",
        )
        need(
            commercial.get("payment_policy") == "offline" or d.get("provider_checked") is True,
            "Перед освобождением резерва проверьте платёж у провайдера",
        )
        result = s.execute(
            c,
            u,
            "order.cancel",
            {
                "id": doc["id"],
                "reason": reason or "Срок оплаты истёк; провайдер проверен",
            },
        )
        c.execute(
            "UPDATE commerce_orders SET status='expired',updated=?,version=version+1 WHERE order_id=?",
            (now(), doc["id"]),
        )
        s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {
                "provider_checked": d.get("provider_checked") is True,
                "payment_policy": commercial.get("payment_policy"),
            },
        )
        return {"id": doc["id"], **result}
    if a == "commerce.refund.record":
        need(
            provider != "not_issued" and payment_id and d.get("verified") is True,
            "Нужен проверенный факт возврата денег",
        )
        amount = d.get("amount_minor")
        need(
            isinstance(amount, int) and not isinstance(amount, bool) and amount > 0,
            "Сумма возврата задаётся копейками",
        )
        need(
            one(
                c,
                "SELECT id FROM commerce_payment_events WHERE order_id=? AND kind='captured'",
                (doc["id"],),
            ),
            "Оплата заказа не подтверждена",
        )
        old = one(
            c,
            "SELECT * FROM commerce_payment_events WHERE order_id=? AND provider=? AND provider_id=? AND kind='refunded'",
            (doc["id"], provider, payment_id),
        )
        if old:
            need(
                old["amount_minor"] == amount,
                "Другой факт с тем же номером возврата",
                409,
                "PAYMENT_CONFLICT",
            )
            return {"id": doc["id"], "resumed": True}
        refunded = sum(
            x["amount_minor"]
            for x in records(
                c,
                "SELECT amount_minor FROM commerce_payment_events WHERE order_id=? AND kind='refunded'",
                (doc["id"],),
            )
        )
        need(
            refunded + amount <= row["amount_minor"],
            "Возврат превышает оплаченную сумму",
            409,
        )
        eid = s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {
                "provider": provider,
                "refund_id": payment_id,
                "amount_minor": amount,
                "reason": reason,
            },
        )
        c.execute(
            "INSERT INTO commerce_payment_events VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                uid("cp_"),
                doc["id"],
                provider,
                payment_id,
                "refunded",
                amount,
                row["currency"],
                u["id"],
                now(),
                eid,
            ),
        )
        commercial["refunded_minor"] = refunded + amount
        s.save_doc(c, doc, body)
        return {
            "id": doc["id"],
            "refunded_minor": refunded + amount,
            "stock_changed": False,
        }
    need(False, "Неизвестная команда торгового канала")


def catalog(s, u, query):
    with s.db.connect() as c:
        u = s.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (u["id"],)))
        need(
            s.permitted(u, "commerce.write"),
            "Нет доступа к каталогу торгового подключения",
            403,
        )
        owner = query.get("owner_id")
        wh = query.get("warehouse_id")
        s.scope(u, owner, wh)
        need(
            owner
            and wh
            and one(c, "SELECT id FROM owners WHERE id=?", (owner,))
            and one(c, "SELECT id FROM warehouses WHERE id=?", (wh,)),
            "Выберите клиента и склад",
        )
        limit = max(1, min(100, int(query.get("limit", 100))))
        items = []
        found = records(
            c,
            "SELECT * FROM products WHERE owner_id=? AND active=1 AND type<>'service'AND id>? ORDER BY id LIMIT ?",
            (owner, query.get("after", ""), limit + 1),
        )
        from app.modules.catalog.catalog import product_data
        from datetime import date

        for p in found[:limit]:
            available = dec(0)
            cutoff = (date.today() + timedelta(days=p["min_days"])).isoformat()
            cursor = c.execute(
                "SELECT st.id,st.quantity FROM stock st JOIN locations l ON l.id=st.location_id WHERE st.owner_id=? AND st.warehouse_id=? AND st.product_id=? AND st.state='stock'AND st.quality='useful'AND l.blocked=0 AND l.kind<>'virtual'AND(st.expiry=''OR st.expiry>=?)AND NOT EXISTS(SELECT 1 FROM inventory_locks q WHERE q.owner_id=st.owner_id AND q.location_id=st.location_id)",
                (owner, wh, p["id"], cutoff),
            )
            while True:
                batch = cursor.fetchmany(500)
                if not batch:
                    break
                for stock in batch:
                    available += max(dec(0), s.free(c, stock["id"]))
            product = product_data(p)
            items.append(
                {
                    **{
                        k: product[k]
                        for k in (
                            "id",
                            "sku",
                            "name",
                            "unit",
                            "type",
                            "tracking",
                            "barcodes",
                            "attributes",
                            "profile",
                            "version",
                        )
                    },
                    "available": qty(available),
                    "warehouse_id": wh,
                    "owner_id": owner,
                    "photos": records(
                        c,
                        "SELECT id,sha256,name,mime FROM media WHERE entity_type='product'AND entity_id=? AND category='photo'AND archived=0 ORDER BY created,id",
                        (p["id"],),
                    ),
                }
            )
        return {
            "items": items,
            "next": found[limit - 1]["id"] if len(found) > limit else None,
        }


def context(s, u):
    with s.db.connect() as c:
        u = s.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (u["id"],)))
        need(s.permitted(u, "commerce.write"), "Нет доступа к торговому подключению", 403)
        return {
            "scope_explicit": bool(u["owners"] and u["warehouses"]),
            "principal": {"id": u["id"], "name": u["name"], "role": u["role"]},
            "owners": [
                r
                for r in records(c, "SELECT * FROM owners")
                if not u["owners"] or r["id"] in u["owners"]
            ],
            "warehouses": [
                r
                for r in records(c, "SELECT * FROM warehouses")
                if not u["warehouses"] or r["id"] in u["warehouses"]
            ],
            "offline_fulfillment": s.permitted(u, "commerce.offline"),
        }


def status(s, u, ident):
    with s.db.connect() as c:
        u = s.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (u["id"],)))
        need(s.permitted(u, "commerce.write"), "Нет доступа к торговому подключению", 403)
        row, doc = load(s, c, u, {"id": ident})
        returns = []
        for returned in records(
            c,
            "SELECT d.id,d.number,d.status,d.version,d.body,r.external_id,r.return_barcode FROM documents d LEFT JOIN return_cases r ON r.return_id=d.id WHERE d.kind='return'AND d.id IN(SELECT return_id FROM commerce_return_links WHERE order_id=?)",
            (doc["id"],),
        ):
            body = json.loads(returned.pop("body"))
            returned["actual_lines"] = (
                [{k: x[k] for k in ("product_id", "quantity")} for x in body.get("lines", [])]
                if returned["status"] == "completed"
                else []
            )
            returned["shortages"] = body.get("shortages", [])
            returned["empty_parcel"] = returned["status"] == "completed" and bool(
                body.get("empty_parcel_confirmed")
            )
            returned["money_refunded"] = False
            returns.append(returned)
        return {
            "id": doc["id"],
            "number": doc["number"],
            "status": doc["status"],
            "version": doc["version"],
            "schema_version": 2,
            "owner_id": doc["owner_id"],
            "warehouse_id": doc["warehouse_id"],
            "lines": [
                {"product_id": line["product_id"], "quantity": line["quantity"]}
                for line in doc["body"].get("lines", [])
            ],
            "commerce_status": row["status"],
            "shipped_lines": doc["body"].get(
                "shipped_lines",
                doc["body"].get("lines", [])
                if doc["status"] in ("shipped", "return_requested", "returned")
                else [],
            ),
            "partial_shipment": bool(doc["body"].get("shipped_lines"))
            and doc["status"] not in ("shipped", "return_requested", "returned"),
            "commerce": doc["body"]["commerce"],
            "parcels": records(
                c,
                "SELECT id,barcode,weight_g,boxes,status FROM parcels WHERE order_id=? AND status<>'invalid' ORDER BY created,id",
                (doc["id"],),
            ),
            "returns": returns,
        }
