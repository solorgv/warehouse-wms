"""Versioned, independently approved shortage closure. No fictitious stock moves."""

import json, hashlib, html
from app.infrastructure.persistence.sqlite import (
    one,
    records,
    dumps,
    uid,
    now,
    dec,
    qty,
)
from app.shared.errors import need


def link(c, document, event):
    for move in records(c, "SELECT id FROM movements WHERE event_id=? AND to_id<>''", (event,)):
        c.execute(
            "INSERT OR IGNORE INTO receipt_movements(document_id,movement_id)VALUES(?,?)",
            (document, move["id"]),
        )


def backfill(c):
    c.execute(
        "INSERT OR IGNORE INTO receipt_movements(document_id,movement_id)SELECT d.id,m.id FROM documents d JOIN events e ON e.object_id=d.id AND e.action='receipt.post' JOIN movements m ON m.event_id=e.id WHERE d.kind='receipt' AND m.to_id<>''"
    )
    for row in records(c, "SELECT conversion FROM unknown_items WHERE status='converted'"):
        value = json.loads(row["conversion"])
        if value.get("receipt_id") and value.get("event_id"):
            link(c, value["receipt_id"], value["event_id"])


def facts(c, ident):
    return records(
        c,
        "SELECT m.id AS movement_id,m.quantity,m.event_id,s.product_id,s.lot,s.expiry,s.serial,s.mark_raw,s.lpn,s.quality,s.state,s.location_id,l.code AS location_code FROM receipt_movements r JOIN movements m ON m.id=r.movement_id JOIN stock s ON s.id=m.to_id JOIN locations l ON l.id=s.location_id WHERE r.document_id=? AND r.active=1 ORDER BY m.created,m.id",
        (ident,),
    )


def snapshot(s, c, u, doc):
    from app.modules.integration.exchange import product_snapshot

    body = json.loads(doc["body"])
    physical = facts(c, doc["id"])
    totals = {}
    grades = {}
    plan = {}
    for line in body["lines"]:
        plan[line["product_id"]] = plan.get(line["product_id"], dec(0)) + dec(line["quantity"])
    for row in physical:
        pid = row["product_id"]
        totals[pid] = totals.get(pid, dec(0)) + dec(row["quantity"])
        grades[pid, row["quality"]] = grades.get((pid, row["quality"]), dec(0)) + dec(
            row["quantity"]
        )
    for pid in set(plan) | set(body.get("posted", {})) | set(totals):
        need(
            totals.get(pid, dec(0)) == dec(body.get("posted", {}).get(pid, 0)),
            "Факты приёмки расходятся с документом: требуется разбор",
            409,
            "RECEIPT_FACT_MISMATCH",
        )
    qc = {
        q["id"]: q
        for q in records(
            c,
            "SELECT q.*,s.product_id,s.quality FROM receipt_qc_items q JOIN receipt_movements r ON r.movement_id=q.movement_id JOIN stock s ON s.id=q.stock_id WHERE q.document_id=? AND r.active=1",
            (doc["id"],),
        )
    }
    for event in records(
        c,
        "SELECT details FROM events WHERE object_id=? AND action='receipt.qc' ORDER BY created,id",
        (doc["id"],),
    ):
        for decision in json.loads(event["details"])["decisions"]:
            item = qc.get(decision["id"])
            if not item:
                continue
            pid = item["product_id"]
            amount = dec(decision["quantity"])
            grades[pid, item["quality"]] = grades.get((pid, item["quality"]), dec(0)) - amount
            grade = decision.get("quality", "useful")
            grades[pid, grade] = grades.get((pid, grade), dec(0)) + amount
    lines = []
    for pid in sorted(set(plan) | set(totals)):
        planned = plan.get(pid, dec(0))
        received = totals.get(pid, dec(0))
        useful = grades.get((pid, "useful"), dec(0))
        defective = grades.get((pid, "defective"), dec(0))
        need(
            useful >= 0 and defective >= 0 and useful + defective == received,
            "Расхождение классификации качества",
            409,
            "RECEIPT_FACT_MISMATCH",
        )
        lines.append(
            {
                "product_id": pid,
                "product": product_snapshot(c, pid),
                "planned": qty(planned),
                "received": qty(received),
                "useful": qty(useful),
                "defective": qty(defective),
                "shortage": qty(max(dec(0), planned - received)),
                "surplus": qty(max(dec(0), received - planned)),
            }
        )
    return {
        "document_id": doc["id"],
        "number": doc["number"],
        "owner_id": doc["owner_id"],
        "owner_name": one(c, "SELECT name FROM owners WHERE id=?", (doc["owner_id"],))["name"],
        "warehouse_id": doc["warehouse_id"],
        "warehouse_name": one(c, "SELECT name FROM warehouses WHERE id=?", (doc["warehouse_id"],))[
            "name"
        ],
        "source_document_version": doc["version"],
        "reference": body.get("reference", ""),
        "inbound": body.get("inbound", {}),
        "lines": lines,
        "physical_facts": physical,
        "captured_at": now(),
        "catalogue_snapshot_time": "at_closure_request",
        "stock_is_unchanged": True,
    }


