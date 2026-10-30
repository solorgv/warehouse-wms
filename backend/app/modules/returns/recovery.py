"""Physical reconciliation of interrupted work, separate from its original result.

Goods must be rechecked at their original quarantine addresses. Missing material
is never silently called consumed: the operator declares actual consumption,
and an independent approver confirms it within the original client's ceiling.
"""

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
from app.shared.validation import positive

ACTIVE = ("in_progress", "reconciling", "reconciliation_review")


def material_groups(c, doc):
    from app.modules.returns.disposition import scans

    groups = {}
    for scan in scans(c, doc["id"]):
        if scan["kind"] != "material":
            continue
        stock = json.loads(scan["analytics"])
        key = scan["stock_id"]
        approved = next(
            x for x in doc["body"]["materials"] if x["product_id"] == scan["product_id"]
        )
        if key not in groups:
            groups[key] = {
                "stock_id": key,
                "product_id": scan["product_id"],
                "quantity": dec(0),
                "source": stock,
                "barcodes": [],
                **{k: approved[k] for k in ("sku", "name", "unit")},
            }
        groups[key]["quantity"] += dec(scan["quantity"])
        if scan["barcode"] not in groups[key]["barcodes"]:
            groups[key]["barcodes"].append(scan["barcode"])
    return [{**row, "quantity": qty(row["quantity"])} for row in groups.values()]


def recovery_scans(c, doc):
    from app.modules.returns.disposition import scans

    return [x for x in scans(c, doc["id"]) if x["kind"] in ("recovery_goods", "recovery_material")]


def recovered(c, doc, kind, key):
    field = "hold_id" if kind == "recovery_goods" else "stock_id"
    return sum(
        (
            dec(x["quantity"])
            for x in recovery_scans(c, doc)
            if x["kind"] == kind and x[field] == key
        ),
        dec(0),
    )


def normalized_consumption(c, doc, raw):
    need(
        isinstance(raw, list)
        and len(raw) <= 200
        and all(isinstance(x, dict) and isinstance(x.get("stock_id"), str) for x in raw),
        "Укажите фактический расход материалов по исходным остаткам",
    )
    groups = {x["stock_id"]: x for x in material_groups(c, doc)}
    result = []
    seen = set()
    for row in raw:
        ident = row["stock_id"]
        need(
            ident in groups and ident not in seen,
            "Остаток материала не входит в физические сканы или повторён",
        )
        seen.add(ident)
        amount = positive(row.get("quantity"))
        reason = str(row.get("reason", "")).strip()
        group = groups[ident]
        need(10 <= len(reason) <= 2000, "Фактический расход требует подробного основания")
        need(
            group["unit"] != "шт" or amount == amount.to_integral(),
            "Штучный материал расходуется целыми единицами",
        )
        need(
            amount <= dec(group["quantity"]),
            "Фактический расход превышает отсканированный материал",
            409,
            "RECONCILIATION_MATERIAL_LIMIT",
        )
        result.append(
            {
                **{k: group[k] for k in ("stock_id", "product_id", "sku", "name", "unit")},
                "quantity": qty(amount),
                "reason": reason,
            }
        )
    for ident, group in groups.items():
        used = sum((dec(x["quantity"]) for x in result if x["stock_id"] == ident), dec(0))
        returned = recovered(c, doc, "recovery_material", ident)
        need(
            used + returned == dec(group["quantity"]),
            "Каждая отсканированная единица упаковки должна быть возвращена на исходный адрес либо явно подтверждена как фактически израсходованная",
            409,
            "RECONCILIATION_MATERIAL_BALANCE",
        )
    return result


def goods_complete(s, c, u, doc):
    from app.modules.returns.disposition import current_hold
    from app.modules.inventory.inventory import unlocked

    for line in doc["body"]["lines"]:
        hold, stock, _ = current_hold(s, c, u, line["hold_id"], check_profile=False)
        need(
            dec(hold["remaining"]) >= dec(line["quantity"]),
            "Удержанный остаток изменился: нужна предметная сверка",
            409,
        )
        unlocked(c, doc["owner_id"], stock["location_id"])
        need(
            recovered(c, doc, "recovery_goods", line["hold_id"]) == dec(line["quantity"]),
            "Сначала физически проверьте весь согласованный товар на исходных адресах карантина",
            409,
            "RECONCILIATION_GOODS_INCOMPLETE",
        )


