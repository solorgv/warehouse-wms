"""queries application operations. Transactions are owned by Service.act."""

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


class QueryServices:
    def state(self, u):
        with self.db.connect() as c:
            from app.modules.workforce.staff import (
                fresh,
                describe,
                task_allowed,
                location_allowed,
            )

            u = fresh(self, c, u)
            result = {
                "user": clean_user(u),
                "permissions": u["permissions"],
                "roles": ROLE_NAMES,
                "demo": bool(one(c, "SELECT key FROM settings WHERE key='demo'")),
                "owners": [
                    r
                    for r in records(c, "SELECT * FROM owners")
                    if not u["owners"] or r["id"] in u["owners"]
                ],
                "warehouses": [
                    r
                    for r in records(c, "SELECT * FROM warehouses")
                    if not u["warehouses"] or r["id"] in u["warehouses"]
                ],
            }
            perms = {
                "products": "products.read",
                "stock": "stock.read",
                "locations": "location.read",
                "tasks": "task.read",
                "charges": "billing.read",
                "tariffs": "billing.read",
                "connectors": "integration.read",
                "outbox": "integration.read",
                "events": "audit.read",
                "movements": "stock.read",
                "files": "files.read",
            }
            for table, perm in perms.items():
                result[table] = (
                    [
                        r
                        for r in records(
                            c,
                            f"SELECT * FROM {table}"
                            + (
                                " ORDER BY created DESC LIMIT 1000"
                                if table in ("events", "movements", "outbox")
                                else ""
                            ),
                        )
                        if self.visible(u, r)
                    ]
                    if self.permitted(u, perm)
                    else []
                )
            result["work"] = describe(c, u)
            from app.modules.identity.access import can_execute

            overseer = (
                self.permitted(u, "task.assign")
                or self.permitted(u, "tsd.supervise")
                or self.permitted(u, "audit.read")
            )
            result["tasks"] = [
                task
                for task in result["tasks"]
                if task_allowed(self, u, task)
                and (
                    overseer
                    or task["assignee"] in (None, "", u["id"])
                    and can_execute(self, u, task)
                )
            ]
            result["stock"] = [
                row
                for row in result["stock"]
                if not u["work_profile"]["zones"]
                or any(
                    loc["id"] == row["location_id"] and location_allowed(u, loc)
                    for loc in result["locations"]
                )
            ]
            result["locations"] = [row for row in result["locations"] if location_allowed(u, row)]
            from app.modules.picking.cluster import decorate_locations

            decorate_locations(self, c, u, result["locations"])
            if result["outbox"]:
                result["outbox"] = [
                    r
                    for r in result["outbox"]
                    if self.visible(
                        u,
                        one(
                            c,
                            "SELECT owner_id,warehouse_id FROM events WHERE id=?",
                            (r["event_id"],),
                        ),
                    )
                ]
            docs = [
                r
                for r in records(c, "SELECT * FROM documents ORDER BY created DESC LIMIT 3000")
                if self.visible(u, r) and self.permitted(u, DOC_READ.get(r["kind"], "task.read"))
            ]
            for doc in docs:
                body = json.loads(doc["body"])
                if doc["kind"] == "inventory" and not self.permitted(u, "inventory.approve"):
                    for l in body.get("lines", []):
                        l.pop("expected", None)
                if not self.permitted(u, "customer.read"):
                    for k in ("customer", "phone", "email", "address"):
                        body.pop(k, None)
                doc["body"] = body
            result["files"] = [
                {k: v for k, v in f.items() if k != "path"}
                for f in result["files"]
                if any(d["id"] == f["document_id"] for d in docs)
            ]
            result["documents"] = docs
            visible_ids = {d["id"] for d in docs}
            result["incoming_parcels"] = [
                r
                for r in records(c, "SELECT * FROM incoming_parcels")
                if r["order_id"] in visible_ids and self.visible(u, r)
            ]
            result["attachments"] = (
                [
                    r
                    for r in records(
                        c,
                        "SELECT id,document_id,name,mime,length(data) AS size,created FROM attachments",
                    )
                    if r["document_id"] in visible_ids
                ]
                if self.permitted(u, "files.read")
                else []
            )
            visible_orders = {d["id"] for d in docs if d["kind"] == "order"}
            result["parcels"] = [
                r for r in records(c, "SELECT * FROM parcels") if r["order_id"] in visible_orders
            ]
            for s in result["stock"]:
                p = one(c, "SELECT min_days FROM products WHERE id=?", (s["product_id"],))
                loc = one(
                    c,
                    "SELECT blocked,kind FROM locations WHERE id=?",
                    (s["location_id"],),
                )
                cutoff = (date.today() + timedelta(days=p["min_days"])).isoformat()
                s["available"] = (
                    qty(max(Decimal(0), self.free(c, s["id"])))
                    if not one(
                        c,
                        "SELECT inventory_id FROM inventory_locks WHERE owner_id=? AND location_id=?",
                        (s["owner_id"], s["location_id"]),
                    )
                    and s["state"] == "stock"
                    and s["quality"] == "useful"
                    and not loc["blocked"]
                    and loc["kind"] != "virtual"
                    and (not s["expiry"] or s["expiry"] >= cutoff)
                    else "0"
                )
            for table, fields in {
                "products": ["barcodes", "attributes", "bom"],
                "tasks": ["body"],
                "parcels": ["body"],
                "connectors": ["body"],
                "outbox": ["body", "locked_by"],
                "events": ["details"],
            }.items():
                for r in result.get(table, []):
                    for field in fields:
                        if isinstance(r.get(field), str):
                            r[field] = json.loads(r[field])
            if not self.permitted(u, "customer.read"):
                from app.modules.integration.exchange import redact_customer

                for row in result["outbox"]:
                    row["body"] = redact_customer(row["body"])
            result["users"] = []
            result["assignees"] = []
            if self.permitted(u, "task.assign"):
                for row in records(c, "SELECT * FROM users WHERE active=1 ORDER BY name,id"):
                    v = self.parse_user(row)
                    overlap = all(
                        not u[key] or not v[key] or set(u[key]) & set(v[key])
                        for key in ("owners", "warehouses")
                    )
                    if overlap and self.permitted(v, "task.execute"):
                        result["assignees"].append(clean_user(v))
            if self.permitted(u, "user.read"):
                for user in records(c, "SELECT * FROM users"):
                    v = self.parse_user(user)
                    from app.modules.identity.access import target_visible

                    if target_visible(u, v):
                        result["users"].append(clean_user(v))
            result["settings"] = (
                {
                    r["key"]: json.loads(r["value"])
                    for r in records(c, "SELECT * FROM settings")
                    if r["key"] not in ("demo",)
                }
                if self.permitted(u, "settings.read")
                else {}
            )
            result["reservations"] = (
                [
                    r
                    for r in records(c, "SELECT * FROM reservations")
                    if r["order_id"] in visible_ids
                ]
                if self.permitted(u, "stock.read")
                else []
            )
            result["order_changes"] = (
                [
                    {**r, "proposed_lines": json.loads(r["proposed_lines"])}
                    for r in records(
                        c,
                        "SELECT * FROM order_changes ORDER BY created DESC LIMIT 1000",
                    )
                    if r["order_id"] in visible_orders
                ]
                if self.permitted(u, "order.read")
                else []
            )
            from app.modules.inventory.unit_inventory import (
                register_payload_disclosures,
            )

            register_payload_disclosures(self, c, u, result)
            result["device"] = {
                "protocol": "USB / Bluetooth HID",
                "online": True,
                "server_time": now(),
            }
            return result