def parsed(row):
    need(
        hashlib.sha256(row["snapshot"].encode()).hexdigest() == row["sha256"],
        "Контрольная сумма акта не совпадает",
        409,
        "ACT_INTEGRITY_FAILED",
    )
    return {**row, "snapshot": json.loads(row["snapshot"])}


def accepted(c, doc, body):
    ident = body.get("inbound", {}).get("closure_id")
    if not ident:
        return {}
    row = one(
        c,
        "SELECT * FROM receipt_closures WHERE id=? AND document_id=? AND status='approved'",
        (ident, doc["id"]),
    )
    if not row:
        return {}
    snap = parsed(row)["snapshot"]
    plan = {}
    for line in body["lines"]:
        plan[line["product_id"]] = plan.get(line["product_id"], dec(0)) + dec(line["quantity"])
    need(
        all(
            plan.get(l["product_id"], dec(0)) == dec(l["planned"])
            and dec(body.get("posted", {}).get(l["product_id"], 0)) == dec(l["received"])
            for l in snap["lines"]
        ),
        "План или факт изменился после согласования акта",
        409,
        "CLOSURE_SNAPSHOT_CHANGED",
    )
    return {line["product_id"]: dec(line["shortage"]) for line in snap["lines"]}


def history(c, ident):
    rows = records(
        c,
        "SELECT r.*,u.name AS requested_name,v.name AS decided_name FROM receipt_closures r JOIN users u ON u.id=r.requested_by LEFT JOIN users v ON v.id=r.decided_by WHERE r.document_id=? ORDER BY r.requested_at DESC,r.id DESC LIMIT 51",
        (ident,),
    )
    return {"items": [parsed(r) for r in rows[:50]], "truncated": len(rows) > 50}


