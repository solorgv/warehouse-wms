"""Private photos/documents with validated content, previews and object permissions."""

import base64, hashlib, io, json, warnings
from app.infrastructure.persistence.sqlite import one, records, dumps, uid, now
from app.shared.errors import need, AppError
from app.shared.document_permissions import DOC_READ


def entity(s, c, u, typ, ident, write=False, append_only=False):
    if typ == "unit_resolution":
        from app.modules.inventory.unit_resolution import media_access

        return media_access(s, c, u, ident, write)
    if typ == "unit_inventory_round":
        from app.modules.inventory.unit_inventory import media_access

        return media_access(s, c, u, ident, write)
    if typ == "inventory_round":
        from app.modules.inventory.inventory import media_access

        return media_access(s, c, u, ident, write)
    if typ == "product":
        need(s.permitted(u, "products.read"), "Нет доступа к товару", 403)
        if write:
            need(
                s.permitted(u, "products.write")
                or s.permitted(u, "catalog.measure")
                or append_only
                and s.permitted(u, "receipt.post"),
                "Изменение фотографий каталога не относится к вашему рабочему участку",
                403,
                "CATALOG_MEDIA_FORBIDDEN",
            )
        return s.get(c, "products", ident, u)
    if typ == "document":
        row = s.get(c, "documents", ident, u)
        need(
            s.permitted(u, DOC_READ.get(row["kind"], "task.read")),
            "Нет доступа к документу",
            403,
        )
        if write and not s.permitted(u, "files.write"):
            need(
                row["kind"] == "order"
                and s.permitted(u, "pack.write")
                and one(
                    c,
                    "SELECT id FROM scan_sessions WHERE document_id=? AND kind='packing'AND status='open'AND user_id=?",
                    (row["id"], u["id"]),
                ),
                "Материалы упаковки добавляются только в вашу активную сессию",
                403,
                "PACK_MEDIA_CUSTODY",
            )
        if write and row["kind"] == "disposition":
            body = json.loads(row["body"])
            need(
                s.permitted(u, "return.disposition.execute")
                and row["status"] in ("in_progress", "reconciling")
                and body.get("executor") == u["id"],
                "Материалы операции добавляет её действующий исполнитель",
                403,
            )
        if row["kind"] == "inventory" and json.loads(row["body"]).get("inventory_v2"):
            need(
                not write,
                "Фотографии инвентаризации добавляются в конкретный раунд",
                409,
                "INVENTORY_ROUND_REQUIRED",
            )
            need(
                s.permitted(u, "inventory.approve"),
                "Материалы общего протокола доступны утверждающему сотруднику",
                403,
            )
            from app.modules.inventory.inventory import media_access

            round_id = one(
                c,
                "SELECT id FROM inventory_rounds WHERE inventory_id=? AND number=?",
                (row["id"], json.loads(row["body"])["round"]),
            )["id"]
            media_access(s, c, u, round_id)
        return row
    if typ == "unknown":
        from app.modules.inbound.unknown import get_unknown

        need(s.permitted(u, "unknown.read"), "Нет доступа к идентификации", 403)
        return get_unknown(s, c, u, ident)
    raise AppError("Неизвестный тип объекта")


def metadata(row, order_id=None):
    result = {
        k: row[k]
        for k in (
            "id",
            "entity_type",
            "entity_id",
            "category",
            "name",
            "mime",
            "caption",
            "sha256",
            "width",
            "height",
            "created_by",
            "created",
            "archived",
        )
    }
    suffix = "?order_id=" + order_id if order_id else ""
    result["url"] = "/api/media/" + row["id"] + suffix
    result["thumbnail_url"] = (
        "/api/media/" + row["id"] + "/thumbnail" + suffix if row["category"] == "photo" else None
    )
    return result


def media_list(s, c, u, typ, ident, include_ids=None, order_id=None):
    if not s.permitted(u, "media.read"):
        return []
    entity(s, c, u, typ, ident)
    cols = "id,entity_type,entity_id,category,name,mime,caption,sha256,width,height,created_by,created,archived"
    if include_ids is not None:
        if not include_ids:
            return []
        need(len(include_ids) <= 200, "Слишком много ссылок на медиа")
        query = (
            f"SELECT {cols} FROM media WHERE entity_type=? AND entity_id=? AND id IN("
            + ",".join("?" for _ in include_ids)
            + ") ORDER BY created,id"
        )
        args = (typ, ident, *include_ids)
    else:
        query = f"SELECT {cols} FROM media WHERE entity_type=? AND entity_id=? AND archived=0 ORDER BY created,id"
        args = (typ, ident)
    return [
        metadata(row, order_id)
        for row in records(c, query, args)
        if row["category"] == "photo" or s.permitted(u, "files.read")
    ]


