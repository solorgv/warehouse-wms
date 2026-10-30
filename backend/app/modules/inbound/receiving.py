"""Inbound lifecycle, tenant-bound parties, QC provenance and bounded registers."""

import copy, json, re
from datetime import datetime, timezone, date, timedelta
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

STAGES = {
    "closure_review": "Согласование завершения",
    "planned": "Запланирована",
    "scheduled": "Назначено прибытие",
    "arrived": "Прибыла",
    "unloading": "Разгрузка",
    "receiving": "Приёмка и размещение",
    "quality": "Контроль качества",
    "identification": "Ожидает идентификации",
    "hold": "Приостановлена",
    "completed": "Завершена",
    "canceled": "Отменена",
}
NEXT = {
    "planned": {"scheduled", "arrived"},
    "scheduled": {"arrived"},
    "arrived": {"unloading", "receiving"},
    "unloading": {"receiving"},
}
CONFIG = (
    "expected_at",
    "priority",
    "dock_code",
    "quality_required",
    "require_arrival",
    "importer_id",
    "supplier_id",
    "transport_reference",
    "invoice_reference",
    "customs_reference",
    "origin_country",
    "notes",
    "dataset_id",
)


def stage(doc, body=None):
    body = body or json.loads(doc["body"])
    return body.get("inbound", {}).get("stage") or {
        "expected": "planned",
        "receiving": "receiving",
        "partial": "receiving",
        "review": "quality",
        "completed": "completed",
        "canceled": "canceled",
    }.get(doc["status"], "planned")


def party(s, c, u, ident, owner, kind):
    if not ident:
        return None
    row = one(c, "SELECT * FROM counterparties WHERE id=?", (ident,))
    need(row, "Контрагент не найден", 404)
    s.scope(u, row["owner_id"])
    need(
        row["owner_id"] == owner,
        "Контрагент принадлежит другому клиенту",
        403,
        "FORBIDDEN_CONTEXT",
    )
    need(
        row["active"] and kind in json.loads(row["types"]),
        "Контрагент не активен или имеет другую роль",
    )
    return {k: row[k] for k in ("id", "code", "name", "legal_name", "country", "version")} | {
        "details": json.loads(row["body"])
    }


def prepare(s, c, u, d, old=None):
    supplied = d.get("inbound", {})
    need(isinstance(supplied, dict), "Параметры поставки должны быть объектом")
    config = {k: supplied.get(k, d.get(k, "")) for k in CONFIG}
    config["priority"] = int(config.get("priority") or 0)
    need(config["priority"] in (0, 1, 2), "Неизвестный приоритет")
    for key in ("quality_required", "require_arrival"):
        value = config.get(key) or False
        need(value in (True, False, 0, 1), "Некорректный флаг " + key)
        config[key] = bool(value)
    for key, limit in (
        ("dock_code", 100),
        ("transport_reference", 200),
        ("invoice_reference", 200),
        ("customs_reference", 200),
        ("origin_country", 2),
        ("notes", 5000),
        ("dataset_id", 100),
    ):
        config[key] = str(config[key] or "").strip()
        need(len(config[key]) <= limit, "Слишком длинное поле " + key)
    if config["origin_country"]:
        config["origin_country"] = config["origin_country"].upper()
        need(
            re.fullmatch("[A-Z]{2}", config["origin_country"]),
            "Страна поставки: двухбуквенный код",
        )
    config["expected_at"] = str(config["expected_at"] or "")
    if config["expected_at"]:
        try:
            timestamp = datetime.fromisoformat(config["expected_at"].replace("Z", "+00:00"))
            need(timestamp.tzinfo, "Плановое время должно содержать часовой пояс")
            config["expected_at"] = timestamp.astimezone(timezone.utc).isoformat(timespec="seconds")
        except ValueError:
            need(False, "Некорректное плановое время")
    for kind in ("importer", "supplier"):
        ident = config[kind + "_id"] or None
        config[kind + "_id"] = ident
        config[kind] = party(s, c, u, ident, d["owner_id"], kind)
    config["stage"] = stage(old) if old else "planned"
    for key in ("arrival_at", "receiving_at", "completed_at"):
        config[key] = json.loads(old["body"]).get("inbound", {}).get(key, "") if old else ""
    d["inbound"] = config
    for key in CONFIG:
        d.pop(key, None)
    return config


