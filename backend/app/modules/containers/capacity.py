"""Versioned measured envelopes and aggregate limits for nested handling units.

Dimensions are necessary geometric bounds, not a 3D packing solver. Missing
measurements stay unknown; a declared limit never treats an unknown tare as zero.
"""

import hashlib, json
from app.infrastructure.persistence.sqlite import (
    one,
    records,
    dumps,
    uid,
    now,
    dec,
    qty,
)
from app.shared.errors import need, AppError


def digest(value):
    return hashlib.sha256(dumps(value).encode()).hexdigest()


def dimensions(value):
    if value in (None, [], ""):
        return None
    need(
        isinstance(value, list) and len(value) == 3,
        "Нужны три наружных/внутренних размера в мм",
    )
    result = []
    for item in value:
        need(
            not isinstance(item, bool) and str(item).isdigit() and 0 < int(item) <= 1000000,
            "Размеры задаются целыми положительными миллиметрами",
        )
        result.append(int(item))
    return result


def optional_number(value, integer=False):
    if value in (None, ""):
        return None
    need(not isinstance(value, bool), "Неверное числовое ограничение")
    number = dec(value)
    need(number >= 0, "Ограничение не может быть отрицательным")
    if integer:
        need(
            number == number.to_integral_value() and number <= 100000,
            "Лимит мест/вложений задаётся целым числом до 100000",
        )
        return int(number)
    return qty(number)


def normalize(body):
    need(isinstance(body, dict), "Укажите параметры тары")
    result = {
        key: optional_number(body.get(key), key in ("max_parcels", "max_children"))
        for key in ("tare_g", "max_gross_g", "max_parcels", "max_children")
    }
    result.update({key: dimensions(body.get(key)) for key in ("outer_mm", "inner_mm")})
    if result["outer_mm"] and result["inner_mm"]:
        need(
            all(a <= b for a, b in zip(sorted(result["inner_mm"]), sorted(result["outer_mm"]))),
            "Внутренние размеры не могут превышать наружные",
        )
    if result["max_gross_g"] is not None and result["tare_g"] is not None:
        need(
            dec(result["tare_g"]) <= dec(result["max_gross_g"]),
            "Масса пустой тары превышает допустимый брутто",
        )
    return result


def latest(c, table, column, ident):
    row = one(
        c,
        "SELECT * FROM " + table + " WHERE " + column + "=? ORDER BY revision DESC LIMIT 1",
        (ident,),
    )
    if row:
        row["snapshot"] = json.loads(row["snapshot"])
        need(
            digest(row["snapshot"]) == row["sha256"],
            "Контрольная сумма параметров изменена",
            409,
        )
    return row


def root(c, ident):
    seen = set()
    while True:
        need(ident not in seen and len(seen) < 500, "Повреждена иерархия тары", 409)
        seen.add(ident)
        row = one(c, "SELECT id,parent_id FROM handling_units WHERE id=?", (ident,))
        need(row, "Тара не найдена", 404)
        if not row["parent_id"]:
            return ident
        ident = row["parent_id"]


def touch(c, ident):
    seen = set()
    while ident:
        need(ident not in seen and len(seen) < 500, "Повреждена иерархия тары", 409)
        seen.add(ident)
        row = one(c, "SELECT parent_id FROM handling_units WHERE id=?", (ident,))
        need(row, "Тара не найдена", 404)
        c.execute(
            "UPDATE handling_units SET version=version+1,updated=? WHERE id=?",
            (now(), ident),
        )
        ident = row["parent_id"]


def parcel_dimensions(c, parcel):
    measured = latest(c, "parcel_envelopes", "parcel_id", parcel["parcel_id"])
    if measured:
        return measured["snapshot"]["outer_mm"]
    body = json.loads(parcel["body"]) if isinstance(parcel["body"], str) else parcel["body"]
    return (
        body.get("material_consumption", {})
        .get("snapshot", {})
        .get("package_envelope", {})
        .get("outer_mm")
    )


