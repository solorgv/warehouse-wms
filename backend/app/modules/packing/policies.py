"""Frozen package rules and actual/normative material accounting.

Materials are consumed when a physical place is closed, not when a whole order
eventually commits. Reopening/cancelling never invents returned consumables.
Geometry checks are necessary bounds; the packer confirms physical fit.
"""

import json, hashlib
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
from app.modules.catalog.operating_profiles import read_version, select, snapshot_ref


def material_eligible(product, stock, raise_error=True):
    from datetime import date, timedelta

    valid = (
        not stock["expiry"]
        or stock["expiry"] >= (date.today() + timedelta(days=product["min_days"])).isoformat()
    )
    if raise_error:
        need(
            valid,
            "Истёк допустимый срок упаковочного материала",
            409,
            "PACK_MATERIAL_EXPIRED",
        )
    return valid


def entries_for_place(place):
    totals = {}
    for scan in place["scans"]:
        for allocation in scan["allocations"]:
            totals[allocation["stock_id"]] = totals.get(allocation["stock_id"], dec(0)) + dec(
                allocation["quantity"]
            )
    return [{"stock_id": key, "quantity": qty(amount)} for key, amount in totals.items()]


def verify_closed_place(c, doc, place, rules):
    pids = {
        allocation["product_id"] for scan in place["scans"] for allocation in scan["allocations"]
    }
    if not any(pid in rules for pid in pids):
        return
    ident = place.get("material_consumption_id")
    need(
        ident,
        "У закрытого места нет документа расхода и контроля упаковки",
        409,
        "PACK_MATERIAL_PROOF_REQUIRED",
    )
    record = read_consumption(c, ident)
    snapshot = record["snapshot"]
    need(
        record["document_id"] == doc["id"],
        "Документ расхода относится к другому заказу",
        409,
    )
    if place.get("previous_parcel_id") and place.get("inherited_closed"):
        previous = one(
            c,
            "SELECT body FROM parcels WHERE id=? AND order_id=?",
            (place["previous_parcel_id"], doc["id"]),
        )
        need(
            previous
            and json.loads(previous["body"]).get("material_consumption", {}).get("id") == ident,
            "Нет исходного документа закрытого места",
            409,
        )
    else:
        need(
            record["place_id"] == place["id"] and record["revision"] == place["revision"],
            "Место менялось после контроля упаковки",
            409,
            "PACK_MATERIAL_PROOF_REQUIRED",
        )
    expected = {row["stock_id"]: dec(row["quantity"]) for row in entries_for_place(place)}
    actual = {}
    for row in snapshot["goods"]:
        actual[row["stock_id"]] = actual.get(row["stock_id"], dec(0)) + dec(row["quantity"])
    need(
        expected == actual
        and str(place["weight_g"]) == str(snapshot["checks"][0]["observed_weight_g"]),
        "Состав или вес отличается от контроля упаковки",
        409,
        "PACK_MATERIAL_PROOF_REQUIRED",
    )


def validate_policy(s, c, u, owner, body):
    materials = body.get("materials", [])
    need(
        isinstance(materials, list) and 1 <= len(materials) <= 100,
        "Добавьте от 1 до 100 допустимых упаковок",
    )
    result = []
    seen = set()
    for material in materials:
        pid = material.get("product_id")
        product = s.product(c, u, pid)
        need(
            product["type"] == "pack" and product["unit"] == "шт",
            "Основная упаковка — штучный упаковочный материал",
        )
        need(pid not in seen, "Упаковка повторяется")
        seen.add(pid)
        dims = {
            key: int(material.get(key, 0))
            for key in ("inner_length_mm", "inner_width_mm", "inner_height_mm")
        }
        need(
            all(0 < value <= 100000 for value in dims.values()),
            "Укажите внутренние габариты упаковки",
        )
        tare = dec(material.get("tare_g", 0))
        maximum = positive(material.get("max_weight_g"))
        need(0 <= tare < maximum, "Масса тары должна быть меньше предельной")
        result.append(
            {
                "product_id": pid,
                **dims,
                "tare_g": qty(tare),
                "max_weight_g": qty(maximum),
            }
        )
    tolerance = body.get("tolerance", {})
    absolute = dec(tolerance.get("absolute_g", 5))
    percent = dec(tolerance.get("percent", 3))
    need(0 <= absolute <= 100000 and 0 <= percent <= 100, "Некорректный допуск веса")
    fill = dec(body.get("max_fill_ratio", "1"))
    need(0 < fill <= 1, "Коэффициент заполнения — от 0 до 1")
    norms = body.get("norms", [])
    need(
        isinstance(norms, list) and len(norms) <= 100,
        "Слишком много расходных материалов",
    )
    normalized = []
    seen = set()
    for line in norms:
        product = s.product(c, u, line.get("product_id"))
        need(
            product["type"] == "pack",
            "Расходник должен иметь тип упаковочного материала",
        )
        basis = line.get("basis", "per_place")
        mode = line.get("mode", "norm")
        need(
            basis in ("per_place", "per_item") and mode in ("norm", "fact"),
            "Неверный способ расчёта расхода",
        )
        key = (product["id"], basis)
        need(key not in seen, "Повторная норма")
        seen.add(key)
        amount = positive(line.get("quantity"))
        need(
            product["unit"] != "шт" or amount == amount.to_integral(),
            "Штучный расходник учитывается целым количеством",
        )
        normalized.append(
            {
                "product_id": product["id"],
                "basis": basis,
                "mode": mode,
                "quantity": qty(amount),
            }
        )
    return {
        "materials": result,
        "tolerance": {"absolute_g": qty(absolute), "percent": qty(percent)},
        "max_fill_ratio": qty(fill),
        "allow_unknown_weight": body.get("allow_unknown_weight") is True,
        "allow_unknown_dimensions": body.get("allow_unknown_dimensions") is True,
        "norms": normalized,
    }


