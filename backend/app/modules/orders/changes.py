"""Stage-aware order amendments with physical reverse picking when required."""

import hashlib, json
from app.infrastructure.persistence.sqlite import one, records, dumps, uid, now, dec
from app.shared.errors import need
from app.modules.catalog.catalog import capture_lines


def line_hash(lines):
    return hashlib.sha256(dumps(lines).encode()).hexdigest()


def get_order(s, c, u, ident):
    doc = s.get(c, "documents", ident, u)
    body = json.loads(doc["body"])
    need(doc["kind"] == "order", "Это не заказ")
    need(
        body.get("model") not in ("cons", "forward"),
        "Состав входящих посылок изменяется отдельным процессом",
    )
    return doc, body


def validate_lines(s, c, u, doc, body, lines):
    s.lines(c, u, {"owner_id": doc["owner_id"], "lines": lines})
    return capture_lines(s, c, u, lines, body.get("lines", []))


def cancel_work(c, ident):
    c.execute(
        "UPDATE tasks SET status='canceled',lease='',version=version+1,updated=? WHERE document_id=? AND status NOT IN('completed','canceled')",
        (now(), ident),
    )
    c.execute(
        "UPDATE parcels SET status='invalid'WHERE order_id=? AND status<>'shipped'",
        (ident,),
    )


def apply_lines(s, c, u, doc, body, lines, change_id=None, reserve=False):
    body["lines"] = lines
    body.pop("wait_reason", None)
    body.pop("fbo_codes", None)
    if change_id:
        body.setdefault("applied_changes", []).append(change_id)
    s.save_doc(c, doc, body, "new")
    if reserve:
        return s.reserve(c, u, doc["id"])
    return {"status": "new"}