def read(s, u, ident, thumbnail=False, order_id=None):
    need(s.permitted(u, "media.read"), "Нет доступа к медиа", 403)
    with s.db.connect() as c:
        row = one(c, "SELECT * FROM media WHERE id=?", (ident,))
        need(row, "Файл не найден", 404)
        entity(s, c, u, row["entity_type"], row["entity_id"])
        historical = False
        if order_id:
            doc = s.get(c, "documents", order_id, u)
            need(
                doc["kind"] == "order" and s.permitted(u, "order.read"),
                "Нет доступа к заказу",
                403,
            )
            historical = any(
                ident in line.get("product_snapshot", {}).get("media_ids", [])
                for line in json.loads(doc["body"]).get("lines", [])
            )
            need(historical, "Файл не зафиксирован в этом заказе", 403)
        if row["entity_type"] == "inventory_round" and s.permitted(u, "inventory.approve"):
            historical = True
        need(not row["archived"] or historical, "Файл снят с публикации", 410)
        if row["category"] != "photo":
            need(s.permitted(u, "files.read"), "Нет права чтения документа", 403)
        if thumbnail:
            need(row["thumbnail"] is not None, "Превью недоступно", 404)
        return (
            bytes(row["thumbnail"] if thumbnail else row["data"]),
            row["thumbnail_mime"] if thumbnail else row["mime"],
            row,
        )


def decode_upload(d):
    try:
        blob = base64.b64decode(d.get("data", ""), validate=True)
    except Exception:
        raise AppError("Неверный формат файла")
    need(0 < len(blob) <= 8_000_000, "Файл должен быть от 1 байта до 8 МБ")
    category = d.get("category", "photo")
    need(category in ("photo", "document"), "Выберите фото или документ")
    if category == "document":
        need(blob.startswith(b"%PDF-"), "Для документа загрузите PDF")
        return blob, "application/pdf", None, None, 0, 0
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(blob)) as picture:
                need(
                    picture.format in ("JPEG", "PNG", "WEBP"),
                    "Поддерживаются JPEG, PNG и WebP",
                )
                need(
                    picture.width * picture.height <= 20_000_000,
                    "Фото должно быть не больше 20 мегапикселей",
                )
                need(
                    not getattr(picture, "is_animated", False),
                    "Загрузите неподвижное фото",
                )
                fmt = picture.format
                picture.verify()
            with Image.open(io.BytesIO(blob)) as picture:
                picture.load()
                preview = ImageOps.exif_transpose(picture)
                width, height = preview.size
                preview.thumbnail((640, 640))
                buffer = io.BytesIO()
                preview.convert("RGB").save(buffer, format="JPEG", quality=85)
        return (
            blob,
            {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}[fmt],
            buffer.getvalue(),
            "image/jpeg",
            width,
            height,
        )
    except (AppError,):
        raise
    except (
        UnidentifiedImageError,
        OSError,
        ValueError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ):
        raise AppError("Файл не является корректным изображением")


