"""Blind physical counts of reusable units, their boxes and actual contents.

Counting never adjusts stock. Explicit witnessed resolution is a separate
protocol. Differences remain locked until independently resolved. Opening a box removes shipping
readiness and requires the normal repacking process after the count.
"""

import hashlib, json, secrets
from datetime import date
from html import escape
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
from app.modules.workforce.staff import fresh, checked_version, guard_location

ANALYTICS = ("lot", "expiry", "serial", "mark_raw", "quality", "state", "lpn")


def sha(value):
    return hashlib.sha256(dumps(value).encode()).hexdigest()


def reason(d):
    value = str(d.get("reason", "")).strip()
    need(3 <= len(value) <= 2000, "Укажите основание")
    return value


def guard(s, c, u, action, data):
    if action.startswith("unit_inventory."):
        return
    ident = data.get("id")
    case = one(c, "SELECT id FROM unit_inventories WHERE id=?", (ident,)) if ident else None
    if case:
        need(
            False,
            "Используйте отдельный процесс пересчёта грузовой единицы",
            409,
            "UNIT_INVENTORY_PROTOCOL",
        )
    if ident and action in (
        "product.save",
        "product.profile",
        "catalog.measure",
        "catalog.custom.save",
    ):
        for row in records(
            c,
            "SELECT i.snapshot FROM unit_inventories i JOIN documents d ON d.id=i.id WHERE d.status IN('counting','review')",
        ):
            need(
                not any(
                    line["product_id"] == ident
                    for parcel in json.loads(row["snapshot"])["parcels"]
                    for line in parcel["contents"]
                ),
                "Карточка товара зафиксирована в активном пересчёте тары",
                409,
                "UNIT_INVENTORY_LOCKED",
            )
    if ident and action in (
        "product.save",
        "product.profile",
        "catalog.measure",
        "catalog.custom.save",
    ):
        for row in records(
            c,
            "SELECT p.snapshot FROM unit_resolutions r JOIN unit_resolution_plans p ON p.resolution_id=r.id AND p.revision=r.revision WHERE r.status NOT IN('posted','abandoned')",
        ):
            need(
                ident not in json.loads(row["snapshot"])["products"],
                "Товар зафиксирован в физическом разборе",
                409,
                "UNIT_INVENTORY_LOCKED",
            )
    if ident and action == "location.save":
        need(
            not one(
                c,
                "SELECT inventory_id FROM inventory_locks WHERE location_id=?",
                (ident,),
            ),
            "Адрес зафиксирован активной инвентаризацией",
            409,
            "INVENTORY_LOCKED",
        )
    if ident and action == "container.parcel.measure":
        need(
            not one(
                c,
                "SELECT inventory_id FROM unit_inventory_parcel_locks WHERE parcel_id=?",
                (ident,),
            ),
            "Коробка зафиксирована пересчётом",
            409,
            "UNIT_INVENTORY_LOCKED",
        )
    units = set()
    if action.startswith("container."):
        units.update(x for x in (data.get("id"), data.get("parent_id")) if x)
        if data.get("parcel_id"):
            need(
                not one(
                    c,
                    "SELECT inventory_id FROM unit_inventory_parcel_locks WHERE parcel_id=?",
                    (data["parcel_id"],),
                ),
                "Коробка находится на пересчёте",
                409,
                "UNIT_INVENTORY_LOCKED",
            )
            units.update(
                x["unit_id"]
                for x in records(
                    c,
                    "SELECT unit_id FROM handling_unit_members WHERE parcel_id=? AND active=1",
                    (data["parcel_id"],),
                )
            )
    if action.startswith(("order.", "shipment.handover.", "pallet.", "parcel.")):
        order_ids = {ident} if action.startswith("order.") else set()
        parcel_ids = (
            data.get("parcel_ids", []) if isinstance(data.get("parcel_ids", []), list) else []
        )
        if action.startswith("parcel.") and ident:
            parcel_ids = parcel_ids + [ident]
        if data.get("barcode"):
            parcel = one(c, "SELECT id FROM parcels WHERE barcode=?", (data["barcode"],))
            if parcel:
                parcel_ids = parcel_ids + [parcel["id"]]
        for parcel_id in parcel_ids:
            need(
                not one(
                    c,
                    "SELECT inventory_id FROM unit_inventory_parcel_locks WHERE parcel_id=?",
                    (parcel_id,),
                ),
                "Коробка находится в пересчёте грузовой единицы",
                409,
                "UNIT_INVENTORY_LOCKED",
            )
            units.update(
                x["unit_id"]
                for x in records(
                    c,
                    "SELECT unit_id FROM handling_unit_members WHERE parcel_id=? AND active=1",
                    (parcel_id,),
                )
            )
        for order_id in order_ids:
            need(
                not one(
                    c,
                    "SELECT l.inventory_id FROM unit_inventory_parcel_locks l JOIN parcels p ON p.id=l.parcel_id WHERE p.order_id=?",
                    (order_id,),
                ),
                "Коробки заказа находятся на пересчёте",
                409,
                "UNIT_INVENTORY_LOCKED",
            )
            units.update(
                x["unit_id"]
                for x in records(
                    c,
                    "SELECT m.unit_id FROM handling_unit_members m JOIN parcels p ON p.id=m.parcel_id WHERE p.order_id=? AND m.active=1",
                    (order_id,),
                )
            )
    for ident in units:
        need(
            not one(
                c,
                "SELECT inventory_id FROM unit_inventory_locks WHERE unit_id=?",
                (ident,),
            ),
            "Грузовая единица находится на физическом пересчёте",
            409,
            "UNIT_INVENTORY_LOCKED",
        )


