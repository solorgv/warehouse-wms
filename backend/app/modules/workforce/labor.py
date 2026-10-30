"""Immutable operational observations and versioned, explicitly estimated norms.

No historical activity is invented. Stock output comes from committed movements;
HID scans are a separate activity measure. Actual clock time is never allocated
to a client/zone/operation by guessing the gaps between commands.
"""

import hashlib, json, re
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone, timedelta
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
from app.modules.workforce.staff import (
    checked_version,
    fresh,
    parsed_time,
    metrics as clock_metrics,
    location_allowed,
)

OPERATIONS = {
    "inbound": "Приёмка",
    "picking": "Комплектация",
    "putaway": "Размещение и перемещение",
    "packing": "Упаковка",
    "shipping": "Отгрузка",
    "quality": "Контроль качества",
    "returns": "Возвраты",
    "inventory": "Инвентаризация адресов",
    "unit_inventory": "Пересчёт тары",
}
METRICS = {
    "quantity": "Фактические товарные единицы",
    "parcels": "Законченные коробки",
    "acts": "Оформленные акты",
    "rounds": "Сданные раунды",
    "scans": "Подтверждённые сканы",
}
FACTORS = {
    "serial": "Экземплярный учёт",
    "marked": "Маркировка",
    "lot": "Партионный учёт",
    "measured": "Мерный товар",
    "fragile": "Подтверждённая хрупкость",
    "nested": "Фактически посчитанная вложенная тара",
    "photo": "Фото в оформленном контроле",
}
_events = ContextVar("labor_command_events", default=None)


def initialize(c, started):
    c.execute("INSERT OR IGNORE INTO labor_meta VALUES(?,?)", ("capture_started", started))


@contextmanager
def collect():
    events = []
    token = _events.set(events)
    try:
        yield events
    finally:
        _events.reset(token)


def remember(event_id):
    events = _events.get()
    if events is not None:
        events.append(event_id)


def sha(value):
    return hashlib.sha256(dumps(value).encode()).hexdigest()


def formatted(value):
    return format(value.normalize(), "f")


def norm_page(s, user):
    with s.db.connect() as c:
        u = fresh(s, c, user)
        need(
            s.permitted(u, "staff.read") or s.permitted(u, "labor.norm.manage"),
            "Нет доступа к нормативам",
            403,
        )
        items = []
        for row in records(
            c,
            "SELECT n.*,v.snapshot,v.sha256,v.created FROM labor_norms n JOIN labor_norm_versions v ON v.norm_id=n.id AND v.revision=n.current_revision ORDER BY n.operation,n.name",
        ):
            if (
                s.visible(u, row)
                and (not u["owners"] or row["owner_id"])
                and (not u["warehouses"] or row["warehouse_id"])
            ):
                items.append({**row, "snapshot": json.loads(row["snapshot"])})
        return {
            "items": items,
            "operations": OPERATIONS,
            "metrics": {k: v for k, v in METRICS.items() if k != "scans"},
            "factors": FACTORS,
            "can_manage": s.permitted(u, "labor.norm.manage"),
        }


