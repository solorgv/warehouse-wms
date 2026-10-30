"""Published, immutable versions of goods, QC and packing operating rules."""

import json, hashlib, re
from datetime import date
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

KINDS = {
    "quality": ("quality.manage", {"quality.read", "ops.read"}),
    "packing": ("packing.profile.manage", {"packing.profile.read", "ops.read"}),
    "fields": ("ops.manage", {"ops.read"}),
    "instructions": ("ops.manage", {"ops.read"}),
}
ACTIONS = {
    "quality.profile.publish": "quality",
    "packing.profile.publish": "packing",
    "catalog.fields.publish": "fields",
    "instruction.profile.publish": "instructions",
}


def validate_fields(body):
    need(
        body.get("entity") in ("product", "receipt", "order"),
        "Поля относятся к товару, поставке или заказу",
    )
    fields = body.get("fields")
    need(isinstance(fields, list) and len(fields) <= 100, "Не более 100 полей")
    seen = set()
    result = []
    for field in fields:
        need(isinstance(field, dict), "Описание поля должно быть объектом")
        code = field.get("code", "")
        need(
            isinstance(code, str)
            and re.fullmatch(r"[a-z][a-z0-9_]{1,63}", code)
            and code not in seen,
            "У каждого поля уникальный латинский код",
        )
        seen.add(code)
        label = str(field.get("label", "")).strip()
        typ = field.get("type")
        need(
            1 <= len(label) <= 120
            and typ
            in (
                "text",
                "decimal",
                "integer",
                "boolean",
                "date",
                "choice",
                "multi_choice",
            ),
            "Укажите название и допустимый тип поля",
        )
        value = {
            "code": code,
            "label": label,
            "type": typ,
            "required": field.get("required") is True,
        }
        if typ in ("choice", "multi_choice"):
            options = field.get("options", [])
            need(
                isinstance(options, list)
                and 1 <= len(options) <= 200
                and all(isinstance(x, str) and 1 <= len(x) <= 200 for x in options)
                and len(set(options)) == len(options),
                "Укажите неповторяющиеся варианты выбора",
            )
            value["options"] = options
        if typ in ("decimal", "integer"):
            for bound in ("min", "max"):
                if field.get(bound) is not None:
                    value[bound] = qty(dec(field[bound]))
            if "min" in value and "max" in value:
                need(dec(value["min"]) <= dec(value["max"]), "Минимум превышает максимум")
        result.append(value)
    return {"entity": body["entity"], "fields": result}


def validate_values(schema, values):
    need(
        isinstance(values, dict) and len(values) <= 100,
        "Дополнительные поля должны быть объектом",
    )
    defs = {x["code"]: x for x in schema["fields"]}
    need(
        not set(values) - set(defs),
        "Есть поля, отсутствующие в опубликованном описании",
        400,
        "CUSTOM_FIELD_UNKNOWN",
    )
    result = {}
    for code, field in defs.items():
        value = values.get(code)
        missing = value is None or value == "" or value == []
        need(
            not missing or not field["required"],
            "Заполните поле «" + field["label"] + "»",
            400,
            "CUSTOM_FIELD_REQUIRED",
        )
        if missing:
            continue
        typ = field["type"]
        if typ == "boolean":
            need(
                isinstance(value, bool),
                "Поле «" + field["label"] + "» должно быть да/нет",
            )
        elif typ in ("decimal", "integer"):
            need(not isinstance(value, bool), "Некорректное числовое поле")
            number = dec(value)
            need(typ != "integer" or number == number.to_integral(), "Нужно целое число")
            need(
                "min" not in field or number >= dec(field["min"]),
                "Число меньше допустимого",
            )
            need(
                "max" not in field or number <= dec(field["max"]),
                "Число больше допустимого",
            )
            value = int(number) if typ == "integer" else qty(number)
        elif typ == "multi_choice":
            need(
                isinstance(value, list)
                and len(value) == len(set(value))
                and all(x in field["options"] for x in value),
                "Выберите допустимые варианты",
            )
        else:
            need(
                isinstance(value, str) and len(value) <= 5000,
                "Поле должно быть строкой до 5000 символов",
            )
            if typ == "date":
                date.fromisoformat(value)
            if typ == "choice":
                need(value in field["options"], "Выберите допустимое значение")
        result[code] = value
    return result


