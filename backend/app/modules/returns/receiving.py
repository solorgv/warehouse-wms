"""Registered return parcels, physical scans and quarantined intake.

Registration, parcel arrival, opening and item scans never add stock. Only an
explicit final intake posts the actually scanned units. Money is independent.
"""

import json, secrets, hashlib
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


def checked_version(value):
    need(
        not isinstance(value, bool)
        and isinstance(value, (int, str))
        and len(str(value)) <= 20
        and str(value).lstrip("-").isdigit(),
        "Версия документа должна быть целым числом",
        400,
        "INVALID_VERSION",
    )
    return int(value)


def composition(value):
    rows = json.loads(value) if isinstance(value, str) else value
    result = {}
    for row in rows or []:
        result[row["product_id"]] = result.get(row["product_id"], dec(0)) + dec(row["quantity"])
    return result


def case(s, c, u, ident, version=None):
    row = one(c, "SELECT * FROM return_cases WHERE return_id=?", (ident,))
    need(row, "Карточка возвратной посылки не найдена", 404)
    doc = s.get(c, "documents", ident, u)
    if version is not None:
        need(
            doc["version"] == checked_version(version),
            "Возврат уже изменился. Обновите карточку.",
            409,
            "VERSION_CONFLICT",
        )
    row["expected"] = json.loads(row["expected"])
    doc["body"] = json.loads(doc["body"])
    return row, doc


def shipped_order(s, c, u, ident, owner, wh):
    order = s.get(c, "documents", ident, u)
    need(
        order["kind"] == "order"
        and (
            order["status"] in ("shipped", "return_requested", "returned")
            or bool(json.loads(order["body"]).get("shipped_lines"))
        ),
        "Исходный заказ ещё не отгружен",
        409,
    )
    need(
        order["owner_id"] == owner and order["warehouse_id"] == wh,
        "Возврат относится к другому клиенту или складу",
        403,
    )
    order["body"] = json.loads(order["body"])
    return order


def return_product(s, c, u, order, product_id):
    product = s.product(c, u, product_id)
    snapshot = next(
        (
            line.get("product_snapshot")
            for line in order["body"].get("lines", [])
            if line["product_id"] == product_id and line.get("product_snapshot")
        ),
        None,
    )
    if snapshot:
        compatible = (
            product["tracking"] == snapshot["tracking"]
            and product["unit"] == snapshot["unit"]
            and product["type"] == snapshot.get("type", product["type"])
        )
        if product["type"] == "kit":
            compatible = compatible and composition(product["bom"]) == composition(
                snapshot.get("bom", [])
            )
        need(
            compatible,
            "Тип, состав комплекта, профиль учёта или единица изменились после исходного заказа. Требуется сверка исходного профиля перед приёмкой или решением по возврату.",
            409,
            "RETURN_PROFILE_CHANGED",
        )
    product["_return_snapshot"] = snapshot
    return product


def return_factor(product, code):
    from app.modules.devices.tsd import product_scan

    current = product_scan(product, code)
    snapshot = product.get("_return_snapshot")
    original = dec(0)
    if snapshot:
        original = product_scan(
            {
                **product,
                "sku": snapshot["sku"],
                "barcodes": dumps(snapshot["barcodes"]),
            },
            code,
        )
    need(
        not (current and original and current != original),
        "Единица по этому коду изменилась после заказа. Сканируйте другой однозначный код базовой единицы товара.",
        409,
        "RETURN_BARCODE_FACTOR_CHANGED",
    )
    return original or current


def remaining(c, order, exclude=None):
    limit = {}
    for line in order["body"].get("shipped_lines", order["body"].get("lines", [])):
        limit[line["product_id"]] = limit.get(line["product_id"], dec(0)) + dec(line["quantity"])
    for doc in records(
        c,
        "SELECT id,status,body FROM documents WHERE kind='return'AND owner_id=? AND status<>'canceled'",
        (order["owner_id"],),
    ):
        if doc["id"] == exclude:
            continue
        body = json.loads(doc["body"])
        if body.get("order_id") != order["id"]:
            continue
        if doc["status"] == "completed":
            lines = body.get("lines", [])
        elif body.get("return_v2"):
            lines = body.get("expected_lines", [])
        else:
            lines = body.get("lines", [])
        for line in lines:
            limit[line["product_id"]] = limit.get(line["product_id"], dec(0)) - dec(
                line["quantity"]
            )
    return limit