def load(s, c, u, ident, version=None):
    doc = s.get(c, "documents", ident, u)
    case = one(c, "SELECT * FROM unit_inventories WHERE id=?", (ident,))
    need(case and doc["kind"] == "inventory", "Пересчёт грузовой единицы не найден", 404)
    doc["body"] = json.loads(doc["body"])
    case["snapshot"] = json.loads(case["snapshot"])
    need(sha(case["snapshot"]) == case["sha256"], "Снимок пересчёта изменён", 409)
    for location in case["snapshot"]["location_ids"]:
        guard_location(c, u, location)
    from app.modules.containers.containers import subtree

    for node in subtree(c, case["unit_id"]):
        guard_location(c, u, node["location_id"])
    if version is not None:
        need(
            doc["version"] == checked_version(version),
            "Пересчёт изменился. Обновите карточку.",
            409,
            "VERSION_CONFLICT",
        )
    r = one(
        c,
        "SELECT * FROM unit_inventory_rounds WHERE inventory_id=? AND number=?",
        (ident, case["round_number"]),
    )
    need(r, "Раунд не найден", 409)
    return doc, case, r


def independent(c, case, r, user_id):
    need(
        not one(
            c,
            "SELECT p.user_id FROM unit_inventory_participants p JOIN unit_inventory_rounds r ON r.id=p.round_id WHERE r.inventory_id=? AND r.number<? AND p.user_id=?",
            (case["id"], r["number"], user_id),
        ),
        "Повторный пересчёт выполняет другой независимый сотрудник",
        409,
        "UNIT_RECOUNT_NOT_INDEPENDENT",
    )
    need(
        not one(
            c,
            "SELECT user_id FROM unit_inventory_disclosures WHERE inventory_id=? AND round_number<=? AND user_id=?",
            (case["id"], r["number"], user_id),
        ),
        "Сотрудник уже видел прошлое сравнение",
        409,
        "UNIT_RECOUNT_DISCLOSED",
    )


def target_user(s, c, u, case, ident):
    person = s.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (ident,)))
    need(
        person
        and (s.permitted(person, "inventory.count") or s.permitted(person, "inventory.approve")),
        "Выберите сотрудника инвентаризации",
        403,
    )
    s.scope(person, case["snapshot"]["owner_id"], case["snapshot"]["warehouse_id"])
    need(
        not one(
            c,
            "SELECT i.id FROM unit_inventories i JOIN documents d ON d.id=i.id WHERE i.custodian_id=? AND i.id<>? AND d.status NOT IN('completed','canceled')",
            (person["id"], case["id"]),
        ),
        "Сотрудник уже отвечает за другой незавершённый пересчёт",
        409,
        "UNIT_COUNT_CUSTODY_BUSY",
    )
    for location in case["snapshot"]["location_ids"]:
        guard_location(c, person, location)
    from app.modules.containers.containers import subtree

    for node in subtree(c, case["unit_id"]):
        guard_location(c, person, node["location_id"])
    resolved = one(
        c,
        "SELECT p.snapshot FROM unit_resolutions r JOIN unit_resolution_plans p ON p.resolution_id=r.id AND p.revision=r.revision WHERE r.inventory_id=? AND r.status NOT IN('posted','abandoned')",
        (case["id"],),
    )
    if resolved:
        guard_location(c, person, json.loads(resolved["snapshot"])["target_location"]["id"])
    return person


def owned(u, doc, case, r, d):
    need(
        doc["status"] == "counting"
        and r["status"] == "counting"
        and r["operator_id"] == u["id"]
        and case["custodian_id"] == u["id"]
        and bool(r["lease"]),
        "Сначала получите раунд и физическую область на себя",
        409,
        "UNIT_INVENTORY_CUSTODY",
    )
    need(
        d.get("lease") == r["lease"],
        "Сессия пересчёта передана другому сотруднику",
        409,
        "UNIT_INVENTORY_LEASE",
    )


def scans(c, r):
    return [
        dict(x, analytics=json.loads(x["analytics"]))
        for x in records(
            c,
            "SELECT s.*,v.id AS void_id FROM unit_inventory_scans s LEFT JOIN unit_inventory_voids v ON v.scan_id=s.id WHERE s.round_id=? ORDER BY s.created,s.id",
            (r["id"],),
        )
    ]


def key(kind, parent, barcode, product="", analytics=None):
    return dumps(
        [kind, parent, barcode, product] + [(analytics or {}).get(k, "") for k in ANALYTICS]
    )


def compare(c, case, r):
    snapshot = case["snapshot"]
    expected = {}
    actual = {}
    labels = {}
    for unit in snapshot["units"]:
        k = key("unit", unit["parent_barcode"], unit["barcode"])
        expected[k] = dec(1)
        labels[k] = {
            "kind": "unit",
            "barcode": unit["barcode"],
            "parent_barcode": unit["parent_barcode"],
        }
    for parcel in snapshot["parcels"]:
        k = key("parcel", parcel["unit_barcode"], parcel["barcode"])
        expected[k] = dec(1)
        labels[k] = {
            "kind": "parcel",
            "barcode": parcel["barcode"],
            "parent_barcode": parcel["unit_barcode"],
        }
        if case["mode"] == "contents":
            for line in parcel["contents"]:
                k = key("goods", parcel["barcode"], "", line["product_id"], line)
                expected[k] = expected.get(k, dec(0)) + dec(line["quantity"])
                labels[k] = {
                    "kind": "goods",
                    "parcel_barcode": parcel["barcode"],
                    "product_id": line["product_id"],
                    "product_snapshot": line.get("product_snapshot", {}),
                    "analytics": {x: line.get(x, "") for x in ANALYTICS},
                }
    for row in scans(c, r):
        if row["void_id"]:
            continue
        k = key(
            row["kind"],
            row["parcel_barcode"] if row["kind"] == "goods" else row["parent_barcode"],
            "" if row["kind"] == "goods" else row["barcode"],
            row["product_id"] or "",
            row["analytics"],
        )
        actual[k] = actual.get(k, dec(0)) + dec(row["quantity"])
        labels.setdefault(
            k,
            {
                k: v
                for k, v in row.items()
                if k not in ("id", "round_id", "created_by", "created", "quantity")
            },
        )
    return [
        {
            **labels[k],
            "expected": qty(expected.get(k, 0)),
            "actual": qty(actual.get(k, 0)),
            "delta": qty(actual.get(k, 0) - expected.get(k, 0)),
        }
        for k in sorted(set(expected) | set(actual))
    ]