def command(s, c, u, a, d):
    from app.modules.returns.disposition import get, current_hold, photos, digest
    from app.modules.inventory.inventory import unlocked

    doc = get(s, c, u, d.get("id"), d.get("version", -1))
    body = doc["body"]
    reason = str(d.get("reason", "")).strip()
    if a == "disposition.reconcile.start":
        need(
            doc["status"] == "in_progress",
            "Сверка запускается только для незавершённой физической обработки",
            409,
        )
        need(
            (body.get("executor") == u["id"] or s.permitted(u, "tsd.supervise"))
            and s.permitted(u, "quality.write"),
            "Нужен исполнитель или ответственный товаровед смены",
            403,
        )
        need(
            d.get("physical_confirmed") is True and 10 <= len(reason) <= 2000,
            "Подтвердите фактическую передачу на сверку и подробно объясните остановку",
        )
        prior = records(
            c,
            "SELECT id FROM media WHERE entity_type='document'AND entity_id=? AND category='photo'AND archived=0",
            (doc["id"],),
        )
        body["reconciliation"] = {
            "started_by": u["id"],
            "started_name": u["name"],
            "started_at": now(),
            "reason": reason,
            "original_executor": body["executor"],
            "preexisting_photo_ids": [x["id"] for x in prior],
            "reviews": [],
        }
        body.update(executor=u["id"], lease=secrets.token_hex(20), target_verified=False)
        s.save_doc(c, doc, body, "reconciling")
    elif a in (
        "disposition.reconcile.scan",
        "disposition.reconcile.scan.void",
        "disposition.reconcile.submit",
    ):
        need(
            doc["status"] == "reconciling"
            and body.get("executor") == u["id"]
            and d.get("lease") == body.get("lease")
            and s.permitted(u, "quality.write"),
            "Сверка у другого сотрудника или уже представлена на проверку",
            403,
            "DISPOSITION_CUSTODY",
        )
        if a == "disposition.reconcile.scan":
            code = d.get("barcode")
            need(
                isinstance(code, str) and 1 <= len(code) <= 8192,
                "Сканируйте физический код товара",
            )
            amount = positive(d.get("quantity", "1"))
            if d.get("material_stock_id"):
                group = next(
                    (x for x in material_groups(c, doc) if x["stock_id"] == d["material_stock_id"]),
                    None,
                )
                need(group, "Материал не был отсканирован в этой обработке")
                stock = s.get(c, "stock", group["stock_id"], u)
                source = group["source"]
                line = group
                kind = "recovery_material"
                hold_id = ""
                key = stock["id"]
                need(
                    code in group["barcodes"],
                    "Сканируйте исходный код фактически выделенного материала",
                    409,
                    "WRONG_BARCODE",
                )
                need(
                    all(
                        stock[k] == source[k]
                        for k in (
                            "owner_id",
                            "warehouse_id",
                            "product_id",
                            "location_id",
                            "lot",
                            "expiry",
                            "quality",
                            "state",
                        )
                    ),
                    "Аналитика материала изменилась после физического выделения",
                    409,
                )
            else:
                line = next((x for x in body["lines"] if x["hold_id"] == d.get("hold_id")), None)
                need(line, "Товара нет в согласованном распоряжении")
                _, stock, product = current_hold(s, c, u, line["hold_id"], check_profile=False)
                kind = "recovery_goods"
                hold_id = line["hold_id"]
                key = hold_id
                if line["tracking"] in ("serial", "marked"):
                    need(
                        code
                        == (stock["mark_raw"] if line["tracking"] == "marked" else stock["serial"])
                        and amount == 1,
                        "Сканируйте полный исходный код экземпляра",
                        409,
                        "WRONG_BARCODE",
                    )
                else:
                    ret = s.get(c, "documents", body["return_id"], u)
                    order = s.get(c, "documents", json.loads(ret["body"])["order_id"], u)
                    snapshot = next(
                        (
                            x.get("product_snapshot")
                            for x in json.loads(order["body"]).get("lines", [])
                            if x["product_id"] == line["product_id"]
                        ),
                        None,
                    )
                    from app.modules.devices.tsd import product_scan

                    original = (
                        {
                            **product,
                            "sku": snapshot["sku"],
                            "barcodes": dumps(snapshot["barcodes"]),
                        }
                        if snapshot
                        else {**product, "sku": line["sku"]}
                    )
                    need(
                        product_scan(original, code) == 1,
                        "Сканируйте исходный базовый код возвращённого товара",
                        409,
                        "WRONG_BARCODE",
                    )
                if line["tracking"] == "lot":
                    need(
                        d.get("lot") == stock["lot"] and d.get("expiry", "") == stock["expiry"],
                        "Подтвердите исходную фактическую партию и срок",
                        409,
                        "WRONG_LOT",
                    )
            need(
                line["unit"] != "шт" or amount == 1,
                "Каждая штука подтверждается отдельным сканом",
            )
            need(
                recovered(c, doc, kind, key) + amount <= dec(line["quantity"]),
                "Количество подтверждения превышает исходный состав",
                409,
                "RECONCILIATION_EXCESS",
            )
            location = s.get(c, "locations", stock["location_id"], u)
            need(
                location["kind"] != "virtual"
                and not location["blocked"]
                and d.get("source_barcode") == location["code"],
                "Проверьте исходный физический адрес",
                409,
                "WRONG_LOCATION",
            )
            unlocked(c, doc["owner_id"], location["id"])
            c.execute(
                "INSERT INTO disposition_scans(id,document_id,kind,hold_id,stock_id,product_id,quantity,barcode,source_barcode,analytics,created_by,created)VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    uid("dscan_"),
                    doc["id"],
                    kind,
                    hold_id,
                    stock["id"],
                    stock["product_id"],
                    qty(amount),
                    code,
                    location["code"],
                    dumps(stock),
                    u["id"],
                    now(),
                ),
            )
            s.save_doc(c, doc, body)
        elif a == "disposition.reconcile.scan.void":
            need(3 <= len(reason) <= 2000, "Объясните исправление")
            scan = one(
                c,
                "SELECT * FROM disposition_scans WHERE id=? AND document_id=? AND voided=0 AND kind IN('recovery_goods','recovery_material')",
                (d.get("scan_id"), doc["id"]),
            )
            need(scan, "Нет действующего скана сверки", 409)
            c.execute(
                "UPDATE disposition_scans SET voided=1,voided_by=?,void_reason=?,voided_at=? WHERE id=?",
                (u["id"], reason, now(), scan["id"]),
            )
            s.save_doc(c, doc, body)
        else:
            need(
                d.get("physical_complete") is True and 10 <= len(reason) <= 2000,
                "Подтвердите полную физическую сверку и результат",
            )
            goods_complete(s, c, u, doc)
            consumed = normalized_consumption(c, doc, d.get("consumed_materials", []))
            evidence = photos(
                c,
                doc,
                d.get("photo_ids"),
                body["reconciliation"]["preexisting_photo_ids"],
            )
            submission = {
                "submitted_by": u["id"],
                "submitted_name": u["name"],
                "submitted_at": now(),
                "reason": reason,
                "consumed_materials": consumed,
                "photos": evidence,
                "scans_sha256": digest(recovery_scans(c, doc)),
                "physical_complete": True,
            }
            body["reconciliation"]["submission"] = submission
            body["fixed_photos"] = body.get("fixed_photos", []) + evidence
            s.save_doc(c, doc, body, "reconciliation_review")
            s.event(
                c,
                u,
                a,
                doc["id"],
                doc["owner_id"],
                doc["warehouse_id"],
                {"submission": submission, "stock_changed": False},
            )
            return {"id": doc["id"], "stock_changed": False}
    elif a in ("disposition.reconcile.approve", "disposition.reconcile.reject"):
        need(
            doc["status"] == "reconciliation_review" and s.permitted(u, "quality.write"),
            "Сверка не представлена или нет права товароведа",
            409,
        )
        need(
            isinstance(d.get("reconciliation_approved"), bool)
            and d["reconciliation_approved"] == (a == "disposition.reconcile.approve")
            and 10 <= len(reason) <= 2000,
            "Нужно явное независимое решение с подробным основанием",
        )
        rec = body["reconciliation"]
        submission = rec["submission"]
        participants = {
            rec["started_by"],
            rec["original_executor"],
            submission["submitted_by"],
            body["executor"],
        }
        participants.update(
            x["created_by"]
            for x in records(
                c,
                "SELECT created_by FROM disposition_scans WHERE document_id=?",
                (doc["id"],),
            )
        )
        need(
            u["id"] not in participants,
            "Сверку подтверждает сотрудник, не участвовавший в физической обработке",
            403,
            "RECONCILIATION_SEPARATION",
        )
        review = {
            "user_id": u["id"],
            "user_name": u["name"],
            "created": now(),
            "approved": d["reconciliation_approved"],
            "reason": reason,
        }
        rec["reviews"].append(review)
        if a == "disposition.reconcile.reject":
            rec.setdefault("previous_submissions", []).append(rec.pop("submission"))
            body["lease"] = secrets.token_hex(20)
            s.save_doc(c, doc, body, "reconciling")
        else:
            goods_complete(s, c, u, doc)
            need(
                digest(recovery_scans(c, doc)) == submission["scans_sha256"],
                "Состав сверки изменился",
                409,
            )
            normalized_consumption(c, doc, submission["consumed_materials"])
            evidence = photos(
                c,
                doc,
                [x["id"] for x in submission["photos"]],
                rec["preexisting_photo_ids"],
            )
            need(
                {x["id"]: x["sha256"] for x in evidence}
                == {x["id"]: x["sha256"] for x in submission["photos"]},
                "Доказательства сверки изменились",
                409,
            )
            eid = s.event(
                c,
                u,
                a,
                doc["id"],
                doc["owner_id"],
                doc["warehouse_id"],
                {"review": review, "money_refunded": False},
            )
            groups = {x["stock_id"]: x for x in material_groups(c, doc)}
            for used in submission["consumed_materials"]:
                group = groups[used["stock_id"]]
                stock = s.get(c, "stock", used["stock_id"], u)
                product = s.product(c, u, used["product_id"])
                saved = group["source"]
                need(
                    product["unit"] == group["unit"]
                    and product["type"] == "pack"
                    and product["tracking"] == "bulk",
                    "Профиль израсходованного материала изменился; нужна предметная сверка единиц",
                    409,
                    "DISPOSITION_MATERIAL_PROFILE",
                )
                need(
                    all(
                        stock[k] == saved[k]
                        for k in (
                            "product_id",
                            "location_id",
                            "lot",
                            "expiry",
                            "quality",
                            "state",
                        )
                    ),
                    "Источник расхода изменился",
                    409,
                )
                s.stock_remove(
                    c,
                    u,
                    stock["id"],
                    dec(used["quantity"]),
                    eid,
                    "Подтверждённый расход при остановке переупаковки",
                    disposition_id=doc["id"],
                )
            client = one(
                c,
                "SELECT * FROM disposition_decisions WHERE document_id=?",
                (doc["id"],),
            )
            need(
                client and json.loads(client["snapshot"])["approved"] is True,
                "Нет исходного согласия клиента",
                409,
            )
            from app.modules.returns.disposition import scans

            snapshot = {
                "result": "reconciled",
                "document_id": doc["id"],
                "number": doc["number"],
                "plan": body,
                "client_decision": json.loads(client["snapshot"]),
                "client_decision_sha256": client["sha256"],
                "authorization": None,
                "prior_authorizations": records(
                    c,
                    "SELECT * FROM disposition_authorizations WHERE document_id=?",
                    (doc["id"],),
                ),
                "reconciliation": rec,
                "scans": records(
                    c,
                    "SELECT * FROM disposition_scans WHERE document_id=? ORDER BY created,id",
                    (doc["id"],),
                ),
                "photos": evidence,
                "executor": submission["submitted_by"],
                "executor_name": submission["submitted_name"],
                "approved_by": u["id"],
                "approved_name": u["name"],
                "completed": now(),
                "reason": reason,
                "certificate_reference": "",
                "outputs": [],
                "movements": records(c, "SELECT * FROM movements WHERE event_id=?", (eid,)),
                "goods_returned_to_quarantine": True,
                "original_operation_completed": False,
                "money_refunded": False,
            }
            act_id = uid("dact_")
            c.execute(
                "INSERT INTO disposition_acts VALUES(?,?,?,?,?,?)",
                (act_id, doc["id"], dumps(snapshot), digest(snapshot), u["id"], now()),
            )
            rec.update(closed_by=u["id"], closed_at=now())
            s.save_doc(c, doc, body, "reconciled")
            s.emit(
                c,
                eid,
                doc["owner_id"],
                "return_disposition_reconciled",
                {
                    "disposition_id": doc["id"],
                    "return_id": body["return_id"],
                    "act_id": act_id,
                    "original_operation_completed": False,
                    "goods_remain_in_quarantine": True,
                    "consumed_materials": submission["consumed_materials"],
                    "money_refunded": False,
                },
            )
            return {
                "id": doc["id"],
                "act_id": act_id,
                "status": "reconciled",
                "stock_changed": bool(submission["consumed_materials"]),
                "goods_released": False,
                "money_refunded": False,
            }
    else:
        need(False, "Неизвестная команда сверки")
    s.event(
        c,
        u,
        a,
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {"reason": reason, "stock_changed": False},
    )
    return {"id": doc["id"], "stock_changed": False}