def expected_lines(s, c, u, order, lines, exclude=None):
    available = remaining(c, order, exclude)
    result = []
    seen = set()
    need(
        isinstance(lines, list) and 1 <= len(lines) <= 200,
        "Укажите от 1 до 200 позиций возврата",
    )
    for line in lines:
        pid = line.get("product_id")
        need(pid not in seen, "Объедините повторяющиеся товары")
        seen.add(pid)
        product = return_product(s, c, u, order, pid)
        need(product["owner_id"] == order["owner_id"], "Чужой товар", 403)
        amount = positive(line.get("quantity"))
        need(
            product["unit"] != "шт" or amount == amount.to_integral(),
            "Штучный товар возвращается целыми единицами",
        )
        need(
            amount <= available.get(pid, dec(0)),
            "Количество уже возвращено или заявлено в другом возврате",
            409,
            "RETURN_LIMIT",
        )
        result.append({"product_id": pid, "quantity": qty(amount)})
    return result


def register(s, c, u, d, external_source="", external_id=""):
    owner = d.get("owner_id")
    wh = d.get("warehouse_id")
    s.scope(u, owner, wh)
    need(
        one(c, "SELECT id FROM owners WHERE id=?", (owner,))
        and one(c, "SELECT id FROM warehouses WHERE id=?", (wh,)),
        "Выберите клиента и склад",
    )
    kind = d.get("return_kind", "partial")
    need(kind in ("full", "partial", "client", "unknown"), "Неизвестный вид возврата")
    reason = str(d.get("reason", "")).strip()
    need(3 <= len(reason) <= 2000, "Укажите основание возврата")
    parcel = str(d.get("parcel_barcode", "")).strip()
    need(len(parcel) <= 256, "Слишком длинный код посылки")
    source = d.get("order_id") or None
    canonical = {
        "owner_id": owner,
        "warehouse_id": wh,
        "order_id": source,
        "return_kind": kind,
        "reason": reason,
        "parcel_barcode": parcel,
        "lines": d.get("lines", []),
    }
    fingerprint = hashlib.sha256(dumps(canonical).encode()).hexdigest()
    if external_source and external_id:
        old = one(
            c,
            "SELECT * FROM return_cases WHERE external_source=? AND external_id=?",
            (external_source, external_id),
        )
        if old:
            s.scope(u, old["owner_id"], old["warehouse_id"])
            need(
                old["created_by"] == u["id"] or s.permitted(u, "commerce.manage"),
                "Возврат другого подключения",
                403,
            )
            need(
                old["fingerprint"] == fingerprint,
                "Номер возврата уже использован с другим составом",
                409,
                "EXTERNAL_RETURN_CONFLICT",
            )
            return {
                "id": old["return_id"],
                "return_barcode": old["return_barcode"],
                "resumed": True,
            }
    if source:
        order = shipped_order(s, c, u, source, owner, wh)
        lines = expected_lines(s, c, u, order, d.get("lines", []))
    else:
        need(kind == "unknown", "Выберите исходный заказ")
        lines = []
    barcode = "RET-" + secrets.token_hex(9).upper()
    body = {
        "owner_id": owner,
        "warehouse_id": wh,
        "order_id": source,
        "lines": lines,
        "expected_lines": lines,
        "return_v2": True,
        "return_kind": kind,
        "reason": reason,
        "parcel_barcode": parcel,
        "return_barcode": barcode,
        "external_source": external_source,
        "external_id": external_id,
        "unknown_order_reference": str(d.get("unknown_order_reference", ""))[:300],
        "opened": False,
        "packaging_state": "not_checked",
        "physical_received": False,
    }
    doc = s.newdoc(c, u, "return", body, "expected")
    c.execute(
        "INSERT INTO return_cases(return_id,owner_id,warehouse_id,source_order,kind,expected,parcel_barcode,return_barcode,external_source,external_id,fingerprint,created_by,created)VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            doc["id"],
            owner,
            wh,
            source,
            kind,
            dumps(lines),
            parcel,
            barcode,
            external_source,
            external_id,
            fingerprint,
            u["id"],
            now(),
        ),
    )
    if source and one(c, "SELECT order_id FROM commerce_orders WHERE order_id=?", (source,)):
        c.execute("INSERT INTO commerce_return_links VALUES(?,?)", (source, doc["id"]))
    eid = s.event(
        c,
        u,
        "return.register",
        doc["id"],
        owner,
        wh,
        {
            "source_order": source,
            "return_barcode": barcode,
            "kind": kind,
            "stock_changed": False,
        },
    )
    s.emit(
        c,
        eid,
        owner,
        "orders_early_return",
        {
            "return_id": doc["id"],
            "order_id": source,
            "return_barcode": barcode,
            "parcel_barcode": parcel,
            "stock_changed": False,
        },
    )
    return {
        "id": doc["id"],
        "number": doc["number"],
        "return_barcode": barcode,
        "status": "expected",
        "stock_changed": False,
        "resumed": False,
    }


def authorize_custodian(s, u, row):
    need(
        row["received_by"] == u["id"],
        "Посылку обрабатывает другой сотрудник. Выполните физическую передачу.",
        403,
        "RETURN_CUSTODY",
    )


def active_scans(c, ident):
    return records(
        c,
        "SELECT * FROM return_scans WHERE return_id=? AND voided=0 ORDER BY created,id",
        (ident,),
    )