def command(s, c, u, a, d):
    if not a.startswith("receipt.close."):
        return None
    need(s.permitted(u, "receipt.read"), "Для согласования нужен доступ к поставке", 403)
    from app.modules.inbound.receiving import stage, pending_qc, finalize

    doc = s.get(c, "documents", d.get("id"), u)
    need(doc["kind"] == "receipt", "Это не поставка")
    need(
        doc["version"] == int(d.get("version", -1)),
        "Поставка изменилась: обновите данные",
        409,
        "VERSION_CONFLICT",
    )
    body = json.loads(doc["body"])
    meta = body.setdefault("inbound", {"stage": stage(doc)})
    reason = str(d.get("reason", "")).strip()
    need(3 <= len(reason) <= 1000, "Укажите основание (3–1000 знаков)")
    if a == "receipt.close.request":
        need(
            stage(doc) in ("receiving", "identification")
            and doc["status"] in ("partial", "receiving"),
            "Завершение запрашивается после фактической приёмки",
            409,
            "CLOSURE_NOT_READY",
        )
        need(
            d.get("physical_confirmed") is True,
            "Подтвердите завершение физических работ",
        )
        need(
            not pending_qc(c, document=doc["id"]),
            "Сначала завершите контроль всего принятого товара",
            409,
            "QC_PENDING",
        )
        need(
            not one(
                c,
                "SELECT id FROM unknown_items WHERE receipt_id=? AND status IN('awaiting_identification','identified')",
                (doc["id"],),
            ),
            "Сначала разберите все неопознанные вложения",
            409,
            "UNKNOWN_PENDING",
        )
        for session in records(
            c,
            "SELECT body FROM scan_sessions WHERE document_id=? AND status='open'",
            (doc["id"],),
        ):
            need(
                not json.loads(session["body"]).get("lines"),
                "Есть непроведённые физические сканы ТСД",
                409,
                "PHYSICAL_SCAN_EXISTS",
            )
        need(
            not one(
                c,
                "SELECT id FROM receipt_closures WHERE document_id=? AND status='pending'",
                (doc["id"],),
            ),
            "Запрос уже ожидает решения",
            409,
            "CLOSURE_PENDING",
        )
        snap = snapshot(s, c, u, doc)
        need(
            any(dec(l["received"]) > 0 for l in snap["lines"]),
            "Прихода нет: используйте процедуру отмены или разбора",
        )
        need(
            any(dec(l["shortage"]) > 0 for l in snap["lines"]),
            "Весь план принят: акт недостачи не требуется",
        )
        ident = uid("rcl_")
        stamp = now()
        raw = dumps(snap)
        digest = hashlib.sha256(raw.encode()).hexdigest()
        c.execute(
            "INSERT INTO receipt_closures(id,document_id,snapshot,sha256,requested_by,requested_at,reason,base_status,base_stage,document_version)VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                doc["id"],
                raw,
                digest,
                u["id"],
                stamp,
                reason,
                doc["status"],
                stage(doc),
                doc["version"] + 1,
            ),
        )
        meta.update({"closure_id": ident, "stage": "closure_review"})
        s.save_doc(c, doc, body, "review")
        c.execute(
            "UPDATE scan_sessions SET status='canceled',updated=?,version=version+1 WHERE document_id=? AND status='open'",
            (stamp, doc["id"]),
        )
        eid = s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {
                "closure_id": ident,
                "sha256": digest,
                "reason": reason,
                "physical_confirmed": True,
            },
        )
        s.emit(
            c,
            eid,
            doc["owner_id"],
            "goods_supply_closure_requested",
            {
                "document_id": doc["id"],
                "closure_id": ident,
                "final": False,
                "sha256": digest,
                "snapshot": snap,
            },
        )
        return {
            "id": doc["id"],
            "closure_id": ident,
            "status": "review",
            "stage": "closure_review",
        }
    need(
        a in ("receipt.close.approve", "receipt.close.reject", "receipt.close.withdraw"),
        "Неизвестное решение",
    )
    row = one(
        c,
        "SELECT * FROM receipt_closures WHERE id=? AND document_id=?",
        (d.get("closure_id"), doc["id"]),
    )
    need(row, "Акт не найден", 404)
    record = parsed(row)
    need(
        row["status"] == "pending"
        and stage(doc) == "closure_review"
        and meta.get("closure_id") == row["id"],
        "Запрос уже решён или этап изменился",
        409,
        "CLOSURE_ALREADY_DECIDED",
    )
    need(
        row["version"] == int(d.get("closure_version", -1))
        and row["document_version"] == doc["version"],
        "Акт или поставка изменились",
        409,
        "VERSION_CONFLICT",
    )
    if a == "receipt.close.withdraw":
        need(row["requested_by"] == u["id"], "Отозвать запрос может его автор", 403)
        status = "withdrawn"
    else:
        need(
            row["requested_by"] != u["id"],
            "Решение должен принять другой сотрудник",
            403,
            "INDEPENDENT_APPROVAL_REQUIRED",
        )
        status = "approved" if a.endswith("approve") else "rejected"
    if status == "approved":
        current = snapshot(s, c, u, doc)
        # Time and stage necessarily differ, but physical quantities and plan must match.
        for key in ("lines", "physical_facts"):
            if key == "lines":
                fields = (
                    "product_id",
                    "planned",
                    "received",
                    "useful",
                    "defective",
                    "shortage",
                    "surplus",
                )
                left = [{k: l[k] for k in fields} for l in current[key]]
                right = [{k: l[k] for k in fields} for l in record["snapshot"][key]]
            else:
                left = current[key]
                right = record["snapshot"][key]
            need(
                left == right,
                "Физические факты изменились: отклоните запрос и сформируйте новый",
                409,
                "CLOSURE_SNAPSHOT_CHANGED",
            )
    stamp = now()
    c.execute(
        "UPDATE receipt_closures SET status=?,decided_by=?,decided_at=?,decision_reason=?,version=version+1 WHERE id=?",
        (status, u["id"], stamp, reason, row["id"]),
    )
    eid = s.event(
        c,
        u,
        a,
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {
            "closure_id": row["id"],
            "sha256": row["sha256"],
            "reason": reason,
            "requested_by": row["requested_by"],
            "decision": status,
        },
    )
    if status == "approved":
        resulting = finalize(c, doc, body)
        need(
            resulting == "completed",
            "Завершение не готово: проверьте качество и идентификацию",
            409,
            "CLOSURE_NOT_READY",
        )
        s.save_doc(c, doc, body, resulting)
        s.emit(
            c,
            eid,
            doc["owner_id"],
            "goods_supply_final",
            {
                "document_id": doc["id"],
                "closure_id": row["id"],
                "final": True,
                "completion": "approved_shortage",
                "sha256": row["sha256"],
                "posted": body.get("posted", {}),
                "discrepancies": record["snapshot"]["lines"],
                "receipt_facts": record["snapshot"]["physical_facts"],
                "receipt_facts_quality_basis": "as_posted; QC classification in discrepancies",
                "inbound": body["inbound"],
                "stock_moved": False,
            },
        )
        return {
            "id": doc["id"],
            "closure_id": row["id"],
            "status": resulting,
            "stage": "completed",
        }
    meta["stage"] = row["base_stage"]
    meta.pop("closure_id", None)
    s.save_doc(c, doc, body, row["base_status"])
    s.emit(
        c,
        eid,
        doc["owner_id"],
        "goods_supply_closure_decided",
        {
            "document_id": doc["id"],
            "closure_id": row["id"],
            "status": status,
            "final": False,
            "sha256": row["sha256"],
        },
    )
    return {
        "id": doc["id"],
        "closure_id": row["id"],
        "status": row["base_status"],
        "stage": row["base_stage"],
    }


