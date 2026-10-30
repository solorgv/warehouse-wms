"""Physical unpacking first; a separate approver then posts a frozen plan.

Missing ownership stays in virtual quarantine. Observed goods enter physical
quarantine. Original orders, shipped places and requested quantities survive.
"""

import json, secrets, copy
from app.infrastructure.persistence.sqlite import (
    one,
    records,
    uid,
    now,
    dumps,
    dec,
    qty,
)
from app.shared.errors import need
from app.shared.validation import positive
from app.modules.workforce.staff import fresh, guard_location, checked_version
from app.modules.inventory.inventory import InventoryPermit, unlocked
from app.modules.inventory import unit_inventory as inv

BASE = ("product_id", "lot", "expiry", "serial", "mark_raw", "lpn")


def base_key(row):
    return dumps([row.get(k, "") for k in BASE])


def physical_key(row):
    return dumps(
        [row["parcel_barcode"], row["product_id"]]
        + [row.get("analytics", {}).get(k, "") for k in inv.ANALYTICS]
    )


def observed(c, r):
    result = {}
    for row in inv.scans(c, r):
        if row["void_id"] or row["kind"] != "goods":
            continue
        k = physical_key(row)
        if k not in result:
            result[k] = {
                "key": k,
                "parcel_barcode": row["parcel_barcode"],
                "product_id": row["product_id"],
                "analytics": row["analytics"],
                "quantity": dec(0),
            }
        result[k]["quantity"] += dec(row["quantity"])
    return [{**result[k], "quantity": qty(result[k]["quantity"])} for k in sorted(result)]


def resolution(c, case, version=None):
    row = one(c, "SELECT * FROM unit_resolutions WHERE inventory_id=?", (case["id"],))
    if row and version is not None:
        need(
            row["version"] == checked_version(version),
            "Разбор изменился. Обновите карточку.",
            409,
            "VERSION_CONFLICT",
        )
    return row


def current_plan(c, row):
    plan = one(
        c,
        "SELECT * FROM unit_resolution_plans WHERE resolution_id=? AND revision=?",
        (row["id"], row["revision"]),
    )
    need(plan, "План разбора не найден", 409)
    plan["snapshot"] = json.loads(plan["snapshot"])
    need(inv.sha(plan["snapshot"]) == plan["sha256"], "План разбора изменён", 409)
    return plan


def active_scans(c, row):
    return [
        dict(x, analytics=json.loads(x["analytics"]))
        for x in records(
            c,
            "SELECT s.*,v.id AS void_id FROM unit_resolution_scans s LEFT JOIN unit_resolution_voids v ON v.scan_id=s.id WHERE s.resolution_id=? ORDER BY s.created,s.id",
            (row["id"],),
        )
    ]


def totals(scans):
    result = {}
    for x in scans:
        if not x.get("void_id"):
            k = physical_key(x)
            result[k] = result.get(k, dec(0)) + dec(x["quantity"])
    return result


def changed(c, row):
    c.execute("UPDATE unit_resolutions SET version=version+1 WHERE id=?", (row["id"],))


def no_participant(c, case, user):
    need(
        not one(
            c,
            "SELECT p.user_id FROM unit_inventory_participants p JOIN unit_inventory_rounds r ON r.id=p.round_id WHERE r.inventory_id=? AND p.user_id=?",
            (case["id"], user["id"]),
        ),
        "Решение принимает сотрудник, не участвовавший в пересчётах",
        403,
        "SEPARATION_OF_DUTIES",
    )


def ensure_no_resolution(c, case):
    row = resolution(c, case)
    need(
        not row or row["status"] == "abandoned",
        "Сначала завершите разбор или отмените ещё не начатую подготовку",
        409,
        "UNIT_RESOLUTION_PENDING",
    )


def move_area(s, c, u, doc, case, d):
    ensure_no_resolution(c, case)
    need(
        doc["status"] == "review" and case["custodian_id"] == u["id"],
        "Область перемещает её действующий хранитель после сдачи раунда",
        409,
        "UNIT_INVENTORY_CUSTODY",
    )
    need(
        d.get("physical_confirmed") is True and d.get("barcode") == doc["body"]["unit_barcode"],
        "Сканируйте тару и подтвердите физическую передачу",
    )
    reason = inv.reason(d)
    from app.modules.containers.containers import subtree, touch

    nodes = subtree(c, case["unit_id"])
    loc = s.get(c, "locations", d.get("location_id"), u)
    need(
        loc["warehouse_id"] == doc["warehouse_id"]
        and loc["kind"] == "packing"
        and not loc["blocked"]
        and d.get("location_barcode") == loc["code"],
        "Сканируйте доступный адрес упаковки этого склада",
    )
    unlocked(c, doc["owner_id"], loc["id"], InventoryPermit(doc["id"]))
    guard_location(c, u, loc["id"])
    c.execute(
        "INSERT OR IGNORE INTO inventory_locks VALUES(?,?,?,?)",
        (doc["owner_id"], loc["id"], doc["id"], now()),
    )
    for node in nodes:
        guard_location(c, u, node["location_id"])
        c.execute(
            "UPDATE handling_units SET location_id=?,version=version+1,updated=? WHERE id=?",
            (loc["id"], now(), node["id"]),
        )
    s.event(
        c,
        u,
        "unit_inventory.area.move",
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {
            "from_locations": list({x["location_id"] for x in nodes}),
            "to_location": loc["id"],
            "reason": reason,
            "stock_changed": False,
        },
    )
    s.save_doc(c, doc, doc["body"])
    return {"id": doc["id"], "stock_changed": False}