def sync(c, doc, body):
    meta = body.get("inbound", {})
    st = stage(doc, body)
    c.execute(
        "INSERT INTO receipt_profiles VALUES(?,?,?,?,?,?,?,?,?,?)ON CONFLICT(document_id)DO UPDATE SET importer_id=excluded.importer_id,supplier_id=excluded.supplier_id,stage=excluded.stage,expected_at=excluded.expected_at,priority=excluded.priority,dock_code=excluded.dock_code,quality_required=excluded.quality_required,require_arrival=excluded.require_arrival,dataset_id=excluded.dataset_id",
        (
            doc["id"],
            meta.get("importer_id"),
            meta.get("supplier_id"),
            st,
            meta.get("expected_at", ""),
            int(meta.get("priority", 0)),
            meta.get("dock_code", ""),
            int(meta.get("quality_required", False)),
            int(meta.get("require_arrival", False)),
            meta.get("dataset_id", ""),
        ),
    )
    totals = {}
    for line in body.get("lines", []):
        totals[line["product_id"]] = totals.get(line["product_id"], dec(0)) + dec(line["quantity"])
    c.execute("DELETE FROM receipt_line_index WHERE document_id=?", (doc["id"],))
    for product, amount in totals.items():
        c.execute(
            "INSERT INTO receipt_line_index VALUES(?,?,?)",
            (doc["id"], product, qty(amount)),
        )


def backfill(c):
    # Projection only: preserve old document bodies, versions and immutable history.
    for doc in records(
        c,
        "SELECT d.* FROM documents d LEFT JOIN receipt_profiles p ON p.document_id=d.id WHERE d.kind='receipt'AND p.document_id IS NULL",
    ):
        sync(c, doc, json.loads(doc["body"]))
    from app.modules.inbound.closure import backfill as facts_backfill

    facts_backfill(c)


def physical_complete(c, doc, body, ignore_unknown=None):
    posted = body.get("posted", {})
    totals = {}
    for line in body.get("lines", []):
        totals[line["product_id"]] = totals.get(line["product_id"], dec(0)) + dec(line["quantity"])
    from app.modules.inbound.closure import accepted

    shortages = accepted(c, doc, body)
    if not totals or any(
        dec(posted.get(pid, 0)) + shortages.get(pid, dec(0)) < amount
        for pid, amount in totals.items()
    ):
        return False
    query = "SELECT id FROM unknown_items WHERE receipt_id=? AND status IN('awaiting_identification','identified')"
    args = [doc["id"]]
    if ignore_unknown:
        query += " AND id<>?"
        args.append(ignore_unknown)
    return not one(c, query, tuple(args))


def pending_qc(c, document=None, stock=None):
    field, value = ("document_id", document) if document else ("stock_id", stock)
    return [
        r
        for r in records(
            c,
            "SELECT * FROM receipt_qc_items WHERE "
            + field
            + "=? AND status IN('pending','partial')",
            (value,),
        )
        if dec(r["quantity"]) > dec(r["reviewed"])
    ]


def full_ready(c, doc, body, ignore_unknown=None):
    return physical_complete(c, doc, body, ignore_unknown) and not pending_qc(c, document=doc["id"])


def before_post(s, c, u, doc, body, lines):
    meta = body.setdefault("inbound", {"stage": stage(doc, body)})
    current = stage(doc, body)
    need(
        current not in ("hold", "canceled", "completed", "quality", "closure_review"),
        "Поставка остановлена, закрыта или ожидает контроля",
        409,
        "RECEIPT_STAGE_BLOCKED",
    )
    if meta.get("require_arrival"):
        need(
            current in ("receiving", "identification"),
            "Сначала подтвердите прибытие и начало приёмки",
            409,
            "ARRIVAL_REQUIRED",
        )
    if not meta.get("arrival_at"):
        meta["arrival_at"] = now()
    if not meta.get("receiving_at"):
        meta["receiving_at"] = now()
    meta["stage"] = "receiving"
    if meta.get("quality_required"):
        for line in lines:
            line["state"] = "quarantine"