def eligible_to_compare(s, c, u, doc, r):
    return s.permitted(u, "inventory.approve") and not (
        doc["status"] == "counting"
        and (
            r["operator_id"] == u["id"]
            or one(
                c,
                "SELECT user_id FROM unit_inventory_participants WHERE round_id=? AND user_id=?",
                (r["id"], u["id"]),
            )
        )
    )


def plan(s, c, u, d):
    from app.modules.containers.containers import (
        unit,
        subtree,
        members,
        full_scope,
        parcel_locations,
        unlocked_units,
    )
    from app.modules.inventory.inventory import unlocked

    row = unit(s, c, u, d.get("unit_id"))
    need(not row["parent_id"], "Для пересчёта выберите корневую грузовую единицу")
    need(
        d.get("barcode") == row["barcode"] and d.get("physical_confirmed") is True,
        "Сканируйте код и подтвердите физическую область",
    )
    mode = d.get("mode", "contents")
    need(
        mode in ("places", "contents"),
        "Выберите сверку мест либо фактического содержимого",
    )
    nodes = subtree(c, row["id"])
    full_scope(s, c, u, nodes)
    unlocked_units(c, nodes)
    need(
        all(x["status"] in ("available", "in_use") for x in nodes),
        "Тара должна находиться на складе",
    )
    parcels = members(c, nodes)
    owners = {s.get(c, "documents", p["order_id"], u)["owner_id"] for p in parcels}
    owner = d.get("owner_id") or row["owner_id"]
    need(
        owner and (not owners or owners == {owner}),
        "Один пересчёт относится к одному клиенту; смешанную тару сначала разделите",
    )
    s.scope(u, owner, row["warehouse_id"])
    need(
        all(not x["owner_id"] or x["owner_id"] == owner for x in nodes),
        "Вложенная тара другого клиента",
        403,
    )
    locations = {x["location_id"] for x in nodes}
    node_codes = {x["id"]: x["barcode"] for x in nodes}
    snap_parcels = []
    for p in parcels:
        need(
            p["status"] in ("printed", "verified") and p["boxes"] == 1,
            "Сначала завершите активную передачу: пересчёт касается закрытых коробок на складе",
            409,
        )
        need(
            not one(
                c,
                "SELECT h.id FROM carrier_handovers h JOIN carrier_handover_items i ON i.handover_id=h.id WHERE i.parcel_id=? AND h.status='open'",
                (p["parcel_id"],),
            ),
            "Коробка находится в передаче перевозчику",
            409,
        )
        body = json.loads(p["body"])
        need(
            mode == "places" or body.get("schema") == "multi-place-v1",
            "Для содержимого нужен зафиксированный состав каждой коробки",
        )
        locations.update(parcel_locations(c, p))
        snap_parcels.append(
            {
                "id": p["parcel_id"],
                "barcode": p["barcode"],
                "unit_barcode": node_codes[p["unit_id"]],
                "order_id": p["order_id"],
                "contents": body.get("contents", []),
                "previous_status": p["status"],
            }
        )
    if mode == "contents":
        included = {x["id"] for x in snap_parcels}
        for order_id in {x["order_id"] for x in snap_parcels}:
            need(
                all(
                    x["id"] in included
                    for x in records(
                        c,
                        "SELECT id FROM parcels WHERE order_id=? AND status NOT IN('invalid','shipped')",
                        (order_id,),
                    )
                ),
                "Перед полным пересчётом соберите все оставшиеся коробки каждого заказа в одну корневую область",
                409,
                "UNIT_RESOLUTION_WHOLE_ORDER",
            )
    for ident in locations:
        guard_location(c, u, ident)
        unlocked(c, owner, ident)
    for node in nodes:
        need(
            not one(
                c,
                "SELECT inventory_id FROM unit_inventory_locks WHERE unit_id=?",
                (node["id"],),
            ),
            "Тара уже пересчитывается",
            409,
            "UNIT_INVENTORY_LOCKED",
        )
    doc = s.newdoc(
        c,
        u,
        "inventory",
        {
            "owner_id": owner,
            "warehouse_id": row["warehouse_id"],
            "unit_inventory_v1": True,
            "unit_id": row["id"],
            "unit_barcode": row["barcode"],
            "mode": mode,
            "reason": reason(d),
            "lines": [],
        },
        "counting",
    )
    snapshot = {
        "schema": "unit-inventory-snapshot-v1",
        "owner_id": owner,
        "warehouse_id": row["warehouse_id"],
        "location_ids": sorted(locations),
        "units": [
            {
                "id": x["id"],
                "barcode": x["barcode"],
                "parent_barcode": node_codes.get(x["parent_id"], ""),
                "name": x["name"],
                "location_id": x["location_id"],
                "version": x["version"],
            }
            for x in nodes
        ],
        "parcels": snap_parcels,
    }
    c.execute(
        "INSERT INTO unit_inventories(id,unit_id,mode,snapshot,sha256,created_by,created)VALUES(?,?,?,?,?,?,?)",
        (doc["id"], row["id"], mode, dumps(snapshot), sha(snapshot), u["id"], now()),
    )
    round_id = uid("uir_")
    c.execute(
        "INSERT INTO unit_inventory_rounds(id,inventory_id,number,created)VALUES(?,?,?,?)",
        (round_id, doc["id"], 1, now()),
    )
    for node in nodes:
        c.execute("INSERT INTO unit_inventory_locks VALUES(?,?)", (node["id"], doc["id"]))
    for parcel in snap_parcels:
        c.execute(
            "INSERT INTO unit_inventory_parcel_locks VALUES(?,?)",
            (parcel["id"], doc["id"]),
        )
    for ident in locations:
        c.execute(
            "INSERT INTO inventory_locks VALUES(?,?,?,?)",
            (owner, ident, doc["id"], now()),
        )
    s.event(
        c,
        u,
        "unit_inventory.plan",
        doc["id"],
        owner,
        row["warehouse_id"],
        {"mode": mode, "unit_id": row["id"], "snapshot_sha256": sha(snapshot)},
    )
    return {"id": doc["id"], "round_id": round_id}