def validate_instructions(body):
    stages = body.get("stages", ["packing"])
    need(
        isinstance(stages, list) and stages == ["packing"],
        "Инструкции этого профиля выполняются на этапе упаковки",
    )
    steps = body.get("steps", [])
    need(isinstance(steps, list) and 1 <= len(steps) <= 100, "Добавьте до 100 операций")
    seen = set()
    result = []
    for step in steps:
        import re

        code = step.get("code", "")
        name = str(step.get("name", "")).strip()
        kind = step.get("kind", "service")
        scope = step.get("scope", "order")
        need(
            isinstance(code, str)
            and re.fullmatch(r"[a-z][a-z0-9_]{1,63}", code)
            and code not in seen
            and 2 <= len(name) <= 180,
            "Нужны уникальный код и название операции",
        )
        seen.add(code)
        need(
            kind in ("service", "print", "advertising") and scope in ("order", "product", "place"),
            "Выберите вид и область операции",
        )
        sop = str(step.get("sop", "")).strip()
        need(3 <= len(sop) <= 10000, "Укажите порядок выполнения")
        item = {
            "code": code,
            "name": name,
            "kind": kind,
            "scope": scope,
            "sop": sop,
            "required": step.get("required", True) is True,
            "photo_required": step.get("photo_required") is True,
        }
        if kind == "print":
            template = str(step.get("template", "")).strip()
            need(1 <= len(template) <= 10000, "Укажите текст печатной формы")
            item["template"] = template
        if kind == "advertising":
            need(
                isinstance(step.get("product_id"), str),
                "Укажите SKU рекламного вложения",
            )
            item["product_id"] = step["product_id"]
            item["quantity"] = qty(positive(step.get("quantity", 1)))
        result.append(item)
    return {"stages": stages, "steps": result}


def capture(c, doc):
    body = json.loads(doc["body"]) if isinstance(doc["body"], str) else doc["body"]
    bound = body.get("_ops", {}).get("packing", {})
    result = {}
    for line in body.get("lines", []):
        pid = line["product_id"]
        if pid in bound:
            result[pid] = bound[pid]
            continue
        product = one(c, "SELECT attributes FROM products WHERE id=?", (pid,))
        if product:
            category = str(json.loads(product["attributes"]).get("category", ""))
            version = select(
                c,
                "packing",
                doc["owner_id"],
                doc["warehouse_id"],
                category,
                str(body.get("channel", "")),
            )
            if version:
                result[pid] = snapshot_ref(version)
    return result


def content(s, c, u, allocations):
    result = []
    for entry in allocations:
        stock = s.get(c, "stock", entry["stock_id"], u)
        product = s.product(c, u, stock["product_id"])
        result.append(
            {
                "stock_id": stock["id"],
                "product_id": product["id"],
                "quantity": qty(entry["quantity"]),
                "sku": product["sku"],
                "unit": product["unit"],
                "product_version": product["version"],
                "measurement": one(
                    c,
                    "SELECT id,revision,source FROM product_measurements WHERE product_id=? ORDER BY revision DESC LIMIT 1",
                    (product["id"],),
                ),
                "weight_g": product["weight_g"],
                "length_mm": product["length_mm"],
                "width_mm": product["width_mm"],
                "height_mm": product["height_mm"],
            }
        )
    return result