def finalize(c, doc, body, event_id=None):
    meta = body.setdefault("inbound", {"stage": stage(doc, body)})
    if event_id:
        from app.modules.inbound.closure import link

        link(c, doc["id"], event_id)
    if meta.get("quality_required") and event_id:
        for row in records(
            c,
            "SELECT id,to_id,quantity FROM movements WHERE event_id=? AND to_id<>''",
            (event_id,),
        ):
            c.execute(
                "INSERT OR IGNORE INTO receipt_qc_items(id,document_id,movement_id,stock_id,quantity,created,updated)VALUES(?,?,?,?,?,?,?)",
                (
                    uid("rqc_"),
                    doc["id"],
                    row["id"],
                    row["to_id"],
                    row["quantity"],
                    now(),
                    now(),
                ),
            )
    complete = physical_complete(c, doc, body)
    pending = pending_qc(c, document=doc["id"])
    if complete and not pending:
        meta["stage"] = "completed"
        meta["completed_at"] = now()
        return "completed"
    if complete and pending:
        meta["stage"] = "quality"
        return "review"
    totals = {}
    for line in body.get("lines", []):
        totals[line["product_id"]] = totals.get(line["product_id"], dec(0)) + dec(line["quantity"])
    all_posted = all(
        dec(body.get("posted", {}).get(pid, 0)) >= amount for pid, amount in totals.items()
    )
    meta["stage"] = "identification" if all_posted else "receiving"
    return "partial"


def detail(s, u, ident):
    with s.db.connect() as c:
        doc = s.get(c, "documents", ident, u)
        need(
            doc["kind"] == "receipt" and s.permitted(u, "receipt.read"),
            "Нет доступа к поставке",
            403,
        )
        body = json.loads(doc["body"])
        meta = body.get("inbound", {})
        rows = records(
            c,
            "SELECT q.*,s.product_id,s.location_id,s.lot,s.expiry,s.serial,s.mark_raw,s.quality,s.state,p.sku,p.name,p.unit,l.code AS location_code FROM receipt_qc_items q JOIN stock s ON s.id=q.stock_id JOIN products p ON p.id=s.product_id JOIN locations l ON l.id=s.location_id WHERE q.document_id=? ORDER BY q.id LIMIT 501",
            (ident,),
        )
        more = len(rows) > 500
        rows = rows[:500]
        events = records(
            c,
            "SELECT id,action,user_id,details,created FROM events WHERE object_id=? ORDER BY created DESC,id DESC LIMIT 100",
            (ident,),
        )
        for event in events:
            event["details"] = json.loads(event["details"])
        actual = (
            records(
                c,
                "SELECT s.product_id,s.lot,s.expiry,s.serial,s.mark_raw,s.lpn,s.quality,s.state,m.quantity AS received_quantity,p.sku,p.name,p.unit,l.code AS location_code FROM receipt_movements r JOIN movements m ON m.id=r.movement_id JOIN stock s ON s.id=m.to_id JOIN products p ON p.id=s.product_id JOIN locations l ON l.id=s.location_id WHERE r.document_id=? AND r.active=1 ORDER BY m.id LIMIT 501",
                (ident,),
            )
            if s.permitted(u, "stock.read")
            else []
        )
        unknown = (
            records(
                c,
                "SELECT id,number,incoming_code,quantity,unit,status,description FROM unknown_items WHERE receipt_id=? ORDER BY created,id LIMIT 100",
                (ident,),
            )
            if s.permitted(u, "unknown.read")
            else []
        )
        from app.modules.inbound.closure import history

        return {
            "id": ident,
            "version": doc["version"],
            "status": doc["status"],
            "stage": stage(doc, body),
            "inbound": meta,
            "qc_items": rows
            if s.permitted(u, "quality.write") or s.permitted(u, "stock.read")
            else [],
            "qc_truncated": more,
            "actual": actual[:500],
            "actual_truncated": len(actual) > 500,
            "unknown": unknown,
            "history": events,
            "posted": body.get("posted", {}),
            "lines": body.get("lines", []),
            "stage_labels": STAGES,
            "closures": history(c, ident),
        }