def visible(user, row):
    return (not row["owner_id"] or not user["owners"] or row["owner_id"] in user["owners"]) and (
        not row["warehouse_id"]
        or not user["warehouses"]
        or row["warehouse_id"] in user["warehouses"]
    )


def read_version(c, ident):
    row = one(c, "SELECT * FROM ops_profile_versions WHERE id=?", (ident,))
    need(row, "Версия профиля не найдена", 404)
    need(
        hashlib.sha256(row["snapshot"].encode()).hexdigest() == row["sha256"],
        "Контрольная сумма профиля не совпала",
        409,
        "OPS_PROFILE_CORRUPT",
    )
    return {**row, "snapshot": json.loads(row["snapshot"])}


def select(c, kind, owner, warehouse=None, category="", channel="", entity=None, stage=None):
    choices = []
    for row in records(c, "SELECT * FROM ops_profiles WHERE kind=? AND active=1", (kind,)):
        if (
            row["owner_id"]
            and row["owner_id"] != owner
            or row["warehouse_id"]
            and row["warehouse_id"] != warehouse
            or row["category"]
            and row["category"] != category
            or row["channel"]
            and row["channel"] != channel
        ):
            continue
        version = one(
            c,
            "SELECT id FROM ops_profile_versions WHERE profile_id=? AND revision=?",
            (row["id"], row["current_revision"]),
        )
        version = read_version(c, version["id"])
        if entity and version["snapshot"]["body"].get("entity") != entity:
            continue
        if stage and stage not in version["snapshot"]["body"].get("stages", []):
            continue
        score = (
            int(bool(row["owner_id"])),
            int(bool(row["warehouse_id"])),
            int(bool(row["category"])),
            int(bool(row["channel"])),
            row["priority"],
        )
        choices.append((score, version))
    if not choices:
        return None
    choices.sort(key=lambda x: x[0], reverse=True)
    need(
        len(choices) == 1 or choices[0][0] != choices[1][0],
        "Подходят несколько равноприоритетных профилей; технолог должен устранить неоднозначность",
        409,
        "OPS_PROFILE_AMBIGUOUS",
    )
    return choices[0][1]


def snapshot_ref(version):
    return {
        "version_id": version["id"],
        "profile_id": version["profile_id"],
        "revision": version["revision"],
        "sha256": version["sha256"],
    }


def media_evidence(s, c, u, entity, ident, ids):
    need(
        isinstance(ids, list) and len(ids) <= 20 and len(ids) == len(set(ids)),
        "Некорректный список материалов",
    )
    result = []
    for mid in ids:
        row = one(
            c,
            "SELECT id,sha256,name,mime,created,created_by FROM media WHERE id=? AND entity_type=? AND entity_id=? AND archived=0",
            (mid, entity, ident),
        )
        need(
            row,
            "Материал не относится к этому объекту или архивирован",
            409,
            "OPS_EVIDENCE_INVALID",
        )
        result.append(row)
    return result


