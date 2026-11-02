"""documents application operations. Transactions are owned by Service.act."""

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


class DocumentServices:
    def get(self, c, table, ident, u):
        need(
            table
            in (
                "products",
                "locations",
                "stock",
                "documents",
                "tasks",
                "parcels",
                "users",
                "connectors",
                "tariffs",
            ),
            "Неизвестный объект",
        )
        r = one(c, f"SELECT * FROM {table} WHERE id=?", (ident,))
        need(r, "Объект не найден", 404, "NOT_FOUND")
        self.scope(u, r.get("owner_id"), r.get("warehouse_id"))
        from app.modules.workforce.staff import guard_location, task_allowed

        if table == "stock":
            guard_location(c, u, r["location_id"])
        if table == "tasks":
            need(
                task_allowed(self, u, r),
                "Задание выходит за рабочие зоны сотрудника",
                403,
                "WORK_ZONE_FORBIDDEN",
            )
        if u.get("_work_warehouse") and r.get("warehouse_id"):
            need(
                r["warehouse_id"] == u["_work_warehouse"],
                "Операция относится к другому складу рабочего места или смены",
                403,
                "WORK_SHIFT_WAREHOUSE",
            )
        return r

    def event(self, c, u, action, oid, owner="", warehouse="", details=None):
        eid = uid("evt_")
        c.execute(
            "INSERT INTO events VALUES(?,?,?,?,?,?,?,?)",
            (eid, action, oid, u["id"], owner, warehouse, dumps(details or {}), now()),
        )
        from app.modules.workforce.labor import remember

        remember(eid)
        return eid

    def number(self, c, prefix):
        if self.db.kind == "postgresql":
            value = one(c, "SELECT nextval('warehouse_document_number')AS value")["value"]
        else:
            value = one(
                c,
                "INSERT INTO counters(name,value)VALUES('document_number',1)ON CONFLICT(name)DO UPDATE SET value=counters.value+1 RETURNING value",
            )["value"]
        return prefix + "-" + date.today().strftime("%y%m%d") + "-" + str(value).zfill(12)

    def charge(self, c, eid, owner, wh, service, quantity=1):
        from app.modules.billing.billing import posting_period

        t = one(
            c,
            "SELECT * FROM tariffs WHERE service=? AND active=1 AND owner_id IN (?,?) ORDER BY owner_id DESC LIMIT 1",
            (service, owner, ""),
        )
        if not t:
            return
        q = dec(quantity)
        from app.modules.billing.contracts import rate

        applied_rate, proof = rate(c, t, wh, q)
        amount = (q * dec(applied_rate)).quantize(Decimal(".01"))
        charge_id = uid("chg_")
        inserted = c.execute(
            "INSERT OR IGNORE INTO charges VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                charge_id,
                eid,
                owner,
                wh,
                service,
                qty(q),
                applied_rate,
                str(amount),
                posting_period(c, owner, wh),
                "open",
            ),
        )
        if proof and inserted.rowcount:
            event = one(c, "SELECT user_id FROM events WHERE id=?", (eid,))
            self.event(
                c,
                {"id": event["user_id"]},
                "billing.pricing",
                charge_id,
                owner,
                wh,
                {
                    "pricing": {
                        service: {
                            **proof,
                            "quantity": qty(q),
                            "rate": applied_rate,
                            "amount": str(amount),
                        }
                    },
                    "source_event_id": eid,
                },
            )

    def emit(self, c, eid, owner, kind, body):
        event = one(c, "SELECT warehouse_id,created FROM events WHERE id=?", (eid,))
        payload = {
            **body,
            "schema_version": 1,
            "event_id": eid,
            "owner_id": owner,
            "warehouse_id": event["warehouse_id"],
            "occurred_at": event["created"],
        }
        c.execute(
            "INSERT INTO outbox(id,event_id,owner_id,kind,body,created)VALUES(?,?,?,?,?,?)",
            (uid("out_"), eid, owner, kind, dumps(payload), now()),
        )

    def newdoc(self, c, u, kind, d, status="draft"):
        owner = d.get("owner_id")
        wh = d.get("warehouse_id")
        self.scope(u, owner, wh)
        need(
            owner and one(c, "SELECT id FROM owners WHERE id=?", (owner,)),
            "Выберите владельца",
        )
        need(
            wh and one(c, "SELECT id FROM warehouses WHERE id=?", (wh,)),
            "Выберите склад",
        )
        ident = uid("doc_")
        prefix = {
            "receipt": "ПР",
            "order": "ЗК",
            "return": "ВЗ",
            "inventory": "ИН",
            "claim": "ПТ",
            "wave": "ВЛ",
            "trip": "РС",
            "service": "ДУ",
            "transfer": "ПМ",
            "cluster": "КЛ",
            "disposition": "РВ",
        }.get(kind, "ДК")
        num = self.number(c, prefix)
        body = {
            k: v
            for k, v in d.items()
            if k not in ("action", "command_id", "owner_id", "warehouse_id")
        }
        from app.modules.catalog.operating_profiles import bind_document

        body = bind_document(self, c, u, kind, owner, wh, body)
        c.execute(
            "INSERT INTO documents VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                num,
                kind,
                owner,
                wh,
                status,
                dumps(body),
                u["id"],
                now(),
                now(),
                1,
            ),
        )
        doc = self.get(c, "documents", ident, u)
        if kind == "receipt":
            from app.modules.inbound.receiving import sync

            sync(c, doc, body)
        return doc

    def save_doc(self, c, doc, body, status=None):
        c.execute(
            "UPDATE documents SET body=?,status=?,updated=?,version=version+1 WHERE id=?",
            (dumps(body), status or doc["status"], now(), doc["id"]),
        )
        if doc["kind"] == "receipt":
            from app.modules.inbound.receiving import sync

            sync(c, {**doc, "status": status or doc["status"]}, body)