def command(s, c, u, a, d):
    if a == "counterparty.save":
        owner = d.get("owner_id")
        s.scope(u, owner)
        need(one(c, "SELECT id FROM owners WHERE id=?", (owner,)), "Выберите владельца")
        ident = d.get("id") or uid("party_")
        old = one(c, "SELECT * FROM counterparties WHERE id=?", (ident,))
        if d.get("id"):
            need(old, "Контрагент не найден", 404)
            s.scope(u, old["owner_id"])
            need(old["owner_id"] == owner, "Нельзя менять владельца контрагента")
            need(
                int(d.get("version", -1)) == old["version"],
                "Контрагент уже изменён",
                409,
                "VERSION_CONFLICT",
            )
        fields = {k: str(d.get(k, "")).strip() for k in ("code", "name", "legal_name", "country")}
        need(
            fields["code"]
            and len(fields["code"]) <= 100
            and fields["name"]
            and len(fields["name"]) <= 200,
            "Укажите код и наименование",
        )
        fields["legal_name"] = fields["legal_name"] or fields["name"]
        need(len(fields["legal_name"]) <= 500, "Юридическое название до 500 знаков")
        fields["country"] = fields["country"].upper()
        need(re.fullmatch("[A-Z]{2}", fields["country"]), "Страна: двухбуквенный код")
        types = d.get("types", [])
        need(
            isinstance(types, list) and types and set(types) <= {"importer", "supplier", "carrier"},
            "Укажите роли контрагента",
        )
        need(
            not one(
                c,
                "SELECT id FROM counterparties WHERE owner_id=? AND code=? AND id<>?",
                (owner, fields["code"], ident),
            ),
            "Код контрагента уже используется у этого клиента",
            409,
            "COUNTERPARTY_CODE_EXISTS",
        )
        body = {
            key: str(d.get("body", {}).get(key, "")).strip()
            for key in (
                "tax_id",
                "registration_id",
                "address",
                "contact",
                "email",
                "phone",
                "notes",
            )
        }
        need(
            all(len(value) <= 2000 for value in body.values()),
            "Слишком длинные реквизиты",
        )
        values = (
            owner,
            fields["code"],
            fields["name"],
            fields["legal_name"],
            fields["country"],
            dumps(sorted(set(types))),
            dumps(body),
            int(bool(d.get("active", True))),
        )
        if old:
            c.execute(
                "UPDATE counterparties SET owner_id=?,code=?,name=?,legal_name=?,country=?,types=?,body=?,active=?,version=version+1,updated=? WHERE id=?",
                values + (now(), ident),
            )
        else:
            c.execute(
                "INSERT INTO counterparties VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (ident,) + values + (1, now(), now()),
            )
        s.event(
            c,
            u,
            a,
            ident,
            owner,
            details={
                "code": fields["code"],
                "types": types,
                "version": old["version"] + 1 if old else 1,
            },
        )
        return {"id": ident, "version": old["version"] + 1 if old else 1}
    if a not in (
        "receipt.plan",
        "receipt.stage",
        "receipt.start",
        "receipt.hold",
        "receipt.resume",
        "receipt.cancel",
        "receipt.qc",
    ):
        return None
    doc = s.get(c, "documents", d.get("id"), u)
    need(doc["kind"] == "receipt", "Это не поставка")
    need(
        doc["version"] == int(d.get("version", -1)),
        "Поставка уже изменилась: обновите карточку",
        409,
        "VERSION_CONFLICT",
    )
    body = json.loads(doc["body"])
    meta = body.setdefault("inbound", {"stage": stage(doc, body)})
    current = stage(doc, body)
    reason = str(d.get("reason", "")).strip()
    need(3 <= len(reason) <= 1000, "Укажите основание (3–1000 знаков)")
    before = copy.deepcopy(meta)
    need(
        current != "closure_review",
        "Поставка ожидает согласования завершения: сначала отклоните или отзовите запрос",
        409,
        "CLOSURE_PENDING",
    )
    if a == "receipt.plan":
        need(
            current in ("planned", "scheduled") and not body.get("posted"),
            "План меняется только до физического поступления",
            409,
        )
        ls = d.get("lines", body.get("lines"))
        s.lines(c, u, {"owner_id": doc["owner_id"], "lines": ls})
        payload = {
            "owner_id": doc["owner_id"],
            "inbound": {**meta, **d.get("inbound", {})},
        }
        prepare(s, c, u, payload, doc)
        body["inbound"] = payload["inbound"]
        body["lines"] = ls
        body["reference"] = str(d.get("reference", body.get("reference", "")))[:500]
    elif a == "receipt.start":
        need(
            current in ("arrived", "unloading"),
            "Начать приёмку можно только после подтверждённого прибытия. Обновите поставку.",
            409,
            "RECEIPT_START_BLOCKED",
        )
        need(
            d.get("physical_confirmed") is True,
            "Подтвердите фактическое начало работы с прибывшим грузом",
            409,
            "PHYSICAL_CONFIRMATION_REQUIRED",
        )
        # Starting work does not post stock, alter the plan or release quarantine.
        meta["stage"] = "receiving"
        meta["receiving_at"] = now()
        meta["receiving_started_by"] = u["id"]
        doc["status"] = "receiving"
    elif a == "receipt.stage":
        requested = d.get("stage")
        need(
            requested in NEXT.get(current, set()),
            "Недопустимый переход этапа",
            409,
            "INVALID_TRANSITION",
        )
        if requested == "scheduled":
            need(meta.get("expected_at"), "Сначала укажите плановое время прибытия")
        meta["stage"] = requested
        if requested == "arrived":
            meta["arrival_at"] = now()
        if requested == "receiving":
            meta["receiving_at"] = now()
            doc["status"] = "receiving"
    elif a == "receipt.hold":
        need(
            current not in ("completed", "canceled", "hold"),
            "Эту поставку нельзя приостановить",
            409,
        )
        meta.update(
            {
                "previous_stage": current,
                "hold_reason": reason,
                "stage": "hold",
                "held_at": now(),
            }
        )
    elif a == "receipt.resume":
        need(current == "hold", "Поставка не приостановлена")
        meta["stage"] = meta.get("previous_stage", "planned")
        meta["resumed_at"] = now()
        meta["hold_reason"] = ""
    elif a == "receipt.cancel":
        need(
            current in ("planned", "scheduled") and not body.get("posted"),
            "После физического поступления нужна складская процедура возврата",
            409,
            "PHYSICAL_RECEIPT_EXISTS",
        )
        need(
            not one(
                c,
                "SELECT id FROM unknown_items WHERE receipt_id=? AND status IN('awaiting_identification','identified','converted')",
                (doc["id"],),
            ),
            "Есть физическое неопознанное поступление",
            409,
            "PHYSICAL_RECEIPT_EXISTS",
        )
        meta["stage"] = "canceled"
        doc["status"] = "canceled"
        need(
            not any(
                json.loads(row["body"]).get("lines")
                for row in records(
                    c,
                    "SELECT body FROM scan_sessions WHERE document_id=? AND status='open'",
                    (doc["id"],),
                )
            ),
            "В сессии ТСД уже есть физические сканы: сначала разберите их",
            409,
            "PHYSICAL_SCAN_EXISTS",
        )
        c.execute(
            "UPDATE scan_sessions SET status='canceled',updated=?,version=version+1 WHERE document_id=? AND status='open'",
            (now(), doc["id"]),
        )
    elif a == "receipt.qc":
        need(
            current not in ("hold", "canceled", "completed"),
            "Контроль недоступен на этом этапе",
            409,
            "RECEIPT_STAGE_BLOCKED",
        )
        decisions = d.get("decisions", [])
        need(
            isinstance(decisions, list) and 0 < len(decisions) <= 500,
            "Добавьте от 1 до 500 решений",
        )
        need(
            len({x.get("id") for x in decisions}) == len(decisions),
            "Повтор строки контроля",
        )
        eid = s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {"reason": reason, "decisions": decisions},
        )
        actual = []
        for decision in decisions:
            item = one(
                c,
                "SELECT * FROM receipt_qc_items WHERE id=? AND document_id=?",
                (decision.get("id"), doc["id"]),
            )
            need(
                item and item["status"] in ("pending", "partial"),
                "Строка уже проверена или не относится к поставке",
                409,
            )
            amount = positive(decision.get("quantity"))
            need(
                amount <= dec(item["quantity"]) - dec(item["reviewed"]),
                "Количество превышает остаток контроля",
            )
            stock = s.get(c, "stock", item["stock_id"], u)
            need(
                stock["state"] == "quarantine",
                "Фонд изменился вне контроля: требуется разбор расхождения",
                409,
                "QC_STOCK_CHANGED",
            )
            quality = decision.get("quality", "useful")
            state = decision.get("state", "stock")
            need(
                quality in ("useful", "defective")
                and state in ("stock", "quarantine", "long_storage"),
                "Недопустимое решение контроля",
            )
            from app.modules.quality.inspections import guard_use, record_use

            act_id = guard_use(
                s,
                c,
                u,
                doc,
                "inbound",
                stock["product_id"],
                item["id"],
                amount,
                decision.get("act_id"),
                quality,
            )
            target = s.relocate(
                c,
                u,
                stock["id"],
                amount,
                stock["location_id"],
                eid,
                "Контроль качества поставки",
                qc_receipt=doc["id"],
                quality=quality,
                state=state,
            )
            record_use(c, act_id, doc, item["id"], amount, a, eid)
            reviewed = dec(item["reviewed"]) + amount
            c.execute(
                "UPDATE receipt_qc_items SET reviewed=?,status=?,version=version+1,updated=? WHERE id=?",
                (
                    qty(reviewed),
                    "reviewed" if reviewed == dec(item["quantity"]) else "partial",
                    now(),
                    item["id"],
                ),
            )
            from app.modules.integration.exchange import actual_stock

            actual.append(actual_stock(c, s.get(c, "stock", target, u), qty(amount)))
        status = finalize(c, doc, body)
        s.save_doc(c, doc, body, status)
        s.emit(
            c,
            eid,
            doc["owner_id"],
            "goods_supply_quality",
            {
                "document_id": doc["id"],
                "final": status == "completed",
                "decisions": decisions,
                "lines": actual,
                "inbound": body["inbound"],
                "posted": body.get("posted", {}),
            },
        )
        return {"id": doc["id"], "status": status, "stage": meta["stage"]}
    s.save_doc(c, doc, body, doc["status"])
    s.event(
        c,
        u,
        a,
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {"reason": reason, "before": before, "after": body["inbound"]},
    )
    return {"id": doc["id"], "status": doc["status"], "stage": body["inbound"]["stage"]}