def material_options(c, rules, pids):
    versions = [
        read_version(c, reference["version_id"]) for pid, reference in rules.items() if pid in pids
    ]
    unique = {row["id"]: row for row in versions}
    versions = list(unique.values())
    common = None
    for version in versions:
        ids = {x["product_id"] for x in version["snapshot"]["body"]["materials"]}
        common = ids if common is None else common & ids
    return versions, common or set()


def plan(s, c, u, doc, entries, rules, observed, data, additional=None):
    goods = content(s, c, u, entries)
    versions, allowed = material_options(c, rules, {x["product_id"] for x in goods})
    if not versions:
        return None
    stock = s.get(c, "stock", data.get("material_stock_id"), u)
    need(
        stock["warehouse_id"] == doc["warehouse_id"] and stock["product_id"] in allowed,
        "Упаковка не разрешена всеми профилями товаров этого места",
        409,
        "PACK_MATERIAL_NOT_ALLOWED",
    )
    product = s.product(c, u, stock["product_id"])
    code = str(data.get("material_barcode", "")).rstrip("\r\n")
    need(
        s.barcode_match(product, stock, code) == 1,
        "Сканируйте базовую единицу выбранной упаковки",
        409,
        "PACK_MATERIAL_BARCODE",
    )
    location = s.get(c, "locations", stock["location_id"], u)
    need(
        data.get("material_location_barcode") == location["code"],
        "Подтвердите фактический адрес упаковочного материала",
        409,
        "PACK_MATERIAL_LOCATION",
    )
    need(
        stock["quality"] == "useful"
        and stock["state"] == "stock"
        and not location["blocked"]
        and location["kind"] != "virtual",
        "Упаковочный материал недоступен",
        409,
    )
    material_eligible(product, stock)
    needs = {stock["product_id"]: {"quantity": dec(1), "mode": "fact", "primary": True}}
    checks = []
    for version in versions:
        policy = version["snapshot"]["body"]
        material = next(x for x in policy["materials"] if x["product_id"] == stock["product_id"])
        box_dims = sorted(
            material[key] for key in ("inner_length_mm", "inner_width_mm", "inner_height_mm")
        )
        volume = dec(0)
        expected = dec(material["tare_g"])
        unknown_weight = []
        unknown_dimensions = []
        for row in goods + (additional or []):
            weight = dec(row["weight_g"])
            dims = [row[key] for key in ("length_mm", "width_mm", "height_mm")]
            amount = dec(row["quantity"])
            need(
                weight > 0 or policy["allow_unknown_weight"],
                "Для товара " + row["sku"] + " нет подтверждённого веса",
                409,
                "PACK_WEIGHT_UNKNOWN",
            )
            need(
                all(dims) or policy["allow_unknown_dimensions"],
                "Для товара " + row["sku"] + " не заполнены габариты",
                409,
                "PACK_DIMENSIONS_UNKNOWN",
            )
            expected += weight * amount
            if not weight:
                unknown_weight.append(row["sku"])
            if not all(dims):
                unknown_dimensions.append(row["sku"])
            if all(dims):
                need(
                    all(a <= b for a, b in zip(sorted(dims), box_dims)),
                    "Товар " + row["sku"] + " не помещается в упаковку",
                    409,
                    "PACK_DIMENSIONS_CONFLICT",
                )
                volume += amount * dims[0] * dims[1] * dims[2]
        need(
            volume <= dec(box_dims[0] * box_dims[1] * box_dims[2]) * dec(policy["max_fill_ratio"]),
            "Превышен допустимый объём упаковки",
            409,
            "PACK_VOLUME_CONFLICT",
        )
        need(
            observed <= dec(material["max_weight_g"]),
            "Превышена допустимая масса упаковки",
            409,
            "PACK_SAFE_WEIGHT_EXCEEDED",
        )
        tolerance = max(
            dec(policy["tolerance"]["absolute_g"]),
            expected * dec(policy["tolerance"]["percent"]) / 100,
        )
        need(
            bool(unknown_weight) or abs(observed - expected) <= tolerance,
            "Фактический вес вне допуска: ожидается "
            + qty(expected)
            + " г, допуск ±"
            + qty(tolerance)
            + " г",
            409,
            "PACK_WEIGHT_CONFLICT",
        )
        checks.append(
            {
                "policy": snapshot_ref(version),
                "expected_weight_g": None if unknown_weight else qty(expected),
                "tolerance_g": None if unknown_weight else qty(tolerance),
                "observed_weight_g": qty(observed),
                "volume_mm3": format(volume.normalize(), "f"),
                "unknown_weight_skus": unknown_weight,
                "unknown_dimensions_skus": unknown_dimensions,
            }
        )
        applicable = sum(
            (
                dec(x["quantity"])
                for x in goods
                if rules.get(x["product_id"], {}).get("version_id") == version["id"]
            ),
            dec(0),
        )
        for norm in policy["norms"]:
            amount = dec(norm["quantity"]) * (applicable if norm["basis"] == "per_item" else 1)
            previous = needs.get(norm["product_id"])
            need(
                not previous or not previous.get("primary"),
                "Основная упаковка не дублируется в нормах",
            )
            entry = needs.setdefault(
                norm["product_id"],
                {
                    "quantity": dec(0),
                    "per_place": dec(0),
                    "per_item": dec(0),
                    "mode": norm["mode"],
                    "primary": False,
                },
            )
            need(
                entry["mode"] == norm["mode"],
                "Профили расходников противоречат друг другу",
                409,
                "PACK_MATERIAL_RULE_CONFLICT",
            )
            entry[norm["basis"]] = (
                max(entry[norm["basis"]], amount)
                if norm["basis"] == "per_place"
                else entry[norm["basis"]] + amount
            )
            entry["quantity"] = entry["per_place"] + entry["per_item"]
    consumption = [
        {
            "stock_id": stock["id"],
            "product_id": stock["product_id"],
            "quantity": "1",
            "mode": "fact",
            "primary": True,
        }
    ]
    scans = data.get("material_scans", [])
    need(
        isinstance(scans, list) and len(scans) <= 100,
        "Некорректный список фактических расходников",
    )
    for pid, item in needs.items():
        if item["primary"]:
            continue
        if item["mode"] == "fact":
            relevant = []
            for scan in scans:
                src = s.get(c, "stock", scan.get("stock_id"), u)
                if src["product_id"] != pid:
                    continue
                p = s.product(c, u, pid)
                loc = s.get(c, "locations", src["location_id"], u)
                need(
                    src["warehouse_id"] == doc["warehouse_id"]
                    and src["state"] == "stock"
                    and src["quality"] == "useful"
                    and not loc["blocked"]
                    and loc["kind"] != "virtual",
                    "Расходник недоступен",
                )
                need(
                    s.barcode_match(p, src, str(scan.get("barcode", ""))) == 1
                    and scan.get("location_barcode") == loc["code"],
                    "Подтвердите код и адрес расходника",
                    409,
                    "PACK_MATERIAL_BARCODE",
                )
                material_eligible(p, src)
                amount = positive(scan.get("quantity"))
                need(
                    p["unit"] != "шт" or amount == amount.to_integral(),
                    "Штучный материал расходуется целыми единицами",
                )
                relevant.append(
                    {
                        "stock_id": src["id"],
                        "product_id": pid,
                        "quantity": qty(amount),
                        "mode": "fact",
                        "primary": False,
                    }
                )
            need(
                relevant,
                "Сканируйте фактический расход материала " + pid,
                409,
                "PACK_MATERIAL_SCAN_REQUIRED",
            )
            consumption.extend(relevant)
        else:
            remaining = item["quantity"]
            p = s.product(c, u, pid)
            for src in records(
                c,
                "SELECT * FROM stock WHERE product_id=? AND warehouse_id=? AND quality='useful'AND state='stock'ORDER BY expiry,location_id,id",
                (pid, doc["warehouse_id"]),
            ):
                if not s.visible(u, src):
                    continue
                from app.modules.workforce.staff import location_allowed

                loc = one(c, "SELECT * FROM locations WHERE id=?", (src["location_id"],))
                if (
                    loc["blocked"]
                    or loc["kind"] == "virtual"
                    or not location_allowed(u, loc)
                    or not material_eligible(p, src, False)
                ):
                    continue
                take = min(remaining, max(dec(0), s.free(c, src["id"])))
                if p["unit"] == "шт":
                    take = take.to_integral_value(rounding="ROUND_FLOOR")
                if take > 0:
                    consumption.append(
                        {
                            "stock_id": src["id"],
                            "product_id": pid,
                            "quantity": qty(take),
                            "mode": "norm",
                            "primary": False,
                        }
                    )
                    remaining -= take
                if not remaining:
                    break
            need(
                not remaining,
                "Недостаточно доступного расходника " + p["name"],
                409,
                "PACK_MATERIAL_SHORTAGE",
            )
    need(
        all(
            s.get(c, "stock", scan.get("stock_id"), u)["product_id"]
            in {
                pid for pid, item in needs.items() if item["mode"] == "fact" and not item["primary"]
            }
            for scan in scans
        ),
        "В фактических сканах есть не предусмотренный профилем материал",
    )
    totals = {}
    for row in consumption:
        totals[row["stock_id"]] = totals.get(row["stock_id"], dec(0)) + dec(row["quantity"])
    for sid, amount in totals.items():
        need(
            s.free(c, sid) >= amount,
            "Упаковочный материал зарезервирован или отсутствует",
            409,
            "PACK_MATERIAL_SHORTAGE",
        )
    return {
        "schema": "packing-materials-v1",
        "goods": goods,
        "additional_contents": additional or [],
        "checks": checks,
        "materials": consumption,
        "material_name": product["name"],
        "package_envelope": {
            "outer_mm": [product[k] for k in ("length_mm", "width_mm", "height_mm")]
            if all(product[k] for k in ("length_mm", "width_mm", "height_mm"))
            else None,
            "product_id": product["id"],
            "product_version": product["version"],
        },
        "physical_fit_confirmed": data.get("physical_fit_confirmed") is True,
        "accounting": "Факт сканирования основной упаковки; дополнительные материалы — по указанному в профиле факту или норме",
    }


