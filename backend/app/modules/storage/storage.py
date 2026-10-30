"""Bounded storage navigation using actual reservations and parcel locations."""

import json
from app.infrastructure.persistence.sqlite import records, one, dec, qty
from app.shared.errors import need
from app.modules.identity.roles import CLIENT_ROLES


def scope_sql(field, allowed, args):
    if not allowed:
        return ""
    args.extend(allowed)
    return " AND " + field + " IN(" + ",".join("?" for _ in allowed) + ")"


def browse(s, u, query):
    with s.db.connect() as c:
        from app.modules.workforce.staff import fresh, guard_location

        u = fresh(s, c, u)
        if query.get("cell_id"):
            guard_location(c, u, query["cell_id"])
        return _browse(s, u, query)


def _browse(s, u, query):
    need(s.permitted(u, "location.read"), "Нет доступа к адресному хранению", 403)
    warehouse = query.get("warehouse_id")
    owner = query.get("owner_id")
    zone = query.get("zone")
    after = query.get("after", "")
    cell = query.get("cell_id")
    s.scope(u, owner, warehouse)
    args = []
    where = "1=1"
    if warehouse:
        where += " AND l.warehouse_id=?"
        args.append(warehouse)
    where += scope_sql("l.warehouse_id", u["warehouses"], args)
    zones = u.get("work_profile", {}).get("zones", [])
    if zones:
        where += " AND(" + " OR ".join("(l.warehouse_id=? AND l.zone=?)" for _ in zones) + ")"
        for item in zones:
            args.extend((item["warehouse_id"], item["zone"]))
    owners = [owner] if owner else u["owners"]
    stock_allowed = s.permitted(u, "stock.read")
    orders_allowed = s.permitted(u, "order.read")
    if owners:
        placeholders = ",".join("?" for _ in owners)
        where += f" AND(EXISTS(SELECT 1 FROM stock s WHERE s.location_id=l.id AND s.quantity<>'0'AND s.owner_id IN({placeholders}))OR EXISTS(SELECT 1 FROM incoming_parcels p WHERE p.location_id=l.id AND p.status IN('stored','picked','released')AND p.owner_id IN({placeholders}))OR EXISTS(SELECT 1 FROM unknown_items x WHERE x.location_id=l.id AND x.status IN('awaiting_identification','identified')AND x.owner_id IN({placeholders}))OR EXISTS(SELECT 1 FROM handling_units h JOIN handling_unit_members m ON m.unit_id=h.id JOIN parcels p ON p.id=m.parcel_id JOIN documents d ON d.id=p.order_id WHERE h.location_id=l.id AND h.status IN('available','in_use')AND m.active=1 AND p.status IN('printed','verified')AND d.owner_id IN({placeholders})))"
        args.extend(owners * 4)
    with s.db.connect() as c:
        zones = records(
            c,
            "SELECT l.warehouse_id,l.zone,l.kind,count(*)AS cells FROM locations l WHERE "
            + where
            + " GROUP BY l.warehouse_id,l.zone,l.kind ORDER BY l.warehouse_id,l.zone,l.kind LIMIT 500",
            tuple(args),
        )
        conditions = where
        cell_args = list(args)
        if zone is not None:
            conditions += " AND l.zone=?"
            cell_args.append(zone)
        if cell:
            conditions += " AND l.id=?"
            cell_args.append(cell)
        if after:
            need(len(after) <= 500 and "|" in after, "Неверный курсор адресов")
            code, ident = after.split("|", 1)
            conditions += " AND(l.code>? OR(l.code=? AND l.id>?))"
            cell_args.extend((code, code, ident))
        cells = records(
            c,
            "SELECT l.* FROM locations l WHERE " + conditions + " ORDER BY l.code,l.id LIMIT 101",
            tuple(cell_args),
        )
        more = len(cells) > 100
        cells = cells[:100]
        ids = [row["id"] for row in cells]
        if not ids:
            return {
                "zones": zones,
                "cells": [],
                "stock": [],
                "orders": [],
                "unknown": [],
                "next": None,
                "truncated": False,
                "can_view_stock": stock_allowed,
            }
        bind = ",".join("?" for _ in ids)
        data_args = list(ids)
        own_clause = scope_sql("s.owner_id", owners, data_args)
        if query.get("search"):
            term = "%" + str(query["search"])[:200] + "%"
            own_clause += " AND(lower(p.sku) LIKE lower(?) OR lower(p.name) LIKE lower(?) OR lower(s.serial) LIKE lower(?) OR lower(s.lot) LIKE lower(?))"
            data_args.extend([term] * 4)
        stocks = (
            records(
                c,
                "SELECT s.*,p.sku,p.name AS product_name,p.unit FROM stock s JOIN products p ON p.id=s.product_id WHERE s.location_id IN("
                + bind
                + ")AND s.quantity<>'0'"
                + own_clause
                + " ORDER BY s.location_id,s.product_id,s.id LIMIT 501",
                tuple(data_args),
            )
            if stock_allowed
            else []
        )
        order_args = list(data_args)
        reservations = (
            records(
                c,
                "SELECT d.id AS order_id,d.number,d.status,d.version,d.owner_id,r.quantity,r.stage,s.product_id,s.location_id,s.lot,s.serial,s.mark_raw,p.sku,p.name AS product_name,p.unit FROM reservations r JOIN stock s ON s.id=r.stock_id JOIN products p ON p.id=s.product_id JOIN documents d ON d.id=r.order_id WHERE s.location_id IN("
                + bind
                + ")AND d.kind='order'AND d.status NOT IN('shipped','canceled','returned','return_requested')"
                + own_clause
                + " ORDER BY d.created DESC,d.id LIMIT 501",
                tuple(order_args),
            )
            if orders_allowed and stock_allowed
            else []
        )
        parcel_args = list(ids)
        parcel_owner = scope_sql("p.owner_id", owners, parcel_args)
        if query.get("search"):
            term = "%" + str(query["search"])[:200] + "%"
            parcel_owner += " AND(lower(p.barcode) LIKE lower(?) OR lower(d.number) LIKE lower(?))"
            parcel_args.extend([term, term])
        parcels = (
            records(
                c,
                "SELECT d.id AS order_id,d.number,d.status,d.version,d.owner_id,p.location_id,p.barcode,p.status AS parcel_status FROM incoming_parcels p JOIN documents d ON d.id=p.order_id WHERE p.location_id IN("
                + bind
                + ")AND p.status IN('stored','picked')AND d.status NOT IN('shipped','canceled','returned')"
                + parcel_owner
                + " ORDER BY d.created DESC,d.id LIMIT 501",
                tuple(parcel_args),
            )
            if orders_allowed and stock_allowed
            else []
        )
        from app.modules.inbound.unknown import list_unknown

        unknown = (
            list_unknown(
                s,
                c,
                u,
                filters={"search": query.get("search", ""), "open_only": True},
                location_ids=ids,
                limit=100,
            )["items"]
            if s.permitted(u, "unknown.read")
            else []
        )
        unit_args = list(ids)
        unit_owner = scope_sql("d.owner_id", owners, unit_args)
        units = (
            records(
                c,
                "SELECT d.id AS order_id,d.number,d.status,d.version,d.owner_id,h.id AS unit_id,h.name AS unit_name,h.barcode AS unit_barcode,h.location_id,p.id AS parcel_id,p.barcode,p.body FROM handling_units h JOIN handling_unit_members m ON m.unit_id=h.id JOIN parcels p ON p.id=m.parcel_id JOIN documents d ON d.id=p.order_id WHERE h.location_id IN("
                + bind
                + ")AND h.status IN('available','in_use')AND m.active=1 AND p.status IN('printed','verified')"
                + unit_owner
                + " ORDER BY h.id,p.id LIMIT 501",
                unit_args,
            )
            if orders_allowed and stock_allowed
            else []
        )
        physical = []
        term = str(query.get("search", "")).lower()[:200]
        for row in units[:500]:
            if len(physical) > 500:
                break
            body = json.loads(row.pop("body"))
            contents = body.get("contents", []) or [
                {
                    "quantity": "1",
                    "product_snapshot": {"name": "Упакованное место", "unit": "место"},
                }
            ]
            for line in contents:
                product = line.get("product_snapshot", {})
                item = {
                    **row,
                    "product_id": line.get("product_id"),
                    "product_name": product.get("name", "Упакованное место"),
                    "sku": product.get("sku", ""),
                    "unit": product.get("unit", "ед."),
                    "quantity": line.get("quantity", "1"),
                    "lot": line.get("lot", ""),
                    "serial": line.get("serial", ""),
                    "physical_container": True,
                }
                if not term or term in " ".join(str(x) for x in item.values()).lower():
                    physical.append(item)
                if len(physical) > 500:
                    break
        groups = {}
        for row in reservations[:500] + parcels[:500] + physical[:500]:
            group = groups.setdefault(
                row["order_id"],
                {k: row[k] for k in ("order_id", "number", "status", "version", "owner_id")},
            )
            group.setdefault("items", []).append(
                {
                    k: v
                    for k, v in row.items()
                    if k not in ("order_id", "number", "status", "version", "owner_id")
                }
            )
        for address in cells:
            address["stock_positions"] = (
                sum(r["location_id"] == address["id"] for r in stocks[:500])
                if stock_allowed
                else None
            )
            address["orders"] = (
                sum(
                    any(item["location_id"] == address["id"] for item in group["items"])
                    for group in groups.values()
                )
                if stock_allowed
                else None
            )
            address["unknown_count"] = (
                sum(r["location_id"] == address["id"] for r in unknown)
                if s.permitted(u, "unknown.read")
                else None
            )
            address["container_parcels"] = (
                sum(r["location_id"] == address["id"] for r in units[:500])
                if stock_allowed
                else None
            )
        return {
            "zones": zones,
            "cells": cells,
            "stock": stocks[:500],
            "orders": list(groups.values()),
            "unknown": unknown,
            "next": cells[-1]["code"] + "|" + cells[-1]["id"] if more else None,
            "truncated": len(stocks) > 500
            or len(reservations) > 500
            or len(parcels) > 500
            or len(units) > 500
            or len(physical) > 500,
            "can_view_stock": stock_allowed,
            "relation": "reservations_incoming_and_physical_containers",
            "physical_containers": physical[:500],
        }