def shipped(c, order):
    result = {}
    for row in records(
        c, "SELECT body FROM parcels WHERE order_id=? AND status='shipped'", (order,)
    ):
        body = json.loads(row["body"])
        need(
            body.get("schema") == "multi-place-v1",
            "У переданной упаковки нет точного состава",
            409,
            "UNIT_RESOLUTION_LEGACY_SHIPMENT",
        )
        for line in body["contents"]:
            result[line["product_id"]] = result.get(line["product_id"], dec(0)) + dec(
                line["quantity"]
            )
    return result


def build_plan(s, c, u, doc, case, r, target):
    need(
        doc["status"] == "review" and case["mode"] == "contents",
        "Разбор требует сданного пересчёта фактических товаров",
        409,
    )
    rounds = records(
        c,
        "SELECT * FROM unit_inventory_rounds WHERE inventory_id=? ORDER BY number DESC LIMIT 2",
        (doc["id"],),
    )
    need(
        len(rounds) == 2 and all(x["status"] == "submitted" for x in rounds),
        "Нужны два завершённых независимых раунда",
        409,
        "UNIT_RESOLUTION_TWO_COUNTS",
    )
    manifest = observed(c, r)
    need(
        manifest == observed(c, rounds[1]),
        "Два последних раунда не совпадают. Нужен новый независимый пересчёт.",
        409,
        "UNIT_RESOLUTION_COUNTS_DIFFER",
    )
    comparison = inv.compare(c, case, r)
    need(
        any(dec(x["delta"]) != 0 for x in comparison),
        "Расхождений нет: утвердите обычный акт",
    )
    need(
        all(x["kind"] == "goods" or dec(x["delta"]) == 0 for x in comparison),
        "Сначала физически разберите расхождения тары, коробок и неопознанных объектов",
        409,
        "UNIT_RESOLUTION_STRUCTURE",
    )
    need(
        all(
            one(
                c,
                "SELECT id FROM unit_inventory_openings WHERE inventory_id=? AND parcel_id=?",
                (doc["id"], p["id"]),
            )
            for p in case["snapshot"]["parcels"]
        ),
        "Вскройте и проверьте каждую коробку, включая пустую",
        409,
        "UNIT_PARCEL_SEALED",
    )
    from app.modules.containers.containers import subtree, members

    nodes = subtree(c, case["unit_id"])
    need(
        all(s.get(c, "locations", x["location_id"], u)["kind"] == "packing" for x in nodes),
        "Перед подготовкой хранитель должен переместить всю область на упаковку",
        409,
        "UNIT_RESOLUTION_PACK_AREA",
    )
    loc = s.get(c, "locations", target, u)
    need(
        loc["warehouse_id"] == doc["warehouse_id"]
        and loc["kind"] == "returns"
        and not loc["blocked"],
        "Выберите физический адрес возвратов/карантина на этом складе",
    )
    unlocked(c, doc["owner_id"], target, InventoryPermit(doc["id"]))
    guard_location(c, u, target)
    current_members = members(c, nodes)
    need(
        {x["parcel_id"] for x in current_members} == {x["id"] for x in case["snapshot"]["parcels"]},
        "Состав тары изменился",
        409,
        "UNIT_RESOLUTION_SNAPSHOT_CHANGED",
    )
    orders = []
    sources = []
    expected = {}
    for parcel in case["snapshot"]["parcels"]:
        for line in parcel["contents"]:
            k = base_key(line)
            expected[k] = expected.get(k, dec(0)) + dec(line["quantity"])
    for ident in sorted({x["order_id"] for x in case["snapshot"]["parcels"]}):
        order = s.get(c, "documents", ident, u)
        body = json.loads(order["body"])
        need(
            order["status"] in ("packed", "waiting_fbo", "partially_shipped")
            and body.get("model") not in ("cons", "forward"),
            "Заказ не поддерживает этот разбор",
            409,
        )
        remaining = records(
            c,
            "SELECT id FROM parcels WHERE order_id=? AND status NOT IN('shipped','invalid')",
            (ident,),
        )
        need(
            {x["id"] for x in remaining} <= {x["id"] for x in case["snapshot"]["parcels"]},
            "Включите в область все оставшиеся коробки каждого заказа",
            409,
            "UNIT_RESOLUTION_WHOLE_ORDER",
        )
        need(
            not one(
                c,
                "SELECT id FROM order_changes WHERE order_id=? AND status IN('pending','reversing')",
                (ident,),
            ),
            "Сначала рассмотрите запрос изменения заказа",
            409,
        )
        need(
            not one(
                c,
                "SELECT id FROM scan_sessions WHERE document_id=? AND status='open'",
                (ident,),
            ),
            "Завершите открытые сессии заказа",
            409,
        )
        reservations = records(
            c, "SELECT * FROM reservations WHERE order_id=? ORDER BY id", (ident,)
        )
        need(
            reservations and all(x["stage"] == "ready" for x in reservations),
            "У заказа нет точного готового резерва",
            409,
        )
        requested = {}
        for line in body["lines"]:
            requested[line["product_id"]] = requested.get(line["product_id"], dec(0)) + dec(
                line["quantity"]
            )
        passed = shipped(c, ident)
        own = {}
        for reservation in reservations:
            stock = s.get(c, "stock", reservation["stock_id"], u)
            guard_location(c, u, stock["location_id"])
            need(
                stock["owner_id"] == doc["owner_id"]
                and stock["warehouse_id"] == doc["warehouse_id"],
                "Резерв за пределами области",
                403,
            )
            own[stock["product_id"]] = own.get(stock["product_id"], dec(0)) + dec(
                reservation["quantity"]
            )
            sources.append({"stock": stock, "quantity": reservation["quantity"]})
        need(
            all(
                requested.get(pid, dec(0)) - passed.get(pid, dec(0)) == own.get(pid, dec(0))
                for pid in set(requested) | set(passed) | set(own)
            ),
            "Остаток заказа не совпадает с фактически отгруженной частью и резервом",
            409,
            "UNIT_RESOLUTION_ORDER_BALANCE",
        )
        orders.append(
            {
                "id": ident,
                "version": order["version"],
                "body_sha256": inv.sha(body),
                "reservations": reservations,
                "shipped_quantity": {k: qty(v) for k, v in passed.items()},
            }
        )
    actual_book = {}
    for row in sources:
        k = base_key(row["stock"])
        actual_book[k] = actual_book.get(k, dec(0)) + dec(row["quantity"])
    need(
        actual_book == expected,
        "Состав коробок не совпадает с источниками резерва",
        409,
        "UNIT_RESOLUTION_STOCK_BALANCE",
    )
    products = {
        pid: s.product(c, u, pid)
        for pid in {x["product_id"] for x in manifest} | {x["stock"]["product_id"] for x in sources}
    }
    pools = [dict(x, left=dec(x["quantity"])) for x in sources]
    missing = []
    for row in records(
        c,
        "SELECT * FROM inventory_missing WHERE owner_id=? AND warehouse_id=? ORDER BY created,id",
        (doc["owner_id"], doc["warehouse_id"]),
    ):
        if dec(row["remaining"]) > 0:
            missing.append(
                {
                    **row,
                    "analytics": json.loads(row["analytics"]),
                    "left": dec(row["remaining"]),
                }
            )
    actions = []
    for item in manifest:
        attrs = {**item["analytics"], "product_id": item["product_id"]}
        left = dec(item["quantity"])
        identity = base_key(attrs)
        for source in pools:
            if left <= 0:
                break
            if base_key(source["stock"]) != identity or source["left"] <= 0:
                continue
            amount = min(left, source["left"])
            actions.append(
                {
                    "kind": "counted_to_quarantine",
                    "from_id": source["stock"]["id"],
                    "quantity": qty(amount),
                    "analytics": attrs,
                    "parcel_barcode": item["parcel_barcode"],
                }
            )
            source["left"] -= amount
            left -= amount
        for old in missing:
            if left <= 0:
                break
            if old["left"] <= 0 or base_key(old["analytics"]) != identity:
                continue
            amount = min(left, old["left"])
            actions.append(
                {
                    "kind": "recovered_missing",
                    "from_id": old["stock_id"],
                    "missing_id": old["id"],
                    "quantity": qty(amount),
                    "analytics": attrs,
                    "parcel_barcode": item["parcel_barcode"],
                }
            )
            old["left"] -= amount
            left -= amount
        if left:
            actions.append(
                {
                    "kind": "surplus_to_quarantine",
                    "quantity": qty(left),
                    "analytics": attrs,
                    "parcel_barcode": item["parcel_barcode"],
                }
            )
    for source in pools:
        if source["left"] > 0:
            actions.append(
                {
                    "kind": "missing_to_virtual",
                    "from_id": source["stock"]["id"],
                    "quantity": qty(source["left"]),
                    "analytics": {k: source["stock"][k] for k in ("product_id", *inv.ANALYTICS)},
                }
            )
    stock_ids = {x["stock"]["id"] for x in sources} | {
        x["from_id"] for x in actions if x.get("from_id")
    }
    stock = [s.get(c, "stock", ident, u) for ident in sorted(stock_ids)]
    missing_rows = [
        one(c, "SELECT * FROM inventory_missing WHERE id=?", (ident,))
        for ident in sorted({x["missing_id"] for x in actions if x.get("missing_id")})
    ]
    # An already present serial cannot be invented as another surplus unit.
    for action in actions:
        if action["kind"] == "surplus_to_quarantine" and action["analytics"]["serial"]:
            need(
                not any(
                    dec(x["quantity"]) > 0
                    for x in records(
                        c,
                        "SELECT quantity FROM stock WHERE owner_id=? AND serial=?",
                        (doc["owner_id"], action["analytics"]["serial"]),
                    )
                ),
                "Экземпляр учтён в другом месте. Сначала подтвердите его отсутствие там.",
                409,
                "SERIAL_ALREADY_USED",
            )
    return {
        "schema": "unit-resolution-plan-v1",
        "inventory_id": doc["id"],
        "round_ids": [x["id"] for x in reversed(rounds)],
        "manifest": manifest,
        "manifest_sha256": inv.sha(manifest),
        "comparison": comparison,
        "nodes": nodes,
        "parcels": case["snapshot"]["parcels"],
        "target_location": loc,
        "orders": orders,
        "stock": stock,
        "missing_rows": missing_rows,
        "products": {
            k: {
                "version": v["version"],
                "sku": v["sku"],
                "name": v["name"],
                "unit": v["unit"],
                "tracking": v["tracking"],
            }
            for k, v in products.items()
        },
        "actions": actions,
    }