def parties(s, u, query):
    need(s.permitted(u, "party.read"), "Нет доступа к контрагентам", 403)
    where = "1=1"
    args = []
    if query.get("owner_id"):
        s.scope(u, query["owner_id"])
        where += " AND owner_id=?"
        args.append(query["owner_id"])
    elif u["owners"]:
        where += " AND owner_id IN(" + ",".join("?" for _ in u["owners"]) + ")"
        args.extend(u["owners"])
    if query.get("search"):
        where += " AND(lower(name) LIKE lower(?)OR lower(code) LIKE lower(?)OR lower(legal_name) LIKE lower(?))"
        args.extend(["%" + str(query["search"])[:200] + "%"] * 3)
    with s.db.connect() as c:
        rows = records(
            c,
            "SELECT * FROM counterparties WHERE " + where + " ORDER BY name,id LIMIT 501",
            tuple(args),
        )
        more = len(rows) > 500
        rows = rows[:500]
        for row in rows:
            row["types"] = json.loads(row["types"])
            row["body"] = json.loads(row["body"])
        return {"items": rows, "truncated": more}


def browse(s, u, query):
    need(s.permitted(u, "receipt.read"), "Нет доступа к поставкам", 403)
    conditions = ["d.kind='receipt'"]
    args = []
    for field, allowed in (
        ("owner_id", u["owners"]),
        ("warehouse_id", u["warehouses"]),
    ):
        value = query.get(field)
        if value:
            s.scope(
                u,
                value if field == "owner_id" else None,
                value if field == "warehouse_id" else None,
            )
            conditions.append("d." + field + "=?")
            args.append(value)
        elif allowed:
            conditions.append("d." + field + " IN(" + ",".join("?" for _ in allowed) + ")")
            args.extend(allowed)
    for field in ("importer_id", "supplier_id", "dataset_id"):
        if query.get(field):
            conditions.append("p." + field + "=?")
            args.append(query[field])
    if query.get("search"):
        term = "%" + str(query["search"])[:200] + "%"
        conditions.append(
            "(lower(d.number) LIKE lower(?)OR lower(d.body) LIKE lower(?)OR lower(i.name) LIKE lower(?)OR lower(v.name) LIKE lower(?)OR EXISTS(SELECT 1 FROM receipt_line_index x JOIN products pr ON pr.id=x.product_id WHERE x.document_id=d.id AND(lower(pr.sku) LIKE lower(?)OR lower(pr.name) LIKE lower(?))))"
        )
        args.extend([term] * 6)
    if query.get("priority") is not None and query.get("priority") != "":
        conditions.append("p.priority=?")
        args.append(int(query["priority"]))
    for field, operator in (("date_from", ">="), ("date_to", "<")):
        if query.get(field):
            day = date.fromisoformat(query[field])
            day = day + timedelta(days=1) if field == "date_to" else day
            conditions.append("p.expected_at" + operator + "?")
            args.append(day.isoformat() + "T00:00:00+00:00")
    base = " AND ".join(conditions)
    stage_sql = "COALESCE(p.stage,CASE d.status WHEN 'completed'THEN 'completed'WHEN 'canceled'THEN 'canceled'WHEN 'review'THEN 'quality'WHEN 'partial'THEN 'receiving'WHEN 'receiving'THEN 'receiving'ELSE 'planned'END)"
    joins = " FROM documents d LEFT JOIN receipt_profiles p ON p.document_id=d.id LEFT JOIN counterparties i ON i.id=p.importer_id LEFT JOIN counterparties v ON v.id=p.supplier_id "
    with s.db.connect() as c:
        dataset_args = []
        dataset_where = ["d.kind='receipt'", "p.dataset_id<>''"]
        for field, allowed in (
            ("owner_id", u["owners"]),
            ("warehouse_id", u["warehouses"]),
        ):
            value = query.get(field)
            if value:
                dataset_where.append("d." + field + "=?")
                dataset_args.append(value)
            elif allowed:
                dataset_where.append("d." + field + " IN(" + ",".join("?" for _ in allowed) + ")")
                dataset_args.extend(allowed)
        datasets = records(
            c,
            "SELECT p.dataset_id,count(*)AS count FROM receipt_profiles p JOIN documents d ON d.id=p.document_id WHERE "
            + " AND ".join(dataset_where)
            + " GROUP BY p.dataset_id ORDER BY p.dataset_id LIMIT 50",
            tuple(dataset_args),
        )
        counts = {
            r["stage"]: r["n"]
            for r in records(
                c,
                "SELECT "
                + stage_sql
                + " AS stage,count(*)AS n"
                + joins
                + "WHERE "
                + base
                + " GROUP BY "
                + stage_sql,
                tuple(args),
            )
        }
        if query.get("stage"):
            need(query["stage"] in STAGES, "Неизвестный этап")
            conditions.append(stage_sql + "=?")
            args.append(query["stage"])
        if query.get("status"):
            conditions.append("d.status=?")
            args.append(query["status"])
        filtered = " AND ".join(conditions)
        total = one(c, "SELECT count(*)AS n" + joins + "WHERE " + filtered, tuple(args))["n"]
        before = query.get("before")
        if before:
            need(
                isinstance(before, str) and len(before) <= 200 and "|" in before,
                "Неверный курсор",
            )
            stamp, ident = before.split("|", 1)
            conditions.append("(d.created<? OR(d.created=? AND d.id<?))")
            args.extend((stamp, stamp, ident))
        limit = int(query.get("limit", 50))
        need(1 <= limit <= 100, "Размер страницы 1–100")
        rows = records(
            c,
            "SELECT d.*,i.name AS importer_name,v.name AS supplier_name,"
            + stage_sql
            + " AS stage"
            + joins
            + "WHERE "
            + " AND ".join(conditions)
            + " ORDER BY d.created DESC,d.id DESC LIMIT ?",
            (*args, limit + 1),
        )
        more = len(rows) > limit
        rows = rows[:limit]
        for row in rows:
            row["body"] = json.loads(row["body"])
            totals = {}
            units = {}
            complete_lines = 0
            line_totals = {}
            for line in row["body"].get("lines", []):
                line_totals[line["product_id"]] = line_totals.get(line["product_id"], dec(0)) + dec(
                    line["quantity"]
                )
            for pid, amount in line_totals.items():
                product = one(c, "SELECT unit FROM products WHERE id=?", (pid,))
                unit = product["unit"]
                received = dec(row["body"].get("posted", {}).get(pid, 0))
                entry = units.setdefault(unit, {"planned": dec(0), "received": dec(0)})
                entry["planned"] += amount
                entry["received"] += received
                complete_lines += received >= amount
            row["progress"] = {
                "lines": len(line_totals),
                "completed_lines": complete_lines,
                "by_unit": {
                    unit: {key: qty(value) for key, value in entry.items()}
                    for unit, entry in units.items()
                },
            }
        return {
            "items": rows,
            "total": total,
            "stage_counts": counts,
            "stage_labels": STAGES,
            "datasets": datasets,
            "next": rows[-1]["created"] + "|" + rows[-1]["id"] if more and rows else None,
            "limit": limit,
        }
