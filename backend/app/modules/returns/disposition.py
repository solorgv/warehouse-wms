"""Client consent and physical disposition of newly received return inventory.

Holds protect fungible quantities, not imaginary physical containers. A plan never
changes the intake act. Every movement is posted atomically after physical scans.
Historical stock without an intake hold requires a separate reconciliation.
"""

import hashlib
import json
import secrets
from datetime import date, timedelta
from app.infrastructure.persistence.sqlite import (
    one,
    records,
    uid,
    now,
    dumps,
    dec,
    qty,
)
from app.modules.identity.roles import CLIENT_ROLES
from app.shared.errors import need
from app.shared.validation import positive

ACTIONS = {"release", "repack", "dispose"}


def digest(value):
    return hashlib.sha256(dumps(value).encode()).hexdigest()


def capture(s, c, doc, event_id):
    """Called in the intake transaction, only for actual inbound movements."""
    for movement in records(
        c,
        "SELECT * FROM movements WHERE event_id=? AND from_id='' AND to_id<>''",
        (event_id,),
    ):
        stock = one(c, "SELECT * FROM stock WHERE id=?", (movement["to_id"],))
        c.execute(
            "INSERT INTO return_holds(id,return_id,movement_id,stock_id,quantity,remaining,analytics,created) VALUES(?,?,?,?,?,?,?,?)",
            (
                uid("rhold_"),
                doc["id"],
                movement["id"],
                stock["id"],
                movement["quantity"],
                movement["quantity"],
                dumps(stock),
                now(),
            ),
        )


def held(c, stock_id):
    return sum(
        (
            dec(x["remaining"])
            for x in records(c, "SELECT remaining FROM return_holds WHERE stock_id=?", (stock_id,))
        ),
        dec(0),
    )


def material_held(c, stock_id, exclude=None):
    return sum(
        (
            dec(x["quantity"])
            for x in records(
                c,
                "SELECT sc.quantity,sc.document_id FROM disposition_scans sc JOIN documents d ON d.id=sc.document_id WHERE sc.stock_id=? AND sc.kind='material' AND sc.voided=0 AND d.status IN('in_progress','reconciling','reconciliation_review')",
                (stock_id,),
            )
            if x["document_id"] != exclude
        ),
        dec(0),
    )


def busy_locations(c, owner, warehouse):
    """Physical work excludes counts even before the atomic stock posting."""
    result = {}
    for doc in records(
        c,
        "SELECT id,number,body FROM documents WHERE owner_id=? AND warehouse_id=? AND kind='disposition' AND status IN('in_progress','reconciling','reconciliation_review')",
        (owner, warehouse),
    ):
        body = json.loads(doc["body"])
        locations = {x["source"]["location_id"] for x in body["lines"]}
        if body["location_id"]:
            locations.add(body["location_id"])
        for row in records(
            c,
            "SELECT analytics FROM disposition_scans WHERE document_id=? AND kind='material' AND voided=0",
            (doc["id"],),
        ):
            locations.add(json.loads(row["analytics"])["location_id"])
        for ident in locations:
            result[ident] = doc["number"]
    return result


def sale_eligible(product, stock):
    need(
        product["active"],
        "Архивный товар нельзя выпускать в продажу",
        409,
        "DISPOSITION_PRODUCT_INACTIVE",
    )
    cutoff = (date.today() + timedelta(days=product["min_days"])).isoformat()
    need(
        not stock["expiry"] or stock["expiry"] >= cutoff,
        "Срок товара меньше допустимого остаточного срока. Переупаковка не продлевает срок годности.",
        409,
        "DISPOSITION_SHELF_LIFE",
    )


def work_unlocked(c, doc):
    from app.modules.inventory.inventory import unlocked

    body = doc["body"]
    for line in body["lines"]:
        unlocked(c, doc["owner_id"], line["source"]["location_id"])
    if body["location_id"]:
        unlocked(c, doc["owner_id"], body["location_id"])


def get(s, c, u, ident, version=None):
    need(
        isinstance(ident, str) and 1 <= len(ident) <= 256,
        "Укажите идентификатор распоряжения",
    )
    doc = s.get(c, "documents", ident, u)
    need(doc["kind"] == "disposition", "Это не решение по возврату", 404)
    if version is not None:
        from app.modules.returns.receiving import checked_version

        need(
            doc["version"] == checked_version(version),
            "Решение изменилось. Обновите карточку.",
            409,
            "VERSION_CONFLICT",
        )
    doc["body"] = json.loads(doc["body"])
    return doc


def scans(c, ident):
    return records(
        c,
        "SELECT * FROM disposition_scans WHERE document_id=? AND voided=0 ORDER BY created,id",
        (ident,),
    )