def bind_document(s, c, u, kind, owner, warehouse, body):
    # Caller-provided rule bindings never cross the registration boundary.
    body.pop("_ops", None)
    ops = {}
    fields = (
        select(c, "fields", owner, warehouse, entity=kind) if kind in ("receipt", "order") else None
    )
    if fields:
        body["custom"] = validate_values(fields["snapshot"]["body"], body.get("custom", {}))
        ops["fields"] = snapshot_ref(fields)
    if kind in ("receipt", "return", "order"):
        quality = {}
        packing = {}
        instructions = {}
        for line in body.get("lines", []):
            product = one(
                c,
                "SELECT attributes FROM products WHERE id=?",
                (line.get("product_id"),),
            )
            if not product:
                continue
            category = str(json.loads(product["attributes"]).get("category", ""))
            stage = "inbound" if kind == "receipt" else "return" if kind == "return" else "packing"
            profile = select(
                c,
                "quality",
                owner,
                warehouse,
                category,
                str(body.get("channel", "")),
                stage=stage,
            )
            if profile and stage in profile["snapshot"]["body"]["stages"]:
                quality[line["product_id"]] = snapshot_ref(profile)
            profile = (
                select(
                    c,
                    "packing",
                    owner,
                    warehouse,
                    category,
                    str(body.get("channel", "")),
                )
                if kind == "order"
                else None
            )
            if profile:
                packing[line["product_id"]] = snapshot_ref(profile)
            profile = (
                select(
                    c,
                    "instructions",
                    owner,
                    warehouse,
                    category,
                    str(body.get("channel", "")),
                    stage="packing",
                )
                if kind == "order"
                else None
            )
            if profile:
                instructions[line["product_id"]] = snapshot_ref(profile)
        if quality:
            ops["quality"] = quality
        if packing:
            ops["packing"] = packing
        if instructions:
            ops["instructions"] = instructions
        if kind == "receipt" and quality:
            body.setdefault("inbound", {})["quality_required"] = True
    if ops:
        body["_ops"] = ops
    return body


def validate_product_fields(c, owner, attrs):
    version = select(c, "fields", owner, category=str(attrs.get("category", "")), entity="product")
    if version:
        attrs["custom"] = validate_values(version["snapshot"]["body"], attrs.get("custom", {}))
    return version


def measurement(
    s,
    c,
    u,
    product,
    before=None,
    source="catalog_edit",
    reason="Изменение габаритов в карточке",
    evidence=None,
):
    keys = ("weight_g", "length_mm", "width_mm", "height_mm")
    if before and all(str(before[key]) == str(product[key]) for key in keys):
        return None
    if not before and not any(dec(product[key]) for key in keys):
        return None
    revision = one(
        c,
        "SELECT coalesce(max(revision),0)+1 AS n FROM product_measurements WHERE product_id=?",
        (product["id"],),
    )["n"]
    ident = uid("measurement_")
    c.execute(
        "INSERT INTO product_measurements VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            ident,
            product["id"],
            revision,
            product["version"],
            product["weight_g"],
            product["length_mm"],
            product["width_mm"],
            product["height_mm"],
            source,
            reason,
            dumps(evidence or []),
            u["id"],
            now(),
        ),
    )
    return ident