def command(s, c, u, a, d):
    if a == "order.cancel":
        doc = s.get(c, "documents", d.get("id"), u)
        need(
            doc["status"] != "amending",
            "Сначала завершите обратное размещение по изменению заказа",
            409,
        )
        c.execute(
            "UPDATE order_changes SET status='rejected',decision_reason='Заказ отменён',updated=?,version=version+1 WHERE order_id=? AND status='pending'",
            (now(), doc["id"]),
        )
        return None
    if a == "order.lines.replace":
        doc, body = get_order(s, c, u, d.get("id"))
        need(
            int(d.get("version", -1)) == doc["version"],
            "Заказ изменён другим сотрудником",
            409,
            "VERSION_CONFLICT",
        )
        need(
            doc["status"] in ("new", "waiting"),
            "Для выпущенного заказа создайте запрос изменения",
            409,
            "CHANGE_REQUEST_REQUIRED",
        )
        need(
            not one(
                c,
                "SELECT id FROM order_changes WHERE order_id=? AND status IN('pending','reversing')",
                (doc["id"],),
            ),
            "У заказа уже есть запрос изменения",
            409,
        )
        need(str(d.get("reason", "")).strip(), "Укажите основание")
        before = body.get("lines")
        lines = validate_lines(s, c, u, doc, body, d.get("lines", []))
        result = apply_lines(s, c, u, doc, body, lines)
        s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {"reason": str(d["reason"])[:1000], "before": before, "after": lines},
        )
        return {"id": doc["id"], **result}
    if a == "order.change.request":
        doc, body = get_order(s, c, u, d.get("id"))
        need(
            int(d.get("version", -1)) == doc["version"],
            "Заказ изменён другим сотрудником",
            409,
            "VERSION_CONFLICT",
        )
        need(
            doc["status"] in ("new", "waiting", "picking", "picked", "packed", "waiting_fbo"),
            "Состав этого заказа уже нельзя изменить; оформите дополнительный заказ",
            409,
        )
        need(
            not one(
                c,
                "SELECT id FROM order_changes WHERE order_id=? AND status IN('pending','reversing')",
                (doc["id"],),
            ),
            "У заказа уже есть незакрытый запрос",
            409,
        )
        need(str(d.get("reason", "")).strip(), "Укажите основание")
        lines = validate_lines(s, c, u, doc, body, d.get("lines", []))
        ident = uid("chg_")
        c.execute(
            "INSERT INTO order_changes(id,order_id,owner_id,warehouse_id,status,base_version,base_hash,proposed_lines,reason,requested_by,created,updated)VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                doc["id"],
                doc["owner_id"],
                doc["warehouse_id"],
                "pending",
                doc["version"],
                line_hash(body["lines"]),
                dumps(lines),
                str(d["reason"])[:1000],
                u["id"],
                now(),
                now(),
            ),
        )
        s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {"change_id": ident, "reason": str(d["reason"])[:1000]},
        )
        return {"id": ident, "status": "pending"}
    if a in ("order.change.approve", "order.change.reject"):
        change = one(c, "SELECT * FROM order_changes WHERE id=?", (d.get("id"),))
        need(change, "Запрос не найден", 404)
        s.scope(u, change["owner_id"], change["warehouse_id"])
        need(change["status"] == "pending", "Запрос уже рассмотрен", 409)
        need(
            int(d.get("version", -1)) == change["version"],
            "Запрос изменён",
            409,
            "VERSION_CONFLICT",
        )
        need(str(d.get("reason", "")).strip(), "Укажите решение")
        if a.endswith(".reject"):
            c.execute(
                "UPDATE order_changes SET status='rejected',approved_by=?,decision_reason=?,updated=?,version=version+1 WHERE id=?",
                (u["id"], str(d["reason"])[:1000], now(), change["id"]),
            )
            s.event(
                c,
                u,
                a,
                change["order_id"],
                change["owner_id"],
                change["warehouse_id"],
                {"change_id": change["id"], "reason": str(d["reason"])[:1000]},
            )
            return {"status": "rejected"}
        doc, body = get_order(s, c, u, change["order_id"])
        need(
            int(d.get("order_version", -1)) == doc["version"],
            "Обновите состояние заказа перед согласованием",
            409,
            "VERSION_CONFLICT",
        )
        need(
            line_hash(body["lines"]) == change["base_hash"],
            "Состав изменился после подачи запроса; нужен новый запрос",
            409,
            "CHANGE_BASE_CONFLICT",
        )
        need(
            doc["status"] in ("new", "waiting", "picking", "picked", "packed", "waiting_fbo"),
            "Заказ уже нельзя изменить",
            409,
        )
        # A half-scanned physical line must be completed/reconciled before a reverse job.
        tasks = records(
            c,
            "SELECT * FROM tasks WHERE document_id=? AND kind='pick'AND status NOT IN('canceled','completed')",
            (doc["id"],),
        )
        need(
            not any(
                not l.get("done") and dec(l.get("confirmed", 0)) > 0
                for t in tasks
                for l in json.loads(t["body"])["lines"]
            ),
            "Завершите начатую строку отбора до согласования",
            409,
            "ACTIVE_PICK_SCAN",
        )
        proposed = json.loads(change["proposed_lines"])
        s.lines(c, u, {"owner_id": doc["owner_id"], "lines": proposed})
        physical = records(
            c,
            "SELECT r.*,s.product_id FROM reservations r JOIN stock s ON s.id=r.stock_id WHERE r.order_id=? AND r.stage='ready'",
            (doc["id"],),
        )
        cancel_work(c, doc["id"])
        c.execute("DELETE FROM reservations WHERE order_id=? AND stage<>'ready'", (doc["id"],))
        if physical:
            dest = s.default_location(c, doc["warehouse_id"], "returns")
            tid = s.newtask(
                c,
                doc,
                "amend_reverse",
                [
                    {
                        "stock_id": r["stock_id"],
                        "product_id": r["product_id"],
                        "quantity": r["quantity"],
                        "confirmed": "0",
                        "source_verified": False,
                        "destination_id": dest,
                    }
                    for r in physical
                ],
            )
            body["active_change_id"] = change["id"]
            s.save_doc(c, doc, body, "amending")
            state = "reversing"
            result = {"status": "amending", "task_id": tid}
        else:
            c.execute("DELETE FROM reservations WHERE order_id=?", (doc["id"],))
            result = apply_lines(
                s,
                c,
                u,
                doc,
                body,
                proposed,
                change["id"],
                reserve=doc["status"] not in ("new", "waiting"),
            )
            state = "approved"
        c.execute(
            "UPDATE order_changes SET status=?,approved_by=?,decision_reason=?,updated=?,version=version+1 WHERE id=?",
            (state, u["id"], str(d["reason"])[:1000], now(), change["id"]),
        )
        s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {
                "change_id": change["id"],
                "decision": str(d["reason"])[:1000],
                "physical_reverse": bool(physical),
            },
        )
        return {"id": doc["id"], **result}
    if a == "order.supplement":
        original, body = get_order(s, c, u, d.get("id"))
        need(str(d.get("reason", "")).strip(), "Укажите основание дополнительного заказа")
        lines = d.get("lines", [])
        s.lines(c, u, {"owner_id": original["owner_id"], "lines": lines})
        copied = {
            k: v
            for k, v in body.items()
            if k in ("model", "channel", "customer", "phone", "email", "address")
        }
        copied.update(
            {
                "owner_id": original["owner_id"],
                "warehouse_id": original["warehouse_id"],
                "lines": capture_lines(s, c, u, lines),
                "source_order_id": original["id"],
                "supplement_reason": str(d["reason"])[:1000],
            }
        )
        doc = s.newdoc(c, u, "order", copied, "new")
        c.execute(
            "INSERT INTO document_links VALUES(?,?,?,?,?)",
            (original["id"], doc["id"], "supplement", u["id"], now()),
        )
        s.event(
            c,
            u,
            a,
            original["id"],
            original["owner_id"],
            original["warehouse_id"],
            {"supplement_id": doc["id"], "reason": str(d["reason"])[:1000]},
        )
        return {"id": doc["id"], "status": "new"}
    return None


def reverse_completed(s, c, u, doc):
    body = json.loads(doc["body"])
    change = one(
        c,
        "SELECT * FROM order_changes WHERE id=? AND order_id=? AND status='reversing'",
        (body.get("active_change_id"), doc["id"]),
    )
    need(change, "Не найден согласованный запрос изменения", 409)
    need(
        not one(c, "SELECT id FROM reservations WHERE order_id=?", (doc["id"],)),
        "Не все товары возвращены из старого состава",
        409,
    )
    body.pop("active_change_id", None)
    result = apply_lines(
        s,
        c,
        u,
        doc,
        body,
        json.loads(change["proposed_lines"]),
        change["id"],
        reserve=True,
    )
    c.execute(
        "UPDATE order_changes SET status='approved',updated=?,version=version+1 WHERE id=?",
        (now(), change["id"]),
    )
    s.event(
        c,
        u,
        "order.change.applied",
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {"change_id": change["id"], "status": result["status"]},
    )
    return result
