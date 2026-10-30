"""Versioned product profiles and immutable order-line catalogue snapshots."""

import copy, json, re
from decimal import Decimal
from app.infrastructure.persistence.sqlite import (
    one,
    records,
    dumps,
    uid,
    now,
    dec,
    qty,
)
from app.shared.errors import need
from app.shared.validation import positive

PROFILE_FIELDS = {
    "description",
    "brand",
    "manufacturer",
    "manufacturer_address",
    "model",
    "material",
    "color",
    "size",
    "composition",
    "purpose",
    "origin_country",
    "tnved_code",
    "hs_code",
    "customs_description",
    "invoice_name",
    "certificate_number",
    "declaration_number",
    "certificate_valid_until",
    "storage_conditions",
    "handling_instructions",
    "dangerous_goods_class",
    "un_number",
    "gtin",
    "country_of_dispatch",
    "currency",
    "net_weight_g",
    "gross_weight_g",
    "declared_value",
}


def validate_profile(profile):
    need(isinstance(profile, dict), "Профиль товара должен быть объектом")
    need(not set(profile) - PROFILE_FIELDS, "Неизвестное поле профиля товара")
    result = {}
    for key, value in profile.items():
        need(
            isinstance(value, (str, int, float)) and not isinstance(value, bool),
            "Некорректное значение поля " + key,
        )
        value = str(value).strip()
        need(len(value) <= 10000, "Слишком длинное поле " + key)
        if key in ("net_weight_g", "gross_weight_g", "declared_value") and value:
            need(dec(value) >= 0, "Отрицательное значение " + key)
            value = qty(value)
        if key == "tnved_code" and value:
            need(re.fullmatch(r"[0-9]{10}", value), "ТН ВЭД: введите 10 цифр")
        if key == "hs_code" and value:
            need(re.fullmatch(r"[0-9]{6}", value), "HS: введите 6 цифр")
        if key in ("origin_country", "country_of_dispatch") and value:
            value = value.upper()
            need(re.fullmatch(r"[A-Z]{2}", value), "Страна задаётся двухбуквенным кодом")
        if key == "currency" and value:
            value = value.upper()
            need(re.fullmatch(r"[A-Z]{3}", value), "Валюта задаётся трёхбуквенным кодом")
        if key == "certificate_valid_until" and value:
            from datetime import date

            try:
                date.fromisoformat(value)
            except ValueError:
                need(False, "Дата документа: ГГГГ-ММ-ДД")
        result[key] = value
    net = result.get("net_weight_g")
    gross = result.get("gross_weight_g")
    if net and gross:
        need(dec(gross) >= dec(net), "Вес брутто меньше веса нетто")
    return result


def product_data(row):
    result = dict(row)
    for key in ("barcodes", "attributes", "bom"):
        if isinstance(result.get(key), str):
            result[key] = json.loads(result[key])
    result["profile"] = result.get("attributes", {}).get("profile", {})
    return result


def capture(s, c, u, line, existing=None):
    product = product_data(s.product(c, u, line["product_id"]))
    from app.modules.catalog.operating_profiles import (
        validate_product_fields,
        snapshot_ref,
    )

    custom_schema = validate_product_fields(c, product["owner_id"], product["attributes"])
    result = copy.deepcopy(line)
    result["line_id"] = existing.get("line_id") if existing else uid("line_")
    if (
        existing
        and existing.get("product_id") == line["product_id"]
        and existing.get("product_snapshot")
    ):
        result["product_snapshot"] = copy.deepcopy(existing["product_snapshot"])
    else:
        result["product_snapshot"] = {
            k: copy.deepcopy(product[k])
            for k in (
                "id",
                "sku",
                "name",
                "owner_id",
                "version",
                "type",
                "unit",
                "tracking",
                "barcodes",
                "weight_g",
                "length_mm",
                "width_mm",
                "height_mm",
                "temperature",
                "price",
                "attributes",
                "profile",
                "bom",
                "expiry_required",
                "min_days",
            )
        }
        result["product_snapshot"]["captured_at"] = now()
        result["product_snapshot"]["media_ids"] = [
            r["id"]
            for r in records(
                c,
                "SELECT id FROM media WHERE entity_type='product'AND entity_id=? AND archived=0 ORDER BY created,id",
                (product["id"],),
            )
        ]
        if custom_schema:
            result["product_snapshot"]["custom_schema"] = snapshot_ref(custom_schema)
    price = line.get(
        "unit_price",
        existing.get("unit_price", product["price"]) if existing else product["price"],
    )
    need(dec(price) >= 0, "Цена не может быть отрицательной")
    result["unit_price"] = qty(price)
    currency = str(
        line.get("currency", existing.get("currency", "RUB") if existing else "RUB")
    ).upper()
    need(
        re.fullmatch(r"[A-Z]{3}", currency),
        "Валюта позиции задаётся трёхбуквенным кодом",
    )
    result["currency"] = currency
    customs = line.get("customs", existing.get("customs", {}) if existing else {})
    result["customs"] = validate_profile(customs)
    return result