def owned(c, u, case, row, d):
    need(
        row
        and row["status"] == "collecting"
        and row["operator_id"] == u["id"]
        and case["custodian_id"] == u["id"]
        and row["lease"]
        and d.get("resolution_lease") == row["lease"],
        "Получите актуальную физическую сессию разбора на себя",
        409,
        "UNIT_RESOLUTION_CUSTODY",
    )
    guard_location(c, u, current_plan(c, row)["snapshot"]["target_location"]["id"])


def step(c, u, row, action, data):
    c.execute(
        "INSERT INTO unit_resolution_steps VALUES(?,?,?,?,?,?)",
        (uid("urs_"), row["id"], action, dumps(data), u["id"], now()),
    )


def command(s, c, u, a, d):
    doc, case, r = inv.load(s, c, u, d.get("id"), d.get("version", -1))
    row = resolution(
        c,
        case,
        d.get("resolution_version")
        if a == "unit_inventory.area.move"
        else d.get("resolution_version", -1),
    )
    if a == "unit_inventory.area.move":
        return move_area(s, c, u, doc, case, d)
    scan_id = None
    reason = (
        inv.reason(d)
        if a.rsplit(".", 1)[-1] in ("prepare", "post", "abandon", "void", "reopen", "return")
        else ""
    )
    if a == "unit_inventory.resolve.prepare":
        no_participant(c, case, u)
        need(
            not row or row["status"] in ("planned", "collecting", "submitted", "abandoned"),
            "Разбор уже закрыт",
            409,
        )
        plan = build_plan(s, c, u, doc, case, r, d.get("location_id"))
        if row:
            previous = current_plan(c, row)["snapshot"]
            need(
                row["status"] == "abandoned"
                or plan["manifest_sha256"] == previous["manifest_sha256"]
                and plan["target_location"]["id"] == previous["target_location"]["id"],
                "После начала подготовки нельзя менять фактический состав или адрес; завершите физический разбор",
                409,
            )
            revision = row["revision"] + 1
            c.execute(
                "UPDATE unit_resolutions SET revision=?,status=?,version=version+1 WHERE id=?",
                (
                    revision,
                    "planned" if row["status"] == "abandoned" else row["status"],
                    row["id"],
                ),
            )
        else:
            row = {"id": uid("ures_"), "revision": 1}
            revision = 1
            c.execute(
                "INSERT INTO unit_resolutions(id,inventory_id,created_by,created)VALUES(?,?,?,?)",
                (row["id"], doc["id"], u["id"], now()),
            )
            for parcel in plan["parcels"]:
                c.execute(
                    "INSERT INTO unit_resolution_places(resolution_id,parcel_id)VALUES(?,?)",
                    (row["id"], parcel["id"]),
                )
        c.execute(
            "INSERT OR IGNORE INTO inventory_locks VALUES(?,?,?,?)",
            (doc["owner_id"], plan["target_location"]["id"], doc["id"], now()),
        )
        plan.update(reason=reason, prepared_by=u["id"], prepared_at=now())
        c.execute(
            "INSERT INTO unit_resolution_plans VALUES(?,?,?,?,?,?,?)",
            (
                uid("urp_"),
                row["id"],
                revision,
                dumps(plan),
                inv.sha(plan),
                u["id"],
                now(),
            ),
        )
        step(c, u, row, "prepare", {"revision": revision, "reason": reason})
        c.execute(
            "INSERT OR IGNORE INTO unit_inventory_disclosures VALUES(?,?,?,?)",
            (doc["id"], r["number"], u["id"], now()),
        )
    elif a == "unit_inventory.resolve.abandon":
        need(
            row
            and row["status"] == "planned"
            and not one(
                c,
                "SELECT id FROM unit_resolution_steps WHERE resolution_id=? AND action NOT IN('prepare','abandon')",
                (row["id"],),
            ),
            "После принятия физической области отмена запрещена; завершите разбор",
            409,
        )
        target = current_plan(c, row)["snapshot"]["target_location"]["id"]
        protected = set(case["snapshot"]["location_ids"]) | {
            x["location_id"] for x in current_plan(c, row)["snapshot"]["nodes"]
        }
        c.execute(
            "UPDATE unit_resolutions SET status='abandoned',version=version+1 WHERE id=?",
            (row["id"],),
        )
        if target not in protected:
            c.execute(
                "DELETE FROM inventory_locks WHERE inventory_id=? AND location_id=?",
                (doc["id"], target),
            )
        step(c, u, row, "abandon", {"reason": reason})
    elif a == "unit_inventory.resolve.return":
        need(row and row["status"] == "submitted", "Разбор ещё не представлен", 409)
        no_participant(c, case, u)
        c.execute(
            "UPDATE unit_resolutions SET status='collecting',lease='',version=version+1 WHERE id=?",
            (row["id"],),
        )
        step(c, u, row, "return", {"reason": reason})
    elif a == "unit_inventory.resolve.claim":
        need(
            row and row["status"] in ("planned", "collecting") and case["custodian_id"] == u["id"],
            "Сначала примите физическую область по передаче",
            409,
            "UNIT_RESOLUTION_CUSTODY",
        )
        need(
            d.get("physical_confirmed") is True and d.get("barcode") == doc["body"]["unit_barcode"],
            "Сканируйте тару и подтвердите принятие",
        )
        guard_location(c, u, current_plan(c, row)["snapshot"]["target_location"]["id"])
        lease = secrets.token_hex(16)
        c.execute(
            "UPDATE unit_resolutions SET status='collecting',operator_id=?,lease=?,version=version+1 WHERE id=?",
            (u["id"], lease, row["id"]),
        )
        c.execute(
            "INSERT OR IGNORE INTO unit_resolution_participants VALUES(?,?)",
            (row["id"], u["id"]),
        )
        step(c, u, row, "claim", {"physical_confirmed": True})
    elif a == "unit_inventory.resolve.post":
        return post(s, c, u, doc, case, r, row, d, reason)
    else:
        owned(c, u, case, row, d)
        plan = current_plan(c, row)["snapshot"]
        parcel = next(
            (x for x in plan["parcels"] if x["barcode"] == d.get("parcel_barcode")),
            None,
        )
        scans = active_scans(c, row)
        if a.endswith(".submit"):
            need(
                all(
                    x["status"] == "done"
                    for x in records(
                        c,
                        "SELECT status FROM unit_resolution_places WHERE resolution_id=?",
                        (row["id"],),
                    )
                ),
                "Проверьте и закройте все коробки",
                409,
            )
            need(
                d.get("physical_confirmed") is True,
                "Подтвердите фактическую сохранность всего разобранного товара",
            )
            c.execute(
                "UPDATE unit_resolutions SET status='submitted',lease='',version=version+1 WHERE id=?",
                (row["id"],),
            )
            step(c, u, row, "submit", {"physical_confirmed": True})
        elif a.endswith(".void"):
            scan = next(
                (x for x in scans if x["id"] == d.get("scan_id") and not x["void_id"]),
                None,
            )
            need(
                scan and d.get("physical_confirmed") is True,
                "Выберите действующий скан и подтвердите проверку",
            )
            p = next(x for x in plan["parcels"] if x["barcode"] == scan["parcel_barcode"])
            need(
                one(
                    c,
                    "SELECT status FROM unit_resolution_places WHERE resolution_id=? AND parcel_id=?",
                    (row["id"], p["id"]),
                )["status"]
                == "open",
                "Сначала откройте коробку для исправления",
            )
            c.execute(
                "INSERT INTO unit_resolution_voids VALUES(?,?,?,?,?)",
                (uid("urv_"), scan["id"], reason, u["id"], now()),
            )
            changed(c, row)
        else:
            need(
                parcel,
                "Сканируйте коробку из плана разбора",
                409,
                "WRONG_PLACE_BARCODE",
            )
            place = one(
                c,
                "SELECT * FROM unit_resolution_places WHERE resolution_id=? AND parcel_id=?",
                (row["id"], parcel["id"]),
            )
            if a.endswith(".begin") or a.endswith(".reopen"):
                need(
                    place["status"] == "pending"
                    if a.endswith(".begin")
                    else place["status"] == "done",
                    "Текущий этап коробки изменился",
                    409,
                )
                need(
                    d.get("physical_confirmed") is True,
                    "Подтвердите физическую проверку коробки",
                )
                c.execute(
                    "UPDATE unit_resolution_places SET status='open'WHERE resolution_id=? AND parcel_id=?",
                    (row["id"], parcel["id"]),
                )
                step(
                    c,
                    u,
                    row,
                    "begin" if a.endswith(".begin") else "reopen",
                    {
                        "parcel_id": parcel["id"],
                        "source_barcode": parcel["barcode"],
                        "reason": reason,
                    },
                )
                changed(c, row)
            elif a.endswith(".scan"):
                need(place["status"] == "open", "Сначала примите коробку сканированием")
                need(len(scans) < 20000, "Не более 20000 сканов")
                p = s.product(c, u, d.get("product_id"))
                need(
                    p["id"] in plan["products"]
                    and p["version"] == plan["products"][p["id"]]["version"],
                    "Товар или его профиль изменились",
                    409,
                    "PRODUCT_CHANGED",
                )
                attrs = {k: str(d.get(k, "")).strip() for k in inv.ANALYTICS}
                attrs["mark_raw"] = str(d.get("mark_raw", "")).rstrip("\r\n")
                attrs["quality"] = d.get("quality", "useful")
                attrs["state"] = d.get("state", "stock")
                amount = positive(d.get("quantity", 1))
                need(
                    p["unit"] != "шт" or amount == 1,
                    "Штучные товары сканируются по одной единице",
                )
                from app.modules.devices.tsd import product_scan

                barcode = str(d.get("barcode", "")).rstrip("\r\n")
                need(
                    product_scan(p, barcode) == 1,
                    "Сканируйте базовый код товара",
                    409,
                    "WRONG_BARCODE",
                )
                serial_code = str(d.get("serial_barcode", "")).rstrip("\r\n")
                if p["tracking"] in ("serial", "marked"):
                    need(
                        serial_code
                        == (attrs["mark_raw"] if p["tracking"] == "marked" else attrs["serial"])
                        and serial_code,
                        "Сканируйте полный код экземпляра",
                        409,
                        "WRONG_BARCODE",
                    )
                item = {
                    "parcel_barcode": parcel["barcode"],
                    "product_id": p["id"],
                    "analytics": attrs,
                }
                key = physical_key(item)
                expected = {x["key"]: dec(x["quantity"]) for x in plan["manifest"]}
                need(
                    key in expected and totals(scans).get(key, dec(0)) + amount <= expected[key],
                    "Скан не соответствует двум фактическим пересчётам или превышает их",
                    409,
                    "UNIT_RESOLUTION_SCAN_EXCESS",
                )
                scan_id = uid("urx_")
                c.execute(
                    "INSERT INTO unit_resolution_scans VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        scan_id,
                        row["id"],
                        parcel["barcode"],
                        p["id"],
                        qty(amount),
                        dumps(attrs),
                        barcode,
                        serial_code,
                        u["id"],
                        now(),
                    ),
                )
                changed(c, row)
            elif a.endswith(".finish"):
                need(
                    place["status"] == "open" and d.get("empty_checked") is True,
                    "Подтвердите, что коробка полностью разобрана и пуста",
                )
                need(
                    d.get("location_barcode") == plan["target_location"]["code"],
                    "Сканируйте физический адрес карантина",
                    409,
                    "WRONG_DESTINATION",
                )
                expected = {
                    x["key"]: dec(x["quantity"])
                    for x in plan["manifest"]
                    if x["parcel_barcode"] == parcel["barcode"]
                }
                actual = totals([x for x in scans if x["parcel_barcode"] == parcel["barcode"]])
                need(
                    expected == actual,
                    "Не весь фактический состав разобран",
                    409,
                    "UNIT_RESOLUTION_INCOMPLETE",
                )
                c.execute(
                    "UPDATE unit_resolution_places SET status='done'WHERE resolution_id=? AND parcel_id=?",
                    (row["id"], parcel["id"]),
                )
                step(
                    c,
                    u,
                    row,
                    "finish",
                    {
                        "parcel_id": parcel["id"],
                        "destination_id": plan["target_location"]["id"],
                        "destination_barcode": d["location_barcode"],
                        "source_barcode": parcel["barcode"],
                        "empty_checked": True,
                    },
                )
                changed(c, row)
            else:
                need(False, "Неизвестная операция разбора")
    s.save_doc(c, doc, doc["body"])
    s.event(
        c,
        u,
        a,
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {
            "reason": reason,
            "resolution_id": row["id"],
            "scan_id": scan_id,
            "stock_changed": False,
        },
    )
    return {
        "id": doc["id"],
        "resolution_id": row["id"],
        "resolution_scan_id": scan_id,
        "stock_changed": False,
    }