def command(s, c, u, a, d):
    if a in ACTIONS:
        kind = ACTIONS[a]
        need(s.permitted(u, KINDS[kind][0]), "Нет права публикации этого профиля", 403)
        owner = d.get("owner_id") or None
        warehouse = d.get("warehouse_id") or None
        s.scope(u, owner, warehouse)
        need(
            owner is not None or not u["owners"],
            "Общий профиль доступен только сотруднику с областью всех клиентов",
            403,
        )
        need(
            warehouse is not None or not u["warehouses"],
            "Общий профиль доступен только сотруднику с областью всех складов",
            403,
        )
        if owner:
            need(one(c, "SELECT id FROM owners WHERE id=?", (owner,)), "Клиент не найден")
        if warehouse:
            need(
                one(c, "SELECT id FROM warehouses WHERE id=?", (warehouse,)),
                "Склад не найден",
            )
        ident = d.get("id") or uid("profile_")
        old = one(c, "SELECT * FROM ops_profiles WHERE id=?", (ident,))
        need(not d.get("id") or old, "Профиль не найден", 404)
        if old:
            need(visible(u, old), "Чужой профиль", 403)
            need(
                old["kind"] == kind
                and old["owner_id"] == owner
                and old["warehouse_id"] == warehouse,
                "Область профиля не меняется; создайте отдельный профиль",
            )
            need(
                int(d.get("version", 0)) == old["version"],
                "Профиль уже изменён",
                409,
                "VERSION_CONFLICT",
            )
        code = str(d.get("code", "")).strip()
        name = str(d.get("name", "")).strip()
        reason = str(d.get("reason", "")).strip()
        need(
            re.fullmatch(r"[a-zA-Z0-9_-]{2,80}", code)
            and 2 <= len(name) <= 150
            and 3 <= len(reason) <= 2000,
            "Нужны код, название и основание публикации",
        )
        body = d.get("body")
        need(isinstance(body, dict), "Правила должны быть объектом")
        if kind == "fields":
            body = validate_fields(body)
            need(
                body["entity"] != "product" or warehouse is None,
                "Поля товара задаются для клиента без привязки к складу",
            )
        elif kind == "quality":
            from app.modules.quality.inspections import validate_policy

            body = validate_policy(body)
        elif kind == "packing":
            from app.modules.packing.policies import validate_policy

            body = validate_policy(s, c, u, owner, body)
        else:
            from app.modules.packing.policies import validate_instructions

            body = validate_instructions(body)
            for step in body["steps"]:
                if step["kind"] == "advertising":
                    product = s.product(c, u, step["product_id"])
                    need(
                        owner and product["owner_id"] == owner,
                        "Для рекламного вложения укажите клиента-владельца SKU",
                    )
                    need(
                        product["unit"] == "шт" and product["tracking"] in ("bulk", "lot"),
                        "Вложение — штучный количественный или партийный товар",
                    )
        category = str(d.get("category", "")).strip()
        channel = str(d.get("channel", "")).strip()
        priority = int(d.get("priority", 0))
        active = int(d.get("active", True) is True)
        need(
            len(category) <= 150 and len(channel) <= 100 and -100 <= priority <= 100,
            "Некорректный контекст профиля",
        )
        revision = old["current_revision"] + 1 if old else 1
        version_id = uid("policy_")
        snapshot = {
            "kind": kind,
            "code": code,
            "name": name,
            "owner_id": owner,
            "warehouse_id": warehouse,
            "category": category,
            "channel": channel,
            "priority": priority,
            "active": bool(active),
            "body": body,
            "reason": reason,
        }
        serialized = dumps(snapshot)
        digest = hashlib.sha256(serialized.encode()).hexdigest()
        if active:
            for other in records(
                c, "SELECT * FROM ops_profiles WHERE kind=? AND active=1", (kind,)
            ):
                if other["id"] == ident or any(
                    other[key] != value
                    for key, value in [
                        ("owner_id", owner),
                        ("warehouse_id", warehouse),
                        ("category", category),
                        ("channel", channel),
                        ("priority", priority),
                    ]
                ):
                    continue
                v = read_version(
                    c,
                    one(
                        c,
                        "SELECT id FROM ops_profile_versions WHERE profile_id=? AND revision=?",
                        (other["id"], other["current_revision"]),
                    )["id"],
                )["snapshot"]["body"]
                overlaps = (
                    body.get("entity") == v.get("entity")
                    if kind == "fields"
                    else bool(set(body["stages"]) & set(v["stages"]))
                    if kind in ("quality", "instructions")
                    else True
                )
                need(
                    not overlaps,
                    "В этом контексте уже есть действующий равноприоритетный профиль. Измените его версию или задайте другой приоритет.",
                    409,
                    "OPS_PROFILE_AMBIGUOUS",
                )
        values = (code, name, category, channel, priority, active, revision, now())
        if old:
            c.execute(
                "UPDATE ops_profiles SET code=?,name=?,category=?,channel=?,priority=?,active=?,current_revision=?,updated=?,version=version+1 WHERE id=?",
                values + (ident,),
            )
        else:
            c.execute(
                "INSERT INTO ops_profiles(code,name,category,channel,priority,active,current_revision,updated,id,kind,owner_id,warehouse_id)VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                values + (ident, kind, owner, warehouse),
            )
        c.execute(
            "INSERT INTO ops_profile_versions VALUES(?,?,?,?,?,?,?)",
            (version_id, ident, revision, serialized, digest, u["id"], now()),
        )
        s.event(
            c,
            u,
            a,
            ident,
            owner or "",
            warehouse or "",
            {"revision": revision, "sha256": digest, "reason": reason},
        )
        return {
            "id": ident,
            "version_id": version_id,
            "revision": revision,
            "sha256": digest,
        }
    if a == "catalog.custom.save":
        product = s.product(c, u, d.get("id"))
        need(
            product["version"] == int(d.get("version", -1)),
            "Карточка товара изменена",
            409,
            "VERSION_CONFLICT",
        )
        attrs = json.loads(product["attributes"])
        schema = select(
            c,
            "fields",
            product["owner_id"],
            category=str(attrs.get("category", "")),
            entity="product",
        )
        need(schema, "Для категории не опубликовано описание полей", 409)
        attrs["custom"] = validate_values(schema["snapshot"]["body"], d.get("custom", {}))
        reason = str(d.get("reason", "")).strip()
        need(3 <= len(reason) <= 2000, "Укажите основание")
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
            details={
                "schema": snapshot_ref(schema),
                "fields": list(attrs["custom"]),
                "reason": reason,
            },
        )
        return {"id": product["id"], "version": product["version"] + 1}
    if a == "catalog.measure":
        product = s.product(c, u, d.get("id"))
        need(
            int(d.get("version", 0)) == product["version"],
            "Товар изменён",
            409,
            "VERSION_CONFLICT",
        )
        weight = dec(d.get("weight_g"))
        need(weight > 0, "Укажите фактический вес")
        raw_dimensions = {key: dec(d.get(key, 0)) for key in ("length_mm", "width_mm", "height_mm")}
        need(
            all(x == x.to_integral() for x in raw_dimensions.values()),
            "Габариты задаются целыми миллиметрами",
        )
        dimensions = {key: int(value) for key, value in raw_dimensions.items()}
        need(
            all(0 < value <= 100000 for value in dimensions.values()),
            "Укажите три положительных габарита в миллиметрах",
        )
        reason = str(d.get("reason", "")).strip()
        need(3 <= len(reason) <= 2000, "Укажите метод или основание измерения")
        need(
            d.get("source", "manual") == "manual",
            "Автоматический источник требует реального адаптера оборудования",
        )
        evidence = media_evidence(s, c, u, "product", product["id"], d.get("photo_ids", []))
        c.execute(
            "UPDATE products SET weight_g=?,length_mm=?,width_mm=?,height_mm=?,version=version+1 WHERE id=?",
            (
                qty(weight),
                dimensions["length_mm"],
                dimensions["width_mm"],
                dimensions["height_mm"],
                product["id"],
            ),
        )
        current = s.product(c, u, product["id"])
        ident = measurement(s, c, u, current, product, "manual", reason, evidence)
        s.event(
            c,
            u,
            a,
            product["id"],
            product["owner_id"],
            details={"measurement_id": ident, "reason": reason},
        )
        return {
            "id": product["id"],
            "measurement_id": ident,
            "version": current["version"],
        }
    if a in ("receipt.fields.save", "order.fields.save"):
        doc = s.get(c, "documents", d.get("id"), u)
        need(doc["kind"] == a.split(".")[0], "Неверный вид документа")
        need(
            doc["version"] == int(d.get("version", 0)),
            "Документ изменён",
            409,
            "VERSION_CONFLICT",
        )
        need(
            doc["status"] not in ("completed", "shipped", "canceled", "partially_shipped"),
            "Документ уже завершён или передаётся",
            409,
        )
        body = json.loads(doc["body"])
        binding = body.get("_ops", {}).get("fields")
        need(binding, "В документе нет опубликованного описания полей")
        schema = read_version(c, binding["version_id"])
        body["custom"] = validate_values(schema["snapshot"]["body"], d.get("custom", {}))
        s.save_doc(c, doc, body)
        s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {"fields": list(body["custom"]), "schema_sha256": schema["sha256"]},
        )
        return {"id": doc["id"]}
    need(False, "Неизвестная операция профиля")