def publish(s, c, u, d):
    owner = d.get("owner_id") or None
    wh = d.get("warehouse_id") or None
    s.scope(u, owner, wh)
    need(not u["owners"] or owner, "Для ограниченной области укажите клиента")
    need(not u["warehouses"] or wh, "Для ограниченной области укажите склад")
    operation = d.get("operation")
    metric = d.get("metric")
    unit = str(d.get("unit", "")).strip()
    need(
        operation in OPERATIONS and metric in METRICS and metric != "scans" and 0 < len(unit) <= 40,
        "Выберите операцию, законченный результат и единицу измерения",
    )
    fixed = {"parcels": "короб", "acts": "акт", "rounds": "раунд"}
    need(
        metric not in fixed or unit == fixed[metric],
        "Единица выбранного результата: " + fixed.get(metric, ""),
    )
    seconds = dec(d.get("seconds", 0))
    need(0 < seconds <= 86400, "Норматив — от 0 до 86400 секунд на единицу")
    factors = d.get("factors", {})
    need(
        isinstance(factors, dict) and not set(factors) - set(FACTORS),
        "Неизвестный фактор сложности",
    )
    factors = {k: qty(dec(v)) for k, v in factors.items()}
    need(
        all(Decimal("0.1") <= dec(x) <= 100 for x in factors.values()),
        "Коэффициенты сложности — от 0,1 до 100",
    )
    priority = dec(d.get("priority", 0))
    need(
        priority == int(priority) and -100 <= priority <= 100,
        "Приоритет — целое число от −100 до 100",
    )
    priority = int(priority)
    code = str(d.get("code", "")).strip()
    name = str(d.get("name", "")).strip()
    reason = str(d.get("reason", "")).strip()
    need(
        re.fullmatch(r"[A-Za-z0-9_-]{2,80}", code)
        and 2 <= len(name) <= 150
        and 3 <= len(reason) <= 2000,
        "Укажите код, название и основание",
    )
    old = one(c, "SELECT * FROM labor_norms WHERE id=?", (d.get("id"),)) if d.get("id") else None
    if old:
        s.scope(u, old["owner_id"], old["warehouse_id"])
        need(
            old["version"] == checked_version(d.get("version", 0)),
            "Норматив изменился",
            409,
            "VERSION_CONFLICT",
        )
        need(
            all(
                old[k] == v
                for k, v in [
                    ("code", code),
                    ("owner_id", owner),
                    ("warehouse_id", wh),
                    ("operation", operation),
                    ("metric", metric),
                    ("unit", unit),
                ]
            ),
            "Контекст существующего норматива не меняется; создайте новый",
        )
    else:
        need(
            not one(c, "SELECT id FROM labor_norms WHERE code=?", (code,)),
            "Код норматива занят",
            409,
        )
    need(
        isinstance(d.get("active", True), bool),
        "Признак активности должен быть логическим",
    )
    need(dec(d.get("priority", 0)) == priority, "Приоритет должен быть целым числом")
    active = int(d.get("active", True))
    specificity = int(bool(owner)) + int(bool(wh))
    if active:
        for other in records(
            c,
            "SELECT * FROM labor_norms WHERE operation=? AND metric=? AND unit=? AND priority=? AND active=1",
            (operation, metric, unit, priority),
        ):
            overlaps = (not owner or not other["owner_id"] or owner == other["owner_id"]) and (
                not wh or not other["warehouse_id"] or wh == other["warehouse_id"]
            )
            need(
                not (
                    other["id"] != (old or {}).get("id")
                    and overlaps
                    and int(bool(other["owner_id"])) + int(bool(other["warehouse_id"]))
                    == specificity
                ),
                "Пересекающиеся нормативы одинакового приоритета: уточните контекст или приоритет",
                409,
                "LABOR_NORM_AMBIGUOUS",
            )
    ident = old["id"] if old else uid("norm_")
    revision = old["current_revision"] + 1 if old else 1
    snapshot = {
        "code": code,
        "name": name,
        "owner_id": owner,
        "warehouse_id": wh,
        "operation": operation,
        "metric": metric,
        "unit": unit,
        "seconds": qty(seconds),
        "factors": factors,
        "priority": priority,
        "active": bool(active),
        "reason": reason,
        "source": "approved_manual_norm",
    }
    if old:
        c.execute(
            "UPDATE labor_norms SET name=?,priority=?,active=?,current_revision=?,version=version+1 WHERE id=?",
            (name, priority, active, revision, ident),
        )
    else:
        c.execute(
            "INSERT INTO labor_norms VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                code,
                name,
                owner,
                wh,
                operation,
                metric,
                unit,
                priority,
                active,
                revision,
                1,
            ),
        )
    version_id = uid("normv_")
    c.execute(
        "INSERT INTO labor_norm_versions VALUES(?,?,?,?,?,?,?)",
        (version_id, ident, revision, dumps(snapshot), sha(snapshot), u["id"], now()),
    )
    s.event(
        c,
        u,
        "staff.norm.publish",
        ident,
        owner or "",
        wh or "",
        {"revision": revision, "reason": reason},
    )
    return {"id": ident, "revision": revision, "version_id": version_id}