def post(s, c, u, doc, case, r, row, d, reason):
    need(row and row["status"] == "submitted", "Сначала завершите физический разбор", 409)
    no_participant(c, case, u)
    need(
        not one(
            c,
            "SELECT user_id FROM unit_resolution_participants WHERE resolution_id=? AND user_id=?",
            (row["id"], u["id"]),
        ),
        "Исполнитель не утверждает свой разбор",
        403,
        "SEPARATION_OF_DUTIES",
    )
    need(
        not one(
            c,
            "SELECT id FROM unit_resolution_plans WHERE resolution_id=? AND created_by=?",
            (row["id"], u["id"]),
        ),
        "Подготовивший план не проводит его",
        403,
        "SEPARATION_OF_DUTIES",
    )
    need(
        d.get("physical_confirmed") is True,
        "Подтвердите независимую проверку сохранности и плана",
    )
    record = current_plan(c, row)
    plan = record["snapshot"]
    fresh_plan = build_plan(s, c, u, doc, case, r, plan["target_location"]["id"])
    need(
        all(
            fresh_plan[k] == plan[k]
            for k in (
                "manifest",
                "nodes",
                "orders",
                "stock",
                "missing_rows",
                "products",
                "actions",
                "target_location",
            )
        ),
        "Учёт изменился. Выпустите новую версию плана и повторно проверьте её.",
        409,
        "UNIT_RESOLUTION_SNAPSHOT_CHANGED",
    )
    need(
        totals(active_scans(c, row)) == {x["key"]: dec(x["quantity"]) for x in plan["manifest"]},
        "Фактические сканы разбора неполны",
        409,
    )
    permit = InventoryPermit(doc["id"])
    eid = s.event(
        c,
        u,
        "unit_inventory.resolve.post",
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {"resolution_id": row["id"], "plan_sha256": record["sha256"], "reason": reason},
    )
    actions = []
    for order in plan["orders"]:
        c.execute("DELETE FROM reservations WHERE order_id=?", (order["id"],))
    for action in plan["actions"]:
        attrs = action["analytics"]
        p = s.product(c, u, attrs["product_id"])
        amount = action["quantity"]
        dest = (
            s.default_location(c, doc["warehouse_id"], "virtual")
            if action["kind"] == "missing_to_virtual"
            else plan["target_location"]["id"]
        )
        fields = {k: attrs[k] for k in inv.ANALYTICS if k != "state"}
        if action.get("from_id"):
            target = s.relocate(
                c,
                u,
                action["from_id"],
                amount,
                dest,
                eid,
                "Разбор расхождений тары: " + action["kind"],
                inventory_id=permit,
                quality=attrs["quality"],
                state="quarantine",
            )
        else:
            target = s.stock_add(
                c,
                u,
                p,
                doc["warehouse_id"],
                dest,
                amount,
                eid,
                "Акт разбора: физический излишек",
                inventory_id=permit,
                **fields,
                state="quarantine",
            )
        actual = {
            **action,
            "to_id": target,
            "destination_id": dest,
            "destination_code": s.get(c, "locations", dest, u)["code"],
            "from_location_code": s.get(
                c,
                "locations",
                next(x["location_id"] for x in plan["stock"] if x["id"] == action["from_id"]),
                u,
            )["code"]
            if action.get("from_id")
            else "Новое подтверждение актом",
            "product_snapshot": plan["products"][attrs["product_id"]],
            "physical_presence": "not_confirmed"
            if action["kind"] == "missing_to_virtual"
            else "confirmed_by_scans",
        }
        if action["kind"] == "missing_to_virtual":
            ident = uid("missing_")
            c.execute(
                "INSERT INTO inventory_missing(id,inventory_id,owner_id,warehouse_id,stock_id,analytics,quantity,remaining,created)VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    ident,
                    doc["id"],
                    doc["owner_id"],
                    doc["warehouse_id"],
                    target,
                    dumps(attrs),
                    amount,
                    amount,
                    now(),
                ),
            )
            actual["missing_id"] = ident
        if action.get("missing_id"):
            old = one(
                c,
                "SELECT remaining FROM inventory_missing WHERE id=?",
                (action["missing_id"],),
            )
            c.execute(
                "UPDATE inventory_missing SET remaining=?,version=version+1 WHERE id=?",
                (qty(dec(old["remaining"]) - dec(amount)), action["missing_id"]),
            )
        actions.append(actual)
    for parcel in plan["parcels"]:
        c.execute("UPDATE parcels SET status='invalid'WHERE id=?", (parcel["id"],))
        c.execute(
            "UPDATE handling_unit_members SET active=0,ended_at=?,ended_by=?,reason=? WHERE parcel_id=? AND active=1",
            (now(), u["id"], reason, parcel["id"]),
        )
        from app.modules.shipping.carrier_handover import unresolved

        refusal = unresolved(c, parcel["id"])
        if refusal:
            c.execute(
                "INSERT INTO carrier_refusal_resolutions VALUES(?,?,?,?,?,?,?)",
                (
                    uid("refusal_"),
                    refusal["id"],
                    parcel["id"],
                    "Физическое расформирование по акту " + doc["number"],
                    eid,
                    u["id"],
                    now(),
                ),
            )
    for node in plan["nodes"]:
        c.execute(
            "UPDATE handling_units SET status='available',version=version+1,updated=? WHERE id=?",
            (now(), node["id"]),
        )
    act_id = uid("ura_")
    for order in plan["orders"]:
        current = s.get(c, "documents", order["id"], u)
        body = json.loads(current["body"])
        body["unit_resolution_act_id"] = act_id
        body["unit_resolution_inventory_id"] = doc["id"]
        body.pop("packing_session_id", None)
        body.pop("fbo_codes", None)
        body["packing_generation"] = body.get("packing_generation", 0) + 1
        s.save_doc(c, current, body, "discrepancy_hold")
    rounds = [
        dict(x, scans=inv.scans(c, x))
        for x in records(
            c,
            "SELECT * FROM unit_inventory_rounds WHERE inventory_id=? ORDER BY number",
            (doc["id"],),
        )
    ]
    from app.modules.media.media import media_list

    for count_round in rounds:
        count_round["photos"] = media_list(s, c, u, "unit_inventory_round", count_round["id"])
        count_round.pop("lease", None)
    snapshot = {
        "schema": "unit-resolution-act-v1",
        "resolution_id": row["id"],
        "plan": plan,
        "plan_sha256": record["sha256"],
        "scans": active_scans(c, row),
        "steps": records(
            c,
            "SELECT * FROM unit_resolution_steps WHERE resolution_id=? ORDER BY created,id",
            (row["id"],),
        ),
        "photos": media_list(s, c, u, "unit_resolution", row["id"]),
        "actions": actions,
        "approved_by": u["id"],
        "approved_at": now(),
        "reason": reason,
        "stock_changed": True,
        "money_changed": False,
    }
    c.execute(
        "INSERT INTO unit_resolution_acts VALUES(?,?,?,?,?,?,?)",
        (act_id, row["id"], dumps(snapshot), inv.sha(snapshot), eid, u["id"], now()),
    )
    summary = {
        "schema": "unit-inventory-act-v2",
        "document_id": doc["id"],
        "number": doc["number"],
        "mode": case["mode"],
        "expected": case["snapshot"],
        "rounds": rounds,
        "comparison": plan["comparison"],
        "opened_parcels": [x["id"] for x in plan["parcels"]],
        "contents_checked": True,
        "stock_changed": True,
        "repacking_required": False,
        "resolution_act_id": act_id,
        "resolution_sha256": inv.sha(snapshot),
        "actions": actions,
        "approved_by": u["id"],
        "approved_at": now(),
        "reason": reason,
    }
    count_act = uid("uia_")
    c.execute(
        "INSERT INTO unit_inventory_acts VALUES(?,?,?,?,?,?,?)",
        (count_act, doc["id"], dumps(summary), inv.sha(summary), eid, u["id"], now()),
    )
    c.execute(
        "UPDATE unit_resolutions SET status='posted',lease='',version=version+1 WHERE id=?",
        (row["id"],),
    )
    c.execute("DELETE FROM unit_inventory_locks WHERE inventory_id=?", (doc["id"],))
    c.execute("DELETE FROM unit_inventory_parcel_locks WHERE inventory_id=?", (doc["id"],))
    c.execute("DELETE FROM inventory_locks WHERE inventory_id=?", (doc["id"],))
    s.save_doc(
        c,
        doc,
        {
            **doc["body"],
            "act_id": count_act,
            "resolution_act_id": act_id,
            "stock_changed": True,
        },
        "completed",
    )
    s.emit(
        c,
        eid,
        doc["owner_id"],
        "inventory_adjustment",
        {
            "inventory_id": doc["id"],
            "resolution_act_id": act_id,
            "plan_sha256": record["sha256"],
            "actions": actions,
            "orders_held": [x["id"] for x in plan["orders"]],
            "external_confirmed": False,
        },
    )
    return {"id": doc["id"], "resolution_act_id": act_id, "stock_changed": True}