def browse(s, user, kind=None):
    with s.db.connect() as c:
        from app.modules.workforce.staff import fresh

        u = fresh(s, c, user)
        allowed = {
            key
            for key, (_, perms) in KINDS.items()
            if any(s.permitted(u, perm) for perm in perms) or s.permitted(u, KINDS[key][0])
        }
        need(allowed, "Нет доступа к технологическим профилям", 403)
        need(kind is None or kind in allowed, "Нет доступа к этому виду профиля", 403)
        items = []
        for row in records(c, "SELECT * FROM ops_profiles ORDER BY kind,name,id"):
            if row["kind"] not in allowed or kind and row["kind"] != kind or not visible(u, row):
                continue
            row["current"] = read_version(
                c,
                one(
                    c,
                    "SELECT id FROM ops_profile_versions WHERE profile_id=? AND revision=?",
                    (row["id"], row["current_revision"]),
                )["id"],
            )
            items.append(row)
        return {
            "items": items,
            "kinds": sorted(allowed),
            "can_publish": {key: s.permitted(u, KINDS[key][0]) for key in allowed},
        }


def product_history(s, user, ident):
    with s.db.connect() as c:
        from app.modules.workforce.staff import fresh

        u = fresh(s, c, user)
        need(s.permitted(u, "products.read"), "Нет доступа к товару", 403)
        p = s.product(c, u, ident)
        schema = select(
            c,
            "fields",
            p["owner_id"],
            category=str(json.loads(p["attributes"]).get("category", "")),
            entity="product",
        )
        rows = records(
            c,
            "SELECT * FROM product_measurements WHERE product_id=? ORDER BY revision DESC",
            (ident,),
        )
        for row in rows:
            row["evidence"] = json.loads(row["evidence"])
        return {
            "product_id": ident,
            "measurements": rows,
            "fields_schema": schema["snapshot"]["body"] if schema else None,
            "fields_schema_version": snapshot_ref(schema) if schema else None,
        }