def binding(c, owner, wh, operation, metric, unit, amount, features):
    norms = records(
        c,
        "SELECT n.*,v.id AS version_id,v.snapshot FROM labor_norms n JOIN labor_norm_versions v ON v.norm_id=n.id AND v.revision=n.current_revision WHERE n.operation=? AND n.metric=? AND n.unit=? AND n.active=1",
        (operation, metric, unit),
    )
    eligible = [
        x for x in norms if x["owner_id"] in (None, owner) and x["warehouse_id"] in (None, wh)
    ]
    eligible.sort(
        key=lambda x: (
            x["priority"],
            int(bool(x["owner_id"])) + int(bool(x["warehouse_id"])),
        ),
        reverse=True,
    )
    if not eligible:
        return None, None, {}
    chosen = eligible[0]
    body = json.loads(chosen["snapshot"])
    used = {key: value for key, value in body["factors"].items() if features.get(key)}
    factor = Decimal(1)
    for value in used.values():
        factor *= Decimal(value)
    return (
        chosen["version_id"],
        formatted(Decimal(body["seconds"]) * amount * factor),
        {
            "revision": chosen["current_revision"],
            "code": chosen["code"],
            "seconds_per_unit": body["seconds"],
            "applied_factors": used,
            "total_factor": formatted(factor),
        },
    )


