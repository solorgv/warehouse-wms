"""Additional operational commands, executed inside the same transaction as core commands."""

import csv, io, json, base64
from decimal import Decimal
from app.infrastructure.persistence.sqlite import (
    one,
    records,
    uid,
    now,
    dumps,
    dec,
    qty,
)
from app.shared.errors import need, AppError
from app.shared.validation import positive
from app.shared.document_permissions import DOC_READ


def extension(s, c, u, a, d):
    from app.modules.catalog import catalog as catalog
    from app.modules.media import media as media
    from app.modules.orders import changes as order_changes
    from app.modules.inbound import unknown as unknown

    for handler in (
        catalog.command,
        media.command,
        order_changes.command,
        unknown.command,
    ):
        result = handler(s, c, u, a, d)
        if result is not None:
            return result
    from app.modules.inbound.incoming import action

    incoming = action(s, c, u, a, d)
    if incoming is not None:
        return incoming
    if a == "stock.task":
        from app.modules.inventory.inventory import unlocked

        counted = s.get(c, "stock", d["id"], u)
        unlocked(c, counted["owner_id"], counted["location_id"])
        unlocked(c, counted["owner_id"], d["location_id"])
        stock = s.get(c, "stock", d["id"], u)
        amount = positive(d["quantity"])
        need(s.free(c, stock["id"]) >= amount, "Свободного остатка недостаточно")
        p = s.product(c, u, stock["product_id"])
        s.validate_location(c, u, p, d["location_id"], stock["warehouse_id"], amount)
        need(
            stock["location_id"] != d["location_id"],
            "Назначение совпадает с источником",
        )
        doc = s.newdoc(
            c,
            u,
            "transfer",
            {
                "owner_id": stock["owner_id"],
                "warehouse_id": stock["warehouse_id"],
                "reason": d.get("reason", "Пополнение / перемещение"),
            },
            "in_progress",
        )
        line = {
            "stock_id": stock["id"],
            "product_id": stock["product_id"],
            "quantity": qty(amount),
            "confirmed": "0",
            "source_verified": False,
            "destination_id": d["location_id"],
        }
        c.execute(
            "INSERT INTO reservations VALUES(?,?,?,?,?)",
            (uid("rsv_"), doc["id"], stock["id"], qty(amount), "move"),
        )
        tid = s.newtask(c, doc, "move", [line])
        s.event(c, u, a, doc["id"], stock["owner_id"], stock["warehouse_id"])
        return {"id": doc["id"], "task_id": tid}
    if a in ("product.import", "product.import.preview"):
        owner = d["owner_id"]
        s.scope(u, owner)
        text = d.get("text", "")
        need(0 < len(text) <= 2_000_000, "Вставьте CSV до 2 МБ")
        delimiter = ";" if ";" in text.splitlines()[0] else ","
        rows = list(csv.DictReader(io.StringIO(text.lstrip("\ufeff")), delimiter=delimiter))
        need(0 < len(rows) <= 2000, "Допускается от 1 до 2000 строк")
        errors = []
        ids = []
        c.execute("SAVEPOINT import_preview")
        for i, row in enumerate(rows, 2):
            try:
                payload = {k: v for k, v in row.items() if k and v is not None and v != ""}
                payload["owner_id"] = owner
                existing = one(
                    c,
                    "SELECT id,version FROM products WHERE owner_id=? AND sku=?",
                    (owner, payload.get("sku", "")),
                )
                if existing:
                    payload = {**s.get(c, "products", existing["id"], u), **payload}
                    payload["barcodes"] = (
                        json.loads(payload["barcodes"])
                        if isinstance(payload.get("barcodes"), str)
                        and payload["barcodes"].startswith("[")
                        else payload.get("barcodes", [])
                    )
                if isinstance(payload.get("barcodes"), str):
                    payload["barcodes"] = [
                        x.strip() for x in payload["barcodes"].split("|") if x.strip()
                    ]
                for key in ("attributes", "bom"):
                    if isinstance(payload.get(key), str):
                        payload[key] = json.loads(payload[key])
                for key in ("expiry_required", "active"):
                    if key in payload:
                        payload[key] = int(str(payload[key]).lower() in ("1", "true", "да"))
                ids.append(s.execute(c, u, "product.save", payload)["id"])
            except (AppError, ValueError, KeyError, TypeError) as e:
                errors.append({"row": i, "error": str(e)})
        if errors or a.endswith(".preview"):
            c.execute("ROLLBACK TO import_preview")
        c.execute("RELEASE import_preview")
        if errors and a == "product.import":
            raise AppError(
                "Импорт отменён: "
                + "; ".join("строка " + str(e["row"]) + ": " + e["error"] for e in errors[:8])
            )
        return {
            "count": len(rows),
            "valid": len(rows) - len(errors),
            "errors": errors,
            "imported": a == "product.import" and not errors,
        }
    if a == "kit.disassemble":
        stock = s.get(c, "stock", d["id"], u)
        p = s.product(c, u, stock["product_id"])
        need(p["type"] == "kit", "На остатке должен быть комплект")
        bom = json.loads(p["bom"])
        need(bom, "Нет состава комплекта")
        amount = positive(d["quantity"])
        eid = s.event(c, u, a, stock["id"], stock["owner_id"], stock["warehouse_id"])
        s.stock_remove(c, u, stock["id"], amount, eid, "Разукомплектация")
        for line in bom:
            component = s.product(c, u, line["product_id"])
            need(
                component["tracking"] == "bulk" and not component["expiry_required"],
                "Компоненты с сериями, партиями и сроками требуют восстановления исходной прослеживаемости",
            )
            s.stock_add(
                c,
                u,
                component,
                stock["warehouse_id"],
                d["location_id"],
                dec(line["quantity"]) * amount,
                eid,
                "Разукомплектация",
            )
        return {}
    if a == "order.release_batch":
        ids = d.get("ids", [])
        need(0 < len(ids) <= 200, "Выберите от 1 до 200 заказов")
        results = []
        for ident in dict.fromkeys(ids):
            results.append({"id": ident, **s.reserve(c, u, ident)})
        return {
            "results": results,
            "message": "Выпущено заказов: " + str(sum(r["status"] == "picking" for r in results)),
        }
    if a == "file.attach":
        checked = s.get(c, "documents", d["document_id"], u)
        need(
            not (
                checked["kind"] == "inventory" and json.loads(checked["body"]).get("inventory_v2")
            ),
            "Материалы инвентаризации добавляются в конкретный раунд",
            409,
            "INVENTORY_ROUND_REQUIRED",
        )
        doc = s.get(c, "documents", d["document_id"], u)
        need(
            s.permitted(u, DOC_READ.get(doc["kind"], "task.read")),
            "Нет права чтения документа",
            403,
        )
        name = str(d.get("name", "")).replace("\\", "/").split("/")[-1][:200]
        need(name, "Нужно имя файла")
        try:
            blob = base64.b64decode(d.get("data", ""), validate=True)
        except Exception:
            raise AppError("Неверный формат вложения")
        need(0 < len(blob) <= 2_000_000, "Вложение должно быть не больше 2 МБ")
        ident = uid("file_")
        c.execute(
            "INSERT INTO attachments VALUES(?,?,?,?,?,?,?)",
            (
                ident,
                doc["id"],
                name,
                d.get("mime", "application/octet-stream"),
                blob,
                u["id"],
                now(),
            ),
        )
        s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {"name": name, "bytes": len(blob)},
        )
        return {"id": ident}
    return None