def read(s, u, ident):
    with s.db.connect() as c:
        row = one(
            c,
            "SELECT r.*,u.name AS requested_name,v.name AS decided_name FROM receipt_closures r JOIN users u ON u.id=r.requested_by LEFT JOIN users v ON v.id=r.decided_by WHERE r.id=?",
            (ident,),
        )
        need(row, "Акт не найден", 404)
        s.get(c, "documents", row["document_id"], u)
        need(s.permitted(u, "receipt.read"), "Нет доступа к поставке", 403)
        return parsed(row)


def render(record):
    h = lambda value: html.escape(str(value or "—"))
    snap = record["snapshot"]
    labels = {
        "pending": "Ожидает решения",
        "approved": "Согласован",
        "rejected": "Отклонён",
        "withdrawn": "Отозван",
    }
    table = "".join(
        "<tr>"
        + "".join(
            "<td>" + h(v) + "</td>"
            for v in (
                l["product"]["sku"],
                l["product"]["name"],
                l["product"]["unit"],
                l["planned"],
                l["received"],
                l["useful"],
                l["defective"],
                l["shortage"],
                l["surplus"],
            )
        )
        + "</tr>"
        for l in snap["lines"]
    )
    return (
        '<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Акт расхождений '
        + h(snap["number"])
        + "</title><style>body{font:14px/1.6 system-ui;color:#183342;max-width:1200px;margin:30px auto;padding:0 18px}table{border-collapse:collapse;width:100%}td,th{padding:8px;border:1px solid #d7e2df;text-align:left}code{overflow-wrap:anywhere}.scroll{overflow:auto}@media print{body{margin:0}.scroll{overflow:visible}}</style><h1>Акт расхождений приёмки</h1><p><b>"
        + h(snap["number"])
        + " · "
        + h(labels[record["status"]])
        + "</b></p><p>Клиент: "
        + h(snap["owner_name"])
        + "<br>Склад: "
        + h(snap["warehouse_name"])
        + "<br>Внешний номер: "
        + h(snap["reference"])
        + '</p><div class="scroll"><table><thead><tr>'
        + "".join(
            "<th>" + h(x) + "</th>"
            for x in (
                "Артикул",
                "Товар",
                "Ед.",
                "План",
                "Принято",
                "Годный",
                "Брак",
                "Недостача",
                "Излишек",
            )
        )
        + "</tr></thead><tbody>"
        + table
        + "</tbody></table></div><p>Товарный факт не изменяется при согласовании. Качество отражает приёмку и её решения контроля на момент составления акта; это не текущий остаток на складе. Карточка товара зафиксирована на момент запроса.</p><p>Запросил: "
        + h(record.get("requested_name") or record["requested_by"])
        + " · "
        + h(record["requested_at"])
        + "<br>Основание: "
        + h(record["reason"])
        + "<br>Решение: "
        + h(record.get("decided_name") or record.get("decided_by"))
        + " · "
        + h(record.get("decided_at"))
        + "<br>Основание решения: "
        + h(record.get("decision_reason"))
        + "</p><p>Акт: "
        + h(record["id"])
        + "<br>Контрольная сумма снимка SHA-256: <code>"
        + h(record["sha256"])
        + "</code></p><p>Электронная запись согласования в системе. Криптографическая электронная подпись и юридическое оформление этим файлом не подтверждаются.</p></html>"
    )