def empty_photos(c, doc, ids):
    need(
        isinstance(ids, list)
        and 1 <= len(ids) <= 20
        and all(isinstance(x, str) for x in ids)
        and len(set(ids)) == len(ids),
        "Выберите фото пустого содержимого, добавленное после вскрытия",
        409,
        "RETURN_EMPTY_EVIDENCE",
    )
    before = {x["id"] for x in doc["body"].get("packaging_photos", [])}
    result = []
    for ident in ids:
        photo = one(
            c,
            "SELECT id,name,sha256,created,created_by FROM media WHERE id=? AND entity_type='document'AND entity_id=? AND category='photo'AND archived=0",
            (ident, doc["id"]),
        )
        need(
            photo and ident not in before,
            "Фото должно относиться к этой посылке и быть добавлено после её вскрытия",
            409,
            "RETURN_EMPTY_EVIDENCE",
        )
        result.append(photo)
    return result


def resolve_product(s, c, u, row, doc, barcode, product_id=None):
    """Recognize only this parcel's expected SKU and its actual shipped units.

    Identification is a read operation. A product barcode cannot prove a physical
    lot, expiry, quantity, quality or the presence of an individual marked unit.
    """
    authorize_custodian(s, u, row)
    need(
        doc["status"] == "receiving" and doc["body"].get("opened"),
        "Сначала откройте посылку после фиксации упаковки",
        409,
    )
    code = str(barcode or "")
    need(1 <= len(code) <= 8192, "Сканируйте штрихкод товара или полный код экземпляра")
    expected = {line["product_id"] for line in row["expected"]}
    if product_id:
        need(product_id in expected, "Товара нет в составе этой возвратной посылки", 409)
    order = shipped_order(s, c, u, row["source_order"], doc["owner_id"], doc["warehouse_id"])
    matches = []
    for pid in sorted(expected):
        if product_id and pid != product_id:
            continue
        product = s.product(c, u, pid)
        snapshot = next(
            (
                line.get("product_snapshot")
                for line in order["body"].get("lines", [])
                if line["product_id"] == pid and line.get("product_snapshot")
            ),
            None,
        )
        product["_return_snapshot"] = snapshot
        tracking = snapshot["tracking"] if snapshot else product["tracking"]
        factor = dec(0)
        if tracking in ("serial", "marked"):
            column = "mark_raw" if tracking == "marked" else "serial"
            source = one(
                c,
                "SELECT st.id FROM movements m JOIN events e ON e.id=m.event_id JOIN stock st ON st.id=m.from_id WHERE e.object_id=? AND e.action='order.ship'AND st.product_id=? AND st."
                + column
                + "=? LIMIT 1",
                (row["source_order"], pid, code),
            )
            if source:
                factor = dec(1)
        else:
            factor = return_factor(product, code)
        if factor:
            matches.append((return_product(s, c, u, order, pid), factor))
    need(
        matches,
        "Этот код не относится к ожидаемым товарам или отгруженным экземплярам этого заказа",
        409,
        "RETURN_BARCODE_NOT_EXPECTED",
    )
    need(
        len(matches) == 1,
        "Код соответствует нескольким товарам. Выберите нужный товар вручную и повторите скан.",
        409,
        "RETURN_BARCODE_AMBIGUOUS",
    )
    product, factor = matches[0]
    lots = []
    if product["tracking"] == "lot":
        lots = records(
            c,
            "SELECT DISTINCT st.lot,st.expiry FROM movements m JOIN events e ON e.id=m.event_id JOIN stock st ON st.id=m.from_id WHERE e.object_id=? AND e.action='order.ship'AND st.product_id=? ORDER BY st.lot,st.expiry",
            (row["source_order"], product["id"]),
        )
    return {
        "id": doc["id"],
        "version": doc["version"],
        "product": {
            k: product[k] for k in ("id", "sku", "name", "tracking", "unit", "expiry_required")
        },
        "factor": qty(factor),
        "shipped_lots": lots,
        "stock_changed": False,
        "financial_event": None,
    }


def page(s, u, ident=None):
    with s.db.connect() as c:
        u = s.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (u["id"],)))
        need(s.permitted(u, "return.read"), "Нет доступа к возвратам", 403)
        if ident:
            row, doc = case(s, c, u, ident)
            from app.modules.returns.legacy import history

            return {
                "case": row,
                "document": doc,
                "legacy_history": history(c, doc),
                "scans": records(
                    c,
                    "SELECT * FROM return_scans WHERE return_id=? ORDER BY created,id",
                    (ident,),
                ),
                "shortages": records(
                    c, "SELECT * FROM return_shortages WHERE return_id=?", (ident,)
                ),
                "stock_changed": doc["status"] == "completed" and bool(doc["body"].get("lines")),
                "financial_event": None,
            }
        result = []
        for row in records(
            c,
            "SELECT r.*,d.number,d.status,d.version,d.body AS document_body FROM return_cases r JOIN documents d ON d.id=r.return_id ORDER BY r.created DESC LIMIT 500",
        ):
            if s.visible(u, row):
                row["expected"] = json.loads(row["expected"])
                row["empty_parcel"] = bool(
                    json.loads(row.pop("document_body")).get("empty_parcel_confirmed")
                )
                result.append(row)
        return {"items": result}