def capture_lines(s, c, u, lines, old_lines=None):
    old = {l.get("line_id"): l for l in (old_lines or []) if l.get("line_id")}
    seen = set()
    result = []
    for line in lines:
        ident = line.get("line_id")
        need(not ident or ident in old, "Строка отсутствует в исходном заказе")
        need(not ident or ident not in seen, "Дублирующийся идентификатор строки")
        seen.add(ident)
        existing = old.get(ident)
        if existing:
            need(
                existing["product_id"] == line["product_id"],
                "Для другого товара добавьте новую строку",
            )
        # Caller-supplied snapshots are never trusted.
        clean = {k: v for k, v in line.items() if k not in ("product_snapshot", "line_id")}
        result.append(capture(s, c, u, clean, existing))
    return result


def command(s, c, u, a, d):
    if a != "product.profile":
        return None
    product = s.get(c, "products", d.get("id"), u)
    need(
        int(d.get("version", -1)) == product["version"],
        "Карточка товара изменена",
        409,
        "VERSION_CONFLICT",
    )
    attrs = json.loads(product["attributes"])
    attrs["profile"] = validate_profile(d.get("profile"))
    c.execute(
        "UPDATE products SET attributes=?,version=version+1 WHERE id=?",
        (dumps(attrs), product["id"]),
    )
    s.event(
        c,
        u,
        a,
        product["id"],
        product["owner_id"],
        details={"fields": sorted(attrs["profile"])},
    )
    return {"id": product["id"]}


def order_items(s, u, ident, offset=0, limit=50, line_id=None):
    from app.modules.media.media import media_list

    need(
        s.permitted(u, "order.read") and s.permitted(u, "products.read"),
        "Нет доступа к составу заказа",
        403,
    )
    with s.db.connect() as c:
        doc = s.get(c, "documents", ident, u)
        need(doc["kind"] == "order", "Это не заказ")
        body = json.loads(doc["body"])
        items = []
        need(
            isinstance(offset, int)
            and offset >= 0
            and isinstance(limit, int)
            and 1 <= limit <= 100,
            "Недопустимая страница состава",
        )
        all_lines = list(enumerate(body.get("lines", [])))
        selected = (
            [(i, l) for i, l in all_lines if l.get("line_id") == line_id]
            if line_id
            else all_lines[offset : offset + limit]
        )
        if line_id:
            need(selected, "Строка заказа не найдена", 404)
        for index, line in selected:
            current = product_data(s.product(c, u, line["product_id"]))
            snapshot = copy.deepcopy(line.get("product_snapshot"))
            places = records(
                c,
                "SELECT r.quantity,r.stage,s.lot,s.expiry,s.serial,s.mark_raw,s.quality,s.state,s.lpn,s.location_id,l.code AS location,l.zone FROM reservations r JOIN stock s ON s.id=r.stock_id JOIN locations l ON l.id=s.location_id WHERE r.order_id=? AND s.product_id=?",
                (doc["id"], current["id"]),
            )
            current_photos = media_list(s, c, u, "product", current["id"])
            snapshot_photos = media_list(
                s,
                c,
                u,
                "product",
                current["id"],
                include_ids=snapshot.get("media_ids", []) if snapshot else [],
                order_id=doc["id"],
            )
            items.append(
                {
                    "line_id": line.get("line_id"),
                    "index": index,
                    "product_id": current["id"],
                    "quantity": line["quantity"],
                    "unit_price": line.get("unit_price", current["price"]),
                    "currency": line.get("currency", "RUB"),
                    "customs": line.get("customs", {}),
                    "snapshot": snapshot,
                    "current": current,
                    "locations": places,
                    "media": current_photos,
                    "snapshot_media": snapshot_photos,
                    "analytics": {
                        k: v
                        for k, v in line.items()
                        if k
                        not in (
                            "product_snapshot",
                            "line_id",
                            "product_id",
                            "quantity",
                            "customs",
                            "unit_price",
                            "currency",
                        )
                    },
                }
            )
        return {
            "id": doc["id"],
            "number": doc["number"],
            "version": doc["version"],
            "status": doc["status"],
            "model": body.get("model"),
            "items": items,
            "total": len(all_lines),
            "offset": offset,
            "next_offset": offset + limit
            if not line_id and offset + limit < len(all_lines)
            else None,
            "changes": [
                {**r, "proposed_lines": json.loads(r["proposed_lines"])}
                for r in records(
                    c,
                    "SELECT * FROM order_changes WHERE order_id=? ORDER BY created DESC LIMIT 100",
                    (doc["id"],),
                )
            ],
            "related_orders": [
                r
                for r in records(
                    c,
                    "SELECT d.id,d.number,d.status,d.owner_id,d.warehouse_id,l.kind,CASE WHEN l.parent_id=? THEN 'child' ELSE 'parent'END AS direction FROM document_links l JOIN documents d ON d.id=CASE WHEN l.parent_id=? THEN l.child_id ELSE l.parent_id END WHERE l.parent_id=? OR l.child_id=? ORDER BY l.created DESC LIMIT 100",
                    (doc["id"], doc["id"], doc["id"], doc["id"]),
                )
                if s.visible(u, r)
            ],
        }