def consume(
    s,
    c,
    u,
    doc,
    entries,
    rules,
    weight,
    data,
    operation_key,
    place_id,
    revision=1,
    session_id=None,
    additional=None,
):
    existing = one(
        c,
        "SELECT id,snapshot,sha256 FROM packing_consumptions WHERE operation_key=?",
        (operation_key,),
    )
    if existing:
        return {
            "id": existing["id"],
            "sha256": existing["sha256"],
            "snapshot": json.loads(existing["snapshot"]),
        }
    snapshot = plan(s, c, u, doc, entries, rules, positive(weight), data, additional)
    if snapshot is None:
        return None
    need(
        snapshot["physical_fit_confirmed"],
        "Подтвердите фактическую укладку и закрытие места",
        409,
        "PACK_PHYSICAL_FIT_REQUIRED",
    )
    event = s.event(
        c,
        u,
        "packing.material.consume",
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {
            "place_id": place_id,
            "session_id": session_id,
            "revision": revision,
            "materials": snapshot["materials"],
            "source": "operator_scan_and_published_norms",
        },
    )
    movements = []
    for row in snapshot["materials"]:
        before = s.stock_remove(
            c,
            u,
            row["stock_id"],
            row["quantity"],
            event,
            "Расход упаковочного материала: " + row["mode"],
        )
        movements.append(
            {
                **row,
                "owner_id": before["owner_id"],
                "location_id": before["location_id"],
                "lot": before["lot"],
                "expiry": before["expiry"],
                "serial": before["serial"],
            }
        )
    snapshot.update(
        {
            "document_id": doc["id"],
            "place_id": place_id,
            "session_id": session_id,
            "revision": revision,
            "movements": movements,
            "consumed_by": u["id"],
            "consumed_at": now(),
            "automatically_reversed_on_cancel": False,
        }
    )
    serialized = dumps(snapshot)
    ident = uid("packmat_")
    digest = hashlib.sha256(serialized.encode()).hexdigest()
    c.execute(
        "INSERT INTO packing_consumptions VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            ident,
            doc["id"],
            session_id,
            operation_key,
            place_id,
            revision,
            serialized,
            digest,
            event,
            u["id"],
            now(),
        ),
    )
    return {"id": ident, "sha256": digest, "snapshot": snapshot}