def command(s, c, u, a, d):
    if a == "return.register":
        return register(s, c, u, d)
    row, doc = case(s, c, u, d.get("id"), d.get("version", -1))
    body = doc["body"]
    reason = str(d.get("reason", "")).strip()
    if a == "return.resolve":
        return resolve_product(s, c, u, row, doc, d.get("barcode"), d.get("product_id"))
    if a == "return.link":
        need(
            not row["source_order"] and doc["status"] in ("expected", "arrived", "identification"),
            "Исходный заказ уже определён",
            409,
        )
        need(len(reason) >= 3, "Укажите основание сопоставления")
        order = shipped_order(s, c, u, d.get("order_id"), doc["owner_id"], doc["warehouse_id"])
        lines = expected_lines(s, c, u, order, d.get("lines", []), doc["id"])
        body.update(order_id=order["id"], expected_lines=lines, lines=lines)
        c.execute(
            "UPDATE return_cases SET source_order=?,expected=?,version=version+1 WHERE return_id=?",
            (order["id"], dumps(lines), doc["id"]),
        )
        s.save_doc(c, doc, body, "arrived" if body["physical_received"] else "expected")
        if one(c, "SELECT order_id FROM commerce_orders WHERE order_id=?", (order["id"],)):
            c.execute(
                "INSERT OR IGNORE INTO commerce_return_links VALUES(?,?)",
                (order["id"], doc["id"]),
            )
    elif a == "return.arrive":
        need(doc["status"] == "expected", "Прибытие уже подтверждено", 409)
        need(
            d.get("physical_received") is True,
            "Подтвердите фактическое прибытие посылки",
        )
        code = str(d.get("barcode", "")).strip()
        need(
            code and code in (row["return_barcode"], row["parcel_barcode"]),
            "Сканируйте код этой возвратной посылки",
            409,
            "WRONG_RETURN_PARCEL",
        )
        packaging = d.get("packaging_state")
        need(
            packaging in ("intact", "damaged", "opened"),
            "Укажите целостность упаковки до вскрытия",
        )
        c.execute(
            "UPDATE return_cases SET received_by=?,received_at=?,version=version+1 WHERE return_id=?",
            (u["id"], now(), doc["id"]),
        )
        body.update(
            physical_received=True,
            packaging_state=packaging,
            packaging_recorded_by=u["id"],
            packaging_recorded_at=now(),
        )
        body.update(
            legacy_presence_unverified=False,
            legacy_physical_reconfirmed_by=u["id"],
            legacy_physical_reconfirmed_at=now(),
        ) if body.get("legacy_adoption_event_id") else None
        s.save_doc(c, doc, body, "arrived" if row["source_order"] else "identification")
    elif a == "return.open":
        authorize_custodian(s, u, row)
        need(
            doc["status"] == "arrived" and row["source_order"],
            "Сначала подтвердите прибытие и исходный заказ",
            409,
        )
        if body["packaging_state"] in ("damaged", "opened") or body.get("photo_required"):
            need(
                one(
                    c,
                    "SELECT id FROM media WHERE entity_type='document'AND entity_id=? AND category='photo'AND archived=0",
                    (doc["id"],),
                ),
                "До вскрытия добавьте фото состояния упаковки",
                409,
                "RETURN_PHOTO_REQUIRED",
            )
        photos = records(
            c,
            "SELECT id,sha256,created FROM media WHERE entity_type='document'AND entity_id=? AND category='photo'AND archived=0 ORDER BY created,id",
            (doc["id"],),
        )
        body.update(opened=True, opened_at=now(), opened_by=u["id"], packaging_photos=photos)
        s.save_doc(c, doc, body, "receiving")
    elif a == "return.handover":
        need(
            doc["status"] in ("arrived", "receiving", "identification"),
            "Сейчас передача недоступна",
            409,
        )
        need(
            row["received_by"] == u["id"] or s.permitted(u, "tsd.supervise"),
            "Нет права передавать чужой возврат",
            403,
        )
        need(
            len(reason) >= 3 and d.get("physical_confirmed") is True,
            "Нужны основание и подтверждение физической передачи",
        )
        target = s.parse_user(
            one(c, "SELECT * FROM users WHERE id=? AND active=1", (d.get("user_id"),))
        )
        need(
            s.permitted(target, "return.write") and s.permitted(target, "return.read"),
            "Получателю не разрешена приёмка возвратов",
            403,
        )
        s.scope(target, doc["owner_id"], doc["warehouse_id"])
        c.execute(
            "UPDATE return_cases SET received_by=?,version=version+1 WHERE return_id=?",
            (target["id"], doc["id"]),
        )
        s.save_doc(c, doc, body)
    elif a == "return.scan":
        authorize_custodian(s, u, row)
        need(
            doc["status"] == "receiving" and body["opened"],
            "Откройте посылку после фиксации упаковки",
            409,
        )
        pid = (
            d.get("product_id")
            or resolve_product(s, c, u, row, doc, d.get("barcode"))["product"]["id"]
        )
        product = return_product(
            s,
            c,
            u,
            shipped_order(s, c, u, row["source_order"], doc["owner_id"], doc["warehouse_id"]),
            pid,
        )
        expected = next((x for x in row["expected"] if x["product_id"] == pid), None)
        need(expected, "Товара нет в зарегистрированном составе", 409)
        amount = positive(d.get("quantity", "1"))
        serial = ""
        mark = ""
        lot = str(d.get("lot", ""))
        expiry = str(d.get("expiry", ""))
        code = str(d.get("barcode", ""))
        need(
            product["unit"] != "шт" or amount == amount.to_integral(),
            "Штучный товар сканируется целыми единицами",
        )
        need(
            product["unit"] != "шт" or amount == 1,
            "Каждый штучный товар сканируется отдельно",
        )
        condition = d.get("quality", "undefined")
        need(
            condition in ("undefined", "useful", "defect", "scrap"),
            "Выберите фактическое качество",
        )
        if product["tracking"] in ("serial", "marked"):
            need(amount == 1, "Экземпляр сканируется по одному")
            source = one(
                c,
                "SELECT st.* FROM movements m JOIN events e ON e.id=m.event_id JOIN stock st ON st.id=m.from_id WHERE e.object_id=? AND e.action='order.ship'AND st.product_id=? AND "
                + ("st.mark_raw=?" if product["tracking"] == "marked" else "st.serial=?")
                + " LIMIT 1",
                (row["source_order"], pid, code),
            )
            need(
                source,
                "Этот экземпляр не был отгружен в исходном заказе",
                409,
                "RETURN_WRONG_SERIAL",
            )
            serial = source["serial"]
            mark = source["mark_raw"]
            lot = source["lot"]
            expiry = source["expiry"]
            for prev in records(
                c,
                "SELECT body FROM documents WHERE kind='return'AND status='completed'AND owner_id=?",
                (doc["owner_id"],),
            ):
                previous = json.loads(prev["body"])
                if previous.get("order_id") == row["source_order"]:
                    need(
                        not any(
                            x["product_id"] == pid
                            and any(
                                (sr if isinstance(sr, str) else sr.get("serial")) == serial
                                for sr in x.get("serials", [])
                            )
                            for x in previous.get("lines", [])
                        ),
                        "Этот экземпляр уже возвращён",
                        409,
                        "RETURN_SERIAL_DUPLICATE",
                    )
            need(
                not one(
                    c,
                    "SELECT id FROM return_scans WHERE source_order=? AND product_id=? AND serial=? AND voided=0",
                    (row["source_order"], pid, serial),
                ),
                "Экземпляр уже сканирован в возврате",
                409,
                "RETURN_SERIAL_DUPLICATE",
            )
        else:
            factor = return_factor(product, code)
            need(factor, "Не совпадает штрихкод товара", 409, "WRONG_BARCODE")
            need(dec(factor) == 1, "На возврате сканируйте базовую единицу товара")
            if product["tracking"] == "lot":
                need(lot, "Сканируйте/укажите фактическую партию")
                need(
                    one(
                        c,
                        "SELECT m.id FROM movements m JOIN events e ON e.id=m.event_id JOIN stock st ON st.id=m.from_id WHERE e.object_id=? AND e.action='order.ship'AND st.product_id=? AND st.lot=? AND st.expiry=?",
                        (row["source_order"], pid, lot, expiry),
                    ),
                    "Партия или срок не соответствуют исходной отгрузке",
                    409,
                    "RETURN_WRONG_LOT",
                )
        scanned = sum(
            (dec(x["quantity"]) for x in active_scans(c, doc["id"]) if x["product_id"] == pid),
            dec(0),
        )
        need(
            scanned + amount <= dec(expected["quantity"]),
            "Отсканировано больше согласованного количества",
            409,
            "RETURN_EXCESS",
        )
        ident = uid("rscan_")
        c.execute(
            "INSERT INTO return_scans(id,return_id,source_order,product_id,quantity,lot,expiry,serial,mark_raw,quality,barcode,created_by,created)VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                doc["id"],
                row["source_order"],
                pid,
                qty(amount),
                lot,
                expiry,
                serial,
                mark,
                condition,
                code,
                u["id"],
                now(),
            ),
        )
        s.save_doc(c, doc, body)
    elif a == "return.scan.void":
        authorize_custodian(s, u, row)
        need(
            doc["status"] == "receiving" and len(reason) >= 3,
            "Скан исправляется во время приёмки с основанием",
        )
        scan = one(
            c,
            "SELECT * FROM return_scans WHERE id=? AND return_id=? AND voided=0",
            (d.get("scan_id"), doc["id"]),
        )
        need(scan, "Скан уже отменён", 409)
        c.execute(
            "UPDATE return_scans SET voided=1,voided_by=?,void_reason=?,voided_at=? WHERE id=?",
            (u["id"], reason, now(), scan["id"]),
        )
        s.save_doc(c, doc, body)
    elif a == "return.submit":
        authorize_custodian(s, u, row)
        need(doc["status"] == "receiving", "Возврат ещё не принимается", 409)
        need(
            d.get("physical_complete") is True,
            "Подтвердите полную проверку содержимого",
        )
        scans = active_scans(c, doc["id"])
        evidence = []
        if not scans:
            need(
                d.get("empty_parcel_confirmed") is True and len(reason) >= 10,
                "Подтвердите пустое содержимое и подробно объясните результат проверки",
                409,
                "RETURN_EMPTY_CONFIRMATION",
            )
            evidence = empty_photos(c, doc, d.get("empty_photo_ids"))
        else:
            need(
                d.get("empty_parcel_confirmed") is not True,
                "Пустая посылка не может содержать действующие сканы товара",
                409,
                "RETURN_EMPTY_CONFIRMATION",
            )
        shortages = []
        for line in row["expected"]:
            actual = sum(
                (dec(x["quantity"]) for x in scans if x["product_id"] == line["product_id"]),
                dec(0),
            )
            missing = dec(line["quantity"]) - actual
            if missing > 0:
                shortages.append({"product_id": line["product_id"], "quantity": qty(missing)})
        need(not shortages or len(reason) >= 3, "Объясните недостающие ожидаемые товары")
        body.update(
            submitted_by=u["id"],
            submitted_at=now(),
            shortages=shortages,
            intake_reason=reason,
            empty_parcel_confirmed=not bool(scans),
            empty_parcel_evidence=evidence,
        )
        s.save_doc(c, doc, body, "review")
    elif a == "return.cancel":
        need(
            not body.get("legacy_presence_unverified"),
            "Физическое наличие старой посылки ещё не проверено. Простая отмена запрещена; требуется отдельная независимая сверка отсутствия.",
            409,
            "LEGACY_RETURN_PRESENCE_UNVERIFIED",
        )
        need(
            doc["status"] == "expected",
            "Фактически прибывшую посылку нельзя отменить как непоступившую",
            409,
        )
        need(len(reason) >= 3, "Укажите основание отмены")
        s.save_doc(c, doc, body, "canceled")
    else:
        need(False, "Неизвестная операция возврата")
    s.event(
        c,
        u,
        a,
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {
            "reason": reason,
            "stock_changed": False,
            "scan_id": d.get("scan_id"),
            "barcode": d.get("barcode"),
        },
    )
    return {"id": doc["id"], "stock_changed": False}


