"""Unidentified physical goods stay outside SKU stock until confirmed conversion."""

import json
from decimal import Decimal
from app.infrastructure.persistence.sqlite import (
    one,
    records,
    dumps,
    uid,
    now,
    qty,
    dec,
)
from app.shared.errors import need
from app.shared.validation import positive

OPEN = ("awaiting_identification", "identified")


def get_unknown(s, c, u, ident, version=None):
    row = one(c, "SELECT * FROM unknown_items WHERE id=?", (ident,))
    need(row, "Объект идентификации не найден", 404)
    s.scope(u, row["owner_id"], row["warehouse_id"])
    if not row["owner_id"]:
        need(s.permitted(u, "unknown.unassigned"), "Владелец ещё не определён", 403)
    if version is not None:
        need(
            int(version) == row["version"],
            "Карточка идентификации изменена",
            409,
            "VERSION_CONFLICT",
        )
    return row


def list_unknown(s, c, u, filters=None, location_ids=None, limit=100):
    need(s.permitted(u, "unknown.read"), "Нет доступа к идентификации", 403)
    filters = filters or {}
    conditions = []
    args = []
    for field, allowed in (
        ("owner_id", u["owners"]),
        ("warehouse_id", u["warehouses"]),
    ):
        value = filters.get(field)
        if value:
            s.scope(
                u,
                value if field == "owner_id" else None,
                value if field == "warehouse_id" else None,
            )
            conditions.append(field + "=?")
            args.append(value)
        elif allowed:
            conditions.append(
                "("
                + field
                + " IN("
                + ",".join("?" for _ in allowed)
                + ")"
                + (
                    " OR owner_id IS NULL"
                    if field == "owner_id" and s.permitted(u, "unknown.unassigned")
                    else ""
                )
                + ")"
            )
            args.extend(allowed)
    if not s.permitted(u, "unknown.unassigned"):
        conditions.append("owner_id IS NOT NULL")
    if location_ids:
        conditions.append("location_id IN(" + ",".join("?" for _ in location_ids) + ")")
        args.extend(location_ids)
    if filters.get("status"):
        conditions.append("status=?")
        args.append(filters["status"])
    if filters.get("open_only"):
        conditions.append("status IN('awaiting_identification','identified')")
    if filters.get("search"):
        value = "%" + str(filters["search"])[:200] + "%"
        conditions.append(
            "(lower(incoming_code) LIKE lower(?) OR lower(number) LIKE lower(?) OR lower(description) LIKE lower(?))"
        )
        args.extend((value, value, value))
    before = filters.get("before")
    if before:
        need(len(before) <= 200 and "|" in before, "Неверный курсор")
        stamp, ident = before.split("|", 1)
        conditions.append("(created<? OR(created=? AND id<?))")
        args.extend((stamp, stamp, ident))
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    rows = records(
        c,
        "SELECT * FROM unknown_items" + where + " ORDER BY created DESC,id DESC LIMIT ?",
        (*args, min(100, max(1, limit)) + 1),
    )
    more = len(rows) > limit
    rows = rows[:limit]
    for row in rows:
        for field in (
            "observed_barcodes",
            "owner_candidates",
            "proposal",
            "conversion",
        ):
            row[field] = json.loads(row[field])
        if not s.permitted(u, "unknown.assign"):
            row.pop("owner_candidates", None)
    return {
        "items": rows,
        "next": rows[-1]["created"] + "|" + rows[-1]["id"] if more and rows else None,
    }


def occupancy(c, location, exclude=None):
    rows = records(
        c,
        "SELECT * FROM unknown_items WHERE location_id=? AND status IN('awaiting_identification','identified')",
        (location,),
    )
    weight = Decimal(0)
    volume = Decimal(0)
    for row in rows:
        if row["id"] == exclude:
            continue
        weight += dec(row["weight_g"]) / 1000
        volume += row["length_mm"] * row["width_mm"] * row["height_mm"] / Decimal(10**9)
    return weight, volume


