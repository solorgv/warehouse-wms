"""stock application operations. Transactions are owned by Service.act."""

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


class StockServices:
    def free(self, c, sid, except_order=None, except_disposition=None):
        r = one(c, "SELECT quantity FROM stock WHERE id=?", (sid,))
        q = dec(r["quantity"]) if r else Decimal(0)
        for rr in records(c, "SELECT * FROM reservations WHERE stock_id=?", (sid,)):
            if rr["order_id"] != except_order:
                q -= dec(rr["quantity"])
        from app.modules.returns.disposition import held, material_held

        return q - held(c, sid) - material_held(c, sid, except_disposition)

    def alloc(self, c, u, pid, wh, quantity, owner, *, allow_partial=False):
        p = self.product(c, u, pid)
        self.scope(u, owner, wh)
        need(p["owner_id"] == owner, "Неверный владелец товара")
        if p["type"] == "service":
            return []
        rows = records(
            c,
            "SELECT * FROM stock WHERE product_id=? AND warehouse_id=? AND owner_id=? AND state='stock' AND quality='useful' ORDER BY CASE WHEN expiry='' THEN '9999-12-31' ELSE expiry END,lot,id",
            (pid, wh, owner),
        )
        left = dec(quantity)
        result = []
        cutoff = (date.today() + timedelta(days=p["min_days"])).isoformat()
        for s in rows:
            if s["expiry"] and s["expiry"] < cutoff:
                continue
            loc = self.get(c, "locations", s["location_id"], u)
            if one(
                c,
                "SELECT inventory_id FROM inventory_locks WHERE owner_id=? AND location_id=?",
                (owner, s["location_id"]),
            ):
                continue
            if loc["blocked"] or loc["kind"] in ("virtual", "cart_slot"):
                continue
            f = max(Decimal(0), self.free(c, s["id"]))
            take = min(left, f)
            if take > 0:
                result.append((s, take))
                left -= take
            if left <= 0:
                break
        need(
            allow_partial or left <= 0,
            f"Недостаточно доступного товара «{p['name']}»: не хватает {qty(left)}",
            409,
            "INSUFFICIENT_STOCK",
        )
        return result

    def validate_location(
        self, c, u, p, locid, wh, quantity, exclude_stock=None, capacity_order=None
    ):
        from app.modules.workforce.staff import guard_location

        guard_location(c, u, locid)
        loc = self.get(c, "locations", locid, u)
        need(loc["warehouse_id"] == wh, "Адрес находится на другом складе")
        need(not loc["blocked"], "Ячейка заблокирована")
        self.ensure_owner_location(c, p["owner_id"], locid)
        if loc["kind"] != "virtual":
            need(loc["temperature"] == p["temperature"], "Не совпадают условия хранения")
            from app.modules.inbound.unknown import occupancy

            weight, volume = occupancy(c, locid)
            from app.modules.storage.capacity import held, incoming

            held_weight, held_volume = held(c, locid, capacity_order)
            weight += held_weight
            volume += held_volume
            if loc["kind"] in ("storage", "long"):
                workflow = one(c, "SELECT value FROM settings WHERE key='workflow'")
                if not workflow or not json.loads(workflow["value"]).get("allow_mixed_owners"):
                    for planned in incoming(c, locid, capacity_order):
                        other = one(
                            c, "SELECT owner_id FROM products WHERE id=?", (planned["product_id"],)
                        )
                        need(
                            other["owner_id"] == p["owner_id"],
                            "Ячейка уже запланирована для другого клиента",
                            409,
                        )
            for s in records(
                c,
                "SELECT s.*,p.weight_g,p.length_mm,p.width_mm,p.height_mm FROM stock s JOIN products p ON p.id=s.product_id WHERE s.location_id=?",
                (locid,),
            ):
                if s["id"] == exclude_stock:
                    continue
                weight += dec(s["quantity"]) * dec(s["weight_g"]) / 1000
                volume += (
                    dec(s["quantity"])
                    * s["length_mm"]
                    * s["width_mm"]
                    * s["height_mm"]
                    / Decimal(10**9)
                )
            weight += dec(quantity) * dec(p["weight_g"]) / 1000
            volume += (
                dec(quantity) * p["length_mm"] * p["width_mm"] * p["height_mm"] / Decimal(10**9)
            )
            need(
                dec(loc["max_weight"]) <= 0 or weight <= dec(loc["max_weight"]),
                "Превышена грузоподъёмность ячейки",
                409,
                "LOCATION_CAPACITY_EXCEEDED",
            )
            need(
                dec(loc["max_volume"]) <= 0 or volume <= dec(loc["max_volume"]),
                "Превышена вместимость ячейки",
                409,
                "LOCATION_CAPACITY_EXCEEDED",
            )
        return loc

    def ensure_owner_location(self, c, owner, locid, exclude_unknown=None):
        loc = one(c, "SELECT kind FROM locations WHERE id=?", (locid,))
        if loc and loc["kind"] not in ("storage", "long"):
            return
        setting = one(c, "SELECT value FROM settings WHERE key='workflow'")
        profile = json.loads(setting["value"]) if setting else {}
        if profile.get("allow_mixed_owners") is True:
            return
        rows = records(c, "SELECT owner_id,quantity FROM stock WHERE location_id=?", (locid,))
        need(
            all(r["owner_id"] == owner or dec(r["quantity"]) <= 0 for r in rows),
            "Ячейка занята другим владельцем",
            409,
            "OWNER_LOCATION_CONFLICT",
        )
        rows = records(
            c,
            "SELECT owner_id FROM incoming_parcels WHERE location_id=? AND status IN('stored','picked')",
            (locid,),
        )
        need(
            all(r["owner_id"] == owner for r in rows),
            "В ячейке находятся посылки другого владельца",
            409,
            "OWNER_LOCATION_CONFLICT",
        )
        rows = records(
            c,
            "SELECT id,owner_id FROM unknown_items WHERE location_id=? AND status IN('awaiting_identification','identified')",
            (locid,),
        )
        need(
            all(r["id"] == exclude_unknown or r["owner_id"] == owner for r in rows),
            "В ячейке находится неопознанный товар другого владельца",
            409,
            "OWNER_LOCATION_CONFLICT",
        )

    def stock_add(self, c, u, p, wh, locid, amount, eid, reason, **attrs):
        from app.modules.picking.cluster import pocket_write

        pocket_write(c, locid, attrs.pop("cluster_permit", None), p)
        from app.modules.inventory.inventory import unlocked

        unlocked(c, p["owner_id"], locid, attrs.pop("inventory_id", None))
        amount = positive(amount)
        need(
            p["unit"] != "шт" or amount == amount.to_integral(),
            "Штучный товар нельзя учитывать дробным количеством",
        )
        self.validate_location(
            c, u, p, locid, wh, amount, capacity_order=attrs.pop("capacity_order", None)
        )
        a = {k: str(attrs.get(k, "")) for k in ("lot", "expiry", "serial", "mark_raw", "lpn")}
        a["quality"] = attrs.get("quality", "useful")
        a["state"] = attrs.get("state", "stock")
        need(a["quality"] in ("useful", "defective"), "Неизвестное качество")
        need(
            a["state"] in ("stock", "quarantine", "long_storage", "transit"),
            "Неизвестная доступность",
        )
        if p["tracking"] in ("serial", "marked"):
            need(
                a["serial"] and amount == 1,
                "Для экземплярного товара нужны уникальная серия и количество 1",
            )
            existing = sum(
                (
                    dec(r["quantity"])
                    for r in records(
                        c,
                        "SELECT quantity FROM stock WHERE owner_id=? AND serial=?",
                        (p["owner_id"], a["serial"]),
                    )
                ),
                Decimal(0),
            )
            need(
                existing == 0,
                "Серийный номер уже находится на складе",
                409,
                "SERIAL_ALREADY_USED",
            )
            if p["tracking"] == "marked":
                need(a["mark_raw"], "Нужен полный код маркировки")
        if p["tracking"] == "lot":
            need(a["lot"], "Для партионного товара обязательна партия")
        if p["expiry_required"]:
            need(a["expiry"], "Обязателен срок годности")
        if a["expiry"]:
            try:
                date.fromisoformat(a["expiry"])
            except ValueError:
                raise AppError("Дата годности должна быть в формате ГГГГ-ММ-ДД")
        key = (
            p["owner_id"],
            wh,
            p["id"],
            locid,
            a["lot"],
            a["expiry"],
            a["serial"],
            a["quality"],
            a["state"],
            a["lpn"],
        )
        row = one(
            c,
            "SELECT * FROM stock WHERE owner_id=? AND warehouse_id=? AND product_id=? AND location_id=? AND lot=? AND expiry=? AND serial=? AND quality=? AND state=? AND lpn=?",
            key,
        )
        if row:
            sid = row["id"]
            c.execute(
                "UPDATE stock SET quantity=?,version=version+1 WHERE id=?",
                (qty(dec(row["quantity"]) + amount), sid),
            )
        else:
            sid = uid("stk_")
            c.execute(
                "INSERT INTO stock(id,owner_id,warehouse_id,product_id,location_id,lot,expiry,serial,mark_raw,quality,state,lpn,quantity)VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    sid,
                    p["owner_id"],
                    wh,
                    p["id"],
                    locid,
                    a["lot"],
                    a["expiry"],
                    a["serial"],
                    a["mark_raw"],
                    a["quality"],
                    a["state"],
                    a["lpn"],
                    qty(amount),
                ),
            )
        c.execute(
            "INSERT INTO movements VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                uid("mov_"),
                eid,
                p["id"],
                p["owner_id"],
                wh,
                "",
                sid,
                qty(amount),
                reason,
                now(),
            ),
        )
        return sid

    def stock_remove(
        self,
        c,
        u,
        sid,
        amount,
        eid,
        reason,
        order=None,
        qc_receipt=None,
        inventory_id=None,
        disposition_id=None,
    ):
        s = self.get(c, "stock", sid, u)
        amount = positive(amount)
        need(
            self.free(c, sid, order, disposition_id) >= amount,
            "Количество зарезервировано или отсутствует",
            409,
            "INSUFFICIENT_STOCK",
        )
        need(dec(s["quantity"]) >= amount, "Отрицательный остаток запрещён")
        from app.modules.inventory.inventory import unlocked, permit_id

        unlocked(c, s["owner_id"], s["location_id"], inventory_id)
        if not permit_id(inventory_id):
            pending_missing = sum(
                (
                    dec(r["remaining"])
                    for r in records(
                        c,
                        "SELECT remaining FROM inventory_missing WHERE stock_id=?",
                        (sid,),
                    )
                ),
                dec(0),
            )
            need(
                dec(s["quantity"]) - pending_missing >= amount,
                "Ненайденное имущество возвращается через согласованную инвентаризацию",
                409,
                "INVENTORY_MISSING_RECONCILIATION",
            )
        from app.modules.inbound.receiving import pending_qc

        pending = pending_qc(c, stock=sid)
        if pending:
            need(
                qc_receipt
                and self.permitted(u, "quality.write")
                and any(row["document_id"] == qc_receipt for row in pending),
                "Товар ожидает контроля поставки: используйте решение по строке контроля",
                409,
                "QC_HOLD",
            )
        c.execute(
            "UPDATE stock SET quantity=?,version=version+1 WHERE id=?",
            (qty(dec(s["quantity"]) - amount), sid),
        )
        c.execute(
            "INSERT INTO movements VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                uid("mov_"),
                eid,
                s["product_id"],
                s["owner_id"],
                s["warehouse_id"],
                sid,
                "",
                qty(amount),
                reason,
                now(),
            ),
        )
        return s

    def relocate(
        self,
        c,
        u,
        sid,
        amount,
        loc,
        eid,
        reason,
        order=None,
        qc_receipt=None,
        **changes,
    ):
        inventory_id = changes.pop("inventory_id", None)
        s = self.stock_remove(
            c,
            u,
            sid,
            amount,
            eid,
            reason,
            order,
            qc_receipt=qc_receipt,
            inventory_id=inventory_id,
        )
        p = self.product(c, u, s["product_id"])
        attrs = {
            k: s[k] for k in ("lot", "expiry", "serial", "mark_raw", "quality", "state", "lpn")
        }
        attrs.update(changes)
        return self.stock_add(
            c,
            u,
            p,
            s["warehouse_id"],
            loc,
            amount,
            eid,
            reason,
            inventory_id=inventory_id,
            capacity_order=order,
            **attrs,
        )

    def default_location(self, c, wh, kind):
        r = one(
            c,
            "SELECT id FROM locations WHERE warehouse_id=? AND kind=? AND blocked=0 ORDER BY code LIMIT 1",
            (wh, kind),
        )
        need(r, f"Нет доступного адреса типа «{kind}»")
        return r["id"]