def post(s, c, u, d):
    row, doc = case(s, c, u, d["id"], d.get("version", -1))
    need(doc["status"] == "review", "Сначала завершите фактическое сканирование", 409)
    need(
        s.permitted(u, "quality.write"),
        "Для выпуска фактического возврата нужно право решения по качеству",
        403,
    )
    scans = active_scans(c, doc["id"])
    lines = []
    decisions = d.get("quality_decisions", {})
    need(
        isinstance(decisions, dict) and set(decisions) == {x["id"] for x in scans},
        "Товаровед должен принять решение по каждой фактической строке",
    )
    from app.modules.quality.inspections import guard_returns, record_use

    quality_protocols = guard_returns(s, c, u, doc, scans, decisions)
    source_order = shipped_order(s, c, u, row["source_order"], doc["owner_id"], doc["warehouse_id"])
    for scan in scans:
        return_product(s, c, u, source_order, scan["product_id"])
        quality = decisions[scan["id"]]
        need(
            quality in ("useful", "defective"),
            "Выберите годный или брак для каждой строки",
        )
        c.execute(
            "INSERT INTO return_qc VALUES(?,?,?,?,?)",
            (scan["id"], doc["id"], quality, u["id"], now()),
        )
        line = {k: scan[k] for k in ("product_id", "quantity", "lot", "expiry")}
        line.update(
            quality=quality,
            state="quarantine",
            location_id=s.default_location(c, doc["warehouse_id"], "returns"),
        )
        if scan["serial"]:
            line["serials"] = [{"serial": scan["serial"], "mark_raw": scan["mark_raw"]}]
        lines.append(line)
    body = doc["body"]
    empty = not bool(lines)
    if empty:
        need(
            body.get("empty_parcel_confirmed") is True,
            "Пустое содержимое не подтверждено при проверке",
            409,
            "RETURN_EMPTY_CONFIRMATION",
        )
        need(
            u["id"] != body.get("submitted_by") and u["id"] != row["received_by"],
            "Пустую посылку подтверждает другой товаровед",
            403,
            "RETURN_EMPTY_SEPARATION",
        )
        reason = str(d.get("reason", "")).strip()
        need(
            d.get("empty_parcel_approved") is True and 10 <= len(reason) <= 2000,
            "Товаровед должен явно подтвердить пустое содержимое и основание решения",
            409,
            "RETURN_EMPTY_APPROVAL",
        )
        saved = body.get("empty_parcel_evidence", [])
        current = empty_photos(c, doc, [x["id"] for x in saved])
        need(
            {x["id"]: x["sha256"] for x in current} == {x["id"]: x["sha256"] for x in saved},
            "Материалы проверки изменились; требуется сверка",
            409,
            "RETURN_EMPTY_EVIDENCE",
        )
        body.update(
            lines=[],
            empty_parcel_review={
                "approved_by": u["id"],
                "approved_at": now(),
                "reason": reason,
            },
        )
        s.save_doc(c, doc, body, "completed")
        eid = s.event(
            c,
            u,
            "return.empty.approved",
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {
                "actual_quantity": "0",
                "reason": reason,
                "stock_changed": False,
                "money_refunded": False,
            },
        )
        kind = {
            "full": "orders_full_return",
            "client": "orders_client_return",
            "unknown": "orders_client_return",
        }.get(body.get("return_kind"), "orders_part_return")
        s.emit(
            c,
            eid,
            doc["owner_id"],
            kind,
            {
                "return_id": doc["id"],
                "order_id": row["source_order"],
                "return_kind": body.get("return_kind", "partial"),
                "lines": [],
                "shortages": body.get("shortages", []),
                "empty_parcel": True,
                "money_refunded": False,
            },
        )
        result = {"stock_changed": False, "actual_quantity": "0"}
    else:
        s.save_doc(c, doc, body, "arrived")
        result = s.post_return(c, u, {"id": doc["id"], "lines": lines})
        for act, pid, amount in quality_protocols:
            record_use(c, act, doc, pid, amount, "return.post", result["intake_event_id"])
        from app.modules.returns.disposition import capture

        capture(s, c, doc, result["intake_event_id"])
    for shortage in body.get("shortages", []):
        c.execute(
            "INSERT INTO return_shortages VALUES(?,?,?,?,?,?)",
            (
                uid("rmiss_"),
                doc["id"],
                shortage["product_id"],
                shortage["quantity"],
                body.get("intake_reason", ""),
                now(),
            ),
        )
    labels = {}
    for expected in row["expected"]:
        original = next(
            (
                line.get("product_snapshot")
                for line in source_order["body"].get("lines", [])
                if line["product_id"] == expected["product_id"] and line.get("product_snapshot")
            ),
            None,
        )
        p = original or s.product(c, u, expected["product_id"])
        labels[expected["product_id"]] = {k: p[k] for k in ("sku", "name", "unit")}
    s.event(
        c,
        u,
        "return.intake.completed",
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {
            "scans": len(scans),
            "empty_parcel": empty,
            "quarantine": not empty,
            "shortages_are_stock": False,
            "money_refunded": False,
        },
    )
    snapshot = {
        "return_id": doc["id"],
        "number": doc["number"],
        "order_id": row["source_order"],
        "return_barcode": row["return_barcode"],
        "parcel_barcode": row["parcel_barcode"],
        "expected": row["expected"],
        "product_labels": labels,
        "scans": records(
            c,
            "SELECT * FROM return_scans WHERE return_id=? ORDER BY created,id",
            (doc["id"],),
        ),
        "quality": records(c, "SELECT * FROM return_qc WHERE return_id=?", (doc["id"],)),
        "shortages": records(c, "SELECT * FROM return_shortages WHERE return_id=?", (doc["id"],)),
        "packaging_photos": body.get("packaging_photos", []),
        "packaging_state": body["packaging_state"],
        "received_by": row["received_by"],
        "received_at": row["received_at"],
        "approved_by": u["id"],
        "completed_at": now(),
        "stock_state": "no_goods_received" if empty else "quarantine",
        "empty_parcel": empty,
        "empty_parcel_evidence": body.get("empty_parcel_evidence", []),
        "empty_parcel_review": body.get("empty_parcel_review"),
        "money_refunded": False,
    }
    serialized = dumps(snapshot)
    act_id = uid("ract_")
    c.execute(
        "INSERT INTO return_acts VALUES(?,?,?,?,?,?)",
        (
            act_id,
            doc["id"],
            serialized,
            hashlib.sha256(serialized.encode()).hexdigest(),
            u["id"],
            now(),
        ),
    )
    return {
        "id": doc["id"],
        "status": "completed",
        "empty_parcel": empty,
        "quarantined": not empty,
        "money_refunded": False,
        "act_id": act_id,
        **result,
    }