def current_hold(s, c, u, ident, check_profile=True):
    hold = one(c, "SELECT * FROM return_holds WHERE id=?", (ident,))
    need(hold, "Строка карантина не найдена", 404)
    stock = s.get(c, "stock", hold["stock_id"], u)
    original = json.loads(hold["analytics"])
    fields = (
        "owner_id",
        "warehouse_id",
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
    need(
        all(stock[k] == original[k] for k in fields),
        "Аналитика карантина изменилась: нужна сверка",
        409,
        "RETURN_HOLD_CHANGED",
    )
    need(stock["state"] == "quarantine", "Возврат должен оставаться в карантине", 409)
    need(
        dec(stock["quantity"]) >= held(c, stock["id"]),
        "Учётный остаток меньше удержанного карантина: нужна предметная сверка",
        409,
        "RETURN_HOLD_BALANCE",
    )
    product = s.product(c, u, stock["product_id"])
    original_return = s.get(c, "documents", hold["return_id"], u)
    from app.modules.returns.receiving import return_product, shipped_order

    body = json.loads(original_return["body"])
    if check_profile:
        return_product(
            s,
            c,
            u,
            shipped_order(s, c, u, body["order_id"], stock["owner_id"], stock["warehouse_id"]),
            stock["product_id"],
        )
    return hold, stock, product


def photos(c, doc, ids, exclude=()):
    need(
        isinstance(ids, list)
        and 1 <= len(ids) <= 20
        and all(isinstance(x, str) for x in ids)
        and len(ids) == len(set(ids)),
        "Выберите от 1 до 20 фотографий этой операции",
    )
    result = []
    for ident in ids:
        photo = one(
            c,
            "SELECT id,name,sha256,created,created_by FROM media WHERE id=? AND entity_type='document' AND entity_id=? AND category='photo' AND archived=0",
            (ident, doc["id"]),
        )
        need(
            photo and ident not in exclude,
            "Нужна новая фотография этой операции",
            409,
            "DISPOSITION_EVIDENCE",
        )
        result.append(photo)
    return result


def custody(s, u, doc, d):
    body = doc["body"]
    need(
        doc["status"] == "in_progress"
        and body.get("executor") == u["id"]
        and d.get("lease") == body.get("lease"),
        "Операция у другого сотрудника. Нужна физическая передача.",
        403,
        "DISPOSITION_CUSTODY",
    )
    need(
        s.permitted(u, "quality.write"),
        "Нужно действующее право решения по качеству",
        403,
    )


def matching_permit(c, doc):
    rows = records(
        c,
        "SELECT * FROM disposition_authorizations WHERE document_id=? ORDER BY created,id",
        (doc["id"],),
    )
    return next((x for x in reversed(rows) if x["lease"] == doc["body"].get("lease")), None)


def target(s, c, u, doc, ident):
    loc = s.get(c, "locations", ident, u)
    need(
        loc["warehouse_id"] == doc["warehouse_id"]
        and loc["kind"] in ("storage", "long", "packing")
        and not loc["blocked"],
        "Выберите действующую физическую ячейку хранения этого склада",
    )
    return loc


def command(s, c, u, a, d):
    if a.startswith("disposition.reconcile."):
        from app.modules.returns.recovery import command as reconcile

        return reconcile(s, c, u, a, d)
    reason = str(d.get("reason", "")).strip()
    if a == "disposition.request":
        ret = s.get(c, "documents", d.get("return_id"), u)
        need(
            ret["kind"] == "return" and ret["status"] == "completed",
            "Сначала завершите приёмку возврата",
            409,
        )
        action = d.get("operation")
        need(
            isinstance(action, str) and action in ACTIONS and 3 <= len(reason) <= 2000,
            "Выберите действие и основание",
        )
        lines = d.get("lines")
        need(
            isinstance(lines, list) and 1 <= len(lines) <= 200,
            "Выберите строки карантина",
        )
        normalized = []
        seen = set()
        for line in lines:
            need(
                isinstance(line, dict) and isinstance(line.get("hold_id"), str),
                "Нужна строка с идентификатором карантина",
            )
            ident = line.get("hold_id")
            need(ident not in seen, "Объедините повторяющиеся строки")
            seen.add(ident)
            hold, stock, product = current_hold(s, c, u, ident)
            need(hold["return_id"] == ret["id"], "Строка другого возврата", 403)
            amount = positive(line.get("quantity"))
            need(
                product["unit"] != "шт" or amount == amount.to_integral(),
                "Штучный товар учитывается целыми единицами",
            )
            allocated = dec(0)
            for active in records(
                c,
                "SELECT body FROM documents WHERE kind='disposition' AND owner_id=? AND status IN('awaiting_client','approved','in_progress','reconciling','reconciliation_review')",
                (ret["owner_id"],),
            ):
                allocated += sum(
                    (
                        dec(x["quantity"])
                        for x in json.loads(active["body"])["lines"]
                        if x["hold_id"] == ident
                    ),
                    dec(0),
                )
            need(
                amount <= dec(hold["remaining"]) - allocated,
                "Количество уже включено в другое решение",
                409,
                "DISPOSITION_ALLOCATED",
            )
            need(
                action != "release" or stock["quality"] == "useful",
                "Брак требует восстановления и повторного контроля",
                409,
                "DISPOSITION_QUALITY",
            )
            if action != "dispose":
                sale_eligible(product, stock)
            normalized.append(
                {
                    "hold_id": ident,
                    "quantity": qty(amount),
                    "stock_id": stock["id"],
                    "product_id": product["id"],
                    "sku": product["sku"],
                    "name": product["name"],
                    "unit": product["unit"],
                    "tracking": product["tracking"],
                    "source": {
                        k: stock[k]
                        for k in (
                            "location_id",
                            "lot",
                            "expiry",
                            "serial",
                            "mark_raw",
                            "quality",
                            "state",
                            "lpn",
                        )
                    },
                }
            )
        destination = (
            target(s, c, u, ret, d.get("location_id"))["id"] if action != "dispose" else ""
        )
        materials = []
        if action == "repack":
            raw = d.get("materials")
            need(
                isinstance(raw, list) and 1 <= len(raw) <= 20,
                "Для переупаковки укажите согласуемые материалы",
            )
            for line in raw:
                need(
                    isinstance(line, dict) and isinstance(line.get("product_id"), str),
                    "Нужна строка упаковочного материала",
                )
                p = s.product(c, u, line.get("product_id"))
                amount = positive(line.get("quantity"))
                need(
                    p["owner_id"] == ret["owner_id"]
                    and p["type"] == "pack"
                    and p["tracking"] == "bulk"
                    and p["active"],
                    "Нужен упаковочный материал этого клиента с простым учётом",
                )
                need(
                    p["unit"] != "шт" or amount == amount.to_integral(),
                    "Материал расходуется целыми штуками",
                )
                need(
                    p["id"] not in [x["product_id"] for x in materials],
                    "Объедините одинаковые материалы",
                )
                materials.append(
                    {
                        "product_id": p["id"],
                        "quantity": qty(amount),
                        "sku": p["sku"],
                        "name": p["name"],
                        "unit": p["unit"],
                    }
                )
        else:
            need(not d.get("materials"), "Материалы применяются только при переупаковке")
        body = {
            "return_id": ret["id"],
            "operation": action,
            "reason": reason,
            "lines": normalized,
            "materials": materials,
            "location_id": destination,
            "owner_id": ret["owner_id"],
            "warehouse_id": ret["warehouse_id"],
        }
        doc = s.newdoc(c, u, "disposition", body, "awaiting_client")
        s.event(
            c,
            u,
            a,
            doc["id"],
            ret["owner_id"],
            ret["warehouse_id"],
            {"plan_sha256": digest(body), "stock_changed": False},
        )
        return {"id": doc["id"], "stock_changed": False}

    doc = get(s, c, u, d.get("id"), d.get("version", -1))
    body = doc["body"]
    if a == "disposition.decide":
        need(
            u["role"] in CLIENT_ROLES,
            "Распоряжение подтверждает учётная запись клиента",
            403,
            "DISPOSITION_CLIENT_REQUIRED",
        )
        need(
            doc["status"] == "awaiting_client"
            and isinstance(d.get("approve"), bool)
            and 3 <= len(reason) <= 2000,
            "Нужно решение клиента и основание",
            409,
        )
        snapshot = {
            "plan": body,
            "approved": d["approve"],
            "reason": reason,
            "user_id": u["id"],
            "user_name": u["name"],
            "created": now(),
        }
        c.execute(
            "INSERT INTO disposition_decisions VALUES(?,?,?,?,?,?)",
            (
                uid("ddec_"),
                doc["id"],
                dumps(snapshot),
                digest(snapshot),
                u["id"],
                now(),
            ),
        )
        s.save_doc(c, doc, body, "approved" if d["approve"] else "rejected")
    elif a == "disposition.cancel":
        need(
            doc["status"] in ("awaiting_client", "approved") and 3 <= len(reason) <= 2000,
            "Начатую физическую операцию нельзя отменить как невыполненную",
            409,
        )
        if u["role"] in CLIENT_ROLES:
            need(
                s.permitted(u, "return.disposition.approve"),
                "Нет права распоряжения",
                403,
            )
        s.save_doc(c, doc, body, "canceled")
    elif a == "disposition.claim":
        need(
            doc["status"] == "approved" and s.permitted(u, "quality.write"),
            "Нужно согласованное распоряжение и право товароведа",
            409,
        )
        work_unlocked(c, doc)
        for line in body["lines"]:
            _, stock, product = current_hold(s, c, u, line["hold_id"])
            if body["operation"] != "dispose":
                sale_eligible(product, stock)
        body.update(executor=u["id"], lease=secrets.token_hex(20), started_at=now())
        s.save_doc(c, doc, body, "in_progress")
    elif a == "disposition.handover":
        need(
            doc["status"] in ("in_progress", "reconciling")
            and (u["id"] == body.get("executor") or s.permitted(u, "tsd.supervise")),
            "Нет права физической передачи",
            403,
        )
        need(
            d.get("physical_confirmed") is True and 3 <= len(reason) <= 2000,
            "Подтвердите передачу и основание",
        )
        recipient = s.parse_user(
            one(c, "SELECT * FROM users WHERE id=? AND active=1", (d.get("user_id"),))
        )
        need(
            s.permitted(recipient, "return.disposition.execute")
            and s.permitted(recipient, "quality.write")
            and s.permitted(recipient, "return.read"),
            "Получатель должен иметь права товароведа и исполнения решений",
            403,
        )
        s.scope(recipient, doc["owner_id"], doc["warehouse_id"])
        body.update(executor=recipient["id"], lease=secrets.token_hex(20), target_verified=False)
        s.save_doc(c, doc, body)
    elif a in (
        "disposition.scan",
        "disposition.scan.void",
        "disposition.target",
        "disposition.finish",
    ):
        custody(s, u, doc, d)
        permit = matching_permit(c, doc)
        if a == "disposition.scan":
            need(
                not permit,
                "Разрешение на уничтожение зафиксировало состав. Изменение требует передачи и повторного разрешения.",
                409,
                "DISPOSITION_PERMITTED",
            )
            if body["operation"] == "repack" and not body.get("before_photos"):
                body["before_photos"] = photos(c, doc, d.get("before_photo_ids"))
                body["fixed_photos"] = body.get("fixed_photos", []) + body["before_photos"]
            code = str(d.get("barcode", ""))
            amount = positive(d.get("quantity", "1"))
            if d.get("material_stock_id"):
                need(
                    body["operation"] == "repack",
                    "Расход материалов здесь не предусмотрен",
                )
                stock = s.get(c, "stock", d["material_stock_id"], u)
                p = s.product(c, u, stock["product_id"])
                approved = next((x for x in body["materials"] if x["product_id"] == p["id"]), None)
                need(
                    approved
                    and stock["owner_id"] == doc["owner_id"]
                    and stock["warehouse_id"] == doc["warehouse_id"]
                    and stock["quality"] == "useful"
                    and stock["state"] == "stock"
                    and p["type"] == "pack"
                    and p["tracking"] == "bulk",
                    "Материал не соответствует распоряжению",
                    409,
                )
                need(
                    p["unit"] == approved["unit"],
                    "Единица материала изменилась после согласования клиента",
                    409,
                    "DISPOSITION_MATERIAL_PROFILE",
                )
                from app.modules.devices.tsd import product_scan

                need(
                    product_scan(p, code) == 1,
                    "Сканируйте базовый штрихкод материала",
                    409,
                    "WRONG_BARCODE",
                )
                ident = ""
                limit = dec(approved["quantity"])
                category = "material"
            else:
                approved = next(
                    (x for x in body["lines"] if x["hold_id"] == d.get("hold_id")), None
                )
                need(approved, "Строки нет в согласованном распоряжении")
                hold, stock, p = current_hold(s, c, u, approved["hold_id"])
                need(
                    p["tracking"] == approved["tracking"] and p["unit"] == approved["unit"],
                    "Профиль товара изменён",
                    409,
                )
                if p["tracking"] in ("serial", "marked"):
                    need(
                        code
                        == (stock["mark_raw"] if p["tracking"] == "marked" else stock["serial"])
                        and amount == 1,
                        "Сканируйте полный код нужного экземпляра",
                        409,
                        "WRONG_BARCODE",
                    )
                else:
                    from app.modules.returns.receiving import (
                        return_factor,
                        return_product,
                        shipped_order,
                    )

                    ret = s.get(c, "documents", body["return_id"], u)
                    rb = json.loads(ret["body"])
                    p = return_product(
                        s,
                        c,
                        u,
                        shipped_order(
                            s,
                            c,
                            u,
                            rb["order_id"],
                            doc["owner_id"],
                            doc["warehouse_id"],
                        ),
                        p["id"],
                    )
                    need(
                        return_factor(p, code) == 1,
                        "Сканируйте базовый код товара",
                        409,
                        "WRONG_BARCODE",
                    )
                if p["tracking"] == "lot":
                    need(
                        d.get("lot") == stock["lot"] and d.get("expiry", "") == stock["expiry"],
                        "Подтвердите фактическую партию и срок",
                        409,
                        "WRONG_LOT",
                    )
                ident = hold["id"]
                limit = dec(approved["quantity"])
                category = "goods"
            loc = s.get(c, "locations", stock["location_id"], u)
            from app.modules.inventory.inventory import unlocked

            unlocked(c, stock["owner_id"], stock["location_id"])
            need(
                loc["kind"] != "virtual"
                and not loc["blocked"]
                and d.get("source_barcode") == loc["code"],
                "Сканируйте адрес фактического источника",
                409,
                "WRONG_LOCATION",
            )
            need(p["unit"] != "шт" or amount == 1, "Каждая штука сканируется отдельно")
            done = sum(
                (
                    dec(x["quantity"])
                    for x in scans(c, doc["id"])
                    if x["kind"] == category
                    and (
                        x["hold_id"] == ident if category == "goods" else x["product_id"] == p["id"]
                    )
                ),
                dec(0),
            )
            need(
                done + amount <= limit,
                "Количество превышает распоряжение",
                409,
                "DISPOSITION_EXCESS",
            )
            if category == "material":
                sale_eligible(p, stock)
                need(
                    s.free(c, stock["id"]) >= amount,
                    "Материала нет в свободном остатке",
                    409,
                )
            c.execute(
                "INSERT INTO disposition_scans(id,document_id,kind,hold_id,stock_id,product_id,quantity,barcode,source_barcode,analytics,created_by,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    uid("dscan_"),
                    doc["id"],
                    category,
                    ident,
                    stock["id"],
                    p["id"],
                    qty(amount),
                    code,
                    loc["code"],
                    dumps(stock),
                    u["id"],
                    now(),
                ),
            )
            s.save_doc(c, doc, body)
        elif a == "disposition.scan.void":
            need(
                not permit and 3 <= len(reason) <= 2000,
                "После разрешения на уничтожение состав зафиксирован; для исправления нужна передача и повторное разрешение",
                409,
            )
            scan = one(
                c,
                "SELECT * FROM disposition_scans WHERE id=? AND document_id=? AND voided=0",
                (d.get("scan_id"), doc["id"]),
            )
            need(scan, "Скан уже отменён", 409)
            c.execute(
                "UPDATE disposition_scans SET voided=1,voided_by=?,void_reason=?,voided_at=? WHERE id=?",
                (u["id"], reason, now(), scan["id"]),
            )
            s.save_doc(c, doc, body)
        elif a == "disposition.target":
            need(body["operation"] != "dispose", "При уничтожении нет ячейки назначения")
            loc = target(s, c, u, doc, body["location_id"])
            need(
                d.get("barcode") == loc["code"],
                "Сканируйте согласованную ячейку назначения",
                409,
                "WRONG_LOCATION",
            )
            body["target_verified"] = True
            s.save_doc(c, doc, body)
        else:
            return finish(s, c, u, doc, d, permit)
    elif a == "disposition.authorize":
        need(
            doc["status"] == "in_progress" and body["operation"] == "dispose",
            "Операция не готова к разрешению уничтожения",
            409,
        )
        need(
            u["id"] != body.get("executor"),
            "Уничтожение разрешает другой ответственный сотрудник",
            403,
            "DISPOSITION_SEPARATION",
        )
        need(
            not matching_permit(c, doc)
            and d.get("authorize_destruction") is True
            and 10 <= len(reason) <= 2000,
            "Нужно явное разрешение ответственного с основанием",
            409,
        )
        complete(c, doc)
        evidence = photos(c, doc, d.get("photo_ids"))
        snapshot = {
            "executor": body["executor"],
            "lease": body["lease"],
            "scans_sha256": digest(scans(c, doc["id"])),
            "photos": evidence,
            "reason": reason,
            "authorized_by": u["id"],
            "authorized_name": u["name"],
            "created": now(),
        }
        c.execute(
            "INSERT INTO disposition_authorizations VALUES(?,?,?,?,?,?,?,?)",
            (
                uid("dauth_"),
                doc["id"],
                body["lease"],
                dumps(snapshot),
                digest(snapshot),
                u["id"],
                now(),
                body["executor"],
            ),
        )
        body["fixed_photos"] = body.get("fixed_photos", []) + evidence
        s.save_doc(c, doc, body)
    else:
        need(False, "Неизвестная операция распоряжения")
    s.event(
        c,
        u,
        a,
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {"reason": reason, "stock_changed": False, "scan_id": d.get("scan_id")},
    )
    return {"id": doc["id"], "stock_changed": False}