def command(s, c, u, a, d):
    if a.startswith("unit_inventory.resolve.") or a == "unit_inventory.area.move":
        from app.modules.inventory.unit_resolution import command as resolve

        return resolve(s, c, u, a, d)
    if a == "unit_inventory.plan":
        return plan(s, c, u, d)
    doc, case, r = load(s, c, u, d.get("id"), d.get("version", -1))
    body = doc["body"]
    details = {"round_number": r["number"]}
    result = {}
    if a in (
        "unit_inventory.recount",
        "unit_inventory.approve",
        "unit_inventory.cancel",
    ):
        from app.modules.inventory.unit_resolution import ensure_no_resolution

        ensure_no_resolution(c, case)
    if a == "unit_inventory.claim":
        need(
            doc["status"] == "counting"
            and r["status"] == "counting"
            and r["operator_id"] in (None, u["id"])
            and case["custodian_id"] in (None, u["id"]),
            "Сначала оформите физическую передачу области",
            409,
            "UNIT_INVENTORY_CUSTODY",
        )
        target_user(s, c, u, case, u["id"])
        independent(c, case, r, u["id"])
        need(
            d.get("barcode") == body["unit_barcode"] and d.get("physical_confirmed") is True,
            "Сканируйте корневую тару и подтвердите принятие области",
        )
        lease = secrets.token_hex(16)
        c.execute(
            "UPDATE unit_inventory_rounds SET operator_id=?,lease=?,version=version+1 WHERE id=?",
            (u["id"], lease, r["id"]),
        )
        c.execute(
            "UPDATE unit_inventories SET custodian_id=? WHERE id=?",
            (u["id"], doc["id"]),
        )
        c.execute(
            "INSERT OR IGNORE INTO unit_inventory_participants VALUES(?,?)",
            (r["id"], u["id"]),
        )
        result["lease"] = lease
    elif a == "unit_inventory.handover":
        need(
            doc["status"] in ("counting", "review")
            and (case["custodian_id"] == u["id"] or s.permitted(u, "inventory.approve")),
            "Нет права передать область",
            403,
        )
        why = reason(d)
        need(d.get("physical_confirmed") is True, "Подтвердите физическую передачу")
        person = target_user(s, c, u, case, d.get("user_id"))
        need(person["id"] != case["custodian_id"], "Выберите другого сотрудника")
        if doc["status"] == "counting":
            need(
                s.permitted(person, "inventory.count"),
                "Сотруднику не разрешён пересчёт",
                403,
            )
            independent(c, case, r, person["id"])
            c.execute(
                "UPDATE unit_inventory_rounds SET operator_id=?,lease=?,version=version+1 WHERE id=?",
                (person["id"], secrets.token_hex(16), r["id"]),
            )
            c.execute(
                "INSERT OR IGNORE INTO unit_inventory_participants VALUES(?,?)",
                (r["id"], person["id"]),
            )
        c.execute(
            "UPDATE unit_inventories SET custodian_id=? WHERE id=?",
            (person["id"], doc["id"]),
        )
        details.update(reason=why, next_user=person["id"])
    elif a == "unit_inventory.scan":
        owned(u, doc, case, r, d)
        need(
            one(
                c,
                "SELECT count(*)AS n FROM unit_inventory_scans WHERE round_id=?",
                (r["id"],),
            )["n"]
            < 20000,
            "Не более 20000 сканов в раунде",
        )
        kind = d.get("kind")
        need(kind in ("unit", "parcel", "goods", "unknown"), "Выберите вид сканирования")
        barcode = str(d.get("barcode", "")).rstrip("\r\n")
        need(0 < len(barcode) <= 8192, "Сканируйте код")
        parent = str(d.get("parent_barcode", "")).strip()
        parcel_code = str(d.get("parcel_barcode", "")).strip()
        amount = dec(1)
        product_id = None
        analytics = {}
        active = [x for x in scans(c, r) if not x["void_id"]]
        if kind in ("unit", "parcel"):
            need(
                not any(x["kind"] == kind and x["barcode"] == barcode for x in active),
                "Этот код уже посчитан",
                409,
                "DUPLICATE_SCAN",
            )
            if kind == "unit":
                need(
                    barcode == body["unit_barcode"]
                    and not parent
                    or any(x["kind"] == "unit" and x["barcode"] == parent for x in active),
                    "Сначала сканируйте фактического родителя",
                )
            else:
                need(
                    any(x["kind"] == "unit" and x["barcode"] == parent for x in active),
                    "Сначала сканируйте тару, в которой обнаружена коробка",
                )
            found = (
                one(
                    c,
                    "SELECT id,owner_id,warehouse_id FROM handling_units WHERE barcode=?",
                    (barcode,),
                )
                if kind == "unit"
                else one(
                    c,
                    "SELECT p.id,d.owner_id,d.warehouse_id FROM parcels p JOIN documents d ON d.id=p.order_id WHERE p.barcode=?",
                    (barcode,),
                )
            )
            if found:
                need(
                    found["warehouse_id"] == doc["warehouse_id"]
                    and found["owner_id"] in (None, doc["owner_id"]),
                    "Код вне области пересчёта",
                    403,
                )
                if kind == "parcel":
                    lock = one(
                        c,
                        "SELECT inventory_id FROM unit_inventory_parcel_locks WHERE parcel_id=?",
                        (found["id"],),
                    )
                    need(
                        not lock or lock["inventory_id"] == doc["id"],
                        "Коробка пересчитывается в другом задании",
                        409,
                        "UNIT_INVENTORY_LOCKED",
                    )
                    c.execute(
                        "INSERT OR IGNORE INTO unit_inventory_parcel_locks VALUES(?,?)",
                        (found["id"], doc["id"]),
                    )
        elif kind == "unknown":
            need(
                any(x["kind"] == "unit" and x["barcode"] == parent for x in active),
                "Сначала сканируйте тару с неидентифицированным объектом",
            )
            analytics = {"description": reason(d)}
        else:
            need(
                case["mode"] == "contents",
                "В этом задании проверяются только закрытые места",
            )
            need(
                any(x["kind"] == "parcel" and x["barcode"] == parcel_code for x in active),
                "Сначала посчитайте коробку",
            )
            parcel = next(
                (x for x in case["snapshot"]["parcels"] if x["barcode"] == parcel_code),
                None,
            )
            if parcel:
                need(
                    one(
                        c,
                        "SELECT id FROM unit_inventory_openings WHERE inventory_id=? AND parcel_id=?",
                        (doc["id"], parcel["id"]),
                    ),
                    "Сначала оформите фактическое вскрытие коробки",
                    409,
                    "UNIT_PARCEL_SEALED",
                )
            p = s.product(c, u, d.get("product_id"))
            need(
                p["owner_id"] == doc["owner_id"] and p["type"] != "service",
                "Товар другого клиента или нематериальная услуга",
                403,
            )
            product_id = p["id"]
            amount = positive(d.get("quantity", "1"))
            need(p["unit"] != "шт" or amount == 1, "Штучные товары сканируются по одному")
            analytics = {key: str(d.get(key, "")).strip() for key in ANALYTICS}
            analytics["mark_raw"] = str(d.get("mark_raw", "")).rstrip("\r\n")
            analytics["quality"] = str(d.get("quality", "useful"))
            analytics["state"] = str(d.get("state", "stock"))
            need(
                all(len(v) <= 8192 for v in analytics.values()),
                "Слишком длинная аналитика",
            )
            need(
                analytics["quality"] in ("useful", "defective")
                and analytics["state"] in ("stock", "quarantine", "long_storage", "transit"),
                "Выберите качество и фонд",
            )
            from app.modules.devices.tsd import product_scan

            factor = product_scan(p, barcode)
            if p["tracking"] in ("serial", "marked"):
                need(amount == 1 and analytics["serial"], "Укажите серийный номер")
                need(
                    d.get("serial_barcode")
                    == (
                        analytics["mark_raw"] if p["tracking"] == "marked" else analytics["serial"]
                    ),
                    "Сканируйте полный код экземпляра",
                    409,
                    "WRONG_BARCODE",
                )
                need(
                    not any(
                        x["kind"] == "goods" and x["analytics"].get("serial") == analytics["serial"]
                        for x in active
                    ),
                    "Экземпляр уже посчитан в раунде",
                    409,
                    "DUPLICATE_SCAN",
                )
            else:
                need(
                    not analytics["serial"] and not analytics["mark_raw"],
                    "Для этого SKU нет экземплярного учёта",
                )
            need(
                factor == 1,
                "Сканируйте базовый код выбранного товара",
                409,
                "WRONG_BARCODE",
            )
            if p["tracking"] == "lot":
                need(analytics["lot"], "Укажите фактическую партию")
            if p["expiry_required"]:
                need(analytics["expiry"], "Укажите срок годности")
            if analytics["expiry"]:
                try:
                    date.fromisoformat(analytics["expiry"])
                except ValueError:
                    need(False, "Дата годности: ГГГГ-ММ-ДД")
        ident = uid("uis_")
        c.execute(
            "INSERT INTO unit_inventory_scans VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                r["id"],
                kind,
                barcode,
                parent,
                parcel_code,
                product_id,
                qty(amount),
                dumps(analytics),
                u["id"],
                now(),
            ),
        )
        result["scan_id"] = ident
    elif a == "unit_inventory.parcel.open":
        owned(u, doc, case, r, d)
        need(case["mode"] == "contents", "В этом задании коробки не вскрываются")
        parcel = next(
            (x for x in case["snapshot"]["parcels"] if x["barcode"] == d.get("barcode")),
            None,
        )
        need(parcel, "Коробка не принадлежит зафиксированной области", 409)
        need(
            d.get("physical_confirmed") is True and d.get("tamper_confirmed") is True,
            "Подтвердите физическое вскрытие и обязательную переупаковку",
        )
        why = reason(d)
        need(
            not one(
                c,
                "SELECT id FROM unit_inventory_openings WHERE inventory_id=? AND parcel_id=?",
                (doc["id"], parcel["id"]),
            ),
            "Коробка уже вскрыта",
            409,
        )
        c.execute(
            "INSERT INTO unit_inventory_openings VALUES(?,?,?,?,?,?)",
            (
                uid("uio_"),
                doc["id"],
                parcel["id"],
                parcel["previous_status"],
                u["id"],
                now(),
            ),
        )
        c.execute("UPDATE parcels SET status='counted_open'WHERE id=?", (parcel["id"],))
        details.update(parcel_id=parcel["id"], reason=why, repacking_required=True)
    elif a == "unit_inventory.scan.void":
        owned(u, doc, case, r, d)
        need(
            d.get("physical_confirmed") is True,
            "Подтвердите фактическую проверку исправления",
        )
        row = one(
            c,
            "SELECT * FROM unit_inventory_scans WHERE id=? AND round_id=?",
            (d.get("scan_id"), r["id"]),
        )
        need(row, "Скан не найден", 404)
        need(
            not one(c, "SELECT id FROM unit_inventory_voids WHERE scan_id=?", (row["id"],)),
            "Скан уже исправлен",
        )
        c.execute(
            "INSERT INTO unit_inventory_voids VALUES(?,?,?,?,?)",
            (uid("uiv_"), row["id"], reason(d), u["id"], now()),
        )
    elif a == "unit_inventory.submit":
        owned(u, doc, case, r, d)
        need(
            d.get("physical_confirmed") is True and d.get("empty_checked") is True,
            "Подтвердите полный физический обход, включая отсутствие неучтённых мест",
        )
        need(
            any(
                x["kind"] == "unit" and x["barcode"] == body["unit_barcode"] and not x["void_id"]
                for x in scans(c, r)
            ),
            "Сканируйте корневую тару",
        )
        c.execute(
            "UPDATE unit_inventory_rounds SET status='submitted',submitted=?,version=version+1 WHERE id=?",
            (now(), r["id"]),
        )
        s.save_doc(c, doc, body, "review")
        details["expected_not_disclosed"] = True
    elif a == "unit_inventory.recount":
        need(doc["status"] == "review", "Сначала завершите текущий раунд")
        need(
            d.get("physical_confirmed") is True,
            "Подтвердите физическую передачу области новому счётчику",
        )
        why = reason(d)
        person = target_user(s, c, u, case, d.get("user_id"))
        need(
            s.permitted(person, "inventory.count"),
            "Сотруднику не разрешён пересчёт",
            403,
        )
        new = {"id": uid("uir_"), "number": r["number"] + 1}
        independent(c, case, new, person["id"])
        c.execute(
            "INSERT INTO unit_inventory_rounds(id,inventory_id,number,operator_id,created)VALUES(?,?,?,?,?)",
            (new["id"], doc["id"], new["number"], person["id"], now()),
        )
        c.execute(
            "UPDATE unit_inventories SET round_number=?,custodian_id=? WHERE id=?",
            (new["number"], person["id"], doc["id"]),
        )
        s.save_doc(c, doc, body, "counting")
        details.update(reason=why, next_counter=person["id"])
    elif a == "unit_inventory.approve":
        need(doc["status"] == "review", "Раунд ещё не сдан")
        need(
            not one(
                c,
                "SELECT p.user_id FROM unit_inventory_participants p JOIN unit_inventory_rounds r ON r.id=p.round_id WHERE r.inventory_id=? AND p.user_id=?",
                (doc["id"], u["id"]),
            ),
            "Утверждает сотрудник, не участвовавший в пересчётах",
            403,
            "SEPARATION_OF_DUTIES",
        )
        comparison = compare(c, case, r)
        need(
            all(dec(x["delta"]) == 0 for x in comparison),
            "Расхождения не устранены: нужен независимый повторный физический пересчёт. Остаток не изменён.",
            409,
            "UNIT_INVENTORY_DIFFERENCES",
        )
        why = reason(d)
        need(
            d.get("physical_confirmed") is True,
            "Подтвердите независимую проверку результата",
        )
        rounds = [
            dict(x, scans=scans(c, x))
            for x in records(
                c,
                "SELECT * FROM unit_inventory_rounds WHERE inventory_id=? ORDER BY number",
                (doc["id"],),
            )
        ]
        from app.modules.media.media import media_list

        for count_round in rounds:
            count_round["photos"] = media_list(s, c, u, "unit_inventory_round", count_round["id"])
        snapshot = {
            "schema": "unit-inventory-act-v1",
            "document_id": doc["id"],
            "number": doc["number"],
            "mode": case["mode"],
            "expected": case["snapshot"],
            "rounds": [{k: v for k, v in x.items() if k != "lease"} for x in rounds],
            "comparison": comparison,
            "opened_parcels": [
                x["parcel_id"]
                for x in records(
                    c,
                    "SELECT parcel_id FROM unit_inventory_openings WHERE inventory_id=?",
                    (doc["id"],),
                )
            ],
            "contents_checked": case["mode"] == "contents",
            "stock_changed": False,
            "repacking_required": bool(
                one(
                    c,
                    "SELECT id FROM unit_inventory_openings WHERE inventory_id=?",
                    (doc["id"],),
                )
            ),
            "approved_by": u["id"],
            "approved_at": now(),
            "reason": why,
        }
        eid = s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {"reason": why, "stock_changed": False},
        )
        act_id = uid("uia_")
        c.execute(
            "INSERT INTO unit_inventory_acts VALUES(?,?,?,?,?,?,?)",
            (act_id, doc["id"], dumps(snapshot), sha(snapshot), eid, u["id"], now()),
        )
        c.execute("DELETE FROM unit_inventory_locks WHERE inventory_id=?", (doc["id"],))
        c.execute("DELETE FROM unit_inventory_parcel_locks WHERE inventory_id=?", (doc["id"],))
        c.execute("DELETE FROM inventory_locks WHERE inventory_id=?", (doc["id"],))
        s.save_doc(
            c,
            doc,
            {
                **body,
                "act_id": act_id,
                "stock_changed": False,
                "repacking_required": snapshot["repacking_required"],
            },
            "completed",
        )
        return {
            "id": doc["id"],
            "act_id": act_id,
            "sha256": sha(snapshot),
            "stock_changed": False,
            "repacking_required": snapshot["repacking_required"],
        }
    elif a == "unit_inventory.cancel":
        need(
            doc["status"] == "counting",
            "Сданный результат сохраняется для независимого разбора",
            409,
        )
        need(
            not one(
                c,
                "SELECT id FROM unit_inventory_openings WHERE inventory_id=?",
                (doc["id"],),
            )
            and not one(
                c,
                "SELECT id FROM unit_inventory_rounds WHERE inventory_id=? AND status='submitted'",
                (doc["id"],),
            ),
            "После вскрытия или сдачи раунда нужен независимый разбор",
            409,
        )
        need(
            d.get("physical_confirmed") is True,
            "Подтвердите сохранность тары и коробок",
        )
        why = reason(d)
        c.execute("DELETE FROM unit_inventory_locks WHERE inventory_id=?", (doc["id"],))
        c.execute("DELETE FROM unit_inventory_parcel_locks WHERE inventory_id=?", (doc["id"],))
        c.execute("DELETE FROM inventory_locks WHERE inventory_id=?", (doc["id"],))
        s.save_doc(c, doc, {**body, "cancel_reason": why}, "canceled")
        details["reason"] = why
    else:
        need(False, "Неизвестная операция пересчёта тары")
    if a not in (
        "unit_inventory.submit",
        "unit_inventory.recount",
        "unit_inventory.cancel",
    ):
        s.save_doc(c, doc, body)
    s.event(
        c,
        u,
        a,
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {**details, "stock_changed": False},
    )
    return {"id": doc["id"], "stock_changed": False, **result}