def assignees(s, u, ident):
    with s.db.connect() as c:
        u = s.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (u["id"],)))
        row, doc = case(s, c, u, ident)
        need(
            row["received_by"] == u["id"] or s.permitted(u, "tsd.supervise"),
            "Нет права передачи возврата",
            403,
        )
        result = []
        for candidate in records(c, "SELECT * FROM users WHERE active=1 ORDER BY name,id"):
            user = s.parse_user(candidate)
            if (
                user["id"] == u["id"]
                or not s.permitted(user, "return.write")
                or not s.permitted(user, "return.read")
            ):
                continue
            if (
                user["owners"]
                and row["owner_id"] not in user["owners"]
                or user["warehouses"]
                and row["warehouse_id"] not in user["warehouses"]
            ):
                continue
            result.append({"id": user["id"], "name": user["name"]})
        return {"items": result}


def act(s, u, ident, printable=False):
    import html

    with s.db.connect() as c:
        u = s.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (u["id"],)))
        need(s.permitted(u, "return.read"), "Нет доступа к акту возврата", 403)
        row, doc = case(s, c, u, ident)
        record = one(c, "SELECT * FROM return_acts WHERE return_id=?", (ident,))
        need(record, "Возврат ещё не принят", 404)
        record["snapshot"] = json.loads(record["snapshot"])
        if not printable:
            return record
        h = lambda value: html.escape(str(value))
        snapshot = record["snapshot"]
        labels = snapshot.get("product_labels", {})

        def label(pid):
            value = labels.get(pid, {})
            return h(value.get("name", pid)) + " · " + h(value.get("sku", pid))

        lines = (
            "".join(
                "<tr><td>"
                + label(x["product_id"])
                + "</td><td>"
                + h(x["quantity"])
                + "</td><td>"
                + h(x["serial"] or x["lot"])
                + "</td></tr>"
                for x in snapshot["scans"]
                if not x["voided"]
            )
            or '<tr><td colspan="3">Товар не принят</td></tr>'
        )
        shortages = (
            "".join(
                "<tr><td>"
                + label(x["product_id"])
                + "</td><td>"
                + h(x["quantity"])
                + " "
                + h(labels.get(x["product_id"], {}).get("unit", ""))
                + "</td><td>"
                + h(x["reason"])
                + "</td></tr>"
                for x in snapshot["shortages"]
            )
            or '<tr><td colspan="3">Недовложений не зафиксировано</td></tr>'
        )
        empty = snapshot.get("empty_parcel", False)
        notice = (
            "Посылка фактически пуста. Товар не принят; складской остаток не изменён. Все ожидаемые позиции отражены как недовложение."
            if empty
            else "Фактический состав принят в карантин. Недостающее не создаёт приход."
        )
        evidence = ""
        if empty:
            evidence = (
                "<h2>Материалы и независимое решение</h2>"
                + "".join(
                    '<figure><a href="/api/media/'
                    + h(photo["id"])
                    + '"><img style="max-width:300px" src="/api/media/'
                    + h(photo["id"])
                    + '/thumbnail" alt="Фото пустого содержимого"></a><figcaption>'
                    + h(photo.get("name", photo["id"]))
                    + " · SHA-256: <code>"
                    + h(photo["sha256"])
                    + "</code></figcaption></figure>"
                    for photo in snapshot.get("empty_parcel_evidence", [])
                )
                + "<p>"
                + h((snapshot.get("empty_parcel_review") or {}).get("reason", ""))
                + "</p>"
            )
        return (
            '<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Акт приёмки возврата</title><style>body{font:14px/1.7 Arial;max-width:1000px;margin:30px auto;padding:20px}td,th{border:1px solid #ccc;padding:10px;text-align:left;overflow-wrap:anywhere}table{border-collapse:collapse;width:100%}code{overflow-wrap:anywhere}figure{margin:15px 0}</style><h1>Акт приёмки возврата '
            + h(snapshot["number"])
            + "</h1><p>Возвратная посылка: "
            + h(snapshot["return_barcode"])
            + "</p><p>"
            + notice
            + " Возврат денег не подтверждён.</p><table><tr><th>Товар</th><th>Принято</th><th>Экземпляр / партия</th></tr>"
            + lines
            + "</table><h2>Недостающее ожидаемое</h2><table><tr><th>Товар</th><th>Не поступило</th><th>Основание</th></tr>"
            + shortages
            + "</table>"
            + evidence
            + "<p>Дата: "
            + h(snapshot["completed_at"])
            + "</p><p>SHA-256: <code>"
            + h(record["sha256"])
            + "</code></p><p>Контрольная сумма обеспечивает проверку снимка; юридическая электронная подпись не применялась.</p></html>"
        )