def complete(c, doc):
    actual = scans(c, doc["id"])
    for line in doc["body"]["lines"]:
        need(
            sum(
                (
                    dec(x["quantity"])
                    for x in actual
                    if x["kind"] == "goods" and x["hold_id"] == line["hold_id"]
                ),
                dec(0),
            )
            == dec(line["quantity"]),
            "Сначала отсканируйте все фактические товары",
            409,
            "DISPOSITION_INCOMPLETE",
        )
    for line in doc["body"]["materials"]:
        need(
            sum(
                (
                    dec(x["quantity"])
                    for x in actual
                    if x["kind"] == "material" and x["product_id"] == line["product_id"]
                ),
                dec(0),
            )
            == dec(line["quantity"]),
            "Сначала отсканируйте все согласованные материалы",
            409,
            "DISPOSITION_MATERIALS",
        )


def finish(s, c, u, doc, d, permit):
    body = doc["body"]
    operation = body["operation"]
    reason = str(d.get("reason", "")).strip()
    need(
        d.get("physical_complete") is True and 10 <= len(reason) <= 2000,
        "Подтвердите выполнение и подробно опишите результат",
    )
    complete(c, doc)
    evidence = []
    authorization = json.loads(permit["snapshot"]) if permit else None
    if operation == "dispose":
        need(
            authorization and authorization["scans_sha256"] == digest(scans(c, doc["id"])),
            "Перед уничтожением требуется независимое разрешение",
            409,
            "DISPOSITION_AUTHORIZATION",
        )
        need(
            d.get("physical_destroyed") is True
            and 3 <= len(str(d.get("certificate_reference", "")).strip()) <= 300,
            "Подтвердите фактическое уничтожение и номер документа",
        )
        evidence = photos(
            c, doc, d.get("after_photo_ids"), [x["id"] for x in authorization["photos"]]
        )
    else:
        target(s, c, u, doc, body["location_id"])
        need(
            body.get("target_verified"),
            "Сканируйте ячейку назначения",
            409,
            "DISPOSITION_TARGET",
        )
        if operation == "repack":
            saved = body.get("before_photos", [])
            before = photos(c, doc, [x["id"] for x in saved])
            after = photos(c, doc, d.get("after_photo_ids"), [x["id"] for x in before])
            need(
                {x["id"]: x["sha256"] for x in before} == {x["id"]: x["sha256"] for x in saved},
                "Фото до работы изменилось",
                409,
            )
            need(
                d.get("quality_rechecked") is True,
                "Подтвердите повторный контроль годности после переупаковки",
            )
            evidence = before + after
    # All checks and movements share the same serializable transaction.
    eid = s.event(
        c,
        u,
        "disposition.finish",
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {"operation": operation, "reason": reason, "money_refunded": False},
    )
    outputs = []
    for line in body["lines"]:
        hold, stock, product = current_hold(s, c, u, line["hold_id"])
        amount = dec(line["quantity"])
        if operation != "dispose":
            sale_eligible(product, stock)
        need(
            product["tracking"] == line["tracking"]
            and product["unit"] == line["unit"]
            and dec(hold["remaining"]) >= amount,
            "Профиль или остаток карантина изменились",
            409,
            "RETURN_HOLD_CHANGED",
        )
        need(
            operation != "release" or stock["quality"] == "useful",
            "Брак нельзя выпустить без повторного контроля",
            409,
        )
        c.execute(
            "UPDATE return_holds SET remaining=? WHERE id=?",
            (qty(dec(hold["remaining"]) - amount), hold["id"]),
        )
        s.stock_remove(c, u, stock["id"], amount, eid, "Решение по возврату: " + operation)
        if operation != "dispose":
            attrs = {k: stock[k] for k in ("lot", "expiry", "serial", "mark_raw", "lpn")}
            sid = s.stock_add(
                c,
                u,
                product,
                doc["warehouse_id"],
                body["location_id"],
                amount,
                eid,
                "Решение по возврату: " + operation,
                quality="useful",
                state="stock",
                **attrs,
            )
            outputs.append({"hold_id": hold["id"], "stock_id": sid, "quantity": qty(amount)})
    for scan in scans(c, doc["id"]):
        if scan["kind"] == "material":
            current = s.get(c, "stock", scan["stock_id"], u)
            saved = json.loads(scan["analytics"])
            need(
                all(
                    current[k] == saved[k]
                    for k in (
                        "product_id",
                        "location_id",
                        "lot",
                        "expiry",
                        "quality",
                        "state",
                    )
                ),
                "Материал изменился после сканирования",
                409,
            )
            product = s.product(c, u, scan["product_id"])
            approved = next(x for x in body["materials"] if x["product_id"] == product["id"])
            need(
                product["type"] == "pack"
                and product["tracking"] == "bulk"
                and product["unit"] == approved["unit"],
                "Профиль упаковочного материала изменился",
                409,
                "DISPOSITION_MATERIAL_PROFILE",
            )
            sale_eligible(product, current)
            s.stock_remove(
                c,
                u,
                scan["stock_id"],
                dec(scan["quantity"]),
                eid,
                "Материал переупаковки возврата",
                disposition_id=doc["id"],
            )
    decision = one(c, "SELECT * FROM disposition_decisions WHERE document_id=?", (doc["id"],))
    need(
        decision and json.loads(decision["snapshot"])["approved"] is True,
        "Нет согласия клиента",
        409,
    )
    snapshot = {
        "document_id": doc["id"],
        "number": doc["number"],
        "plan": body,
        "client_decision": json.loads(decision["snapshot"]),
        "client_decision_sha256": decision["sha256"],
        "authorization": authorization,
        "scans": records(
            c,
            "SELECT * FROM disposition_scans WHERE document_id=? ORDER BY created,id",
            (doc["id"],),
        ),
        "photos": evidence,
        "executor": u["id"],
        "completed": now(),
        "reason": reason,
        "certificate_reference": str(d.get("certificate_reference", ""))[:300],
        "outputs": outputs,
        "movements": records(c, "SELECT * FROM movements WHERE event_id=?", (eid,)),
        "money_refunded": False,
    }
    snapshot.update(
        executor_name=u["name"],
        physical_complete=True,
        quality_rechecked=d.get("quality_rechecked") is True if operation == "repack" else None,
        physical_destroyed=d.get("physical_destroyed") is True if operation == "dispose" else None,
    )
    act_id = uid("dact_")
    c.execute(
        "INSERT INTO disposition_acts VALUES(?,?,?,?,?,?)",
        (act_id, doc["id"], dumps(snapshot), digest(snapshot), u["id"], now()),
    )
    body["fixed_photos"] = body.get("fixed_photos", []) + evidence
    s.save_doc(c, doc, body, "completed")
    s.emit(
        c,
        eid,
        doc["owner_id"],
        "return_disposition_completed",
        {
            "disposition_id": doc["id"],
            "return_id": body["return_id"],
            "operation": operation,
            "lines": body["lines"],
            "outputs": outputs,
            "act_id": act_id,
            "money_refunded": False,
        },
    )
    return {
        "id": doc["id"],
        "status": "completed",
        "act_id": act_id,
        "stock_changed": True,
        "money_refunded": False,
    }


