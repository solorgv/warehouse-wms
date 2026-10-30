"""Durable online receiving and packing sessions. Draft scans never move stock.

Every mutation is versioned and goes through Service.act's idempotent transaction.
Commit invokes the same warehouse invariants as the desktop workflows.
"""

import json
from datetime import date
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

RIGHTS = {
    "receipt": ("receipt.read", "receipt.post"),
    "packing": ("order.read", "pack.write"),
}


def authorize(s, u, kind, write=False):
    need(kind in RIGHTS, "Неизвестный сценарий ТСД")
    need(s.permitted(u, "tsd.use"), "Нет доступа к режиму ТСД", 403)
    need(
        s.permitted(u, RIGHTS[kind][0]) and (not write or s.permitted(u, RIGHTS[kind][1])),
        "Операция ТСД не разрешена текущими правами",
        403,
        "TSD_ACCESS_REVOKED",
    )


def load(s, c, u, ident, write=False, supervisor=False):
    row = one(c, "SELECT * FROM scan_sessions WHERE id=?", (ident,))
    need(row, "Сессия ТСД не найдена", 404)
    s.scope(u, row["owner_id"], row["warehouse_id"])
    need(
        row["user_id"] == u["id"] or supervisor and s.permitted(u, "tsd.supervise"),
        "Сессия принадлежит другому сотруднику",
        403,
    )
    authorize(s, u, row["kind"], write=write)
    row["body"] = json.loads(row["body"])
    return row


def page(s, u, ident=None):
    with s.db.connect() as c:
        u = s.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (u["id"],)))
        need(u and s.permitted(u, "tsd.use"), "Нет доступа к ТСД", 403)
        if ident:
            return load(s, c, u, ident, supervisor=True)
        rows = []
        for row in records(
            c,
            "SELECT * FROM scan_sessions WHERE user_id=? ORDER BY updated DESC,id DESC LIMIT 50",
            (u["id"],),
        ):
            if s.visible(u, row) and s.permitted(u, RIGHTS[row["kind"]][0]):
                row["body"] = json.loads(row["body"])
                rows.append(row)
        return {"items": rows, "limit": 50}


def assignees(s, u, ident, search=""):
    with s.db.connect() as c:
        need(s.permitted(u, "tsd.supervise"), "Нет права передавать сессии ТСД", 403)
        row = load(s, c, u, ident, supervisor=True)
        items = []
        for candidate in records(c, "SELECT * FROM users WHERE active=1 ORDER BY name,id"):
            candidate = s.parse_user(candidate)
            if (
                candidate["id"] == row["user_id"]
                or not s.permitted(candidate, "tsd.use")
                or not all(s.permitted(candidate, p) for p in RIGHTS[row["kind"]])
            ):
                continue
            if (
                candidate["owners"]
                and row["owner_id"] not in candidate["owners"]
                or candidate["warehouses"]
                and row["warehouse_id"] not in candidate["warehouses"]
            ):
                continue
            if (
                search
                and search.casefold()
                not in (candidate["name"] + " " + candidate["username"]).casefold()
            ):
                continue
            from app.modules.identity.presentation import clean_user

            items.append(clean_user(candidate))
            if len(items) > 500:
                break
        return {"items": items[:500], "truncated": len(items) > 500}


def product_scan(p, barcode):
    if barcode == p["sku"]:
        return dec(1)
    return next(
        (dec(b["factor"]) for b in json.loads(p["barcodes"]) if b["code"] == barcode),
        dec(0),
    )