def fields_for_context(s, user, d):
    from app.modules.workforce.staff import fresh
    from app.shared.document_permissions import DOC_READ

    with s.db.connect() as c:
        u = fresh(s, c, user)
        if d.get("document_id"):
            doc = s.get(c, "documents", d["document_id"], u)
            need(
                doc["kind"] in ("receipt", "order") and s.permitted(u, DOC_READ[doc["kind"]]),
                "Нет доступа к полям документа",
                403,
            )
            body = json.loads(doc["body"])
            reference = body.get("_ops", {}).get("fields")
            schema = read_version(c, reference["version_id"]) if reference else None
            return {
                "schema": schema["snapshot"]["body"] if schema else None,
                "reference": reference,
                "values": body.get("custom", {}),
                "version": doc["version"],
            }
        entity = d.get("entity")
        need(entity in ("product", "receipt", "order"), "Выберите объект")
        need(
            s.permitted(
                u,
                {
                    "product": "products.write",
                    "receipt": "receipt.write",
                    "order": "order.write",
                }[entity],
            ),
            "Нет доступа к описанию полей",
            403,
        )
        owner = d.get("owner_id")
        wh = d.get("warehouse_id") or None
        s.scope(u, owner, wh)
        need(one(c, "SELECT id FROM owners WHERE id=?", (owner,)), "Выберите владельца")
        schema = select(
            c,
            "fields",
            owner,
            wh if entity != "product" else None,
            str(d.get("category", "")),
            entity=entity,
        )
        return {
            "schema": schema["snapshot"]["body"] if schema else None,
            "reference": snapshot_ref(schema) if schema else None,
        }