def restrict_counting_reads(c, user, rights):
    """A counting persona cannot retrieve expected data through another module."""
    active = one(
        c,
        "SELECT r.id FROM unit_inventory_rounds r JOIN documents d ON d.id=r.inventory_id WHERE r.operator_id=? AND r.status='counting'AND r.lease<>''AND d.status='counting'",
        (user["id"],),
    )
    if active:
        user["blind_unit_count"] = True
        return rights & {
            "work.read",
            "staff.clock",
            "inventory.read",
            "inventory.count",
            "products.read",
            "location.read",
            "media.read",
            "media.write",
        }
    return rights


def disclose_unit(s, c, u, ident):
    lock = one(c, "SELECT inventory_id FROM unit_inventory_locks WHERE unit_id=?", (ident,))
    if not lock:
        return
    doc, case, r = load(s, c, u, lock["inventory_id"])
    need(
        eligible_to_compare(s, c, u, doc, r),
        "Плановый состав скрыт до независимого завершения пересчёта",
        403,
        "BLIND_UNIT_COUNT",
    )
    c.execute(
        "INSERT OR IGNORE INTO unit_inventory_disclosures VALUES(?,?,?,?)",
        (case["id"], r["number"], u["id"], now()),
    )


def register_payload_disclosures(s, c, u, payload):
    orders = {row["id"] for row in payload.get("documents", []) if row["kind"] == "order"}
    locations = {row["location_id"] for row in payload.get("stock", [])}
    if not orders and not locations:
        return
    for row in records(
        c,
        "SELECT i.* FROM unit_inventories i JOIN documents d ON d.id=i.id WHERE d.status IN('counting','review')",
    ):
        snapshot = json.loads(row["snapshot"])
        if set(snapshot["location_ids"]) & locations or any(
            x["order_id"] in orders for x in snapshot["parcels"]
        ):
            c.execute(
                "INSERT OR IGNORE INTO unit_inventory_disclosures VALUES(?,?,?,?)",
                (row["id"], row["round_number"], u["id"], now()),
            )