def eligible_document(doc, kind):
    if kind == "receipt":
        need(
            doc["kind"] == "receipt" and doc["status"] in ("expected", "receiving", "partial"),
            "Поставка не принимает товары",
            409,
            "DOCUMENT_NOT_READY",
        )
        from app.modules.inbound.receiving import stage

        meta = json.loads(doc["body"]).get("inbound", {})
        current = stage(doc)
        need(
            current not in ("hold", "canceled", "completed", "quality", "closure_review"),
            "Поставка остановлена или ожидает контроля",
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
    else:
        need(
            doc["kind"] == "order" and doc["status"] == "picked",
            "Сначала завершите отбор заказа",
            409,
            "DOCUMENT_NOT_READY",
        )


def command(s, c, u, a, d):
    if not a.startswith("tsd."):
        return None
    if a == "tsd.open":
        kind = d.get("kind")
        authorize(s, u, kind, write=True)
        doc = s.get(c, "documents", d.get("document_id"), u)
        eligible_document(doc, kind)
        if kind == "packing":
            need(
                not one(
                    c,
                    "SELECT id FROM scan_sessions WHERE document_id=? AND kind='packing' AND status='open' AND user_id<>?",
                    (doc["id"], u["id"]),
                ),
                "Заказ уже упаковывает другой сотрудник. Для передачи обратитесь к начальнику смены.",
                409,
                "PACKING_IN_USE",
            )
        existing = one(
            c,
            "SELECT id FROM scan_sessions WHERE document_id=? AND user_id=? AND kind=? AND status='open'",
            (doc["id"], u["id"], kind),
        )
        if existing:
            old = json.loads(
                one(c, "SELECT body FROM scan_sessions WHERE id=?", (existing["id"],))["body"]
            )
            need(
                (old.get("mode") == "multi") == (d.get("mode") == "multi"),
                "У вас уже открыта упаковка другого режима: завершите или отмените её",
                409,
                "PACK_MODE_CONFLICT",
            )
            return {"id": existing["id"], "resumed": True}
        ident = uid("scan_")
        stamp = now()
        body = {
            "lines": [],
            "scans": [],
            "base_document_version": doc["version"],
            "device": str(d.get("device", "web-tsd"))[:120],
        }
        if kind == "packing":
            body["repacking"] = bool(json.loads(doc["body"]).get("unit_resolution_act_id"))
            from app.modules.quality.inspections import bindings
            from app.modules.packing.policies import capture
            from app.modules.packing.instructions import capture as instruction_capture

            body["instruction_rules"] = instruction_capture(c, doc)
            body["instruction_media_before"] = [
                x["id"]
                for x in records(
                    c,
                    "SELECT id FROM media WHERE entity_type='document'AND entity_id=?",
                    (doc["id"],),
                )
            ]
            body["quality_rules"] = bindings(c, doc, json.loads(doc["body"]))
            body["packing_rules"] = capture(c, doc)
        if kind == "packing" and d.get("mode") == "multi":
            from app.modules.packing.multi_place import initialize

            initialize(s, c, u, doc, body)
        c.execute(
            "INSERT INTO scan_sessions(id,kind,document_id,user_id,owner_id,warehouse_id,body,created,updated)VALUES(?,?,?,?,?,?,?,?,?)",
            (
                ident,
                kind,
                doc["id"],
                u["id"],
                doc["owner_id"],
                doc["warehouse_id"],
                dumps(body),
                stamp,
                stamp,
            ),
        )
        s.event(
            c,
            u,
            a,
            ident,
            doc["owner_id"],
            doc["warehouse_id"],
            {"document_id": doc["id"], "kind": kind, "device": body["device"]},
        )
        return {"id": ident, "resumed": False}
    row = load(
        s,
        c,
        u,
        d.get("id"),
        write=a not in ("tsd.cancel", "tsd.handover"),
        supervisor=a in ("tsd.cancel", "tsd.handover"),
    )
    need(row["status"] == "open", "Сессия уже завершена", 409, "SESSION_CLOSED")
    need(
        row["version"] == int(d.get("version", -1)),
        "Сессия изменилась: обновите данные",
        409,
        "VERSION_CONFLICT",
    )
    body = row["body"]
    doc = s.get(c, "documents", row["document_id"], u)
    if a == "tsd.handover":
        need(s.permitted(u, "tsd.supervise"), "Нет права передавать сессию", 403)
        reason = str(d.get("reason", "")).strip()
        need(
            3 <= len(reason) <= 1000 and d.get("physical_confirmed") is True,
            "Укажите основание и подтвердите физическую передачу",
        )
        eligible_document(doc, row["kind"])
        target = s.parse_user(
            one(c, "SELECT * FROM users WHERE id=? AND active=1", (d.get("user_id"),))
        )
        need(
            target and target["id"] != row["user_id"],
            "Выберите другого активного сотрудника",
        )
        authorize(s, target, row["kind"], write=True)
        s.scope(target, row["owner_id"], row["warehouse_id"])
        from app.modules.workforce.staff import guard_location

        for line in body.get("lines", []):
            guard_location(c, target, line.get("location_id"))
        if row["kind"] == "packing":
            for item in records(
                c,
                "SELECT st.location_id FROM reservations r JOIN stock st ON st.id=r.stock_id WHERE r.order_id=?",
                (doc["id"],),
            ):
                guard_location(c, target, item["location_id"])
        need(
            not one(
                c,
                "SELECT id FROM scan_sessions WHERE document_id=? AND kind=? AND user_id=? AND status='open' AND id<>?",
                (doc["id"], row["kind"], target["id"], row["id"]),
            ),
            "У сотрудника уже есть своя открытая сессия этого документа",
            409,
            "SESSION_CONFLICT",
        )
        c.execute(
            "UPDATE scan_sessions SET user_id=?,updated=?,version=version+1 WHERE id=?",
            (target["id"], now(), row["id"]),
        )
        s.event(
            c,
            u,
            a,
            row["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {
                "document_id": doc["id"],
                "previous_user": row["user_id"],
                "next_user": target["id"],
                "reason": reason,
                "physical_confirmed": True,
                "version": row["version"] + 1,
                "scans_retained": True,
                "kind": row["kind"],
            },
        )
        return {
            "id": row["id"],
            "user_id": target["id"],
            "version": row["version"] + 1,
            "transferred": True,
        }
    if a == "tsd.cancel":
        if any(
            place.get("material_consumption_id")
            or place.get("previous_material_consumptions")
            or place.get("instruction_placements")
            for place in body.get("places", [])
        ):
            need(
                d.get("physical_goods_secured") is True,
                "Подтвердите сохранность товара. Уже израсходованная упаковка автоматически не возвращается.",
                409,
                "PACK_PHYSICAL_CANCEL_REQUIRED",
            )
        reason = str(d.get("reason", "")).strip()
        need(3 <= len(reason) <= 1000, "Укажите основание отмены")
        c.execute(
            "UPDATE scan_sessions SET status='canceled',updated=?,version=version+1 WHERE id=?",
            (now(), row["id"]),
        )
        s.event(
            c,
            u,
            a,
            row["id"],
            row["owner_id"],
            row["warehouse_id"],
            {"reason": reason, "document_id": doc["id"], "scans_retained": True},
        )
        return {"id": row["id"], "status": "canceled"}
    eligible_document(doc, row["kind"])
    if body.get("mode") == "multi":
        from app.modules.packing.multi_place import command as multi_command

        return multi_command(s, c, u, a, d, row, doc)
    if a == "tsd.receipt.add":
        need(row["kind"] == "receipt", "Это не сессия приёмки")
        need(
            len(body["lines"]) < 1000,
            "В сессии не более 1000 строк: проведите текущую часть",
        )
        p = s.product(c, u, d.get("product_id"))
        need(
            p["owner_id"] == doc["owner_id"] and p["active"] and p["type"] != "service",
            "Товар не подходит этой поставке",
        )
        barcode = str(d.get("barcode", "")).rstrip("\r\n")
        factor = product_scan(p, barcode)
        need(
            factor > 0,
            "Сначала сканируйте артикул или зарегистрированный штрихкод товара",
            409,
            "WRONG_BARCODE",
        )
        amount = positive(d.get("quantity", qty(factor)))
        need(
            p["unit"] != "шт" or amount == amount.to_integral(),
            "Штучный товар принимается целыми единицами",
        )
        line = {"line_id": uid("sl_"), "product_id": p["id"], "quantity": qty(amount)}
        for field in ("lot", "expiry", "lpn"):
            line[field] = str(d.get(field, "")).strip()
        line["quality"] = d.get("quality", "useful")
        line["state"] = d.get("state", "stock")
        need(
            line["quality"] in ("useful", "defective")
            and line["state"] in ("stock", "quarantine", "long_storage", "transit"),
            "Неверное качество или фонд",
        )
        if p["tracking"] == "lot":
            need(line["lot"], "Сканируйте или укажите партию")
        if p["expiry_required"]:
            need(line["expiry"], "Укажите срок годности")
        if line["expiry"]:
            try:
                date.fromisoformat(line["expiry"])
            except ValueError:
                need(False, "Дата годности должна быть в формате ГГГГ-ММ-ДД")
        if p["tracking"] in ("serial", "marked"):
            need(amount == 1, "Экземплярный товар сканируется по одной единице")
            serial = str(d.get("serial", "")).strip()
            mark = str(d.get("mark_raw", "")).rstrip("\r\n")
            serial_barcode = str(d.get("serial_barcode", "")).rstrip("\r\n")
            need(serial, "Укажите серийный номер")
            need(
                serial_barcode == (mark if p["tracking"] == "marked" else serial)
                and serial_barcode,
                "Подтвердите сканированием полный код экземпляра",
                409,
                "WRONG_BARCODE",
            )
            need(
                not any(
                    sr.get("serial") == serial for l in body["lines"] for sr in l.get("serials", [])
                ),
                "Этот экземпляр уже отсканирован",
                409,
                "DUPLICATE_SCAN",
            )
            need(
                not any(
                    dec(r["quantity"]) > 0
                    for r in records(
                        c,
                        "SELECT quantity FROM stock WHERE owner_id=? AND serial=?",
                        (p["owner_id"], serial),
                    )
                ),
                "Экземпляр уже находится на складе",
                409,
                "SERIAL_ALREADY_USED",
            )
            line["serials"] = [{"serial": serial, "mark_raw": mark}]
        else:
            need(
                not d.get("serial") and not d.get("mark_raw"),
                "Для этой карточки не настроен экземплярный учёт",
            )
        loc = s.get(c, "locations", d.get("location_id"), u)
        need(
            loc["warehouse_id"] == doc["warehouse_id"]
            and not loc["blocked"]
            and loc["kind"] != "virtual",
            "Выберите физическую ячейку этого склада",
        )
        need(
            d.get("location_barcode") == loc["code"],
            "Подтвердите ячейку размещения сканированием",
            409,
            "WRONG_BARCODE",
        )
        need(loc["temperature"] == p["temperature"], "Не совпадают условия хранения")
        s.ensure_owner_location(c, p["owner_id"], loc["id"])
        line["location_id"] = loc["id"]
        planned = json.loads(doc["body"])
        limit = sum(
            (dec(l["quantity"]) for l in planned["lines"] if l["product_id"] == p["id"]),
            dec(0),
        )
        posted = dec(planned.get("posted", {}).get(p["id"], 0))
        in_session = sum(
            (dec(l["quantity"]) for l in body["lines"] if l["product_id"] == p["id"]),
            dec(0),
        )
        need(
            limit > 0,
            "Товар отсутствует в плане: оформите отдельную поставку или неопознанное поступление",
        )
        need(
            planned.get("allow_surplus") or posted + in_session + amount <= limit,
            "Количество превышает непринятый остаток поставки",
            409,
            "RECEIPT_EXCESS",
        )
        line["scan_evidence"] = {
            "product_barcode": barcode,
            "serial_barcode": d.get("serial_barcode", ""),
            "location_barcode": loc["code"],
            "at": now(),
            "product_version": p["version"],
        }
        body["lines"].append(line)
    elif a == "tsd.pack.scan":
        need(row["kind"] == "packing", "Это не сессия упаковки")
        need(len(body["scans"]) < 10000, "Не более 10 000 сканов в сессии")
        code = str(d.get("barcode", "")).rstrip("\r\n")
        need(code, "Сканируйте товар")
        allocs = records(
            c,
            "SELECT s.*,r.quantity AS reserved_qty FROM reservations r JOIN stock s ON s.id=r.stock_id WHERE r.order_id=?",
            (doc["id"],),
        )
        scan = {"barcode": code, "quantity": qty(positive(d.get("quantity", 1)))}
        s.packing_matches(c, u, allocs, body["scans"] + [scan])
        body["scans"].append(scan)
    elif a == "tsd.line.remove":
        reason = str(d.get("reason", "")).strip()
        need(3 <= len(reason) <= 1000, "Укажите основание удаления скана")
        if row["kind"] == "receipt":
            before = len(body["lines"])
            body["lines"] = [line for line in body["lines"] if line["line_id"] != d.get("line_id")]
            need(len(body["lines"]) < before, "Строка не найдена", 404)
        else:
            index = int(d.get("index", -1))
            need(0 <= index < len(body["scans"]), "Скан не найден", 404)
            body["scans"].pop(index)
    elif a == "tsd.commit":
        if row["kind"] == "receipt":
            need(body["lines"], "Сначала отсканируйте товары")
            for line in body["lines"]:
                need(
                    s.product(c, u, line["product_id"])["version"]
                    == line["scan_evidence"]["product_version"],
                    "Карточка товара изменилась: проверьте и пересканируйте строку",
                    409,
                    "PRODUCT_CHANGED",
                )
            lines = [
                {k: v for k, v in l.items() if k not in ("line_id", "scan_evidence")}
                for l in body["lines"]
            ]
            result = s.execute(
                c,
                u,
                "receipt.post",
                {"id": doc["id"], "lines": lines, "source_session_id": row["id"]},
            )
        else:
            result = s.execute(
                c,
                u,
                "order.pack",
                {
                    "id": doc["id"],
                    "scans": body["scans"],
                    "weight_g": d.get("weight_g"),
                    "boxes": d.get("boxes", 1),
                    "material": d.get("material", "Короб"),
                    "source_session_id": row["id"],
                    **{
                        key: d[key]
                        for key in (
                            "material_stock_id",
                            "material_barcode",
                            "material_location_barcode",
                            "material_scans",
                            "physical_fit_confirmed",
                        )
                        if key in d
                    },
                },
            )
        body["result"] = result
        c.execute(
            "UPDATE scan_sessions SET status='committed',body=?,updated=?,version=version+1 WHERE id=?",
            (dumps(body), now(), row["id"]),
        )
        s.event(
            c,
            u,
            a,
            row["id"],
            row["owner_id"],
            row["warehouse_id"],
            {"document_id": doc["id"], "kind": row["kind"], "result": result},
        )
        return {
            "id": row["id"],
            "status": "committed",
            "document_id": doc["id"],
            "result": result,
        }
    else:
        return None
    c.execute(
        "UPDATE scan_sessions SET body=?,updated=?,version=version+1 WHERE id=?",
        (dumps(body), now(), row["id"]),
    )
    s.event(
        c,
        u,
        a,
        row["id"],
        row["owner_id"],
        row["warehouse_id"],
        {
            "document_id": doc["id"],
            "line_id": body["lines"][-1]["line_id"] if a == "tsd.receipt.add" else d.get("line_id"),
            "barcode": d.get("barcode"),
            "reason": d.get("reason", ""),
            "line_count": len(body["lines"]),
            "scan_count": len(body["scans"]),
        },
    )
    return {"id": row["id"], "version": row["version"] + 1}