def capture(s, c, event_ids, command, result):
    for event_id in event_ids:
        event = one(c, "SELECT * FROM events WHERE id=?", (event_id,))
        # Preview operations roll back their savepoint, including temporary events.
        # Only events still committed in this command may produce labor observations.
        if not event:
            continue
        a = event["action"]
        details = json.loads(event["details"])
        obj = event["object_id"]
        session = None
        task = None
        case = None
        features = {}
        rework = False
        operation = None
        context = {"object_id": obj, "action": a}
        location = None
        rows = []
        if a == "receipt.post":
            operation = "inbound"
        elif a == "order.ship":
            operation = "shipping"
        elif a == "return.post":
            operation = "returns"
        elif a == "task.scan":
            task = one(c, "SELECT * FROM tasks WHERE id=?", (obj,))
            kind = task["kind"]
            operation = "picking" if "pick" in kind or kind == "reverse" else "putaway"
            rework = kind == "reverse" or bool(
                json.loads(
                    one(
                        c,
                        "SELECT body FROM documents WHERE id=?",
                        (task["document_id"],),
                    )["body"]
                ).get("unit_resolution_act_id")
            )
            location = (
                details.get("destination_location_id")
                if details.get("phase") == "destination"
                else details.get("source_location_id")
            )
            context["scan_phase"] = details.get("phase")
            rows.append(
                {
                    "metric": "scans",
                    "quantity": dec(1),
                    "unit": "скан",
                    "category": "activity",
                    "key": "scan",
                }
            )
        elif a in ("unit_inventory.resolve.scan", "unit_inventory.resolve.post"):
            from app.modules.inventory.unit_resolution import current_plan

            resolved = one(
                c,
                "SELECT * FROM unit_resolutions WHERE id=?",
                (details.get("resolution_id"),),
            )
            operation = "unit_inventory"
            rework = True
            if resolved:
                plan = current_plan(c, resolved)["snapshot"]
                location = plan["nodes"][0]["location_id"]
                context.update(
                    unit_resolution_id=resolved["id"],
                    unit_resolution_scan_id=details.get("scan_id"),
                )
            rows.append(
                {
                    "metric": "scans" if a.endswith(".scan") else "acts",
                    "quantity": dec(1),
                    "unit": "скан" if a.endswith(".scan") else "акт",
                    "category": "activity" if a.endswith(".scan") else "output",
                    "key": "scan" if a.endswith(".scan") else "act",
                }
            )
        elif a in ("tsd.receipt.add", "tsd.pack.scan"):
            session = one(c, "SELECT * FROM scan_sessions WHERE id=?", (obj,))
            body = json.loads(session["body"])
            operation = "inbound" if a == "tsd.receipt.add" else "packing"
            rework = bool(body.get("repacking"))
            context.update(session_id=obj, session_scan_id=details.get("line_id"))
            if a == "tsd.pack.scan":
                scanned = body.get("scans", [])
                if body.get("packing_mode") == "multi" or body.get("places"):
                    place = next(
                        (x for x in body.get("places", []) if x["id"] == body.get("active_place")),
                        {},
                    )
                    scanned = place.get("scans", [])
                if scanned:
                    context["session_scan_id"] = scanned[-1].get("id")
            rows.append(
                {
                    "metric": "scans",
                    "quantity": dec(1),
                    "unit": "скан",
                    "category": "activity",
                    "key": "scan",
                }
            )
        elif a == "order.pack":
            operation = "packing"
            session_id = details.get("session_id")
            session = (
                one(c, "SELECT * FROM scan_sessions WHERE id=?", (session_id,))
                if session_id
                else None
            )
            rework = bool(session and json.loads(session["body"]).get("repacking"))
            context["session_id"] = session_id
            places = details.get("places")
            amount = (
                len(places)
                if isinstance(places, list)
                else sum(
                    x["boxes"]
                    for x in records(
                        c,
                        "SELECT boxes FROM parcels WHERE order_id=? AND status<>'invalid'",
                        (obj,),
                    )
                )
            )
            rows.append(
                {
                    "metric": "parcels",
                    "quantity": dec(amount),
                    "unit": "короб",
                    "category": "output",
                    "key": "parcels",
                }
            )
        elif a in ("quality.sample.scan", "quality.inspection.complete"):
            operation = "quality"
            case = one(c, "SELECT * FROM quality_cases WHERE id=?", (obj,))
            rework = bool(case and case["case_index"] > 1)
            if case:
                snapshot = json.loads(case["snapshot"])
                sources = snapshot.get("sources", [])
                locations = {x.get("location_id") for x in sources if x.get("location_id")}
                location = next(iter(locations)) if len(locations) == 1 else None
            if a.endswith("complete"):
                rows.append(
                    {
                        "metric": "acts",
                        "quantity": dec(1),
                        "unit": "акт",
                        "category": "output",
                        "key": "act",
                    }
                )
                act = one(
                    c,
                    "SELECT snapshot FROM quality_acts WHERE id=?",
                    (details.get("act_id"),),
                )
                features["photo"] = bool(act and json.loads(act["snapshot"]).get("evidence"))
            else:
                rows.append(
                    {
                        "metric": "scans",
                        "quantity": dec(1),
                        "unit": "скан",
                        "category": "activity",
                        "key": "scan",
                    }
                )
        elif a in (
            "unit_inventory.scan",
            "unit_inventory.submit",
            "unit_inventory.approve",
            "inventory.scan",
            "inventory.round.submit",
            "inventory.approve",
        ):
            operation = "unit_inventory" if a.startswith("unit_") else "inventory"
            unit_case = (
                one(c, "SELECT * FROM unit_inventories WHERE id=?", (obj,))
                if operation == "unit_inventory"
                else None
            )
            if unit_case:
                snapshot = json.loads(unit_case["snapshot"])
                location = snapshot["units"][0]["location_id"]
                features["nested"] = (
                    one(
                        c,
                        "SELECT count(*)AS n FROM unit_inventory_scans s JOIN unit_inventory_rounds r ON r.id=s.round_id LEFT JOIN unit_inventory_voids v ON v.scan_id=s.id WHERE r.inventory_id=? AND r.number=? AND s.kind='unit'AND v.id IS NULL",
                        (obj, unit_case["round_number"]),
                    )["n"]
                    > 1
                )
                rework = details.get("round_number", 1) > 1
                context["unit_scan_id"] = (
                    result.get("scan_id") if a == "unit_inventory.scan" else None
                )
            else:
                location = details.get("location_id")
            if a.endswith("scan"):
                rows.append(
                    {
                        "metric": "scans",
                        "quantity": dec(1),
                        "unit": "скан",
                        "category": "activity",
                        "key": "scan",
                    }
                )
            elif a.endswith("submit"):
                rows.append(
                    {
                        "metric": "rounds",
                        "quantity": dec(1),
                        "unit": "раунд",
                        "category": "output",
                        "key": "round",
                    }
                )
            else:
                rows.append(
                    {
                        "metric": "acts",
                        "quantity": dec(1),
                        "unit": "акт",
                        "category": "output",
                        "key": "act",
                    }
                )
        elif a == "return.scan":
            operation = "returns"
            rows.append(
                {
                    "metric": "scans",
                    "quantity": dec(1),
                    "unit": "скан",
                    "category": "activity",
                    "key": "scan",
                }
            )
        if not operation:
            continue
        movements = records(c, "SELECT * FROM movements WHERE event_id=? ORDER BY id", (event_id,))
        if a in ("receipt.post", "order.ship", "return.post", "task.scan"):
            for movement in movements:
                stock_id = (
                    movement["from_id"] if a in ("order.ship", "task.scan") else movement["to_id"]
                )
                if not stock_id:
                    continue
                stock = one(c, "SELECT location_id FROM stock WHERE id=?", (stock_id,))
                p = one(c, "SELECT * FROM products WHERE id=?", (movement["product_id"],))
                attributes = json.loads(p["attributes"])
                custom = attributes.get("custom", {})
                custom = custom if isinstance(custom, dict) else {}
                product_features = {
                    "serial": p["tracking"] == "serial",
                    "marked": p["tracking"] == "marked",
                    "lot": p["tracking"] == "lot",
                    "measured": p["unit"].lower() in ("кг", "г", "м", "л", "м²", "м³", "м3"),
                    "fragile": custom.get("fragile_confirmed") is True,
                }
                rows.append(
                    {
                        "metric": "quantity",
                        "quantity": dec(movement["quantity"]),
                        "unit": p["unit"],
                        "category": "output",
                        "key": movement["id"],
                        "location_id": stock["location_id"] if stock else None,
                        "features": product_features,
                        "product_id": p["id"],
                    }
                )
        clock = one(
            c,
            "SELECT * FROM work_clocks WHERE user_id=? AND ended_at=''",
            (event["user_id"],),
        )
        department = {
            "inbound": "inbound",
            "picking": "picking",
            "putaway": "inbound",
            "packing": "packing",
            "shipping": "shipping",
            "quality": "quality",
            "returns": "quality",
            "inventory": "inventory",
            "unit_inventory": "inventory",
        }[operation]
        for row in rows:
            initialize(c, event["created"])
            loc = one(
                c,
                "SELECT zone FROM locations WHERE id=?",
                (row.get("location_id") or location,),
            )
            zone = loc["zone"] if loc else ""
            version, seconds, norm = binding(
                c,
                event["owner_id"],
                event["warehouse_id"],
                operation,
                row["metric"],
                row["unit"],
                row["quantity"],
                {**features, **row.get("features", {})},
            )
            snapshot = {
                **context,
                "product_id": row.get("product_id"),
                "norm": norm,
                "features": {**features, **row.get("features", {})},
                "manual_norm_not_actual_duration": True,
            }
            c.execute(
                "INSERT INTO labor_facts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    uid("labor_"),
                    event_id,
                    row["key"],
                    event["user_id"],
                    clock["id"] if clock else None,
                    clock["shift_id"] if clock else None,
                    event["owner_id"],
                    event["warehouse_id"],
                    zone,
                    department,
                    operation,
                    row["metric"],
                    qty(row["quantity"]),
                    row["unit"],
                    int(rework),
                    row["category"],
                    version,
                    seconds,
                    dumps(snapshot),
                    event["created"],
                ),
            )