def browse(s, u, ident=None):
    with s.db.connect() as c:
        u = s.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (u["id"],)))
        need(s.permitted(u, "return.read"), "Нет права просмотра возвратов", 403)
        if ident:
            doc = get(s, c, u, ident)
            from app.modules.returns.recovery import material_groups

            return {
                "recovery_materials": material_groups(c, doc),
                "document": doc,
                "scans": records(
                    c,
                    "SELECT * FROM disposition_scans WHERE document_id=? ORDER BY created,id",
                    (ident,),
                ),
                "decisions": records(
                    c,
                    "SELECT id,sha256,created_by,created,snapshot FROM disposition_decisions WHERE document_id=?",
                    (ident,),
                ),
                "authorizations": records(
                    c,
                    "SELECT id,sha256,created_by,created,snapshot FROM disposition_authorizations WHERE document_id=?",
                    (ident,),
                ),
                "act": one(c, "SELECT * FROM disposition_acts WHERE document_id=?", (ident,)),
            }
        docs = []
        for doc in records(
            c,
            "SELECT * FROM documents WHERE kind='disposition' ORDER BY created DESC LIMIT 500",
        ):
            if s.visible(u, doc):
                doc["body"] = json.loads(doc["body"])
                docs.append(doc)
        holds = []
        for hold in records(
            c,
            "SELECT h.*,st.owner_id,st.warehouse_id,st.product_id,st.location_id,st.lot,st.expiry,st.serial,st.quality FROM return_holds h JOIN stock st ON st.id=h.stock_id ORDER BY h.created DESC LIMIT 5000",
        ):
            if s.visible(u, hold) and dec(hold["remaining"]) > 0:
                hold.pop("analytics")
                hold["allocated"] = qty(
                    sum(
                        (
                            dec(line["quantity"])
                            for doc in docs
                            if doc["status"]
                            in (
                                "awaiting_client",
                                "approved",
                                "in_progress",
                                "reconciling",
                                "reconciliation_review",
                            )
                            for line in doc["body"]["lines"]
                            if line["hold_id"] == hold["id"]
                        ),
                        dec(0),
                    )
                )
                holds.append(hold)
        return {
            "items": docs,
            "holds": holds,
            "historical_reconciliation_required": True,
            "money_refunded": False,
        }


