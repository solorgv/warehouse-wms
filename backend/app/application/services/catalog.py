"""catalog application operations. Transactions are owned by Service.act."""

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


class CatalogServices:
    def product(self, c, u, pid):
        return self.get(c, "products", pid, u)

    def lines(self, c, u, d):
        ls = d.get("lines", [])
        need(
            isinstance(ls, list) and 0 < len(ls) <= 10000,
            "Добавьте от 1 до 10 000 позиций",
        )
        for l in ls:
            p = self.product(c, u, l.get("product_id"))
            need(p["owner_id"] == d["owner_id"], "Товар принадлежит другому владельцу")
            q = positive(l.get("quantity", 0))
            need(p["active"], "Товар архивирован")
            need(
                p["unit"] != "шт" or q == q.to_integral(),
                "Штучный товар нельзя учитывать дробным количеством",
            )
            l["quantity"] = qty(q)
        return ls

    def barcode_match(self, p, s, barcode):
        if s.get("serial") and barcode in (s["serial"], s.get("mark_raw")):
            return Decimal(1)
        if p["tracking"] in ("serial", "marked"):
            return Decimal(0)
        if barcode == p["sku"]:
            return Decimal(1)
        return next(
            (dec(b["factor"]) for b in json.loads(p["barcodes"]) if b["code"] == barcode),
            Decimal(0),
        )

    def packing_matches(self, c, u, allocs, scans):
        need(
            isinstance(scans, list) and len(scans) <= 10000,
            "Допустимо до 10 000 сканов",
        )
        matched = {s["id"]: Decimal(0) for s in allocs}
        for raw in scans:
            need(isinstance(raw, (str, dict)), "Неверный формат скана")
            code = raw.get("barcode", "") if isinstance(raw, dict) else raw
            mult = positive(raw.get("quantity", 1)) if isinstance(raw, dict) else Decimal(1)
            match = next(
                (
                    s
                    for s in allocs
                    if self.barcode_match(self.product(c, u, s["product_id"]), s, code) > 0
                    and matched[s["id"]] < dec(s["reserved_qty"])
                ),
                None,
            )
            need(match, "Лишний или чужой товар при контроле", 409, "WRONG_BARCODE")
            p = self.product(c, u, match["product_id"])
            need(
                p["unit"] != "шт" or mult == 1,
                "Штучный товар на упаковке сканируется по каждой единице или упаковочному коду",
            )
            matched[match["id"]] += self.barcode_match(p, match, code) * mult
            need(
                matched[match["id"]] <= dec(match["reserved_qty"]),
                "Скан превышает количество заказа",
                409,
                "SCAN_EXCESS",
            )
        return matched