def destination(s, c, u, row, location, barcode, exclude=None):
    from app.modules.inventory.inventory import unlocked

    unlocked(c, row.get("owner_id"), location)
    loc = s.get(c, "locations", location, u)
    need(
        loc["warehouse_id"] == row["warehouse_id"]
        and not loc["blocked"]
        and loc["kind"] in ("receiving", "storage", "returns"),
        "Недопустимый адрес для неопознанного товара",
    )
    need(barcode == loc["code"], "Подтвердите адрес сканированием", 409, "WRONG_BARCODE")
    if row.get("owner_id"):
        s.ensure_owner_location(c, row["owner_id"], loc["id"])
    else:
        need(
            loc["kind"] in ("receiving", "returns"),
            "Без владельца используйте буфер приёмки или возвратов",
        )
    weight, volume = occupancy(c, location, exclude)
    for stock in records(
        c,
        "SELECT s.quantity,p.weight_g,p.length_mm,p.width_mm,p.height_mm FROM stock s JOIN products p ON p.id=s.product_id WHERE s.location_id=?",
        (location,),
    ):
        weight += dec(stock["quantity"]) * dec(stock["weight_g"]) / 1000
        volume += (
            dec(stock["quantity"])
            * stock["length_mm"]
            * stock["width_mm"]
            * stock["height_mm"]
            / Decimal(10**9)
        )
    weight += dec(row["weight_g"]) / 1000
    volume += row["length_mm"] * row["width_mm"] * row["height_mm"] / Decimal(10**9)
    need(
        dec(loc["max_weight"]) <= 0 or weight <= dec(loc["max_weight"]),
        "Превышена грузоподъёмность ячейки",
        409,
        "LOCATION_CAPACITY_EXCEEDED",
    )
    need(
        dec(loc["max_volume"]) <= 0 or volume <= dec(loc["max_volume"]),
        "Превышена вместимость ячейки",
        409,
        "LOCATION_CAPACITY_EXCEEDED",
    )
    return loc


def receipt_complete(s, c, doc, ignore=None):
    from app.modules.inbound.receiving import full_ready

    return full_ready(c, doc, json.loads(doc["body"]), ignore)


