"""fulfillment application operations. Transactions are owned by Service.act."""

from __future__ import annotations
from app.shared.errors import AppError
from app.shared.errors import need
from app.shared.validation import positive
from app.modules.identity.presentation import clean_user
from app.shared.document_permissions import DOC_READ
import json, hashlib, secrets, sqlite3, time, random, copy
from datetime import date, timedelta, datetime, timezone
from decimal import Decimal
from app.infrastructure.persistence.sqlite import (
    now,
    uid,
    dumps,
    dec,
    qty,
    password_hash,
    password_ok,
    one,
    records,
    RetryTransaction,
    current_connection,
)
from app.modules.identity.roles import (
    ROLES,
    ROLE_NAMES,
    CLIENT_ROLES,
    PICK_KINDS,
    MOVE_KINDS,
)
from app.application.permissions import ACTION_PERMS


class FulfillmentServices:
    def newtask(self, c, doc, kind, lines):
        ident = uid("tsk_")
        num = self.number(c, "ЗД")
        c.execute(
            "INSERT INTO tasks(id,number,kind,document_id,owner_id,warehouse_id,body,created,updated)VALUES(?,?,?,?,?,?,?,?,?)",
            (
                ident,
                num,
                kind,
                doc["id"],
                doc["owner_id"],
                doc["warehouse_id"],
                dumps({"lines": lines}),
                now(),
                now(),
            ),
        )
        return ident

    def reserve(self, c, u, ident, *, allow_partial=False):
        doc = self.get(c, "documents", ident, u)
        body = json.loads(doc["body"])
        need(
            doc["kind"] == "order"
            and (
                doc["status"] in ("new", "waiting")
                or doc["status"] == "partially_shipped"
                and body.get("partial_supply")
            ),
            "Заказ уже выпущен / не допускает резервирования",
        )
        if allow_partial or body.get("partial_supply"):
            from app.modules.orders.supply import guard, remaining

            guard(c, doc, body)
        if allow_partial:
            body["partial_supply"] = True
            body["handover_control"] = True
        need(not body.get("is_fake_order"), "Фиктивный заказ нельзя выпускать")
        need(
            not body.get("not_before") or body["not_before"] <= date.today().isoformat(),
            "Дата выпуска ещё не наступила",
        )
        allocations = []
        c.execute("SAVEPOINT reserve_all")
        try:
            grouped = {}
            for l in body.get("lines", []):
                grouped[l["product_id"]] = grouped.get(l["product_id"], Decimal(0)) + dec(
                    l["quantity"]
                )
            from app.modules.inventory.unit_resolution import remaining_for_reserve

            grouped = (
                remaining(body)
                if body.get("partial_supply")
                else remaining_for_reserve(c, doc, body, grouped)
            )
            for pid, total in grouped.items():
                for s, q in self.alloc(
                    c,
                    u,
                    pid,
                    doc["warehouse_id"],
                    total,
                    doc["owner_id"],
                    allow_partial=allow_partial,
                ):
                    old = one(
                        c,
                        "SELECT * FROM reservations WHERE order_id=? AND stock_id=?",
                        (ident, s["id"]),
                    )
                    if old:
                        c.execute(
                            "UPDATE reservations SET quantity=? WHERE id=?",
                            (qty(dec(old["quantity"]) + q), old["id"]),
                        )
                    else:
                        c.execute(
                            "INSERT INTO reservations VALUES(?,?,?,?,?)",
                            (uid("rsv_"), ident, s["id"], qty(q), "picking"),
                        )
                    allocations.append(
                        {
                            "stock_id": s["id"],
                            "product_id": s["product_id"],
                            "quantity": qty(q),
                            "confirmed": "0",
                            "source_verified": False,
                            "destination_id": self.default_location(
                                c, doc["warehouse_id"], "packing"
                            ),
                        }
                    )
        except AppError as ex:
            c.execute("ROLLBACK TO reserve_all")
            c.execute("RELEASE reserve_all")
            body["wait_reason"] = str(ex)
            status = (
                "partially_shipped"
                if body.get("partial_supply") and body.get("shipped_lines")
                else "waiting"
            )
            self.save_doc(c, doc, body, status)
            return {"status": status, "message": str(ex)}
        c.execute("RELEASE reserve_all")
        if not allocations and body.get("partial_supply"):
            body["wait_reason"] = "Нет доступного товара для следующей части"
            status = "partially_shipped" if body.get("shipped_lines") else "waiting"
            self.save_doc(c, doc, body, status)
            return {"status": status, "message": body["wait_reason"]}
        need(allocations, "Заказ не содержит складских товаров")
        body.pop("wait_reason", None)
        self.save_doc(c, doc, body, "picking")
        tid = self.newtask(c, doc, "pick", allocations)
        if body.get("partial_supply"):
            self.event(
                c,
                u,
                "order.supply.batch",
                ident,
                doc["owner_id"],
                doc["warehouse_id"],
                {"task_id": tid, "allocations": allocations},
            )
        self.event(c, u, "order.reserve", ident, doc["owner_id"], doc["warehouse_id"])
        return {"status": "picking", "task_id": tid}

    def scan(self, c, u, d):
        from app.modules.picking.cluster import active_order, factor as cluster_factor

        task = self.get(c, "tasks", d["id"], u)
        need(
            task["status"] == "in_progress" and task["assignee"] == u["id"],
            "Сначала получите задание на себя",
            409,
            "TASK_LEASE_EXPIRED",
        )
        need(
            d.get("lease") == task["lease"],
            "Сессия задания устарела",
            409,
            "TASK_LEASE_EXPIRED",
        )
        need(
            int(d.get("version", -1)) == task["version"],
            "Задание изменилось, обновите экран",
            409,
            "VERSION_CONFLICT",
        )
        need(
            task["kind"] not in PICK_KINDS or self.permitted(u, "task.pick"),
            "Нет права на отбор",
            403,
        )
        body = json.loads(task["body"])
        line = next((l for l in body["lines"] if not l.get("done")), None)
        need(line, "Задание завершено")
        s = self.get(c, "stock", line["stock_id"], u)
        p = self.product(c, u, s["product_id"])
        barcode = (
            str(d.get("barcode", "")).rstrip("\r\n")
            if active_order(c, task["document_id"])
            else str(d.get("barcode", "")).strip()
        )
        need(barcode, "Сканируйте штрихкод")
        eid = self.event(
            c,
            u,
            "task.scan",
            task["id"],
            task["owner_id"],
            task["warehouse_id"],
            {
                "barcode": barcode,
                "device": str(d.get("device", "web-tsd"))[:80],
                "source_location_id": s["location_id"],
                "destination_location_id": line["destination_id"],
                "phase": "source"
                if not line.get("source_verified")
                else "goods"
                if dec(line.get("confirmed", 0)) < dec(line["quantity"])
                else "destination",
            },
        )
        need(
            task["kind"] not in MOVE_KINDS or self.permitted(u, "task.move"),
            "Нет права выполнять перемещения",
            403,
        )
        doc = self.get(c, "documents", task["document_id"], u)
        if task["kind"] == "pick":
            need(
                doc["status"] == "picking",
                "Заказ отменён или остановлен",
                409,
                "ORDER_CANCEL_REQUESTED",
            )
        if task["kind"] == "amend_reverse":
            need(doc["status"] == "amending", "Изменение заказа остановлено", 409)
        if not line.get("source_verified"):
            loc = self.get(c, "locations", s["location_id"], u)
            need(
                barcode == loc["code"],
                "Сначала сканируйте ячейку " + loc["code"],
                409,
                "WRONG_BARCODE",
            )
            line["source_verified"] = True
        elif dec(line.get("confirmed", 0)) < dec(line["quantity"]):
            factor = self.barcode_match(p, s, barcode)
            if task["kind"] == "reverse" and active_order(c, doc["id"]):
                snapshot = next(
                    (
                        x.get("product_snapshot")
                        for x in json.loads(doc["body"]).get("lines", [])
                        if x["product_id"] == p["id"]
                    ),
                    None,
                )
                p["_return_snapshot"] = snapshot
                factor = cluster_factor(p, s, barcode)
            need(
                factor > 0,
                "Считан другой товар или серийный номер",
                409,
                "WRONG_BARCODE",
            )
            mult = positive(d.get("quantity", 1))
            need(
                p["unit"] != "шт" or mult <= 1 or self.permitted(u, "task.bulk_confirm"),
                "Массовое ручное подтверждение доступно начальнику смены",
            )
            amount = factor * mult
            need(
                dec(line.get("confirmed", 0)) + amount <= dec(line["quantity"]),
                "Сканирование превышает количество задания",
            )
            line["confirmed"] = qty(dec(line.get("confirmed", 0)) + amount)
        else:
            loc = self.get(c, "locations", line["destination_id"], u)
            need(
                barcode == loc["code"],
                "Сканируйте назначение " + loc["code"],
                409,
                "WRONG_BARCODE",
            )
            q = dec(line["quantity"])
            newid = self.relocate(
                c,
                u,
                s["id"],
                q,
                loc["id"],
                eid,
                {"pick": "Отбор", "putaway": "Размещение", "replenishment": "Пополнение"}.get(
                    task["kind"], "Обратное размещение"
                ),
                doc["id"],
            )
            c.execute(
                "DELETE FROM reservations WHERE order_id=? AND stock_id=?",
                (doc["id"], s["id"]),
            )
            if task["kind"] == "pick":
                existing = one(
                    c,
                    "SELECT * FROM reservations WHERE order_id=? AND stock_id=?",
                    (doc["id"], newid),
                )
                if existing:
                    c.execute(
                        "UPDATE reservations SET quantity=? WHERE id=?",
                        (qty(dec(existing["quantity"]) + q), existing["id"]),
                    )
                else:
                    c.execute(
                        "INSERT INTO reservations VALUES(?,?,?,?,?)",
                        (uid("rsv_"), doc["id"], newid, qty(q), "ready"),
                    )
            line["done"] = True
            line["result_stock_id"] = newid
        complete = all(l.get("done") for l in body["lines"])
        c.execute(
            "UPDATE tasks SET body=?,status=?,updated=?,version=version+1 WHERE id=?",
            (
                dumps(body),
                "completed" if complete else "in_progress",
                now(),
                task["id"],
            ),
        )
        if complete:
            if task["kind"] == "amend_reverse":
                from app.modules.orders.changes import reverse_completed

                return {
                    "completed": True,
                    "task_id": task["id"],
                    **reverse_completed(self, c, u, doc),
                }
            self.save_doc(
                c,
                doc,
                json.loads(doc["body"]),
                "picked"
                if task["kind"] == "pick"
                else (
                    "partially_canceled"
                    if json.loads(doc["body"]).get("shipped_lines")
                    else "canceled"
                )
                if task["kind"] == "reverse"
                else "completed",
            )
            if task["kind"] == "pick":
                self.charge(
                    c,
                    eid,
                    task["owner_id"],
                    task["warehouse_id"],
                    "pick",
                    sum((dec(l["quantity"]) for l in body["lines"]), Decimal(0)),
                )
        return {"completed": complete, "task_id": task["id"]}

    def pack(self, c, u, d):
        sessions = records(
            c,
            "SELECT * FROM scan_sessions WHERE document_id=? AND kind='packing' AND status='open'",
            (d.get("id"),),
        )
        if sessions:
            need(
                len(sessions) == 1
                and sessions[0]["id"] == d.get("source_session_id")
                and sessions[0]["user_id"] == u["id"],
                "У заказа есть активная упаковочная сессия. Завершите её или оформите отмену/передачу.",
                409,
                "PACKING_IN_USE",
            )
            need(
                json.loads(sessions[0]["body"]).get("mode") != "multi",
                "Завершите состав всех мест через многоместную сессию",
                409,
                "PACK_MODE_CONFLICT",
            )
        doc = self.get(c, "documents", d["id"], u)
        need(
            doc["kind"] == "order" and doc["status"] == "picked",
            "Сначала завершите все задания отбора",
        )
        body = json.loads(doc["body"])
        need(
            not body.get("partial_supply"),
            "Частичное обеспечение упаковывается по точному составу коробок: откройте ТСД → многоместная упаковка",
            409,
            "PACK_EXACT_PLACES_REQUIRED",
        )
        body["packing_mode"] = "single" if int(d.get("boxes", 1)) == 1 else "legacy_aggregate"
        scans = d.get("scans", [])
        verify_all = d.get("verify_all") and self.permitted(u, "pack.override")
        allocs = records(
            c,
            "SELECT s.*,r.quantity AS reserved_qty FROM reservations r JOIN stock s ON s.id=r.stock_id WHERE r.order_id=?",
            (doc["id"],),
        )
        need(allocs, "Нет подобранных товаров")
        if not verify_all:
            matched = self.packing_matches(c, u, allocs, scans)
            need(
                all(matched[s["id"]] == dec(s["reserved_qty"]) for s in allocs),
                "Проверьте сканированием весь фактический состав",
            )
        from app.modules.quality.inspections import guard_packing
        from app.modules.packing.policies import capture
        from app.modules.packing.instructions import (
            capture as instruction_capture,
            guard_single,
        )

        instruction_rules = (
            json.loads(sessions[0]["body"]).get("instruction_rules", instruction_capture(c, doc))
            if sessions
            else instruction_capture(c, doc)
        )
        instruction_proofs = guard_single(c, doc, instruction_rules)
        quality_uses = guard_packing(self, c, u, doc)
        packing_rules = (
            json.loads(sessions[0]["body"]).get("packing_rules", capture(c, doc))
            if sessions
            else capture(c, doc)
        )
        weight = positive(d.get("weight_g", 0))
        boxes = int(d.get("boxes", 1))
        need(
            not packing_rules or boxes == 1,
            "Для профиля упаковки требуется точный состав каждого места: используйте многоместную сессию",
            409,
            "PACK_EXACT_PLACES_REQUIRED",
        )
        need(1 <= boxes <= 1000, "Недопустимое количество мест")
        need(
            not one(
                c,
                "SELECT id FROM parcels WHERE order_id=? AND status<>'invalid'",
                (doc["id"],),
            ),
            "Место уже сформировано",
        )
        pid = uid("box_")
        barcode = "WOS-" + secrets.token_hex(10).upper()
        c.execute(
            "INSERT INTO parcels VALUES(?,?,?,?,?,?,?,?)",
            (
                pid,
                doc["id"],
                barcode,
                qty(weight),
                boxes,
                "printed",
                dumps(
                    {
                        "material": d.get("material", "Короб"),
                        "lines": body.get("lines", []),
                    }
                ),
                now(),
            ),
        )
        status = (
            "waiting_fbo"
            if body.get("model") == "FBO" and body.get("fbo_needed", True)
            else "packed"
        )
        self.save_doc(c, doc, body, status)
        eid = self.event(c, u, "order.pack", doc["id"], doc["owner_id"], doc["warehouse_id"])
        from app.modules.quality.inspections import record_use

        quality_proof = []
        for act, product_id, amount, source_amounts in quality_uses:
            use = record_use(
                c,
                act,
                doc,
                product_id,
                amount,
                "order.pack",
                eid,
                source_amounts,
                pid + ":1",
            )
            quality_proof.append(
                {
                    "act_id": act,
                    "use_id": use,
                    "product_id": product_id,
                    "quantity": qty(amount),
                }
            )
        from app.modules.packing.policies import consume

        accounting = consume(
            self,
            c,
            u,
            doc,
            [{"stock_id": row["id"], "quantity": row["reserved_qty"]} for row in allocs],
            packing_rules,
            weight,
            d,
            "single:" + pid,
            pid,
        )
        parcel_body = {
            "material": accounting["snapshot"]["material_name"]
            if accounting
            else d.get("material", "Короб"),
            "lines": body.get("lines", []),
            "quality_control": quality_proof,
            "quality_rules": body.get("_ops", {}).get("quality", {}),
        }
        parcel_body["instruction_proofs"] = instruction_proofs
        parcel_body["instruction_rules"] = instruction_rules
        if accounting:
            parcel_body["material_consumption"] = accounting
        c.execute("UPDATE parcels SET body=? WHERE id=?", (dumps(parcel_body), pid))
        self.charge(c, eid, doc["owner_id"], doc["warehouse_id"], "pack", boxes)
        return {"id": pid, "barcode": barcode, "status": status}

    def ship(self, c, u, d, *, shipping_trip_id=None, shipping_dispatch_id=None):
        self.get(c, "documents", d["id"], u)
        assigned = one(
            c,
            "SELECT a.trip_id FROM shipping_trip_orders a JOIN shipping_trips t ON t.id=a.trip_id WHERE a.order_id=? AND a.active=1 AND t.status='loading'",
            (d["id"],),
        )
        need(
            not assigned or assigned["trip_id"] == shipping_trip_id,
            "Заказ включён в рейс: используйте подтверждение фактической передачи рейса",
            409,
            "ORDER_ON_TRIP",
        )
        doc = self.get(c, "documents", d["id"], u)
        need(
            not json.loads(doc["body"]).get("handover_control"),
            "Используйте передачу перевозчику с решением по каждому месту",
            409,
            "CARRIER_PROTOCOL_REQUIRED",
        )
        from app.modules.picking.cluster import before_ship

        before_ship(self, c, u, doc)
        need(
            doc["kind"] == "order" and doc["status"] == "packed",
            "Заказ не готов к передаче или ожидает FBO-данные",
        )
        places = records(
            c,
            "SELECT * FROM parcels WHERE order_id=? AND status<>'invalid' ORDER BY created,id",
            (doc["id"],),
        )
        parcel = places[0] if places else None
        need(
            places and all(p["status"] == "verified" for p in places),
            "Сначала подтвердите физический адресный ярлык",
            409,
            "PRINT_NOT_VERIFIED",
        )
        body = json.loads(doc["body"])
        eid = self.event(
            c,
            u,
            "order.ship",
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {"trip": d.get("trip", "Сборный рейс")},
        )
        from app.modules.integration.exchange import shipment_payload

        payload = shipment_payload(c, doc, parcel, d.get("trip", "Сборный рейс"))
        if shipping_trip_id:
            t = one(c, "SELECT body FROM shipping_trips WHERE id=?", (shipping_trip_id,))
            value = json.loads(t["body"])
            payload["shipping_trip"] = {
                "id": shipping_trip_id,
                "dispatch_id": shipping_dispatch_id,
                **{k: value[k] for k in ("carrier", "route", "vehicle", "dock")},
                "places": records(
                    c,
                    "SELECT m.parcel_id,p.id AS pallet_id,p.barcode AS pallet_barcode,f.id AS manifest_id,f.sha256 AS manifest_sha256 FROM shipping_members m JOIN shipping_pallets p ON p.id=m.pallet_id JOIN shipping_manifests f ON f.pallet_id=p.id WHERE m.order_id=? AND m.active=1 AND p.trip_id=? AND f.status=? ORDER BY m.parcel_id",
                    (doc["id"], shipping_trip_id, "valid"),
                ),
            }
        for r in records(c, "SELECT * FROM reservations WHERE order_id=?", (doc["id"],)):
            self.stock_remove(c, u, r["stock_id"], r["quantity"], eid, "Отгрузка", doc["id"])
        c.execute("DELETE FROM reservations WHERE order_id=?", (doc["id"],))
        c.execute(
            "UPDATE parcels SET status='shipped'WHERE order_id=? AND status<>'invalid'",
            (doc["id"],),
        )
        body["trip"] = d.get("trip", "Сборный рейс")
        self.save_doc(c, doc, body, "shipped")
        c.execute(
            "UPDATE incoming_parcels SET status='shipped',updated=?,version=version+1 WHERE order_id=?",
            (now(), doc["id"]),
        )
        self.charge(
            c,
            eid,
            doc["owner_id"],
            doc["warehouse_id"],
            "ship",
            sum(p["boxes"] for p in places),
        )
        self.emit(c, eid, doc["owner_id"], "orders_shipment", payload)
        return {"status": "shipped"}

    def post_return(self, c, u, d):
        candidate = self.get(c, "documents", d["id"], u)
        facts = json.loads(candidate["body"])
        need(
            facts.get("return_v2")
            and facts.get("physical_received")
            and facts.get("opened")
            and one(
                c,
                "SELECT return_id FROM return_cases WHERE return_id=? AND received_by IS NOT NULL",
                (candidate["id"],),
            ),
            "Приход возврата разрешён только после физической приёмки",
            409,
            "LEGACY_RETURN_RECONCILIATION",
        )
        doc = self.get(c, "documents", d["id"], u)
        need(doc["kind"] == "return" and doc["status"] == "arrived", "Возврат уже принят")
        body = json.loads(doc["body"])
        order = self.get(c, "documents", body["order_id"], u)
        ob = json.loads(order["body"])
        eid = self.event(c, u, "return.post", doc["id"], doc["owner_id"], doc["warehouse_id"])
        ls = d.get("lines") or body["lines"]
        current = {}
        for l in ls:
            from app.modules.returns.receiving import return_product

            p = return_product(self, c, u, {**order, "body": ob}, l["product_id"])
            limit = sum(
                (dec(t["quantity"]) for t in ob.get("lines", []) if t["product_id"] == p["id"]),
                Decimal(0),
            )
            returned = Decimal(0)
            for prev in records(
                c,
                "SELECT body FROM documents WHERE kind='return'AND status='completed' AND owner_id=?",
                (doc["owner_id"],),
            ):
                pb = json.loads(prev["body"])
                if pb.get("order_id") == order["id"]:
                    returned += sum(
                        (dec(t["quantity"]) for t in pb["lines"] if t["product_id"] == p["id"]),
                        Decimal(0),
                    )
            amount = positive(l["quantity"])
            current[p["id"]] = current.get(p["id"], Decimal(0)) + amount
            need(
                returned + current[p["id"]] <= limit,
                "Возвращается больше, чем было отгружено в заказе",
            )
            loc = (
                l.get("location_id")
                or d.get("location_id")
                or self.default_location(c, doc["warehouse_id"], "returns")
            )
            attrs = {k: l.get(k, "") for k in ("lot", "expiry", "lpn")}
            attrs.update(quality=l.get("quality", "useful"), state=l.get("state", "stock"))
            if p["tracking"] in ("serial", "marked"):
                need(
                    len(l.get("serials", [])) == amount,
                    "Укажите фактические серии возврата",
                )
                for sr in l["serials"]:
                    sr = sr if isinstance(sr, dict) else {"serial": sr}
                    need(
                        one(
                            c,
                            "SELECT m.id FROM movements m JOIN events e ON e.id=m.event_id JOIN stock s ON s.id=m.from_id WHERE e.object_id=? AND e.action='order.ship' AND s.product_id=? AND s.serial=?",
                            (order["id"], p["id"], sr.get("serial", "")),
                        ),
                        "Серия не была отгружена в исходном заказе",
                    )
                    self.stock_add(
                        c,
                        u,
                        p,
                        doc["warehouse_id"],
                        loc,
                        1,
                        eid,
                        "Возврат",
                        **attrs,
                        **sr,
                    )
            else:
                self.stock_add(c, u, p, doc["warehouse_id"], loc, amount, eid, "Возврат", **attrs)
        body["lines"] = ls
        self.save_doc(c, doc, body, "completed")
        self.charge(
            c,
            eid,
            doc["owner_id"],
            doc["warehouse_id"],
            "return",
            sum((dec(l["quantity"]) for l in ls), Decimal(0)),
        )
        self.emit(
            c,
            eid,
            doc["owner_id"],
            (
                {
                    "full": "orders_full_return",
                    "client": "orders_client_return",
                    "unknown": "orders_client_return",
                }.get(body.get("return_kind"), "orders_part_return")
                if body.get("return_v2")
                else "orders_part_return"
            ),
            {
                "return_id": doc["id"],
                "order_id": order["id"],
                "return_kind": body.get("return_kind", "partial"),
                "lines": ls,
                "shortages": body.get("shortages", []),
                "money_refunded": False,
            },
        )
        return {"intake_event_id": eid}

    def approve_count(self, c, u, d):
        doc = self.get(c, "documents", d["id"], u)
        need(
            doc["kind"] == "inventory" and doc["status"] == "review",
            "Пересчёт ещё не завершён",
        )
        body = json.loads(doc["body"])
        need(
            body.get("counted_by") != u["id"],
            "Результат должен утвердить другой сотрудник",
            409,
            "SEPARATION_OF_DUTIES",
        )
        eid = self.event(
            c,
            u,
            "inventory.approve",
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {"reason": d.get("reason", "Результат пересчёта")},
        )
        for l in body["lines"]:
            s = self.get(c, "stock", l["stock_id"], u)
            need(
                dec(s["quantity"]) == dec(l["expected"]),
                "После снимка были движения: нужен повторный пересчёт",
                409,
                "VERSION_CONFLICT",
            )
            actual = dec(l["actual"])
            delta = actual - dec(s["quantity"])
            p = self.product(c, u, s["product_id"])
            if delta < 0:
                need(
                    self.free(c, s["id"]) >= -delta,
                    "Расхождение затрагивает зарезервированный товар: сначала разрешите заказы",
                )
                self.relocate(
                    c,
                    u,
                    s["id"],
                    -delta,
                    self.default_location(c, s["warehouse_id"], "virtual"),
                    eid,
                    "Инвентаризация: недостача",
                    state="quarantine",
                )
            elif delta > 0:
                self.stock_add(
                    c,
                    u,
                    p,
                    s["warehouse_id"],
                    s["location_id"],
                    delta,
                    eid,
                    "Инвентаризация: излишек",
                    **{k: s[k] for k in ("lot", "expiry", "quality", "state", "lpn")},
                )
        self.save_doc(c, doc, body, "completed")
        return {}

    def assemble(self, c, u, d):
        p = self.product(c, u, d["product_id"])
        need(p["type"] == "kit", "Выберите комплект")
        bom = json.loads(p["bom"])
        need(bom, "Не задан состав комплекта")
        amount = positive(d["quantity"])
        self.scope(u, p["owner_id"], d["warehouse_id"])
        eid = self.event(c, u, "kit.assemble", p["id"], p["owner_id"], d["warehouse_id"])
        plans = []
        for line in bom:
            plans += self.alloc(
                c,
                u,
                line["product_id"],
                d["warehouse_id"],
                dec(line["quantity"]) * amount,
                p["owner_id"],
            )
        for s, q in plans:
            self.stock_remove(c, u, s["id"], q, eid, "Сборка комплекта")
        self.stock_add(
            c,
            u,
            p,
            d["warehouse_id"],
            d["location_id"],
            amount,
            eid,
            "Сборка комплекта",
        )
        self.charge(c, eid, p["owner_id"], d["warehouse_id"], "service", amount)
        return {}