def status(c, row, cache):
    snapshot = row["snapshot"]
    scan = snapshot.get("unit_scan_id")
    if scan and one(c, "SELECT id FROM unit_inventory_voids WHERE scan_id=?", (scan,)):
        return "corrected"
    if snapshot.get("unit_resolution_scan_id"):
        if one(
            c,
            "SELECT id FROM unit_resolution_voids WHERE scan_id=?",
            (snapshot["unit_resolution_scan_id"],),
        ):
            return "corrected"
        resolved = one(
            c,
            "SELECT status FROM unit_resolutions WHERE id=?",
            (snapshot["unit_resolution_id"],),
        )
        if resolved and resolved["status"] != "posted":
            return "provisional"
    session_id = snapshot.get("session_id")
    if session_id and row["category"] == "activity":
        if session_id not in cache:
            session = one(c, "SELECT status,body FROM scan_sessions WHERE id=?", (session_id,))
            cache[session_id] = session
        session = cache[session_id]
        if session and session["status"] == "canceled":
            return "canceled"
        if session and snapshot.get("session_scan_id"):
            body = json.loads(session["body"])
            scans = body.get("scans", []) + body.get("lines", [])
            for place in body.get("places", []):
                scans += place.get("scans", [])
            if not any(
                (x.get("id") or x.get("line_id")) == snapshot["session_scan_id"] for x in scans
            ):
                return "corrected"
        if session and session["status"] == "open":
            return "provisional"
    return "rework" if row["rework"] else "confirmed"


