"""Incoming parcel lifecycle. Video 00:26–01:13: arrival is followed by a separate pick."""

import json, secrets
from decimal import Decimal
from app.infrastructure.persistence.sqlite import (
    one,
    records,
    uid,
    now,
    dumps,
    qty,
    dec,
)
from app.shared.errors import need
from app.shared.validation import positive


def register(s, c, u, doc, d):
    codes = d["incoming_parcels"]
    for code in codes:
        need(
            isinstance(code, str) and 0 < len(code.strip()) <= 500,
            "Нужен строковый штрихкод входящей посылки",
        )
        code = code.strip()
        old = one(
            c,
            "SELECT * FROM incoming_parcels WHERE warehouse_id=? AND barcode=?",
            (doc["warehouse_id"], code),
        )
        if old:
            previous = one(c, "SELECT status FROM documents WHERE id=?", (old["order_id"],))
            need(
                old["owner_id"] == doc["owner_id"]
                and previous["status"] == "canceled"
                and old["status"] in ("released", "expected"),
                "Входящий штрихкод уже закреплён за другим активным процессом",
                409,
                "PARCEL_ALREADY_ASSIGNED",
            )
            c.execute(
                "UPDATE incoming_parcels SET order_id=?,status=?,version=version+1 WHERE id=?",
                (doc["id"], "stored" if old["location_id"] else "expected", old["id"]),
            )
            s.event(
                c,
                u,
                "parcel.reassigned",
                old["id"],
                doc["owner_id"],
                doc["warehouse_id"],
                {"previous_order": old["order_id"], "new_order": doc["id"]},
            )
        else:
            c.execute(
                "INSERT INTO incoming_parcels(id,barcode,owner_id,warehouse_id,order_id,status,created,updated)VALUES(?,?,?,?,?,?,?,?)",
                (
                    uid("in_"),
                    code,
                    doc["owner_id"],
                    doc["warehouse_id"],
                    doc["id"],
                    "expected",
                    now(),
                    now(),
                ),
            )
    _ready(s, c, doc)


def _ready(s, c, doc):
    rows = records(c, "SELECT * FROM incoming_parcels WHERE order_id=?", (doc["id"],))
    if rows and all(r["status"] == "stored" for r in rows):
        dest = s.default_location(c, doc["warehouse_id"], "packing")
        lines = [
            {
                "parcel_id": r["id"],
                "quantity": "1",
                "confirmed": "0",
                "source_verified": False,
                "destination_id": dest,
            }
            for r in rows
        ]
        s.newtask(c, doc, "parcel_pick", lines)
        s.save_doc(c, doc, json.loads(doc["body"]), "consolidation_ready")
        return True
    return False