def render_act(s, u, ident):
    from html import escape

    record = browse(s, u, ident)["act"]
    need(record, "Акт ещё не сформирован", 404)
    snap = json.loads(record["snapshot"])
    plan = snap["plan"]
    e = lambda value: escape(str(value))
    names = {
        "release": "Допуск к продаже",
        "repack": "Переупаковка и повторный контроль",
        "dispose": "Утилизация",
    }
    lines = "".join(
        "<tr><td>"
        + e(x["name"])
        + "<small>"
        + e(x["sku"])
        + "</small></td><td>"
        + e(x["quantity"])
        + " "
        + e(x["unit"])
        + "</td><td>"
        + e(x["source"]["location_id"])
        + "<small>Партия "
        + e(x["source"]["lot"])
        + " · Срок "
        + e(x["source"]["expiry"])
        + "<br>Серия "
        + e(x["source"]["serial"])
        + "</small></td></tr>"
        for x in plan["lines"]
    )
    reconciled = snap.get("result") == "reconciled"
    title = "Сверка и остановка незавершённой обработки" if reconciled else names[plan["operation"]]
    actual_materials = (
        snap["reconciliation"]["submission"]["consumed_materials"]
        if reconciled
        else plan["materials"]
    )
    destination_label = (
        "Товар подтверждён на исходных адресах карантина; прежняя операция не выполнена"
        if reconciled
        else plan["location_id"] or "Фактическое уничтожение"
    )
    materials = "".join(
        "<li>" + e(x["name"]) + " · " + e(x["quantity"]) + " " + e(x["unit"]) + "</li>"
        for x in actual_materials
    )
    evidence = snap["photos"] + (snap.get("authorization") or {}).get("photos", [])
    pictures = "".join(
        '<figure><img src="/api/media/'
        + e(x["id"])
        + '"><figcaption>'
        + e(x["name"])
        + "<small>SHA-256 "
        + e(x["sha256"])
        + "</small></figcaption></figure>"
        for x in {x["id"]: x for x in evidence}.values()
    )
    client = snap["client_decision"]
    authority = snap.get("authorization")
    return (
        '<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Акт '
        + e(snap["number"])
        + "</title><style>body{font:15px system-ui;color:#203238;max-width:1080px;margin:32px auto;padding:0 20px}h1{font-size:27px}table{width:100%;border-collapse:collapse;table-layout:fixed}th,td{border:1px solid #dce3df;padding:12px;text-align:left;overflow-wrap:anywhere}small{display:block;overflow-wrap:anywhere;color:#52635d}section{margin:24px 0}.photos{display:flex;gap:16px;flex-wrap:wrap}figure{margin:0;width:240px}img{width:100%;height:170px;object-fit:contain}figcaption{font-size:12px}@media print{tr,figure{break-inside:avoid}}</style><h1>Акт "
        + e(snap["number"])
        + " · "
        + e(title)
        + "</h1><p>Возврат "
        + e(plan["return_id"])
        + "<br>Выполнено "
        + e(snap["completed"])
        + "</p><small>SHA-256 акта "
        + e(record["sha256"])
        + "</small><section><h2>Распоряжение клиента</h2><p>"
        + e(client.get("user_name", client["user_id"]))
        + " · "
        + e(client["created"])
        + "<br>"
        + e(client["reason"])
        + "</p><small>SHA-256 согласованного решения "
        + e(snap["client_decision_sha256"])
        + "</small></section><table><thead><tr><th>Товар</th><th>Количество</th><th>Исходный карантин</th></tr></thead><tbody>"
        + lines
        + "</tbody></table><p>Назначение: "
        + e(destination_label)
        + "</p>"
        + ("<h2>Расход упаковки</h2><ul>" + materials + "</ul>" if materials else "")
        + (
            "<h2>Независимое разрешение уничтожения</h2><p>"
            + e(authority.get("authorized_name", authority["authorized_by"]))
            + " · "
            + e(authority["created"])
            + "<br>"
            + e(authority["reason"])
            + "</p><p>Документ уничтожения: "
            + e(snap["certificate_reference"])
            + "</p>"
            if authority
            else ""
        )
        + "<h2>Результат</h2><p>Исполнитель "
        + e(snap.get("executor_name", snap["executor"]))
        + "<br>"
        + e(snap["reason"])
        + "</p>"
        + (
            "<p>Независимое подтверждение: " + e(snap.get("approved_name", "")) + "</p>"
            if reconciled
            else ""
        )
        + "<p>Физических сканов: "
        + e(len([x for x in snap["scans"] if not x["voided"]]))
        + " · Движений: "
        + e(len(snap["movements"]))
        + '</p><p>Денежный возврат не выполнялся.</p><h2>Доказательства</h2><div class="photos">'
        + pictures
        + "</div></html>"
    )