def report(s, user, query):
    with s.db.connect() as c:
        u = fresh(s, c, user)
        leader = s.permitted(u, "staff.read")
        need(
            leader or s.permitted(u, "staff.clock"),
            "Нет доступа к показателям сотрудников",
            403,
        )
        end = (
            parsed_time(query["until"])
            if query.get("until")
            else datetime.now(timezone.utc) + timedelta(seconds=1)
        )
        start = parsed_time(query["since"]) if query.get("since") else end - timedelta(days=7)
        need(
            timedelta(0) < end - start <= timedelta(days=32),
            "Период показателей — до 32 дней",
        )
        capture_start = one(c, "SELECT value FROM labor_meta WHERE key=?", ("capture_started",))
        user_id = query.get("user_id") or None
        if not leader:
            need(
                user_id in (None, u["id"]),
                "Можно просматривать только свои показатели",
                403,
            )
            user_id = u["id"]
        sql = "SELECT * FROM labor_facts WHERE created>=? AND created<?"
        args = [start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds")]
        for key in ("owner_id", "warehouse_id", "zone", "operation", "shift_id"):
            if query.get(key):
                sql += " AND " + key + "=?"
                args.append(query[key])
        if user_id:
            sql += " AND user_id=?"
            args.append(user_id)
        for key, values in [
            ("owner_id", u["owners"]),
            ("warehouse_id", u["warehouses"]),
        ]:
            if values:
                sql += " AND " + key + " IN(" + ",".join("?" for _ in values) + ")"
                args.extend(values)
        raw = records(c, sql + " ORDER BY created,id LIMIT 10001", args)
        truncated = len(raw) > 10000
        facts = []
        groups = {}
        cache = {}
        norm_total = Decimal(0)
        priced = 0
        unpriced = 0
        for row in raw[:10000]:
            if not location_allowed(u, {"warehouse_id": row["warehouse_id"], "zone": row["zone"]}):
                continue
            row["snapshot"] = json.loads(row["snapshot"])
            row["status"] = status(c, row, cache)
            eligible = row["category"] == "output" and row["status"] == "confirmed"
            row["norm_counted"] = eligible and row["norm_seconds"] is not None
            if eligible:
                if row["norm_seconds"] is None:
                    unpriced += 1
                else:
                    priced += 1
                    norm_total += Decimal(row["norm_seconds"])
            dimension = tuple(
                row[k]
                for k in (
                    "user_id",
                    "shift_id",
                    "owner_id",
                    "warehouse_id",
                    "zone",
                    "operation",
                    "metric",
                    "unit",
                )
            )
            group = groups.setdefault(
                dimension,
                {
                    k: row[k]
                    for k in (
                        "user_id",
                        "shift_id",
                        "owner_id",
                        "warehouse_id",
                        "zone",
                        "operation",
                        "metric",
                        "unit",
                    )
                },
            )
            group.setdefault("_confirmed", Decimal(0))
            group.setdefault("_rework", Decimal(0))
            group.setdefault("_other", Decimal(0))
            group.setdefault("_norm", Decimal(0))
            group[
                "_confirmed"
                if row["status"] == "confirmed"
                else "_rework"
                if row["status"] == "rework"
                else "_other"
            ] += Decimal(row["quantity"])
            group["_norm"] += Decimal(row["norm_seconds"]) if row["norm_counted"] else 0
            facts.append(row)
        items = []
        for group in groups.values():
            worker = one(c, "SELECT name FROM users WHERE id=?", (group["user_id"],))
            group.update(
                user_name=worker["name"] if worker else "Сотрудник",
                confirmed_quantity=formatted(group.pop("_confirmed")),
                rework_quantity=formatted(group.pop("_rework")),
                other_quantity=formatted(group.pop("_other")),
                norm_seconds=formatted(group.pop("_norm")),
            )
            items.append(group)
        # Clock intervals have no invented client/operation attribution.
        actual_time_available = (
            not any(query.get(k) for k in ("owner_id", "zone", "operation"))
            and not u["owners"]
            and not u["warehouses"]
        )
        time = {"working": 0, "pause": 0, "waiting": 0}
        if actual_time_available:
            people = {row["user_id"] for row in facts}
            if user_id:
                people = {user_id}
            else:
                people.update(
                    x["user_id"]
                    for x in records(
                        c,
                        "SELECT DISTINCT user_id FROM work_clocks WHERE start_at<? AND (ended_at=''OR ended_at>?)",
                        (end.isoformat(), start.isoformat()),
                    )
                )
            for person_id in people:
                # A warehouse/shift filter cannot be applied to undimensioned intervals by guessing.
                if query.get("warehouse_id") or query.get("shift_id"):
                    actual_time_available = False
                    break
                value = clock_metrics(c, person_id, start.isoformat(), end.isoformat())
                for key in time:
                    time[key] += value["seconds"][key]
        return {
            "items": items,
            "facts": facts[:200],
            "facts_returned": len(facts),
            "facts_details_limit": 200,
            "truncated": truncated,
            "since": start.isoformat(),
            "until": end.isoformat(),
            "capture_started": capture_start["value"] if capture_start else None,
            "historical_activity_backfilled": False,
            "period_has_uncaptured_history": bool(
                capture_start and start < parsed_time(capture_start["value"])
            ),
            "norm_seconds": formatted(norm_total),
            "norm_covered_outputs": priced,
            "norm_uncovered_outputs": unpriced,
            "actual_time": time if actual_time_available else None,
            "time_basis": "Отмеченные интервалы работы, перерывов и ожидания. Время по клиентам, зонам и операциям не распределяется предположением.",
            "operations": OPERATIONS,
            "metrics": METRICS,
            "can_see_team": leader,
            "money_calculated": False,
        }