def command(s, c, u, a, d):
    if a == "media.upload":
        typ = d.get("entity_type")
        ident = d.get("entity_id")
        obj = entity(s, c, u, typ, ident, write=True, append_only=True)
        blob, mime, thumbnail, thumb_mime, width, height = decode_upload(d)
        if d.get("category", "photo") == "document":
            need(s.permitted(u, "files.write"), "Нет права добавления документов", 403)
        digest = hashlib.sha256(blob).hexdigest()
        old = one(
            c,
            "SELECT * FROM media WHERE entity_type=? AND entity_id=? AND sha256=?",
            (typ, ident, digest),
        )
        if old:
            need(
                not old["archived"],
                "Такой файл был снят с публикации; загрузите новую версию",
                409,
            )
            return {"id": old["id"], "duplicate": True}
        need(
            one(
                c,
                "SELECT count(*)AS n FROM media WHERE entity_type=? AND entity_id=? AND archived=0",
                (typ, ident),
            )["n"]
            < 100,
            "У объекта уже 100 файлов",
        )
        name = (
            str(d.get("name", "Фото" if thumbnail else "Документ"))
            .replace("\\", "/")
            .rsplit("/", 1)[-1][:200]
        )
        caption = str(d.get("caption", "")).strip()
        need(len(caption) <= 1000, "Подпись до 1000 символов")
        mid = uid("media_")
        c.execute(
            "INSERT INTO media(id,entity_type,entity_id,category,owner_id,warehouse_id,name,mime,caption,sha256,data,thumbnail,thumbnail_mime,width,height,created_by,created)VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                mid,
                typ,
                ident,
                d.get("category", "photo"),
                obj.get("owner_id") or None,
                obj.get("warehouse_id") or None,
                name,
                mime,
                caption,
                digest,
                blob,
                thumbnail,
                thumb_mime,
                width,
                height,
                u["id"],
                now(),
            ),
        )
        s.event(
            c,
            u,
            a,
            ident,
            obj.get("owner_id") or "",
            obj.get("warehouse_id") or "",
            {
                "media_id": mid,
                "sha256": digest,
                "bytes": len(blob),
                "category": d.get("category", "photo"),
            },
        )
        return {"id": mid}
    if a == "media.archive":
        row = one(c, "SELECT * FROM media WHERE id=?", (d.get("id"),))
        need(row, "Файл не найден", 404)
        obj = entity(s, c, u, row["entity_type"], row["entity_id"], write=True)
        if row["entity_type"] == "document" and obj.get("kind") == "return":
            body = json.loads(obj["body"])
            fixed = body.get("packaging_photos", []) + body.get("empty_parcel_evidence", [])
            need(
                row["id"] not in [x["id"] for x in fixed],
                "Фото зафиксировано в проверке возврата и не снимается с публикации",
                409,
                "RETURN_PHOTO_IMMUTABLE",
            )
        if row["entity_type"] == "document" and obj.get("kind") == "disposition":
            need(
                row["id"] not in [x["id"] for x in json.loads(obj["body"]).get("fixed_photos", [])],
                "Материалы зафиксированы в разрешении или акте",
                409,
                "DISPOSITION_PHOTO_IMMUTABLE",
            )
        if row["entity_type"] == "document":
            for act in records(
                c,
                "SELECT a.snapshot,a.sha256 FROM quality_acts a JOIN quality_cases q ON q.id=a.case_id WHERE q.document_id=?",
                (row["entity_id"],),
            ):
                need(
                    hashlib.sha256(act["snapshot"].encode()).hexdigest() == act["sha256"],
                    "Акт контроля изменён",
                    409,
                )
                fixed = json.loads(act["snapshot"]).get("evidence", [])
                need(
                    row["id"] not in {x["id"] for x in fixed},
                    "Фото сохранено в неизменяемом акте контроля",
                    409,
                    "QC_PHOTO_IMMUTABLE",
                )
            for run in records(
                c,
                "SELECT snapshot,sha256 FROM instruction_runs WHERE document_id=?",
                (row["entity_id"],),
            ):
                need(
                    hashlib.sha256(run["snapshot"].encode()).hexdigest() == run["sha256"],
                    "Подтверждение инструкции изменено",
                    409,
                )
                fixed = json.loads(run["snapshot"]).get("evidence", [])
                need(
                    row["id"] not in {x["id"] for x in fixed},
                    "Фото сохранено в выполненной инструкции",
                    409,
                    "INSTRUCTION_PHOTO_IMMUTABLE",
                )
        need(
            u["id"] == row["created_by"] or s.permitted(u, "media.moderate"),
            "Только автор или ответственный сотрудник снимает файл с публикации",
            403,
        )
        need(str(d.get("reason", "")).strip(), "Укажите основание")
        need(not row["archived"], "Файл уже снят с публикации", 409)
        c.execute("UPDATE media SET archived=1 WHERE id=?", (row["id"],))
        s.event(
            c,
            u,
            a,
            row["entity_id"],
            obj.get("owner_id") or "",
            obj.get("warehouse_id") or "",
            {"media_id": row["id"], "reason": str(d["reason"])[:1000]},
        )
        return {"id": row["id"]}
    return None