def media_access(s, c, u, round_id, write=False):
    r = one(c, "SELECT * FROM unit_inventory_rounds WHERE id=?", (round_id,))
    need(r, "Раунд не найден", 404)
    doc, case, current = load(s, c, u, r["inventory_id"])
    need(s.permitted(u, "inventory.read"), "Нет доступа к пересчёту", 403)
    if write:
        need(
            doc["status"] == "counting"
            and r["id"] == current["id"]
            and r["operator_id"] == u["id"]
            and bool(r["lease"])
            and case["custodian_id"] == u["id"],
            "Фото добавляет действующий счётчик текущего раунда",
            403,
        )
    else:
        need(
            doc["status"] == "completed"
            or r["id"] == current["id"]
            and r["operator_id"] == u["id"]
            or eligible_to_compare(s, c, u, doc, current)
            and doc["status"] == "review",
            "Материалы чужого раунда скрыты до независимого завершения",
            403,
            "BLIND_UNIT_COUNT",
        )
    if not write and doc["status"] != "completed" and r["operator_id"] != u["id"]:
        c.execute(
            "INSERT OR IGNORE INTO unit_inventory_disclosures VALUES(?,?,?,?)",
            (doc["id"], current["number"], u["id"], now()),
        )
    return doc


def page(s, user, ident=None, reveal=False):
    with s.db.connect() as c:
        u = fresh(s, c, user)
        need(s.permitted(u, "inventory.read"), "Нет доступа к пересчётам", 403)
        items = []
        for row in records(
            c,
            "SELECT d.*,i.unit_id,i.mode FROM unit_inventories i JOIN documents d ON d.id=i.id ORDER BY d.created DESC LIMIT 1000",
        ):
            if not s.visible(u, row):
                continue
            try:
                doc, case, r = load(s, c, u, row["id"])
            except Exception as error:
                from app.shared.errors import AppError

                if isinstance(error, AppError) and error.status == 403:
                    continue
                raise
            items.append(
                {
                    "id": row["id"],
                    "number": row["number"],
                    "status": row["status"],
                    "mode": row["mode"],
                    "unit_id": row["unit_id"],
                    "unit_barcode": doc["body"]["unit_barcode"],
                    "owner_id": doc["owner_id"],
                    "warehouse_id": doc["warehouse_id"],
                    "mine": case["custodian_id"] == u["id"],
                    "assigned": r["operator_id"] in (None, u["id"]),
                }
            )
        if not ident:
            return {"items": items, "can_plan": s.permitted(u, "inventory.approve")}
        doc, case, r = load(s, c, u, ident)
        may_compare = eligible_to_compare(s, c, u, doc, r)
        own = r["operator_id"] == u["id"]
        result = {
            "document": doc,
            "mode": case["mode"],
            "round": {k: v for k, v in r.items() if k != "lease"},
            "custodian_id": case["custodian_id"],
            "scans": scans(c, r)
            if own or reveal and may_compare or doc["status"] == "completed"
            else [],
            "blind": not may_compare,
            "can_count": s.permitted(u, "inventory.count"),
            "can_approve": s.permitted(u, "inventory.approve")
            and not one(
                c,
                "SELECT p.user_id FROM unit_inventory_participants p JOIN unit_inventory_rounds r ON r.id=p.round_id WHERE r.inventory_id=? AND p.user_id=?",
                (ident, u["id"]),
            ),
            "opened_barcodes": [
                x["barcode"]
                for x in records(
                    c,
                    "SELECT p.barcode FROM unit_inventory_openings o JOIN parcels p ON p.id=o.parcel_id WHERE o.inventory_id=?",
                    (ident,),
                )
            ],
            "assignees": [],
        }
        actual_boxes = {
            x["barcode"] for x in result["scans"] if x["kind"] == "parcel" and not x["void_id"]
        }
        if doc["status"] != "completed" and not (reveal and may_compare):
            result["opened_barcodes"] = [x for x in result["opened_barcodes"] if x in actual_boxes]
        pending_resolution = one(
            c,
            "SELECT id,status FROM unit_resolutions WHERE inventory_id=?",
            (doc["id"],),
        )
        result["resolution_status"] = pending_resolution["status"] if pending_resolution else None
        if own:
            result["round"]["lease"] = r["lease"]
        if reveal:
            need(
                may_compare,
                "План и чужие результаты скрыты во время слепого пересчёта",
                403,
                "BLIND_UNIT_COUNT",
            )
            if doc["status"] in ("counting", "review"):
                c.execute(
                    "INSERT OR IGNORE INTO unit_inventory_disclosures VALUES(?,?,?,?)",
                    (ident, r["number"], u["id"], now()),
                )
            result["comparison"] = compare(c, case, r)
        for person in records(c, "SELECT id FROM users WHERE active=1"):
            try:
                candidate = target_user(s, c, u, case, person["id"])
                can_recount = s.permitted(candidate, "inventory.count")
                try:
                    independent(c, case, {"number": r["number"] + 1}, candidate["id"])
                except Exception:
                    can_recount = False
                result["assignees"].append(
                    {
                        "id": candidate["id"],
                        "name": candidate["name"],
                        "can_count": s.permitted(candidate, "inventory.count"),
                        "can_recount": can_recount,
                    }
                )
            except Exception as error:
                from app.shared.errors import AppError

                if not isinstance(error, AppError):
                    raise
        act = one(c, "SELECT * FROM unit_inventory_acts WHERE inventory_id=?", (ident,))
        if act:
            result["act"] = {
                "id": act["id"],
                "sha256": act["sha256"],
                "snapshot": json.loads(act["snapshot"]),
            }
        return result


