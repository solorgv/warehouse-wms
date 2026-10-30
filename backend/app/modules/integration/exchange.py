"""Immutable facts for integration adapters; creation is not remote delivery."""

import json
from app.infrastructure.persistence.sqlite import one, records
from app.modules.catalog.catalog import product_data


def product_snapshot(c, ident):
    p = product_data(one(c, "SELECT * FROM products WHERE id=?", (ident,)))
    p["media_ids"] = [
        r["id"]
        for r in records(
            c,
            "SELECT id FROM media WHERE entity_type='product'AND entity_id=? AND archived=0 ORDER BY created,id",
            (ident,),
        )
    ]
    return p


def actual_stock(c, row, quantity):
    return {
        **{
            k: row[k]
            for k in (
                "product_id",
                "location_id",
                "lot",
                "expiry",
                "serial",
                "mark_raw",
                "lpn",
                "quality",
                "state",
            )
        },
        "stock_id": row["id"],
        "quantity": quantity,
        "product_snapshot": product_snapshot(c, row["product_id"]),
    }


def receipt_payload(c, doc, event_id, posted, final, session_id=None):
    lines = [
        actual_stock(c, r, r["moved_quantity"])
        for r in records(
            c,
            "SELECT s.*,m.quantity AS moved_quantity FROM movements m JOIN stock s ON s.id=m.to_id WHERE m.event_id=? ORDER BY m.id",
            (event_id,),
        )
    ]
    current = json.loads(one(c, "SELECT body FROM documents WHERE id=?", (doc["id"],))["body"])
    return {
        "document_id": doc["id"],
        "number": doc["number"],
        "document_version": doc["version"] + 1,
        "final": final,
        "posted": posted,
        "lines": lines,
        "inbound": current.get("inbound", {}),
        "source_session_id": session_id,
    }


def shipment_payload(c, doc, parcel, trip):
    lines = [
        actual_stock(c, r, r["reserved_qty"])
        for r in records(
            c,
            "SELECT s.*,r.quantity AS reserved_qty FROM reservations r JOIN stock s ON s.id=r.stock_id WHERE r.order_id=? ORDER BY s.id",
            (doc["id"],),
        )
    ]
    return {
        "order_id": doc["id"],
        "number": doc["number"],
        "document_version": doc["version"] + 1,
        "parcels": [
            {**p, "body": json.loads(p["body"])}
            for p in records(
                c,
                "SELECT * FROM parcels WHERE order_id=? AND status<>'invalid' ORDER BY created,id",
                (doc["id"],),
            )
        ],
        "barcode": parcel["barcode"],
        "parcel": {**parcel, "body": json.loads(parcel["body"])},
        "order": json.loads(doc["body"]),
        "lines": lines,
        "incoming_parcels": records(
            c,
            "SELECT id,barcode,location_id,status FROM incoming_parcels WHERE order_id=? ORDER BY id",
            (doc["id"],),
        ),
        "trip": trip,
    }


def redact_customer(value):
    if isinstance(value, dict):
        return {
            k: redact_customer(v)
            for k, v in value.items()
            if k not in ("customer", "phone", "email", "address")
        }
    if isinstance(value, list):
        return [redact_customer(v) for v in value]
    return value
