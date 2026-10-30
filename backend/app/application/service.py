"""Public transactional facade and command dispatcher. Domain operations live in modules/."""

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
from app.application.services.identity import IdentityServices
from app.application.services.documents import DocumentServices
from app.application.services.catalog import CatalogServices
from app.application.services.stock import StockServices
from app.application.services.fulfillment import FulfillmentServices
from app.application.services.queries import QueryServices


class Service(
    IdentityServices,
    DocumentServices,
    CatalogServices,
    StockServices,
    FulfillmentServices,
    QueryServices,
):
    def __init__(self, db):
        self.db = db

    def act(self, user, d):
        for attempt in range(8):
            try:
                return self._act_once(user, copy.deepcopy(d))
            except RetryTransaction:
                if attempt == 7:
                    raise AppError(
                        "Высокая конкуренция: повторите ту же команду с тем же command_id",
                        409,
                        "RETRY_TRANSACTION",
                    )
                time.sleep(min(0.15, 0.002 * (2**attempt)) + random.random() * 0.005)

    def _act_once(self, user, d):
        action = d.get("action")
        need(action in ACTION_PERMS, "Неизвестная команда")
        cmd = d.get("command_id", "")
        need(
            isinstance(cmd, str) and 8 <= len(cmd) <= 120,
            "Команде нужен уникальный command_id",
        )
        digest = hashlib.sha256(
            json.dumps(d, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        with self.db.connect() as c:
            device_context = user.get("_work_device_hash")
            c.execute("BEGIN IMMEDIATE")
            fresh = one(c, "SELECT * FROM users WHERE id=? AND active=1", (user["id"],))
            need(fresh, "Пользователь отключён", 401)
            user = self.parse_user(fresh)
            if device_context:
                user["_work_device_hash"] = device_context
            need(self.permitted(user, ACTION_PERMS[action]), "Право отозвано", 403)
            old = one(c, "SELECT * FROM commands WHERE command_id=?", (cmd,))
            if old:
                need(
                    old["user_id"] == user["id"] and old["request_hash"] == digest,
                    "command_id уже использован другой командой",
                    409,
                    "IDEMPOTENCY_CONFLICT",
                )
                return json.loads(old["result"])
            from app.modules.workforce.staff import guard_action

            guard_action(self, c, user, action, d)
            from app.modules.workforce.labor import collect, capture

            with collect() as labor_events:
                result = self.execute(c, user, action, d)
                result = {"ok": True, **(result or {})}
                capture(self, c, labor_events, d, result)
            c.execute(
                "INSERT INTO commands VALUES(?,?,?,?,?)",
                (cmd, user["id"], digest, dumps(result), now()),
            )
            return result

    def execute(self, c, u, a, d):
        from app.modules.inventory.unit_inventory import guard as unit_inventory_guard

        unit_inventory_guard(self, c, u, a, d)
        if a.startswith("unit_inventory."):
            from app.modules.inventory.unit_inventory import command

            return command(self, c, u, a, d)
        if a in ("order.cancel", "order.discrepancy.restart"):
            from app.modules.inventory.unit_resolution import order_command

            resolved = order_command(self, c, u, a, d)
            if resolved is not None:
                return resolved
        if a == "staff.norm.publish":
            from app.modules.workforce.labor import publish

            return publish(self, c, u, d)
        if a.startswith("container."):
            from app.modules.containers.containers import command

            return command(self, c, u, a, d)
        if a.startswith(("shipment.handover.", "shipment.refusal.")):
            from app.modules.shipping.carrier_handover import command

            return command(self, c, u, a, d)
        from app.modules.shipping.carrier_handover import (
            guard as handover_guard,
            cancel_remaining,
        )

        handover_guard(self, c, u, a, d)
        if a == "order.cancel":
            partial_cancel = cancel_remaining(self, c, u, d)
            if partial_cancel is not None:
                return partial_cancel
        if a.startswith("quality.") and a != "quality.profile.publish":
            from app.modules.quality.inspections import command

            return command(self, c, u, a, d)
        if a.startswith(("staff.", "work.")):
            from app.modules.workforce.staff import command

            return command(self, c, u, a, d)
        if a.startswith("instruction.") and a != "instruction.profile.publish":
            from app.modules.packing.instructions import command

            return command(self, c, u, a, d)
        if a in (
            "quality.profile.publish",
            "packing.profile.publish",
            "catalog.fields.publish",
            "instruction.profile.publish",
            "catalog.measure",
            "catalog.custom.save",
            "receipt.fields.save",
            "order.fields.save",
        ):
            from app.modules.catalog.operating_profiles import command

            return command(self, c, u, a, d)
        from app.modules.picking.cluster import intercept

        clustered = intercept(self, c, u, a, d)
        if clustered is not None:
            return clustered
        from app.modules.picking.exceptions import guard as pick_guard

        pick_guard(self, c, u, a, d)
        if a == "task.shortage":
            from app.modules.picking.exceptions import report

            return report(self, c, u, d)
        if a == "task.shortage.resolve":
            from app.modules.picking.exceptions import resolve

            return resolve(self, c, u, d)
        if a.startswith("disposition."):
            from app.modules.returns.disposition import command

            return command(self, c, u, a, d)
        if a == "return.legacy.adopt":
            from app.modules.returns.legacy import adopt

            return adopt(self, c, u, d)
        if a == "return.create":
            from app.modules.returns.receiving import register

            return register(
                self,
                c,
                u,
                {
                    **d,
                    "reason": d.get("reason")
                    or "Заявка через прежний интерфейс: требуется физическая приёмка",
                },
            )
        if a.startswith("return.") and a != "return.post":
            from app.modules.returns.receiving import command

            return command(self, c, u, a, d)
        if a == "return.post":
            candidate = self.get(c, "documents", d.get("id"), u)
            need(
                json.loads(candidate["body"]).get("return_v2")
                and one(
                    c,
                    "SELECT return_id FROM return_cases WHERE return_id=?",
                    (candidate["id"],),
                ),
                "Старый возврат нужно явно перевести в физическую приёмку. Проведение декларации без сканирования запрещено.",
                409,
                "LEGACY_RETURN_RECONCILIATION",
            )
            from app.modules.returns.receiving import post

            return post(self, c, u, d)
        if a.startswith("commerce."):
            from app.modules.commerce.bridge import command

            return command(self, c, u, a, d)
        if a in ("order.lines.replace", "order.change.request", "order.supplement"):
            guarded = self.get(c, "documents", d.get("id"), u)
            need(
                not one(
                    c,
                    "SELECT order_id FROM commerce_orders WHERE order_id=?",
                    (guarded["id"],),
                ),
                "Состав оплачиваемого заказа изменяется через торговый канал с пересчётом оплаты",
                409,
                "COMMERCE_AMENDMENT_REQUIRED",
            )
        if a == "order.change.approve":
            change = one(c, "SELECT order_id FROM order_changes WHERE id=?", (d.get("id"),))
            if change:
                guarded = self.get(c, "documents", change["order_id"], u)
                need(
                    not one(
                        c,
                        "SELECT order_id FROM commerce_orders WHERE order_id=?",
                        (guarded["id"],),
                    ),
                    "Изменение требует пересчёта в торговом канале",
                    409,
                    "COMMERCE_AMENDMENT_REQUIRED",
                )
        if a.startswith("inventory."):
            advanced = a not in (
                "inventory.create",
                "inventory.count",
                "inventory.approve",
            )
            if a in ("inventory.count", "inventory.approve"):
                inv = self.get(c, "documents", d.get("id"), u)
                advanced = bool(json.loads(inv["body"]).get("inventory_v2"))
                need(
                    not advanced or a != "inventory.count",
                    "Используйте сканирование текущего раунда инвентаризации",
                    409,
                    "INVENTORY_ROUND_REQUIRED",
                )
            if advanced:
                from app.modules.inventory.inventory import command

                return command(self, c, u, a, d)
        from app.modules.shipping.shipping import guard_command

        guard_command(self, c, u, a, d)
        if a.startswith(("trip.", "pallet.")):
            from app.modules.shipping.shipping import command

            return command(self, c, u, a, d)
        if a == "order.repack":
            from app.modules.packing.multi_place import repack

            return repack(self, c, u, d)
        if a.startswith("receipt.close."):
            from app.modules.inbound.closure import command

            return command(self, c, u, a, d)
        if a.startswith("receipt.") or a == "counterparty.save":
            from app.modules.inbound.receiving import command

            handled = command(self, c, u, a, d)
            if handled is not None:
                return handled
        if a.startswith("tsd."):
            from app.modules.devices.tsd import command

            return command(self, c, u, a, d)
        if a.startswith("access."):
            from app.modules.identity.access import command

            return command(self, c, u, a, d)
        if a.startswith("job."):
            from app.application.jobs import command

            return command(self, c, u, a, d)
        from app.application.extensions import extension

        extra = extension(self, c, u, a, d)
        if extra is not None:
            return extra
        if a == "product.save":
            owner = d.get("owner_id")
            self.scope(u, owner)
            need(
                one(c, "SELECT id FROM owners WHERE id=?", (owner,)),
                "Выберите владельца",
            )
            need(
                str(d.get("sku", "")).strip() and str(d.get("name", "")).strip(),
                "Укажите артикул и наименование",
            )
            ident = d.get("id") or uid("prd_")
            old = self.get(c, "products", ident, u) if d.get("id") else None
            if old:
                need(old["owner_id"] == owner, "Смена владельца карточки запрещена")
                need(
                    int(d.get("version", old["version"])) == old["version"],
                    "Карточка изменена другим пользователем",
                    409,
                    "VERSION_CONFLICT",
                )
            tracking = d.get("tracking", "bulk")
            need(
                tracking in ("bulk", "lot", "serial", "marked"),
                "Неверный профиль учёта",
            )
            typ = d.get("type", "good")
            need(
                typ in ("good", "kit", "pack", "service", "flyer", "advertising"),
                "Неверный тип номенклатуры",
            )
            bars = d.get("barcodes", [])
            bars = [
                {
                    "code": str(b if isinstance(b, str) else b["code"]).strip(),
                    "factor": qty(positive(1 if isinstance(b, str) else b.get("factor", 1))),
                }
                for b in bars
            ]
            need(len(bars) <= 100, "Слишком много штрихкодов")
            from app.modules.picking.cluster import equipment_code

            need(
                not any(
                    equipment_code(c, code)
                    for code in [str(d["sku"]).strip()] + [b["code"] for b in bars]
                ),
                "Код зарезервирован за оборудованием склада",
                409,
                "CART_BARCODE_CONFLICT",
            )
            for p in records(
                c,
                "SELECT id,barcodes FROM products WHERE owner_id=? AND id<>?",
                (owner, ident),
            ):
                used = {b["code"] for b in json.loads(p["barcodes"])}
                need(
                    not used & {b["code"] for b in bars},
                    "Штрихкод уже связан с другим товаром",
                    409,
                    "BARCODE_CONFLICT",
                )
            if old and any(
                dec(s["quantity"]) > 0
                for s in records(c, "SELECT quantity FROM stock WHERE product_id=?", (ident,))
            ):
                need(
                    tracking == old["tracking"] and d.get("unit", "шт") == old["unit"],
                    "Нельзя менять профиль и единицу товара с остатками",
                )
            attrs = d.get("attributes", {})
            need(isinstance(attrs, dict), "Атрибуты должны быть объектом")
            bom = d.get("bom", [])
            from app.modules.catalog.operating_profiles import (
                validate_product_fields,
                measurement,
            )

            validate_product_fields(c, owner, attrs)
            if "profile" in attrs:
                from app.modules.catalog.catalog import validate_profile

                attrs["profile"] = validate_profile(attrs["profile"])
            for b in bom:
                need(b["product_id"] != ident, "Комплект не может содержать сам себя")
                component = self.product(c, u, b["product_id"])
                need(
                    component["owner_id"] == owner,
                    "Компонент принадлежит другому владельцу",
                )
                positive(b["quantity"])
                pending = [b["product_id"]]
                seen = set()
                while pending:
                    cid = pending.pop()
                    need(cid != ident, "Циклический состав комплекта")
                    if cid in seen:
                        continue
                    seen.add(cid)
                    cp = self.product(c, u, cid)
                    pending.extend(x["product_id"] for x in json.loads(cp["bom"]))
            vals = (
                owner,
                d["sku"].strip(),
                d["name"].strip(),
                typ,
                d.get("unit", "шт"),
                dumps(bars),
                tracking,
                int(bool(d.get("expiry_required"))),
                max(0, int(d.get("min_days", 0))),
                qty(max(Decimal(0), dec(d.get("weight_g", 0)))),
                max(0, int(d.get("length_mm", 0))),
                max(0, int(d.get("width_mm", 0))),
                max(0, int(d.get("height_mm", 0))),
                d.get("temperature", "ambient"),
                qty(max(Decimal(0), dec(d.get("price", 0)))),
                int(d.get("active", 1)),
                dumps(attrs),
                dumps(bom),
            )
            if old:
                c.execute(
                    "UPDATE products SET owner_id=?,sku=?,name=?,type=?,unit=?,barcodes=?,tracking=?,expiry_required=?,min_days=?,weight_g=?,length_mm=?,width_mm=?,height_mm=?,temperature=?,price=?,active=?,attributes=?,bom=?,version=version+1 WHERE id=?",
                    vals + (ident,),
                )
            else:
                c.execute(
                    "INSERT INTO products(id,owner_id,sku,name,type,unit,barcodes,tracking,expiry_required,min_days,weight_g,length_mm,width_mm,height_mm,temperature,price,active,attributes,bom,created)VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (ident,) + vals + (now(),),
                )
            measurement(self, c, u, self.product(c, u, ident), old)
            self.event(c, u, a, ident, owner)
            return {"id": ident}
        if a == "location.save":
            wh = d.get("warehouse_id")
            self.scope(u, warehouse=wh)
            need(str(d.get("code", "")).strip(), "Укажите адрес")
            ident = d.get("id") or uid("loc_")
            if d.get("id"):
                self.get(c, "locations", ident, u)
            c.execute(
                "INSERT INTO locations VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id)DO UPDATE SET code=excluded.code,zone=excluded.zone,kind=excluded.kind,blocked=excluded.blocked,max_weight=excluded.max_weight,max_volume=excluded.max_volume,temperature=excluded.temperature",
                (
                    ident,
                    wh,
                    d["code"].strip(),
                    d.get("zone", "Хранение"),
                    d.get("kind", "storage"),
                    int(d.get("blocked", 0)),
                    qty(max(Decimal(0), dec(d.get("max_weight", 0)))),
                    qty(max(Decimal(0), dec(d.get("max_volume", 0)))),
                    d.get("temperature", "ambient"),
                ),
            )
            self.event(c, u, a, ident, warehouse=wh)
            return {"id": ident}
        if a in ("receipt.create", "order.create"):
            kind = a.split(".")[0]
            mode = d.get("model", "FBS")
            special = kind == "order" and mode in ("cons", "forward")
            if special:
                d["incoming_parcels"] = [str(x).strip() for x in d.get("incoming_parcels", [])]
                d.pop("lines", None)
            if special:
                need(
                    d.get("incoming_parcels")
                    and len(set(d["incoming_parcels"])) == len(d["incoming_parcels"]),
                    "Нужны уникальные штрихкоды входящих посылок",
                )
            else:
                self.lines(c, u, d)
            if kind == "order" and not special:
                from app.modules.catalog.catalog import capture_lines

                d["lines"] = capture_lines(self, c, u, d["lines"])
            if kind == "receipt":
                from app.modules.inbound.receiving import prepare

                prepare(self, c, u, d)
            if kind == "order":
                need(
                    mode in ("FBS", "DBS", "FBO", "B2B", "crossdock", "cons", "forward"),
                    "Неверная схема работы",
                )
            doc = self.newdoc(
                c,
                u,
                kind,
                d,
                {
                    "receipt": "expected",
                    "order": "waiting_arrival" if special else "new",
                    "return": "arrived",
                }[kind],
            )
            if special:
                from app.modules.inbound.incoming import register

                register(self, c, u, doc, d)
            self.event(c, u, a, doc["id"], doc["owner_id"], doc["warehouse_id"])
            return {"id": doc["id"]}
        if a == "receipt.post":
            doc = self.get(c, "documents", d["id"], u)
            need(
                doc["kind"] == "receipt" and doc["status"] in ("expected", "receiving", "partial"),
                "Поставка уже завершена",
            )
            body = json.loads(doc["body"])
            ls = d.get("lines") or body["lines"]
            from app.modules.quality.inspections import bind, consume_serial_pool

            bind(self, c, u, doc, body)
            doc["body"] = dumps(body)
            from app.modules.inbound.receiving import before_post, finalize

            before_post(self, c, u, doc, body, ls)
            eid = self.event(c, u, a, doc["id"], doc["owner_id"], doc["warehouse_id"])
            posted = body.get("posted", {})
            for l in ls:
                need(
                    any(t["product_id"] == l["product_id"] for t in body["lines"]),
                    "Позиции нет в поставке",
                )
                p = self.product(c, u, l["product_id"])
                need(p["owner_id"] == doc["owner_id"], "Чужой товар")
                amount = positive(l.get("quantity"))
                plan = sum(
                    (dec(t["quantity"]) for t in body["lines"] if t["product_id"] == p["id"]),
                    Decimal(0),
                )
                prior = dec(posted.get(p["id"], 0))
                need(
                    body.get("allow_surplus") or prior + amount <= plan,
                    "Количество превышает план поставки",
                )
                loc = l.get("location_id") or d.get("location_id")
                need(loc, "Выберите конечный адрес размещения")
                attrs = {k: l.get(k, "") for k in ("lot", "expiry", "lpn")}
                attrs["quality"] = l.get("quality", "useful")
                attrs["state"] = l.get("state", "stock")
                if p["tracking"] in ("serial", "marked"):
                    serials = l.get("serials", [])
                    need(
                        len(serials) == amount,
                        "Количество серий должно совпадать с количеством единиц",
                    )
                    for s in serials:
                        sr = s if isinstance(s, dict) else {"serial": s}
                        consume_serial_pool(
                            c, doc, p, sr.get("serial", ""), sr.get("mark_raw", ""), eid
                        )
                        self.stock_add(
                            c,
                            u,
                            p,
                            doc["warehouse_id"],
                            loc,
                            1,
                            eid,
                            "Приёмка",
                            **attrs,
                            serial=sr.get("serial", ""),
                            mark_raw=sr.get("mark_raw", ""),
                        )
                else:
                    self.stock_add(
                        c,
                        u,
                        p,
                        doc["warehouse_id"],
                        loc,
                        amount,
                        eid,
                        "Приёмка",
                        **attrs,
                    )
                posted[p["id"]] = qty(prior + amount)
            from app.modules.integration.exchange import receipt_payload

            body["posted"] = posted
            status = finalize(c, doc, body, eid)
            complete = status == "completed"
            self.save_doc(c, doc, body, status)
            self.charge(
                c,
                eid,
                doc["owner_id"],
                doc["warehouse_id"],
                "receipt",
                sum((dec(l["quantity"]) for l in ls), Decimal(0)),
            )
            self.emit(
                c,
                eid,
                doc["owner_id"],
                "goods_supply",
                receipt_payload(c, doc, eid, posted, complete, d.get("source_session_id")),
            )
            return {"id": doc["id"], "status": status}
        if a == "order.reserve":
            return self.reserve(c, u, d["id"])
        if a in ("task.claim", "task.assign"):
            task = self.get(c, "tasks", d["id"], u)
            need(
                task["status"] in ("queued", "assigned", "in_progress", "held"),
                "Задание закрыто",
            )
            body = json.loads(task["body"])
            handover = body.get("access_hold") or (
                task["assignee"]
                and task["assignee"] != d.get("user_id", u["id"])
                and task["status"] == "in_progress"
            )
            if handover:
                need(
                    a == "task.assign" and 3 <= len(str(d.get("reason", "")).strip()) <= 1000,
                    "Начальник смены должен назначить исполнителя и указать основание физической передачи",
                    409,
                    "TASK_HANDOVER_REQUIRED",
                )
            who = d.get("user_id", u["id"]) if a == "task.assign" else u["id"]
            target = self.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (who,)))
            need(target, "Исполнитель не найден")
            self.scope(target, task["owner_id"], task["warehouse_id"])
            need(
                self.permitted(target, "task.execute"),
                "Исполнителю не разрешена работа с заданиями",
            )
            need(
                task["kind"] not in PICK_KINDS or self.permitted(target, "task.pick"),
                "Исполнителю не разрешён отбор и обратное размещение",
                403,
            )
            need(
                task["kind"] not in MOVE_KINDS or self.permitted(target, "task.move"),
                "Исполнителю не разрешены перемещения и размещение",
                403,
            )
            from app.modules.workforce.staff import task_allowed

            need(
                task_allowed(self, target, task),
                "Адреса задания вне рабочих зон получателя",
                403,
                "WORK_ZONE_FORBIDDEN",
            )
            need(
                not task["assignee"] or task["assignee"] == u["id"] or a == "task.assign",
                "Задание занято другим сотрудником",
                409,
                "TASK_BUSY",
            )
            body.pop("access_hold", None)
            lease = secrets.token_hex(12)
            c.execute(
                "UPDATE tasks SET assignee=?,lease=?,status='in_progress',body=?,updated=?,version=version+1 WHERE id=?",
                (who, lease, dumps(body), now(), task["id"]),
            )
            self.event(
                c,
                u,
                a,
                task["id"],
                task["owner_id"],
                task["warehouse_id"],
                {
                    "previous_assignee": task["assignee"],
                    "assignee": who,
                    "reason": d.get("reason", ""),
                    "custody_handover": bool(handover),
                },
            )
            return {"id": task["id"], "lease": lease}
        if a == "task.scan":
            return self.scan(c, u, d)
        if a == "order.cancel":
            doc = self.get(c, "documents", d["id"], u)
            need(doc["kind"] == "order", "Неверный тип документа")
            need(
                doc["status"] not in ("canceled", "cancel_requested", "returned"),
                "Заказ уже отменён / возвращён",
            )
            body = json.loads(doc["body"])
            eid = self.event(
                c,
                u,
                a,
                doc["id"],
                doc["owner_id"],
                doc["warehouse_id"],
                {"reason": d.get("reason", "Отмена")},
            )
            if doc["status"] in ("shipped", "return_requested"):
                self.save_doc(c, doc, body, "return_requested")
                self.emit(
                    c,
                    eid,
                    doc["owner_id"],
                    "delivery_return_request",
                    {"order_id": doc["id"]},
                )
                return {"status": "return_requested"}
            picked = doc["status"] in ("picked", "packed", "waiting_fbo") or any(
                dec(l.get("confirmed", 0)) > 0
                for t in records(c, "SELECT body FROM tasks WHERE document_id=?", (doc["id"],))
                for l in json.loads(t["body"]).get("lines", [])
            )
            if picked:
                lines = []
                for r in records(
                    c,
                    "SELECT r.*,s.location_id FROM reservations r JOIN stock s ON s.id=r.stock_id WHERE r.order_id=?",
                    (doc["id"],),
                ):
                    lines.append(
                        {
                            "stock_id": r["stock_id"],
                            "product_id": self.get(c, "stock", r["stock_id"], u)["product_id"],
                            "quantity": r["quantity"],
                            "confirmed": "0",
                            "destination_id": self.default_location(
                                c, doc["warehouse_id"], "storage"
                            ),
                        }
                    )
                self.newtask(c, doc, "reverse", lines)
                status = "cancel_requested"
            else:
                c.execute("DELETE FROM reservations WHERE order_id=?", (doc["id"],))
                status = "canceled"
            c.execute(
                "UPDATE tasks SET status='canceled',lease='',version=version+1 WHERE document_id=? AND kind='pick' AND status<>'completed'",
                (doc["id"],),
            )
            c.execute(
                "UPDATE parcels SET status='invalid' WHERE order_id=? AND status<>'shipped'",
                (doc["id"],),
            )
            self.save_doc(c, doc, body, status)
            return {"status": status}
        if a == "order.pack":
            return self.pack(c, u, d)
        if a == "parcel.verify":
            parcel = self.get(c, "parcels", d["id"], u)
            doc = self.get(c, "documents", parcel["order_id"], u)
            need(
                doc["status"] in ("packed", "waiting_fbo", "partially_shipped"),
                "Заказ не готов к проверке",
            )
            need(
                d.get("barcode") == parcel["barcode"],
                "Считан ярлык другого отправления",
                409,
                "WRONG_BARCODE",
            )
            need(
                parcel["status"] in ("printed", "verified"),
                "Ярлык аннулирован или место уже передано",
            )
            c.execute("UPDATE parcels SET status='verified' WHERE id=?", (parcel["id"],))
            self.event(c, u, a, parcel["id"], doc["owner_id"], doc["warehouse_id"])
            return {}
        if a == "fbo.complete":
            doc = self.get(c, "documents", d["id"], u)
            need(doc["status"] == "waiting_fbo", "Отгрузка не ожидает FBO-данных")
            body = json.loads(doc["body"])
            places = records(
                c,
                "SELECT * FROM parcels WHERE order_id=? AND status NOT IN('invalid','shipped')",
                (doc["id"],),
            )
            places.sort(key=lambda p: json.loads(p["body"]).get("position", 0))
            codes = d.get("codes", [])
            need(
                places
                and len(codes) == sum(p["boxes"] for p in places)
                and all(isinstance(x, str) and x.strip() for x in codes)
                and len(set(codes)) == len(codes),
                "Нужен уникальный внешний код для каждого короба",
            )
            body["fbo_codes"] = codes
            if body.get("packing_mode") == "multi":
                for index, p in enumerate(places):
                    value = json.loads(p["body"])
                    value["fbo_code"] = codes[index]
                    c.execute("UPDATE parcels SET body=? WHERE id=?", (dumps(value), p["id"]))
            self.save_doc(c, doc, body, "packed")
            self.event(c, u, a, doc["id"], doc["owner_id"], doc["warehouse_id"])
            return {}
        if a == "order.ship":
            return self.ship(c, u, d)
        if a in ("stock.move", "stock.quality", "stock.long", "stock.restore"):
            s = self.get(c, "stock", d["id"], u)
            amount = positive(d.get("quantity", s["quantity"]))
            eid = self.event(
                c,
                u,
                a,
                s["id"],
                s["owner_id"],
                s["warehouse_id"],
                {"reason": d.get("reason", "")},
            )
            if a in ("stock.long", "stock.restore"):
                need(s["lpn"], "Для длительного хранения нужен закрытый короб / LPN")
                rows = records(
                    c,
                    "SELECT * FROM stock WHERE owner_id=? AND warehouse_id=? AND lpn=?",
                    (s["owner_id"], s["warehouse_id"], s["lpn"]),
                )
                need(
                    a != "stock.restore"
                    or all(r["state"] == "long_storage" for r in rows if dec(r["quantity"]) > 0),
                    "Короб не находится на длительном хранении",
                )
                state = "long_storage" if a == "stock.long" else "stock"
                for r in rows:
                    if dec(r["quantity"]) > 0:
                        self.relocate(
                            c,
                            u,
                            r["id"],
                            r["quantity"],
                            d.get("location_id", r["location_id"]),
                            eid,
                            "Длительное хранение",
                            state=state,
                        )
            elif a == "stock.quality":
                need(d.get("reason"), "Укажите причину смены качества")
                self.relocate(
                    c,
                    u,
                    s["id"],
                    amount,
                    d.get("location_id", s["location_id"]),
                    eid,
                    "Смена качества",
                    quality=d.get("quality", "defective"),
                    state=d.get("state", s["state"]),
                )
            else:
                loc = d.get("location_id")
                need(loc != s["location_id"], "Выберите другой адрес")
                self.relocate(c, u, s["id"], amount, loc, eid, "Перемещение")
            return {}
        if a == "inventory.create":
            loc = self.get(c, "locations", d["location_id"], u)
            self.scope(u, d["owner_id"], loc["warehouse_id"])
            ls = [
                {
                    "stock_id": s["id"],
                    "product_id": s["product_id"],
                    "expected": s["quantity"],
                    "actual": None,
                }
                for s in records(
                    c,
                    "SELECT * FROM stock WHERE owner_id=? AND location_id=?",
                    (d["owner_id"], loc["id"]),
                )
                if dec(s["quantity"]) > 0
            ]
            need(ls, "В ячейке нет учтённого товара")
            doc = self.newdoc(
                c,
                u,
                "inventory",
                {**d, "warehouse_id": loc["warehouse_id"], "lines": ls},
                "counting",
            )
            self.event(c, u, a, doc["id"], doc["owner_id"], doc["warehouse_id"])
            return {"id": doc["id"]}
        if a == "inventory.count":
            doc = self.get(c, "documents", d["id"], u)
            need(
                doc["kind"] == "inventory" and doc["status"] == "counting",
                "Пересчёт закрыт",
            )
            body = json.loads(doc["body"])
            actual = d.get("counts", {})
            for l in body["lines"]:
                need(l["stock_id"] in actual, "Пересчитайте все позиции")
                v = dec(actual[l["stock_id"]])
                need(v >= 0, "Факт не может быть отрицательным")
                l["actual"] = qty(v)
            body["counted_by"] = u["id"]
            self.save_doc(c, doc, body, "review")
            self.event(c, u, a, doc["id"], doc["owner_id"], doc["warehouse_id"])
            return {}
        if a == "inventory.approve":
            return self.approve_count(c, u, d)
        if a == "kit.assemble":
            return self.assemble(c, u, d)
        if a in ("document.create", "claim.create"):
            kind = "claim" if a == "claim.create" else d.get("kind", "service")
            need(kind in ("service", "claim", "wave", "trip"), "Неверный тип документа")
            if kind == "service":
                positive(d.get("quantity", 1))
            doc = self.newdoc(c, u, kind, d, "open")
            self.event(c, u, a, doc["id"], doc["owner_id"], doc["warehouse_id"])
            return {"id": doc["id"]}
        if a in ("document.finish", "claim.resolve"):
            doc = self.get(c, "documents", d["id"], u)
            need(
                doc["kind"] in ("service", "claim", "wave", "trip"),
                "Этот документ завершается специализированной операцией",
            )
            need(
                (a == "claim.resolve" and doc["kind"] == "claim")
                or (a == "document.finish" and doc["kind"] != "claim"),
                "Действие не соответствует типу документа",
                403,
            )
            need(doc["status"] != "completed", "Документ уже закрыт")
            body = json.loads(doc["body"])
            body["resolution"] = d.get("resolution", "Выполнено")
            self.save_doc(c, doc, body, "completed")
            eid = self.event(c, u, a, doc["id"], doc["owner_id"], doc["warehouse_id"])
            if doc["kind"] == "service":
                self.charge(
                    c,
                    eid,
                    doc["owner_id"],
                    doc["warehouse_id"],
                    "service",
                    body.get("quantity", 1),
                )
            return {}
        if a == "tariff.save":
            rate = dec(d["rate"])
            need(rate >= 0, "Ставка не может быть отрицательной")
            owner = d.get("owner_id", "")
            self.scope(u, owner)
            ident = d.get("id") or uid("tar_")
            c.execute(
                "INSERT INTO tariffs VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id)DO UPDATE SET rate=excluded.rate,name=excluded.name,active=excluded.active,version=tariffs.version+1",
                (
                    ident,
                    owner,
                    d["service"],
                    d["name"],
                    qty(rate),
                    d.get("unit", "операция"),
                    int(d.get("active", 1)),
                    1,
                ),
            )
            self.event(c, u, a, ident, owner)
            return {}
        if a == "billing.calculate":
            period = d.get("period", date.today().strftime("%Y-%m"))
            need(len(period) == 7, "Укажите период ГГГГ-ММ")
            need(
                not one(
                    c,
                    "SELECT id FROM charges WHERE period=? AND status='closed'",
                    (period,),
                ),
                "Период закрыт; используйте корректировку",
            )
            return {
                "total": qty(
                    sum(
                        (
                            dec(r["amount"])
                            for r in records(c, "SELECT * FROM charges WHERE period=?", (period,))
                            if self.visible(u, r)
                        ),
                        Decimal(0),
                    )
                )
            }
        if a == "billing.close":
            period = d["period"]
            rows = [
                r
                for r in records(
                    c,
                    "SELECT * FROM charges WHERE period=? AND status='open'",
                    (period,),
                )
                if self.visible(u, r)
            ]
            need(rows, "Нет открытых начислений")
            for r in rows:
                c.execute("UPDATE charges SET status='closed'WHERE id=?", (r["id"],))
            self.event(c, u, a, period, details={"count": len(rows)})
            return {}
        if a == "billing.adjust":
            self.scope(u, d.get("owner_id"), d.get("warehouse_id"))
            need(d.get("reason"), "Укажите основание корректировки")
            amount = dec(d["amount"])
            eid = self.event(
                c,
                u,
                a,
                d.get("period", ""),
                d["owner_id"],
                d["warehouse_id"],
                {"reason": d["reason"]},
            )
            c.execute(
                "INSERT INTO charges VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    uid("chg_"),
                    eid,
                    d["owner_id"],
                    d["warehouse_id"],
                    "adjustment",
                    "1",
                    qty(amount),
                    qty(amount),
                    date.today().strftime("%Y-%m"),
                    "open",
                ),
            )
            return {}
        if a == "user.save":
            return self.save_user(c, u, d)
        if a == "settings.save":
            need(
                not u["owners"] and not u["warehouses"],
                "Общесистемные настройки требуют полной области доступа",
                403,
                "FORBIDDEN_CONTEXT",
            )
            key = d.get("key", "workflow")
            need(
                key in ("workflow", "company", "packing", "retention"),
                "Неизвестный профиль",
            )
            need(isinstance(d.get("value"), dict), "Профиль должен быть объектом")
            c.execute(
                "INSERT INTO settings VALUES(?,?) ON CONFLICT(key)DO UPDATE SET value=excluded.value",
                (key, dumps(d["value"])),
            )
            self.event(c, u, a, key)
            return {}
        if a == "connector.save":
            owner = d.get("owner_id", "")
            self.scope(u, owner)
            ident = d.get("id") or uid("con_")
            if d.get("id"):
                self.get(c, "connectors", ident, u)
            body = {"notes": d.get("notes", ""), "endpoint": d.get("endpoint", "")}
            c.execute(
                "INSERT INTO connectors VALUES(?,?,?,?,?,?,?) ON CONFLICT(id)DO UPDATE SET name=excluded.name,environment=excluded.environment,body=excluded.body,status=excluded.status",
                (
                    ident,
                    d["name"],
                    d.get("kind", "API"),
                    owner,
                    d.get("environment", "test"),
                    "not_configured",
                    dumps(body),
                ),
            )
            self.event(c, u, a, ident, owner)
            return {}
        if a in ("outbox.lock", "outbox.unlock"):
            r = one(c, "SELECT * FROM outbox WHERE id=?", (d["id"],))
            need(r, "Документ не найден", 404)
            origin = one(c, "SELECT warehouse_id FROM events WHERE id=?", (r["event_id"],))
            self.scope(u, r["owner_id"], origin["warehouse_id"])
            locks = set(json.loads(r["locked_by"]))
            consumer = d.get("consumer", "local_erp")
            if a.endswith(".lock"):
                locks.add(consumer)
            else:
                need(d.get("reason"), "Нужно основание разблокировки")
                locks.discard(consumer)
            c.execute(
                "UPDATE outbox SET locked_by=? WHERE id=?",
                (dumps(sorted(locks)), r["id"]),
            )
            self.event(c, u, a, r["id"], r["owner_id"])
            return {}
        if a in ("owner.create", "warehouse.create"):
            need(
                not u["owners"] and not u["warehouses"],
                "Создание организаций и складов требует полной области доступа",
                403,
                "FORBIDDEN_CONTEXT",
            )
            need(d.get("name") and d.get("code"), "Укажите название и код")
            ident = uid("owner_" if a == "owner.create" else "wh_")
            if a == "owner.create":
                c.execute("INSERT INTO owners VALUES(?,?,?)", (ident, d["name"], d["code"]))
            else:
                c.execute(
                    "INSERT INTO warehouses VALUES(?,?,?,?)",
                    (ident, d["name"], d["code"], d.get("address", "")),
                )
            self.event(c, u, a, ident)
            return {"id": ident}
        raise AppError("Команда ещё не реализована", 501)