def read_consumption(c, ident):
    row = one(c, "SELECT * FROM packing_consumptions WHERE id=?", (ident,))
    need(row, "Расход упаковки не найден", 404)
    need(
        hashlib.sha256(row["snapshot"].encode()).hexdigest() == row["sha256"],
        "Документ расхода изменён",
        409,
    )
    return {**row, "snapshot": json.loads(row["snapshot"])}


def page(s, user, document_id, session_id=None):
    with s.db.connect() as c:
        from app.modules.workforce.staff import fresh

        u = fresh(s, c, user)
        need(
            s.permitted(u, "pack.write") or s.permitted(u, "packing.profile.read"),
            "Нет доступа к упаковке",
            403,
        )
        doc = s.get(c, "documents", document_id, u)
        need(doc["kind"] == "order", "Выберите заказ")
        rules = capture(c, doc)
        session = None
        if session_id:
            session = one(
                c,
                "SELECT * FROM scan_sessions WHERE id=? AND document_id=? AND kind='packing'",
                (session_id, doc["id"]),
            )
            need(
                session and (session["user_id"] == u["id"] or s.permitted(u, "tsd.supervise")),
                "Чужая упаковочная сессия",
                403,
            )
            session["body"] = json.loads(session["body"])
            rules = session["body"].get("packing_rules", rules)
        versions = {ref["version_id"]: read_version(c, ref["version_id"]) for ref in rules.values()}
        material_ids = {
            material["product_id"]
            for version in versions.values()
            for material in version["snapshot"]["body"]["materials"]
        }
        material_ids |= {
            line["product_id"]
            for version in versions.values()
            for line in version["snapshot"]["body"]["norms"]
        }
        stocks = []
        for pid in sorted(material_ids):
            product = s.product(c, u, pid)
            for row in records(
                c,
                "SELECT * FROM stock WHERE product_id=? AND warehouse_id=? AND quality='useful'AND state='stock'",
                (pid, doc["warehouse_id"]),
            ):
                if not s.visible(u, row):
                    continue
                location = s.get(c, "locations", row["location_id"], u)
                from app.modules.workforce.staff import location_allowed

                if not location_allowed(u, location):
                    continue
                free = s.free(c, row["id"])
                if free > 0:
                    stocks.append(
                        {
                            "id": row["id"],
                            "product_id": pid,
                            "sku": product["sku"],
                            "name": product["name"],
                            "unit": product["unit"],
                            "location_code": location["code"],
                            "available": qty(free),
                            "primary": any(
                                pid
                                in {
                                    mat["product_id"]
                                    for mat in version["snapshot"]["body"]["materials"]
                                }
                                for version in versions.values()
                            ),
                        }
                    )
        history = []
        for row in records(
            c,
            "SELECT id,place_id,revision,created,sha256 FROM packing_consumptions WHERE document_id=? ORDER BY created,id",
            (doc["id"],),
        ):
            history.append(row)
        from app.modules.quality.inspections import bindings
        from datetime import datetime, timedelta

        quality_rules = (
            session["body"]["quality_rules"]
            if session and "quality_rules" in session["body"]
            else bindings(c, doc, json.loads(doc["body"]))
        )
        controls = []
        for pid, ref in quality_rules.items():
            product = s.product(c, u, pid)
            case = one(
                c,
                "SELECT * FROM quality_cases WHERE document_id=? AND stage='packing'AND product_id=? AND target_id=? AND profile_version_id=? AND status NOT IN('superseded','abandoned')ORDER BY case_index DESC LIMIT 1",
                (doc["id"], pid, pid, ref["version_id"]),
            )
            status = "needed"
            approved = "0"
            if case:
                status = "in_progress" if case["status"] == "in_progress" else "needed"
                if case["act_id"]:
                    act = one(
                        c,
                        "SELECT snapshot FROM quality_acts WHERE id=?",
                        (case["act_id"],),
                    )
                    facts = json.loads(act["snapshot"])
                    policy = json.loads(case["snapshot"])
                    used = sum(
                        (
                            dec(x["quantity"])
                            for x in records(
                                c,
                                "SELECT quantity FROM quality_uses WHERE act_id=?",
                                (case["act_id"],),
                            )
                        ),
                        dec(0),
                    )
                    approved = qty(max(dec(0), dec(policy["quantity"]) - used))
                    status = "failed" if facts["verdict"] != "pass" else "approved"
                    if now() > (
                        datetime.fromisoformat(facts["completed_at"])
                        + timedelta(minutes=policy["policy"]["max_age_minutes"])
                    ).isoformat(timespec="seconds") or policy["identity"][
                        "generation"
                    ] != json.loads(doc["body"]).get("packing_generation", 0):
                        status = "expired"
            controls.append(
                {
                    "product_id": pid,
                    "name": product["name"],
                    "status": status,
                    "approved_remaining": approved,
                    "case_id": case["id"] if case else None,
                }
            )
        return {
            "document_id": doc["id"],
            "rules": rules,
            "profiles": list(versions.values()),
            "materials": stocks,
            "consumptions": history,
            "norms_are_labeled": True,
            "hardware_scale_connected": False,
            "quality_controls": controls,
        }