def command(s, c, u, a, d):
    if a == "unknown.receive":
        owner = d.get("owner_id") or None
        warehouse = d.get("warehouse_id")
        s.scope(u, owner, warehouse)
        need(
            one(c, "SELECT id FROM warehouses WHERE id=?", (warehouse,)),
            "Выберите склад",
        )
        if owner:
            need(
                one(c, "SELECT id FROM owners WHERE id=?", (owner,)),
                "Владелец не найден",
            )
        else:
            need(s.permitted(u, "unknown.unassigned"), "Нужно указать владельца", 403)
        quantity = positive(d.get("quantity", 1))
        unit = d.get("unit", "шт")
        need(unit in ("шт", "кг", "г", "л", "м", "м²", "м³"), "Неверная единица")
        need(
            unit != "шт" or quantity == quantity.to_integral(),
            "Штучное количество должно быть целым",
        )
        description = str(d.get("description", "")).strip()
        need(0 < len(description) <= 10000, "Опишите поступивший товар")
        ident = uid("unk_")
        number = "UNK-" + uid()[:16].upper()
        incoming = str(d.get("incoming_code") or number).strip()
        need(0 < len(incoming) <= 500, "Входящий код до 500 символов")
        need(
            not one(
                c,
                "SELECT id FROM unknown_items WHERE warehouse_id=? AND incoming_code=?",
                (warehouse, incoming),
            ),
            "Входящий код уже зарегистрирован",
            409,
            "DUPLICATE_UNKNOWN",
        )
        observed = d.get("observed_barcodes", [])
        need(
            isinstance(observed, list)
            and len(observed) <= 50
            and all(isinstance(x, str) and 0 < len(x) <= 500 for x in observed),
            "Некорректные штрихкоды",
        )
        candidates = d.get("owner_candidates", [])
        need(
            isinstance(candidates, list)
            and len(candidates) <= 20
            and all(isinstance(value, str) for value in candidates),
            "Некорректные кандидаты владельца",
        )
        candidates = list(dict.fromkeys(candidates))
        for candidate in candidates:
            s.scope(u, candidate, warehouse)
            need(
                one(c, "SELECT id FROM owners WHERE id=?", (candidate,)),
                "Кандидат владельца не найден",
            )
        row = {
            "id": ident,
            "owner_id": owner,
            "warehouse_id": warehouse,
            "quantity": qty(quantity),
            "weight_g": qty(d.get("weight_g", 0)),
            **{k: int(d.get(k, 0)) for k in ("length_mm", "width_mm", "height_mm")},
        }
        need(
            dec(row["weight_g"]) >= 0
            and all(0 <= row[k] <= 1000000 for k in ("length_mm", "width_mm", "height_mm")),
            "Некорректные замеры",
        )
        loc = destination(s, c, u, row, d.get("location_id"), d.get("location_barcode"))
        receipt = d.get("receipt_id") or None
        if receipt:
            doc = s.get(c, "documents", receipt, u)
            need(
                doc["kind"] == "receipt"
                and doc["status"] in ("expected", "receiving", "partial")
                and doc["owner_id"] == owner
                and doc["warehouse_id"] == warehouse,
                "Поставка уже закрыта или относится к другому контексту",
            )
            from app.modules.inbound.receiving import stage

            meta = json.loads(doc["body"]).get("inbound", {})
            need(
                stage(doc) not in ("hold", "canceled", "completed", "closure_review"),
                "Связанная поставка остановлена",
                409,
                "RECEIPT_STAGE_BLOCKED",
            )
            if meta.get("require_arrival"):
                need(
                    stage(doc) in ("receiving", "identification"),
                    "Сначала начните приёмку поставки",
                    409,
                    "ARRIVAL_REQUIRED",
                )
        c.execute(
            "INSERT INTO unknown_items(id,number,incoming_code,observed_barcodes,owner_id,owner_candidates,warehouse_id,receipt_id,location_id,quantity,unit,description,weight_g,length_mm,width_mm,height_mm,created_by,created,updated)VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                number,
                incoming,
                dumps(observed),
                owner,
                dumps(candidates),
                warehouse,
                receipt,
                loc["id"],
                row["quantity"],
                unit,
                description,
                row["weight_g"],
                row["length_mm"],
                row["width_mm"],
                row["height_mm"],
                u["id"],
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
            warehouse,
            {
                "incoming_code": incoming,
                "quantity": row["quantity"],
                "location_id": loc["id"],
                "receipt_id": receipt,
            },
        )
        return {"id": ident, "number": number, "status": "awaiting_identification"}
    if a not in (
        "unknown.assign",
        "unknown.propose",
        "unknown.post",
        "unknown.move",
        "unknown.reverse",
    ):
        return None
    from app.modules.inventory.inventory import unlocked

    row = get_unknown(s, c, u, d.get("id"), d.get("version", -1))
    need(str(d.get("reason", "")).strip(), "Укажите основание")
    if a in ("unknown.assign", "unknown.post", "unknown.move", "unknown.reverse"):
        unlocked(c, row["owner_id"], row["location_id"])
    if a == "unknown.assign":
        need(row["status"] in OPEN, "Нельзя менять владельца после оприходования")
        owner = d.get("owner_id")
        s.scope(u, owner, row["warehouse_id"])
        need(one(c, "SELECT id FROM owners WHERE id=?", (owner,)), "Выберите владельца")
        s.ensure_owner_location(c, owner, row["location_id"], exclude_unknown=row["id"])
        if row["receipt_id"]:
            need(
                s.get(c, "documents", row["receipt_id"], u)["owner_id"] == owner,
                "Владелец связанной поставки отличается",
            )
        c.execute(
            "UPDATE unknown_items SET owner_id=?,proposal='[]',status='awaiting_identification',updated=?,version=version+1 WHERE id=?",
            (owner, now(), row["id"]),
        )
        c.execute(
            "UPDATE media SET owner_id=? WHERE entity_type='unknown'AND entity_id=?",
            (owner, row["id"]),
        )
        s.event(
            c,
            u,
            a,
            row["id"],
            owner,
            row["warehouse_id"],
            {"previous_owner": row["owner_id"], "reason": str(d["reason"])[:1000]},
        )
        return {"id": row["id"]}
    if a == "unknown.move":
        need(row["status"] in OPEN, "Товар уже оприходован")
        source = s.get(c, "locations", row["location_id"], u)
        need(
            d.get("source_barcode") == source["code"]
            and d.get("barcode") in (row["number"], row["incoming_code"]),
            "Проверьте исходный адрес и временный штрихкод",
            409,
            "WRONG_BARCODE",
        )
        dest = destination(s, c, u, row, d.get("location_id"), d.get("location_barcode"), row["id"])
        c.execute(
            "UPDATE unknown_items SET location_id=?,updated=?,version=version+1 WHERE id=?",
            (dest["id"], now(), row["id"]),
        )
        s.event(
            c,
            u,
            a,
            row["id"],
            row["owner_id"] or "",
            row["warehouse_id"],
            {
                "from_id": source["id"],
                "to_id": dest["id"],
                "reason": str(d["reason"])[:1000],
            },
        )
        return {"id": row["id"]}
    if a == "unknown.propose":
        need(
            row["owner_id"] and row["status"] in OPEN,
            "Сначала определите владельца или отмените проведённое соответствие",
        )
        lines = d.get("lines", [])
        s.lines(c, u, {"owner_id": row["owner_id"], "lines": lines})
        need(
            all(s.product(c, u, l["product_id"])["unit"] == row["unit"] for l in lines),
            "Единицы SKU должны совпадать с единицей временного объекта",
        )
        need(
            sum((dec(l["quantity"]) for l in lines), Decimal(0)) == dec(row["quantity"]),
            "Сумма идентифицированных единиц не совпадает с принятым количеством",
        )
        c.execute(
            "UPDATE unknown_items SET proposal=?,status='identified',updated=?,version=version+1 WHERE id=?",
            (dumps(lines), now(), row["id"]),
        )
        s.event(
            c,
            u,
            a,
            row["id"],
            row["owner_id"],
            row["warehouse_id"],
            {
                "previous": json.loads(row["proposal"]),
                "proposed": lines,
                "reason": str(d["reason"])[:1000],
            },
        )
        return {"id": row["id"], "status": "identified"}
    if a == "unknown.post":
        need(
            row["status"] == "identified" and row["owner_id"],
            "Соответствие ещё не согласовано",
        )
        source = s.get(c, "locations", row["location_id"], u)
        need(
            d.get("source_barcode") == source["code"]
            and d.get("barcode") in (row["number"], row["incoming_code"]),
            "Сканируйте исходный адрес и временный объект",
            409,
            "WRONG_BARCODE",
        )
        dest = s.get(c, "locations", d.get("location_id"), u)
        need(
            dest["warehouse_id"] == row["warehouse_id"]
            and dest["kind"] in ("storage", "receiving", "returns")
            and not dest["blocked"],
            "Недопустимый адрес размещения",
        )
        need(
            d.get("location_barcode") == dest["code"],
            "Подтвердите назначение сканированием",
            409,
            "WRONG_BARCODE",
        )
        lines = json.loads(row["proposal"])
        s.lines(c, u, {"owner_id": row["owner_id"], "lines": lines})
        need(
            all(s.product(c, u, l["product_id"])["unit"] == row["unit"] for l in lines)
            and sum((dec(l["quantity"]) for l in lines), Decimal(0)) == dec(row["quantity"]),
            "Единицы или количество изменились после идентификации",
        )
        receipt = s.get(c, "documents", row["receipt_id"], u) if row["receipt_id"] else None
        if receipt:
            from app.modules.inbound.receiving import stage

            need(
                receipt["status"] in ("expected", "receiving", "partial"),
                "Связанная поставка уже закрыта",
                409,
            )
            need(
                stage(receipt) != "hold",
                "Связанная поставка остановлена",
                409,
                "RECEIPT_STAGE_BLOCKED",
            )
        separate = not receipt or bool(d.get("separate_receipt"))
        inherited_qc = bool(
            receipt and json.loads(receipt["body"]).get("inbound", {}).get("quality_required")
        )
        if separate:
            receipt = s.newdoc(
                c,
                u,
                "receipt",
                {
                    "owner_id": row["owner_id"],
                    "warehouse_id": row["warehouse_id"],
                    "lines": lines,
                    "unknown_id": row["id"],
                    "source_receipt_id": row["receipt_id"],
                    "allow_surplus": True,
                    "inbound": {"stage": "receiving", "quality_required": inherited_qc},
                },
                "receiving",
            )
        body = json.loads(receipt["body"])
        posted = body.get("posted", {})
        totals = {}
        for line in lines:
            totals[line["product_id"]] = totals.get(line["product_id"], Decimal(0)) + dec(
                line["quantity"]
            )
        for pid, amount in totals.items():
            plan = sum(
                (dec(x["quantity"]) for x in body["lines"] if x["product_id"] == pid),
                Decimal(0),
            )
            need(
                body.get("allow_surplus")
                or (plan > 0 and dec(posted.get(pid, 0)) + amount <= plan),
                "Идентифицированный товар превышает план: выделите отдельную поставку",
                409,
                "UNKNOWN_EXCEEDS_PLAN",
            )
        from app.modules.inbound.receiving import before_post, finalize

        before_post(s, c, u, receipt, body, lines)
        c.execute("UPDATE unknown_items SET status='converted'WHERE id=?", (row["id"],))
        eid = s.event(
            c,
            u,
            a,
            row["id"],
            row["owner_id"],
            row["warehouse_id"],
            {"receipt_id": receipt["id"], "reason": str(d["reason"])[:1000]},
        )
        allocations = []
        for line in lines:
            p = s.product(c, u, line["product_id"])
            amount = dec(line["quantity"])
            attrs = {k: line.get(k, "") for k in ("lot", "expiry", "lpn")}
            attrs.update(
                {
                    "quality": line.get("quality", "useful"),
                    "state": line.get("state", "stock"),
                }
            )
            if p["tracking"] in ("serial", "marked"):
                serials = line.get("serials", [])
                need(
                    len(serials) == amount,
                    "Количество серий не совпадает с количеством",
                )
                for value in serials:
                    value = value if isinstance(value, dict) else {"serial": value}
                    sid = s.stock_add(
                        c,
                        u,
                        p,
                        row["warehouse_id"],
                        dest["id"],
                        1,
                        eid,
                        "Идентификация",
                        **attrs,
                        serial=value.get("serial", ""),
                        mark_raw=value.get("mark_raw", ""),
                    )
                    allocations.append({"stock_id": sid, "quantity": "1", "product_id": p["id"]})
            else:
                sid = s.stock_add(
                    c,
                    u,
                    p,
                    row["warehouse_id"],
                    dest["id"],
                    amount,
                    eid,
                    "Идентификация",
                    **attrs,
                )
                allocations.append(
                    {"stock_id": sid, "quantity": qty(amount), "product_id": p["id"]}
                )
            posted[p["id"]] = qty(dec(posted.get(p["id"], 0)) + amount)
        body["posted"] = posted
        receipt["body"] = dumps(body)
        receipt_status = finalize(c, receipt, body, eid)
        complete = receipt_status == "completed"
        s.save_doc(c, receipt, body, receipt_status)
        conversion = {
            "receipt_id": receipt["id"],
            "allocations": allocations,
            "event_id": eid,
            "location_id": dest["id"],
        }
        from app.modules.integration.exchange import receipt_payload

        c.execute(
            "UPDATE unknown_items SET conversion=?,location_id=?,updated=?,version=version+1 WHERE id=?",
            (dumps(conversion), dest["id"], now(), row["id"]),
        )
        s.charge(c, eid, row["owner_id"], row["warehouse_id"], "receipt", row["quantity"])
        s.emit(
            c,
            eid,
            row["owner_id"],
            "goods_supply",
            {
                **receipt_payload(c, receipt, eid, posted, complete),
                "unknown_id": row["id"],
            },
        )
        if separate and row["receipt_id"]:
            original = s.get(c, "documents", row["receipt_id"], u)
            original_body = json.loads(original["body"])
            original_status = finalize(c, original, original_body)
            s.save_doc(c, original, original_body, original_status)
            s.emit(
                c,
                eid,
                row["owner_id"],
                "goods_supply",
                {
                    "document_id": original["id"],
                    "final": original_status == "completed",
                    "identification_completed": row["id"],
                    "posted": original_body.get("posted", {}),
                },
            )
        return {"id": row["id"], "receipt_id": receipt["id"], "status": "converted"}
    if a == "unknown.reverse":
        need(row["status"] == "converted", "Оприходование ещё не выполнено")
        conv = json.loads(row["conversion"])
        source = s.get(c, "locations", conv["location_id"], u)
        need(
            d.get("source_barcode") == source["code"]
            and d.get("barcode") in (row["number"], row["incoming_code"]),
            "Подтвердите адрес и временный код",
            409,
            "WRONG_BARCODE",
        )
        eid = s.event(
            c,
            u,
            a,
            row["id"],
            row["owner_id"],
            row["warehouse_id"],
            {"conversion": conv, "reason": str(d["reason"])[:1000]},
        )
        qc_rows = records(
            c,
            "SELECT q.* FROM receipt_qc_items q JOIN movements m ON m.id=q.movement_id WHERE m.event_id=?",
            (conv["event_id"],),
        )
        need(
            all(dec(q["reviewed"]) == 0 for q in qc_rows),
            "После решения контроля нужна отдельная складская корректировка",
            409,
            "QC_ALREADY_REVIEWED",
        )
        from app.modules.inbound.receiving import stage

        original_receipt = s.get(c, "documents", conv["receipt_id"], u)
        need(
            stage(original_receipt) not in ("hold", "canceled"),
            "Связанная поставка остановлена",
            409,
            "RECEIPT_STAGE_BLOCKED",
        )
        for item in qc_rows:
            c.execute(
                "UPDATE receipt_qc_items SET status='canceled',updated=?,version=version+1 WHERE id=?",
                (now(), item["id"]),
            )
        for receipt_id in {conv["receipt_id"], row["receipt_id"]}:
            if receipt_id:
                need(
                    not one(
                        c,
                        "SELECT id FROM receipt_closures WHERE document_id=? AND status='approved'",
                        (receipt_id,),
                    ),
                    "Приёмка завершена по согласованному акту: нужна отдельная корректировка",
                    409,
                    "CLOSURE_FINAL",
                )
        c.execute(
            "UPDATE receipt_movements SET active=0 WHERE movement_id IN(SELECT id FROM movements WHERE event_id=?)",
            (conv["event_id"],),
        )
        for allocation in conv["allocations"]:
            stock = s.get(c, "stock", allocation["stock_id"], u)
            need(stock["location_id"] == source["id"], "Товар уже перемещён")
            s.stock_remove(c, u, stock["id"], allocation["quantity"], eid, "Отмена идентификации")
        newrow = {**row, "status": "awaiting_identification"}
        dest = destination(
            s, c, u, newrow, d.get("location_id"), d.get("location_barcode"), row["id"]
        )
        receipt = s.get(c, "documents", conv["receipt_id"], u)
        body = json.loads(receipt["body"])
        for allocation in conv["allocations"]:
            body["posted"][allocation["product_id"]] = qty(
                dec(body["posted"][allocation["product_id"]]) - dec(allocation["quantity"])
            )
        body.setdefault("inbound", {})["stage"] = "identification"
        s.save_doc(c, receipt, body, "partial")
        c.execute(
            "UPDATE unknown_items SET status='awaiting_identification',proposal='[]',conversion='{}',location_id=?,updated=?,version=version+1 WHERE id=?",
            (dest["id"], now(), row["id"]),
        )
        if row["receipt_id"] and row["receipt_id"] != receipt["id"]:
            original = s.get(c, "documents", row["receipt_id"], u)
            if original["status"] in ("completed", "review"):
                original_body = json.loads(original["body"])
                original_body.setdefault("inbound", {})["stage"] = "identification"
                s.save_doc(c, original, original_body, "partial")
        s.emit(
            c,
            eid,
            row["owner_id"],
            "goods_supply_correction",
            {
                "document_id": receipt["id"],
                "unknown_id": row["id"],
                "reversed_allocations": conv["allocations"],
                "reason": str(d["reason"])[:1000],
            },
        )
        return {"id": row["id"], "status": "awaiting_identification"}
    return None
