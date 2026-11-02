"""Planned physical moves: reserve source stock, execute via the existing scan task."""

import json
from datetime import date, timedelta
from app.infrastructure.persistence.sqlite import one, records, uid, dumps, dec, qty
from app.shared.errors import need, AppError
from app.shared.validation import positive


def source(s, c, u, ident, amount):
    row = s.get(c, "stock", ident, u)
    p = s.product(c, u, row["product_id"])
    from app.modules.inventory.inventory import unlocked
    from app.modules.inbound.receiving import pending_qc

    unlocked(c, row["owner_id"], row["location_id"])
    need(
        not pending_qc(c, stock=ident),
        "Сначала завершите контроль качества поставки",
        409,
        "QC_HOLD",
    )
    need(
        row["state"] == "stock" and row["quality"] == "useful",
        "Сначала разрешите качество и доступность товара",
        409,
    )
    need(
        s.free(c, row["id"]) >= amount,
        "Свободного количества недостаточно: часть товара уже зарезервирована",
        409,
        "INSUFFICIENT_STOCK",
    )
    need(
        p["unit"] != "шт" or amount == amount.to_integral(), "Штучное количество должно быть целым"
    )
    need(
        p["tracking"] not in ("serial", "marked") or amount == 1,
        "Экземпляры перемещаются по одному",
    )
    return row, p


def preview(s, u, query):
    with s.db.connect() as c:
        from app.modules.workforce.staff import fresh

        u = fresh(s, c, u)
        need(
            s.permitted(u, "move.write") and s.permitted(u, "stock.read"),
            "Нет доступа к планированию перемещений",
            403,
        )
        amount = positive(query.get("quantity", 1))
        row, p = source(s, c, u, query.get("stock_id"), amount)
        from app.modules.inventory.inventory import unlocked

        options = []
        for loc in records(
            c,
            "SELECT * FROM locations WHERE warehouse_id=? AND kind='storage' AND id<>? ORDER BY code LIMIT 501",
            (row["warehouse_id"], row["location_id"]),
        ):
            try:
                s.validate_location(c, u, p, loc["id"], row["warehouse_id"], amount)
                unlocked(c, row["owner_id"], loc["id"])
                options.append({"id": loc["id"], "code": loc["code"], "zone": loc["zone"]})
            except AppError:
                continue
        return {
            "stock_id": row["id"],
            "stock_version": row["version"],
            "available": qty(s.free(c, row["id"])),
            "quantity": qty(amount),
            "destinations": options[:100],
            "truncated": len(options) > 100,
        }