def action(s, c, u, a, d):
    if a == "parcel.arrive":
        doc = s.get(c, "documents", d["id"], u)
        body = json.loads(doc["body"])
        need(
            doc["kind"] == "order"
            and body.get("model") in ("cons", "forward")
            and doc["status"] == "waiting_arrival",
            "Заказ не ожидает входящие посылки",
        )
        code = str(d.get("barcode", "")).strip()
        r = one(
            c,
            "SELECT * FROM incoming_parcels WHERE order_id=? AND barcode=?",
            (doc["id"], code),
        )
        need(r, "Входящая посылка не заявлена в этом заказе")
        need(r["status"] == "expected", "Посылка уже принята", 409, "DUPLICATE_PARCEL")
        loc = s.get(c, "locations", d.get("location_id"), u)
        need(
            loc["warehouse_id"] == doc["warehouse_id"]
            and not loc["blocked"]
            and loc["kind"] in ("storage", "receiving", "returns"),
            "Недопустимый адрес ожидания",
        )
        need(
            d.get("location_barcode") == loc["code"],
            "Подтвердите адрес сканированием",
            409,
            "WRONG_BARCODE",
        )
        from app.modules.inventory.inventory import unlocked

        unlocked(c, doc["owner_id"], loc["id"])
        s.ensure_owner_location(c, doc["owner_id"], loc["id"])
        c.execute(
            "UPDATE incoming_parcels SET location_id=?,status='stored',received_by=?,received_at=?,updated=?,version=version+1 WHERE id=?",
            (loc["id"], u["id"], now(), now(), r["id"]),
        )
        eid = s.event(
            c,
            u,
            a,
            r["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {"order_id": doc["id"], "location_id": loc["id"], "barcode": code},
        )
        body["arrived"] = sorted(set(body.get("arrived", [])) | {code})
        s.save_doc(c, doc, body)
        doc["body"] = dumps(body)
        ready = _ready(s, c, doc)
        s.emit(
            c,
            eid,
            doc["owner_id"],
            "incoming_parcel_received",
            {
                "order_id": doc["id"],
                "barcode": code,
                "location_id": loc["id"],
                "group_ready": ready,
            },
        )
        return {"status": "consolidation_ready" if ready else "waiting_arrival"}
    if a == "task.scan":
        t = s.get(c, "tasks", d["id"], u)
        if t["kind"] not in ("parcel_pick", "parcel_reverse"):
            return None
        need(s.permitted(u, "task.pick"), "Нет права на подбор посылок", 403)
        need(
            t["status"] == "in_progress"
            and t["assignee"] == u["id"]
            and t["lease"] == d.get("lease"),
            "Сначала получите актуальное задание на себя",
            409,
            "TASK_LEASE_EXPIRED",
        )
        need(
            t["version"] == int(d.get("version", -1)),
            "Задание изменилось",
            409,
            "VERSION_CONFLICT",
        )
        doc = s.get(c, "documents", t["document_id"], u)
        is_pick = t["kind"] == "parcel_pick"
        need(
            doc["status"]
            in (("consolidation_ready", "consolidating") if is_pick else ("cancel_requested",)),
            "Заказ остановлен или отменён",
            409,
        )
        body = json.loads(t["body"])
        line = next((l for l in body["lines"] if not l.get("done")), None)
        need(line, "Задание завершено")
        r = one(c, "SELECT * FROM incoming_parcels WHERE id=?", (line["parcel_id"],))
        need(r and r["order_id"] == doc["id"], "Посылка относится к другому процессу")
        source = s.get(c, "locations", r["location_id"], u)
        dest = s.get(c, "locations", line["destination_id"], u)
        need(not dest["blocked"], "Назначение заблокировано")
        code = str(d.get("barcode", "")).strip()
        from app.modules.inventory.inventory import unlocked

        unlocked(c, doc["owner_id"], source["id"])
        unlocked(c, doc["owner_id"], dest["id"])
        if not line.get("source_verified"):
            need(
                code == source["code"],
                "Сканируйте адрес " + source["code"],
                409,
                "WRONG_BARCODE",
            )
            line["source_verified"] = True
        elif line.get("confirmed", "0") == "0":
            need(
                code == r["barcode"],
                "Сканируйте нужную входящую посылку",
                409,
                "WRONG_BARCODE",
            )
            line["confirmed"] = "1"
        else:
            need(
                code == dest["code"],
                "Сканируйте назначение " + dest["code"],
                409,
                "WRONG_BARCODE",
            )
            c.execute(
                "UPDATE incoming_parcels SET location_id=?,status=?,version=version+1,updated=? WHERE id=?",
                (dest["id"], "picked" if is_pick else "released", now(), r["id"]),
            )
            line["done"] = True
        done = all(l.get("done") for l in body["lines"])
        c.execute(
            "UPDATE tasks SET body=?,status=?,version=version+1,updated=? WHERE id=?",
            (dumps(body), "completed" if done else "in_progress", now(), t["id"]),
        )
        s.save_doc(
            c,
            doc,
            json.loads(doc["body"]),
            ("consolidated" if is_pick else "canceled")
            if done
            else ("consolidating" if is_pick else "cancel_requested"),
        )
        s.event(
            c,
            u,
            "parcel.pick_scan" if is_pick else "parcel.reverse_scan",
            r["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {
                "task_id": t["id"],
                "barcode": code,
                "source": source["id"],
                "destination": dest["id"],
                "moved": bool(line.get("done")),
            },
        )
        return {"task_id": t["id"], "completed": done}
    if a == "order.pack":
        doc = s.get(c, "documents", d["id"], u)
        body = json.loads(doc["body"])
        if body.get("model") not in ("cons", "forward"):
            return None
        need(doc["kind"] == "order", "Это не заказ")
        need(
            doc["status"] == "consolidated",
            "Сначала завершите физическую сборку группы",
        )
        rows = records(c, "SELECT * FROM incoming_parcels WHERE order_id=?", (doc["id"],))
        need(
            rows and all(r["status"] == "picked" for r in rows),
            "Не все посылки подобраны",
        )
        expected = sorted(r["barcode"] for r in rows)
        actual = d.get("scans", [])
        bypass = bool(d.get("verify_all")) and s.permitted(u, "pack.override")
        need(
            bypass or sorted(actual) == expected,
            "Проверьте все входящие посылки сканированием",
        )
        weight = positive(d.get("weight_g", 0))
        need(
            int(d.get("boxes", 1)) == 1,
            "В этом процессе формируется одно объединённое место",
        )
        need(
            not one(c, "SELECT id FROM parcels WHERE order_id=?", (doc["id"],)),
            "Место уже сформировано",
        )
        ident = uid("box_")
        barcode = "WOS-" + secrets.token_hex(10).upper()
        snapshot = {
            "incoming_ids": [r["id"] for r in rows],
            "incoming_barcodes": expected,
            "material": d.get("material", "Короб"),
            "declared_weight_g": body.get("weight_g"),
            "measured_weight_g": qty(weight),
        }
        c.execute(
            "INSERT INTO parcels VALUES(?,?,?,?,?,?,?,?)",
            (
                ident,
                doc["id"],
                barcode,
                qty(weight),
                1,
                "printed",
                dumps(snapshot),
                now(),
            ),
        )
        s.save_doc(c, doc, body, "packed")
        eid = s.event(
            c,
            u,
            "order.pack_consolidation",
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            snapshot,
        )
        s.charge(c, eid, doc["owner_id"], doc["warehouse_id"], "pack", 1)
        return {"id": ident, "barcode": barcode, "status": "packed"}
    if a == "order.cancel":
        doc = s.get(c, "documents", d["id"], u)
        body = json.loads(doc["body"])
        if body.get("model") not in ("cons", "forward") or doc["status"] in (
            "shipped",
            "return_requested",
        ):
            return None
        need(
            doc["status"] not in ("canceled", "cancel_requested"),
            "Отмена уже оформлена",
        )
        rows = records(c, "SELECT * FROM incoming_parcels WHERE order_id=?", (doc["id"],))
        physical = [r for r in rows if r["location_id"] and r["status"] in ("stored", "picked")]
        c.execute(
            "UPDATE tasks SET status='canceled',lease='',version=version+1 WHERE document_id=? AND status<>'completed'",
            (doc["id"],),
        )
        c.execute("UPDATE parcels SET status='invalid'WHERE order_id=?", (doc["id"],))
        eid = s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {"reason": d.get("reason", "Отмена")},
        )
        if physical:
            dest = s.default_location(c, doc["warehouse_id"], "returns")
            s.newtask(
                c,
                doc,
                "parcel_reverse",
                [
                    {
                        "parcel_id": r["id"],
                        "quantity": "1",
                        "confirmed": "0",
                        "destination_id": dest,
                    }
                    for r in physical
                ],
            )
            status = "cancel_requested"
        else:
            status = "canceled"
        s.save_doc(c, doc, body, status)
        return {"status": status}
    return None