def render(s, user, ident):
    data = page(s, user, ident)
    act = data.get("act")
    need(act, "Акт ещё не оформлен", 409)
    a = act["snapshot"]
    e = lambda value: escape(str(value))
    kinds = {
        "goods": "Товар",
        "parcel": "Коробка",
        "unit": "Тара",
        "unknown": "Неопознанный объект",
    }

    def identity(x):
        product = x.get("product_snapshot", {})
        parts = [x.get("barcode") or product.get("sku") or x.get("product_id") or ""]
        if x.get("parcel_barcode"):
            parts.append("В коробке: " + x["parcel_barcode"])
        if x.get("parent_barcode"):
            parts.append("В таре: " + x["parent_barcode"])
        for key, label in [
            ("lot", "Партия"),
            ("expiry", "Срок годности"),
            ("serial", "Серийный номер"),
            ("mark_raw", "Полный код маркировки"),
            ("lpn", "LPN"),
            ("quality", "Качество"),
            ("state", "Фонд"),
        ]:
            value = x.get("analytics", {}).get(key)
            if value:
                parts.append(label + ": " + str(value))
        return "<br>".join(e(part) for part in parts)

    rows = "".join(
        "<tr><td>"
        + e(kinds.get(x["kind"], x["kind"]))
        + "</td><td>"
        + identity(x)
        + "</td><td>"
        + e(x["expected"])
        + "</td><td>"
        + e(x["actual"])
        + "</td><td>"
        + e(x["delta"])
        + "</td></tr>"
        for x in a["comparison"]
    )
    history = ""
    for r in a["rounds"]:
        history += (
            "<h3>Раунд "
            + e(r["number"])
            + "</h3><p>Исполнитель: "
            + e(r.get("operator_id", ""))
            + " · создан: "
            + e(r.get("created", ""))
            + " · статус: "
            + e(
                {"submitted": "Сдан", "counting": "Пересчёт"}.get(
                    r.get("status"), r.get("status", "")
                )
            )
            + "</p><table><tr><th>Объект и состав</th><th>Количество</th><th>История</th></tr>"
        )
        for scan in r.get("scans", []):
            history += (
                "<tr><td>"
                + e(kinds.get(scan["kind"], scan["kind"]))
                + "<br>"
                + identity(scan)
                + "</td><td>"
                + e(scan["quantity"])
                + "</td><td>"
                + e(scan.get("created", ""))
                + "<br>"
                + ("Исправлен, сохранён в истории" if scan.get("void_id") else "Учтён")
                + "</td></tr>"
            )
        history += (
            "</table><p>Фото и документы раунда: "
            + (", ".join(e(x["id"]) for x in r.get("photos", [])) or "не приложены")
            + "</p>"
        )
    actions = ""
    if a.get("stock_changed"):
        labels = {
            "counted_to_quarantine": "Фактический товар в карантин",
            "recovered_missing": "Восстановлено ранее ненайденное",
            "surplus_to_quarantine": "Подтверждённый излишек",
            "missing_to_virtual": "Не найдено; владение сохранено",
        }
        actions = (
            "<h2>Складские проводки разбора</h2><p>Денежные операции не выполнялись. Ярлыки разобранных коробок аннулированы.</p><table><tr><th>Решение</th><th>Товар</th><th>Количество</th><th>Источник → назначение</th></tr>"
            + "".join(
                "<tr><td>"
                + e(labels[x["kind"]])
                + "</td><td>"
                + e(x.get("product_snapshot", {}).get("sku", x["analytics"]["product_id"]))
                + "</td><td>"
                + e(x["quantity"])
                + " "
                + e(x.get("product_snapshot", {}).get("unit", ""))
                + "</td><td>"
                + e(x.get("from_location_code", "—"))
                + " → "
                + e(x.get("destination_code", x["destination_id"]))
                + "</td></tr>"
                for x in a["actions"]
            )
            + "</table><small>Акт разбора "
            + e(a["resolution_act_id"])
            + " · SHA-256 "
            + e(a["resolution_sha256"])
            + "</small>"
        )
    return (
        '<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>'
        + e(a["number"])
        + '</title><link rel="stylesheet" href="/help/act.css"><main><h1>Акт пересчёта грузовой единицы '
        + e(a["number"])
        + "</h1><p>Клиент: "
        + e(a["expected"]["owner_id"])
        + " · склад: "
        + e(a["expected"]["warehouse_id"])
        + "</p><p>"
        + (
            "Проверено фактическое содержимое"
            if a["contents_checked"]
            else "Проверено присутствие закрытых мест; содержимое не вскрывалось"
        )
        + "</p><p>"
        + (
            "Учёт скорректирован по акту разбора: фактический товар в физическом карантине, ненайденное владение сохранено в виртуальном карантине. Исходные заказы остановлены. "
            if a.get("stock_changed")
            else "Остаток не изменялся. "
        )
        + ("Вскрытые коробки требуют переупаковки." if a["repacking_required"] else "")
        + "</p><table><tr><th>Объект</th><th>Код и аналитики</th><th>План</th><th>Факт</th><th>Разница</th></tr>"
        + rows
        + "</table><p>Утвердил: "
        + e(a["approved_by"])
        + " · "
        + e(a["approved_at"])
        + "</p><p>"
        + e(a["reason"])
        + "</p>"
        + actions
        + history
        + "<p>SHA-256: "
        + e(act["sha256"])
        + "</p></main></html>"
    )