def command(s, c, u, action, d):
    if action in ("storage.retarget", "storage.return_to_source"):
        doc = s.get(c, "documents", d.get("id"), u)
        document = json.loads(doc["body"])
        need(
            doc["kind"] == "transfer"
            and document.get("storage_plan")
            and doc["status"] == "planned",
            "Для завершённого перемещения создайте новое обратное задание",
            409,
        )
        task = one(
            c,
            "SELECT * FROM tasks WHERE document_id=? AND status NOT IN('completed','canceled')",
            (doc["id"],),
        )
        need(task, "Активное задание не найдено", 409)
        task = s.get(c, "tasks", task["id"], u)
        body = json.loads(task["body"])
        line = body["lines"][0]
        stock = s.get(c, "stock", line["stock_id"], u)
        p = s.product(c, u, stock["product_id"])
        need(
            int(d.get("task_version", -1)) == task["version"],
            "Задание изменилось. Обновите данные",
            409,
            "VERSION_CONFLICT",
        )
        reason = str(d.get("reason", "")).strip()
        need(3 <= len(reason) <= 1000, "Укажите основание исправления")
        if action == "storage.return_to_source":
            need(
                task["assignee"] == u["id"]
                and task["lease"] == d.get("lease")
                and task["status"] == "in_progress",
                "Вернуть товар должен текущий исполнитель задания",
                403,
            )
            loc = s.get(c, "locations", stock["location_id"], u)
            need(
                d.get("barcode") == loc["code"],
                "Подтвердите исходную ячейку сканированием",
                409,
                "WRONG_BARCODE",
            )
            need(
                d.get("physical_returned") is True and line.get("source_verified"),
                "Подтвердите физический возврат товара на исходный адрес",
                409,
            )
            confirmed = line.get("confirmed", "0")
            line.update(confirmed="0", source_verified=False)
            details = {
                "reason": reason,
                "confirmed_returned": confirmed,
                "source": loc["id"],
                "physical_returned": True,
            }
        else:
            from app.modules.inventory.inventory import unlocked

            need(
                not line.get("source_verified")
                or task["assignee"] == u["id"]
                and d.get("physical_goods_secured") is True,
                "После начала работы сначала получите задание на себя и подтвердите сохранность товара",
                409,
                "CUSTODY_CONFIRMATION_REQUIRED",
            )
            loc = s.validate_location(
                c,
                u,
                p,
                d.get("destination_id"),
                stock["warehouse_id"],
                dec(line["quantity"]),
                capacity_order=doc["id"],
            )
            unlocked(c, stock["owner_id"], loc["id"])
            need(
                loc["kind"] == "storage"
                and loc["id"] not in (stock["location_id"], line["destination_id"]),
                "Выберите другую ячейку хранения",
            )
            previous = line["destination_id"]
            line["destination_id"] = loc["id"]
            document["lines"][0]["destination_id"] = loc["id"]
            s.save_doc(c, doc, document)
            details = {
                "reason": reason,
                "previous_destination": previous,
                "destination": loc["id"],
                "physical_goods_secured": bool(d.get("physical_goods_secured")),
            }
        c.execute("UPDATE tasks SET body=?,version=version+1 WHERE id=?", (dumps(body), task["id"]))
        s.event(c, u, action, doc["id"], doc["owner_id"], doc["warehouse_id"], details)
        return {"id": doc["id"], "task_id": task["id"], "version": task["version"] + 1}
    if action == "storage.plan":
        mode = d.get("kind", "putaway")
        need(mode in ("putaway", "replenishment"), "Выберите размещение или пополнение")
        amount = positive(d.get("quantity"))
        row, p = source(s, c, u, d.get("stock_id"), amount)
        if mode == "replenishment" and row["expiry"]:
            need(
                row["expiry"] >= (date.today() + timedelta(days=p["min_days"])).isoformat(),
                "Остаточный срок годности не позволяет пополнение зоны отбора",
                409,
                "SHELF_LIFE_REQUIRED",
            )
        from app.modules.inventory.inventory import unlocked

        unlocked(c, row["owner_id"], d.get("destination_id"))
        need(
            int(d.get("stock_version", -1)) == row["version"],
            "Остаток изменился. Обновите подбор адресов",
            409,
            "VERSION_CONFLICT",
        )
        loc = s.validate_location(c, u, p, d.get("destination_id"), row["warehouse_id"], amount)
        need(
            loc["id"] != row["location_id"] and loc["kind"] == "storage",
            "Нужна другая ячейка хранения",
        )
        reason = str(d.get("reason", "")).strip()
        need(3 <= len(reason) <= 1000, "Укажите основание задания")
        line = {
            "stock_id": row["id"],
            "product_id": p["id"],
            "quantity": qty(amount),
            "confirmed": "0",
            "source_verified": False,
            "destination_id": loc["id"],
        }
        doc = s.newdoc(
            c,
            u,
            "transfer",
            {
                "owner_id": row["owner_id"],
                "warehouse_id": row["warehouse_id"],
                "storage_plan": True,
                "operation": mode,
                "reason": reason,
                "lines": [line],
            },
            "planned",
        )
        c.execute(
            "INSERT INTO reservations VALUES(?,?,?,?,?)",
            (uid("rsv_"), doc["id"], row["id"], qty(amount), "storage"),
        )
        task = s.newtask(c, doc, mode, [line])
        s.event(
            c,
            u,
            action,
            doc["id"],
            row["owner_id"],
            row["warehouse_id"],
            {
                "task_id": task,
                "quantity": qty(amount),
                "source_id": row["location_id"],
                "destination_id": loc["id"],
                "reason": reason,
            },
        )
        return {
            "id": doc["id"],
            "number": doc["number"],
            "task_id": task,
            "task_number": one(c, "SELECT number FROM tasks WHERE id=?", (task,))["number"],
            "status": "planned",
        }
    if action == "storage.cancel":
        doc = s.get(c, "documents", d.get("id"), u)
        body = json.loads(doc["body"])
        need(
            doc["kind"] == "transfer" and body.get("storage_plan") and doc["status"] == "planned",
            "Задание уже выполнено или отменено",
            409,
        )
        need(
            int(d.get("version", -1)) == doc["version"],
            "Документ изменился",
            409,
            "VERSION_CONFLICT",
        )
        tasks = records(c, "SELECT * FROM tasks WHERE document_id=?", (doc["id"],))
        need(
            all(
                not line.get("source_verified") and not dec(line.get("confirmed", 0))
                for task in tasks
                for line in json.loads(task["body"])["lines"]
            ),
            "Сканирование началось: завершите физическую операцию или передайте её руководителю. После выполнения исправление оформляется новым перемещением",
            409,
            "PHYSICAL_WORK_STARTED",
        )
        reason = str(d.get("reason", "")).strip()
        need(3 <= len(reason) <= 1000, "Укажите основание отмены")
        c.execute("DELETE FROM reservations WHERE order_id=?", (doc["id"],))
        c.execute(
            "UPDATE tasks SET status='canceled',version=version+1,lease='' WHERE document_id=?",
            (doc["id"],),
        )
        body["cancel_reason"] = reason
        s.save_doc(c, doc, body, "canceled")
        s.event(c, u, action, doc["id"], doc["owner_id"], doc["warehouse_id"], {"reason": reason})
        return {"id": doc["id"], "status": "canceled"}
