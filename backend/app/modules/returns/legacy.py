"""Explicit conversion of unposted historical declarations to physical intake.

An old 'arrived' status proves neither presence nor absence. Preserve the exact
old document in the immutable audit before converting the same document ID.
"""

import hashlib, json, secrets
from app.infrastructure.persistence.sqlite import one, now, dumps
from app.shared.errors import need


def adopt(s, c, u, d):
    from app.modules.returns.receiving import (
        checked_version,
        shipped_order,
        expected_lines,
    )

    doc = s.get(c, "documents", d.get("id"), u)
    need(doc["kind"] == "return", "Выберите возврат", 409)
    need(
        doc["version"] == checked_version(d.get("version", -1)),
        "Возврат уже изменился. Обновите список.",
        409,
        "VERSION_CONFLICT",
    )
    need(
        not one(c, "SELECT return_id FROM return_cases WHERE return_id=?", (doc["id"],)),
        "Возврат уже переведён в физическую приёмку",
        409,
        "LEGACY_RETURN_ALREADY_ADOPTED",
    )
    need(
        doc["status"] in ("expected", "arrived"),
        "Проведённый или отменённый возврат нельзя преобразовать",
        409,
        "LEGACY_RETURN_POSTED",
    )
    need(
        not one(
            c,
            "SELECT id FROM events WHERE object_id=? AND action IN('return.post','return.intake.completed','return.empty.approved')",
            (doc["id"],),
        )
        and not one(
            c,
            "SELECT m.id FROM movements m JOIN events e ON e.id=m.event_id WHERE e.object_id=? LIMIT 1",
            (doc["id"],),
        )
        and not one(c, "SELECT id FROM return_acts WHERE return_id=?", (doc["id"],)),
        "Есть факт проведения. Нужна отдельная сверка происхождения остатка.",
        409,
        "LEGACY_RETURN_POSTED",
    )
    body = json.loads(doc["body"])
    need(
        not body.get("return_v2"),
        "Нарушена связь карточки приёмки; требуется проверка данных",
        409,
        "LEGACY_RETURN_INCONSISTENT",
    )
    reason = str(d.get("reason", "")).strip()
    need(
        10 <= len(reason) <= 2000,
        "Объясните переход к физической приёмке (10–2000 символов)",
    )
    order = shipped_order(s, c, u, body.get("order_id"), doc["owner_id"], doc["warehouse_id"])
    lines = expected_lines(s, c, u, order, body.get("lines", []), exclude=doc["id"])
    parcel = str(body.get("parcel_barcode", "")).strip()
    need(
        len(parcel) <= 256,
        "Старый код посылки слишком длинный; нужна сверка исходного документа",
    )
    barcode = "RET-" + secrets.token_hex(9).upper()
    kind = body.get("return_kind", "partial")
    kind = kind if kind in ("full", "partial", "client") else "partial"
    snapshot = {
        k: doc[k]
        for k in (
            "id",
            "number",
            "kind",
            "owner_id",
            "warehouse_id",
            "status",
            "body",
            "created_by",
            "created",
            "updated",
            "version",
        )
    }
    saved = dumps(snapshot)
    digest = hashlib.sha256(saved.encode()).hexdigest()
    eid = s.event(
        c,
        u,
        "return.legacy.adopt",
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {
            "original_document": snapshot,
            "snapshot_sha256": digest,
            "original_body_sha256": hashlib.sha256(doc["body"].encode()).hexdigest(),
            "reason": reason,
            "physical_presence": "unverified",
            "stock_changed": False,
        },
    )
    fresh = {
        "order_id": order["id"],
        "lines": lines,
        "expected_lines": lines,
        "return_v2": True,
        "return_kind": kind,
        "reason": reason,
        "parcel_barcode": parcel,
        "return_barcode": barcode,
        "external_source": "",
        "external_id": "",
        "opened": False,
        "packaging_state": "not_checked",
        "physical_received": False,
        "legacy_presence_unverified": True,
        "legacy_adoption_event_id": eid,
        "legacy_snapshot_sha256": digest,
    }
    fingerprint = hashlib.sha256(
        dumps({"legacy_document": doc["id"], "snapshot_sha256": digest}).encode()
    ).hexdigest()
    c.execute(
        "INSERT INTO return_cases(return_id,owner_id,warehouse_id,source_order,kind,expected,parcel_barcode,return_barcode,fingerprint,created_by,created)VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            order["id"],
            kind,
            dumps(lines),
            parcel,
            barcode,
            fingerprint,
            u["id"],
            now(),
        ),
    )
    s.save_doc(c, doc, fresh, "expected")
    if one(c, "SELECT order_id FROM commerce_orders WHERE order_id=?", (order["id"],)):
        c.execute(
            "INSERT OR IGNORE INTO commerce_return_links VALUES(?,?)",
            (order["id"], doc["id"]),
        )
    return {
        "id": doc["id"],
        "number": doc["number"],
        "status": "expected",
        "return_barcode": barcode,
        "snapshot_sha256": digest,
        "physical_presence": "unverified",
        "stock_changed": False,
        "money_refunded": False,
    }


def history(c, doc):
    ident = doc["body"].get("legacy_adoption_event_id")
    if not ident:
        return None
    event = one(
        c,
        "SELECT id,user_id,details,created FROM events WHERE id=? AND object_id=? AND action='return.legacy.adopt'",
        (ident, doc["id"]),
    )
    need(
        event,
        "Нет исходного снимка перехода возврата",
        409,
        "LEGACY_RETURN_INCONSISTENT",
    )
    details = json.loads(event.pop("details"))
    original = details["original_document"]
    need(
        hashlib.sha256(dumps(original).encode()).hexdigest() == details["snapshot_sha256"],
        "Снимок перехода не прошёл проверку",
        409,
        "LEGACY_RETURN_INCONSISTENT",
    )
    return {
        **event,
        "original_document": original,
        "snapshot_sha256": details["snapshot_sha256"],
        "original_body_sha256": details["original_body_sha256"],
        "reason": details["reason"],
    }