def remaining_for_reserve(c, doc, body, grouped):
    if not body.get("unit_resolution_act_id"):
        return grouped
    act = one(
        c,
        "SELECT snapshot FROM unit_resolution_acts WHERE id=?",
        (body["unit_resolution_act_id"],),
    )
    need(
        act and doc["id"] in {x["id"] for x in json.loads(act["snapshot"])["plan"]["orders"]},
        "Не подтверждён источник восстановления заказа",
        409,
    )
    passed = shipped(c, doc["id"])
    need(
        all(grouped.get(pid, dec(0)) >= amount for pid, amount in passed.items()),
        "Запрошенный состав меньше переданного",
    )
    return {
        pid: amount - passed.get(pid, dec(0))
        for pid, amount in grouped.items()
        if amount > passed.get(pid, dec(0))
    }


def order_command(s, c, u, a, d):
    doc = s.get(c, "documents", d.get("id"), u)
    if doc["kind"] != "order" or doc["status"] != "discrepancy_hold":
        need(a != "order.discrepancy.restart", "Заказ не ожидает восстановления", 409)
        return None
    need(
        doc["version"] == checked_version(d.get("version", -1)),
        "Заказ изменился",
        409,
        "VERSION_CONFLICT",
    )
    reason = inv.reason(d)
    body = json.loads(doc["body"])
    record = one(
        c,
        "SELECT snapshot FROM unit_resolution_acts WHERE id=?",
        (body.get("unit_resolution_act_id"),),
    )
    need(
        record and doc["id"] in {x["id"] for x in json.loads(record["snapshot"])["plan"]["orders"]},
        "Не подтверждён источник восстановления",
        409,
    )
    need(
        not one(c, "SELECT id FROM reservations WHERE order_id=?", (doc["id"],)),
        "Резерв уже изменился",
        409,
    )
    if a == "order.cancel":
        need(
            one(
                c,
                "SELECT id FROM unit_resolution_acts WHERE id=?",
                (body.get("unit_resolution_act_id"),),
            ),
            "Не найден акт разбора",
            409,
        )
        status = "partially_canceled" if shipped(c, doc["id"]) else "canceled"
        body["remaining_cancel_reason"] = reason
        s.save_doc(c, doc, body, status)
        eid = s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {
                "reason": reason,
                "resolution_act_id": body["unit_resolution_act_id"],
                "physical_goods_in_quarantine": True,
            },
        )
        s.emit(
            c,
            eid,
            doc["owner_id"],
            "order_cancelled",
            {"order_id": doc["id"], "remaining_only": bool(shipped(c, doc["id"]))},
        )
        return {"id": doc["id"], "status": status}
    s.save_doc(c, doc, body, "new")
    s.event(
        c,
        u,
        a,
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {"reason": reason, "resolution_act_id": body["unit_resolution_act_id"]},
    )
    return {"id": doc["id"], **s.reserve(c, u, doc["id"])}