def inspect(s, c, u, ident):
    from app.modules.containers.containers import subtree, members, full_scope

    nodes = subtree(c, root(c, ident))
    full_scope(s, c, u, nodes)
    parcels = members(c, nodes)
    loads = {}
    issues = []
    for node in reversed(nodes):
        spec = latest(c, "handling_unit_specs", "unit_id", node["id"])
        limits = spec["snapshot"]["capacity"] if spec else normalize({})
        children = [x for x in nodes if x["parent_id"] == node["id"]]
        direct = [x for x in parcels if x["unit_id"] == node["id"]]
        unknown = []
        mass = dec(limits["tare_g"] or 0)
        volume = 0
        envelopes = []
        count = 0
        if limits["tare_g"] is None:
            unknown.append(node["barcode"])
        for parcel in direct:
            mass += dec(parcel["weight_g"])
            count += parcel["boxes"]
            dims = parcel_dimensions(c, parcel)
            envelopes.append((parcel["barcode"], dims))
        for child in children:
            load = loads[child["id"]]
            mass += load["_mass"]
            count += load["parcel_count"]
            unknown.extend(load["unknown_mass"])
            envelopes.append((child["barcode"], load["limits"]["outer_mm"]))

        def issue(code, message):
            issues.append(
                {
                    "unit_id": node["id"],
                    "barcode": node["barcode"],
                    "code": code,
                    "message": message,
                }
            )

        if limits["max_gross_g"] is not None:
            if unknown:
                issue(
                    "UNIT_WEIGHT_UNKNOWN",
                    "Для лимита брутто измерьте массу пустой тары: " + ", ".join(unknown[:5]),
                )
            elif mass > dec(limits["max_gross_g"]):
                issue(
                    "UNIT_WEIGHT_EXCEEDED",
                    "Превышена допустимая масса грузовой единицы",
                )
        if limits["max_parcels"] is not None and count > limits["max_parcels"]:
            issue(
                "UNIT_PARCELS_EXCEEDED",
                "Превышен лимит коробок, включая вложенные единицы",
            )
        if limits["max_children"] is not None and len(children) > limits["max_children"]:
            issue(
                "UNIT_CHILDREN_EXCEEDED",
                "Превышен лимит непосредственно вложенной тары",
            )
        for code, dims in envelopes:
            if limits["inner_mm"]:
                if not dims:
                    issue(
                        "UNIT_DIMENSIONS_UNKNOWN",
                        "Не измерены наружные размеры вложения " + code,
                    )
                elif not all(a <= b for a, b in zip(sorted(dims), sorted(limits["inner_mm"]))):
                    issue(
                        "UNIT_DIMENSIONS_EXCEEDED",
                        "Вложение " + code + " не проходит по габаритам",
                    )
            if dims:
                volume += dims[0] * dims[1] * dims[2]
        if (
            limits["inner_mm"]
            and volume > limits["inner_mm"][0] * limits["inner_mm"][1] * limits["inner_mm"][2]
        ):
            issue(
                "UNIT_VOLUME_EXCEEDED",
                "Суммарный наружный объём вложений превышает внутренний объём тары",
            )
        loads[node["id"]] = {
            "_mass": mass,
            "gross_g": None if unknown else format(mass.normalize(), "f"),
            "known_mass_g": format(mass.normalize(), "f"),
            "unknown_mass": unknown,
            "parcel_count": count,
            "direct_children": len(children),
            "occupied_volume_mm3": str(volume),
            "limits": limits,
            "spec_revision": spec["revision"] if spec else None,
        }
    for value in loads.values():
        value.pop("_mass")
    return {
        "root_id": nodes[0]["id"],
        "loads": loads,
        "issues": issues,
        "safe_with_declared_limits": not issues,
        "geometry_is_necessary_not_3d_solver": True,
    }


def validate(s, c, u, ident):
    result = inspect(s, c, u, ident)
    if result["issues"]:
        first = result["issues"][0]
        raise AppError(first["barcode"] + ": " + first["message"], 409, first["code"])
    return result


def command(s, c, u, a, d):
    from app.modules.containers.containers import unit

    if a == "container.capacity.save":
        row = unit(s, c, u, d.get("id"), d.get("version", -1))
        need(d.get("barcode") == row["barcode"], "Сканируйте код тары", 409)
        need(
            d.get("physical_confirmed") is True,
            "Подтвердите физическую проверку параметров",
        )
        why = str(d.get("reason", "")).strip()
        need(3 <= len(why) <= 2000, "Укажите основание")
        capacity = normalize(d.get("capacity"))
        revision = (latest(c, "handling_unit_specs", "unit_id", row["id"]) or {}).get(
            "revision", 0
        ) + 1
        snapshot = {
            "capacity": capacity,
            "reason": why,
            "source": "manual",
            "unit_id": row["id"],
            "barcode": row["barcode"],
        }
        ident = uid("huspec_")
        c.execute(
            "INSERT INTO handling_unit_specs VALUES(?,?,?,?,?,?,?)",
            (
                ident,
                row["id"],
                revision,
                dumps(snapshot),
                digest(snapshot),
                u["id"],
                now(),
            ),
        )
        touch(c, row["id"])
        result = inspect(s, c, u, row["id"])
        s.event(
            c,
            u,
            a,
            row["id"],
            row["owner_id"] or "",
            row["warehouse_id"],
            {
                "revision": revision,
                "reason": why,
                "issues": result["issues"],
                "stock_changed": False,
            },
        )
        return {"id": row["id"], "revision": revision, "issues": result["issues"]}
    if a == "container.parcel.measure":
        parcel = one(c, "SELECT * FROM parcels WHERE id=?", (d.get("parcel_id"),))
        need(parcel, "Коробка не найдена", 404)
        doc = s.get(c, "documents", parcel["order_id"], u)
        need(
            parcel["status"] in ("printed", "verified"),
            "Измеряются ещё не отгруженные закрытые коробки",
            409,
        )
        need(
            d.get("barcode") == parcel["barcode"] and d.get("physical_confirmed") is True,
            "Сканируйте код и подтвердите измерение",
        )
        dims = dimensions(d.get("outer_mm"))
        need(dims, "Укажите наружные размеры")
        why = str(d.get("reason", "")).strip()
        need(3 <= len(why) <= 2000, "Укажите основание")
        revision = (latest(c, "parcel_envelopes", "parcel_id", parcel["id"]) or {}).get(
            "revision", 0
        ) + 1
        snapshot = {
            "parcel_id": parcel["id"],
            "outer_mm": dims,
            "source": "manual",
            "reason": why,
            "weight_g_unchanged": parcel["weight_g"],
        }
        ident = uid("envelope_")
        c.execute(
            "INSERT INTO parcel_envelopes VALUES(?,?,?,?,?,?,?)",
            (
                ident,
                parcel["id"],
                revision,
                dumps(snapshot),
                digest(snapshot),
                u["id"],
                now(),
            ),
        )
        member = one(
            c,
            "SELECT unit_id FROM handling_unit_members WHERE parcel_id=? AND active=1",
            (parcel["id"],),
        )
        issues = []
        if member:
            touch(c, member["unit_id"])
            issues = inspect(s, c, u, member["unit_id"])["issues"]
        s.event(
            c,
            u,
            a,
            parcel["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {
                "revision": revision,
                "reason": why,
                "issues": issues,
                "stock_changed": False,
            },
        )
        return {"id": ident, "revision": revision, "issues": issues}
    need(False, "Неизвестная операция параметров тары")