def media_access(s, c, u, ident, write=False):
    row = one(c, "SELECT * FROM unit_resolutions WHERE id=?", (ident,))
    need(row, "Разбор не найден", 404)
    doc, case, r = inv.load(s, c, u, row["inventory_id"])
    need(s.permitted(u, "inventory.read"), "Нет доступа", 403)
    guard_location(c, u, current_plan(c, row)["snapshot"]["target_location"]["id"])
    if write:
        need(
            row["status"] == "collecting"
            and row["operator_id"] == u["id"]
            and case["custodian_id"] == u["id"],
            "Фото добавляет текущий исполнитель физического разбора",
            403,
        )
    else:
        need(
            row["status"] == "posted"
            or s.permitted(u, "inventory.approve")
            or row["operator_id"] == u["id"]
            or case["custodian_id"] == u["id"],
            "Нет доступа к материалам разбора",
            403,
        )
    if row["status"] != "posted":
        c.execute(
            "INSERT OR IGNORE INTO unit_inventory_disclosures VALUES(?,?,?,?)",
            (doc["id"], r["number"], u["id"], now()),
        )
    return doc


def page(s, user, ident):
    with s.db.connect() as c:
        u = fresh(s, c, user)
        need(s.permitted(u, "inventory.read"), "Нет доступа к разбору", 403)
        doc, case, r = inv.load(s, c, u, ident)
        row = resolution(c, case)
        if not row:
            return {"resolution": None}
        need(
            row["status"] == "posted"
            or s.permitted(u, "inventory.approve")
            or case["custodian_id"] == u["id"]
            or row["operator_id"] == u["id"],
            "Разбор доступен проверяющему или хранителю",
            403,
        )
        if row["status"] != "posted":
            c.execute(
                "INSERT OR IGNORE INTO unit_inventory_disclosures VALUES(?,?,?,?)",
                (doc["id"], r["number"], u["id"], now()),
            )
        plan = current_plan(c, row)
        guard_location(c, u, plan["snapshot"]["target_location"]["id"])
        value = plan["snapshot"]
        can_review = s.permitted(u, "inventory.approve")
        can_book = can_review or row["status"] == "posted" and s.permitted(u, "stock.read")
        result = {
            "document_id": doc["id"],
            "document_version": doc["version"],
            "resolution": {k: v for k, v in row.items() if k != "lease"},
            "plan": value
            if can_book
            else {
                **{
                    k: value[k]
                    for k in (
                        "manifest",
                        "manifest_sha256",
                        "target_location",
                        "products",
                    )
                },
                "parcels": [
                    {k: p[k] for k in ("id", "barcode", "order_id")} for p in value["parcels"]
                ],
            },
            "plan_sha256": plan["sha256"],
            "places": records(
                c,
                "SELECT * FROM unit_resolution_places WHERE resolution_id=?",
                (row["id"],),
            ),
            "scans": active_scans(c, row),
            "can_prepare": can_review,
            "custodian_id": case["custodian_id"],
            "can_post": can_review
            and not one(
                c,
                "SELECT id FROM unit_resolution_plans WHERE resolution_id=? AND created_by=?",
                (row["id"], u["id"]),
            )
            and not one(
                c,
                "SELECT user_id FROM unit_resolution_participants WHERE resolution_id=? AND user_id=?",
                (row["id"], u["id"]),
            )
            and not one(
                c,
                "SELECT p.user_id FROM unit_inventory_participants p JOIN unit_inventory_rounds q ON q.id=p.round_id WHERE q.inventory_id=? AND p.user_id=?",
                (doc["id"], u["id"]),
            ),
        }
        if row["operator_id"] == u["id"]:
            result["resolution"]["lease"] = row["lease"]
        act = one(c, "SELECT * FROM unit_resolution_acts WHERE resolution_id=?", (row["id"],))
        if act:
            snapshot = json.loads(act["snapshot"])
            result["act"] = {
                "id": act["id"],
                "sha256": act["sha256"],
                "snapshot": snapshot
                if can_book
                else {
                    k: snapshot[k]
                    for k in (
                        "actions",
                        "reason",
                        "approved_by",
                        "approved_at",
                        "stock_changed",
                        "money_changed",
                    )
                },
            }
        return result
