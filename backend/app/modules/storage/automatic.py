"""Bounded automatic putaway/min-max replenishment; plans reuse physical scan commands."""

import json, time
from datetime import date, timedelta
from app.infrastructure.persistence.sqlite import one, records, uid, dumps, dec, qty, now
from app.shared.errors import need, AppError
from app.modules.storage.planning import command as plan, source
from app.modules.storage.capacity import incoming

PREFIX = "storage.rule:"


def rules(s, c, u):
    return [
        json.loads(r["value"])
        for r in records(
            c, "SELECT value FROM settings WHERE key LIKE 'storage.rule:%' ORDER BY key"
        )
        if s.visible(u, json.loads(r["value"]))
    ]


def load(s, c, u, ident):
    row = one(c, "SELECT value FROM settings WHERE key=?", (PREFIX + str(ident),))
    need(row, "Правило не найдено", 404)
    rule = json.loads(row["value"])
    s.scope(u, rule["owner_id"], rule["warehouse_id"])
    return rule


def build(s, c, u, rule):
    need(rule["active"], "Правило отключено", 409)
    locations = records(
        c,
        "SELECT * FROM locations WHERE warehouse_id=? AND kind='storage' AND blocked=0 ORDER BY code",
        (rule["warehouse_id"],),
    )
    targets = [
        loc
        for loc in locations
        if (
            loc["id"] == rule["target_id"]
            if rule["mode"] == "replenishment"
            else loc["zone"] == rule["target_zone"]
        )
    ]
    created, issues = [], []
    stocks = records(
        c,
        "SELECT st.* FROM stock st JOIN locations l ON l.id=st.location_id WHERE st.owner_id=? AND st.warehouse_id=? AND l.zone=? AND st.quality='useful' AND st.state='stock' ORDER BY CASE WHEN expiry='' THEN '9999-12-31' ELSE expiry END,st.id LIMIT 501",
        (rule["owner_id"], rule["warehouse_id"], rule["source_zone"]),
    )
    for loc in targets[:100]:
        needed = None
        if rule["mode"] == "replenishment":
            current = sum(
                (
                    dec(x["quantity"])
                    for x in records(
                        c,
                        "SELECT quantity FROM stock WHERE owner_id=? AND product_id=? AND location_id=? AND state='stock' AND quality='useful'",
                        (rule["owner_id"], rule["product_id"], loc["id"]),
                    )
                ),
                dec(0),
            )
            current += sum(
                (
                    dec(x["quantity"])
                    for x in incoming(c, loc["id"])
                    if x["product_id"] == rule["product_id"]
                ),
                dec(0),
            )
            if current > dec(rule["minimum"]):
                continue
            needed = dec(rule["maximum"]) - current
        for row in stocks:
            if len(created) >= 20:
                break
            if (
                row["location_id"] == loc["id"]
                or rule["product_id"]
                and row["product_id"] != rule["product_id"]
            ):
                continue
            available = max(dec(0), s.free(c, row["id"]))
            amount = min(available, needed) if needed is not None else available
            if amount <= 0:
                continue
            p = s.product(c, u, row["product_id"])
            if (
                row["expiry"]
                and row["expiry"] < (date.today() + timedelta(days=p["min_days"])).isoformat()
            ):
                continue
            if p["tracking"] in ("serial", "marked"):
                amount = min(amount, dec(1))
            # A binary search chooses a quantity fitting both actual and held capacity.
            low, high = dec(0), amount
            for step in range(32):
                candidate = high if step == 0 else (low + high) / 2
                try:
                    source(s, c, u, row["id"], candidate)
                    s.validate_location(c, u, p, loc["id"], row["warehouse_id"], candidate)
                    low = candidate
                    if low == amount:
                        break
                except AppError as ex:
                    if ex.code != "LOCATION_CAPACITY_EXCEEDED":
                        issues.append({"stock_id": row["id"], "message": str(ex)})
                        break
                    high = candidate
            amount = (
                low.to_integral(rounding="ROUND_FLOOR")
                if p["unit"] == "шт"
                else low.quantize(dec(".001"), rounding="ROUND_FLOOR")
            )
            if amount <= 0:
                continue
            c.execute("SAVEPOINT automatic_item")
            try:
                result = plan(
                    s,
                    c,
                    u,
                    "storage.plan",
                    {
                        "stock_id": row["id"],
                        "stock_version": row["version"],
                        "quantity": qty(amount),
                        "destination_id": loc["id"],
                        "kind": rule["mode"],
                        "reason": "По правилу «" + rule["name"] + "»",
                    },
                )
                created.append(
                    {
                        **result,
                        "product_id": p["id"],
                        "product_name": p["name"],
                        "quantity": qty(amount),
                        "unit": p["unit"],
                        "source_id": row["location_id"],
                        "destination_id": loc["id"],
                    }
                )
                if needed is not None:
                    needed -= amount
                    if needed <= 0:
                        break
            except AppError as ex:
                c.execute("ROLLBACK TO automatic_item")
                issues.append({"stock_id": row["id"], "message": str(ex)})
            finally:
                c.execute("RELEASE automatic_item")
    return {
        "items": created,
        "issues": issues[:30],
        "limit": 20,
        "source_limit_reached": len(stocks) > 500,
    }


def page(s, u, query):
    from app.modules.workforce.staff import fresh

    with s.db.connect() as c:
        u = fresh(s, c, u)
        need(
            s.permitted(u, "move.write") and s.permitted(u, "stock.read"),
            "Нет доступа к планированию",
            403,
        )
        if not query.get("id"):
            return {"rules": rules(s, c, u)}
        rule = load(s, c, u, query["id"])
        c.execute("SAVEPOINT automatic_preview")
        try:
            return {**build(s, c, u, rule), "rule_version": rule["version"]}
        finally:
            c.execute("ROLLBACK TO automatic_preview")
            c.execute("RELEASE automatic_preview")


def command(s, c, u, a, d):
    need(s.permitted(u, "stock.read"), "Для планирования нужен доступ к остаткам", 403)
    if a == "storage.rule.save":
        ident = d.get("id") or uid("rule_")
        old = load(s, c, u, ident) if d.get("id") else None
        if old:
            need(
                old["version"] == int(d.get("version", -1)),
                "Правило изменилось",
                409,
                "VERSION_CONFLICT",
            )
        owner, wh = d.get("owner_id"), d.get("warehouse_id")
        s.scope(u, owner, wh)
        need(
            owner
            and wh
            and one(c, "SELECT id FROM owners WHERE id=?", (owner,))
            and one(c, "SELECT id FROM warehouses WHERE id=?", (wh,)),
            "Выберите клиента и склад",
        )
        name = str(d.get("name", "")).strip()
        mode = d.get("mode", "putaway")
        zone = str(d.get("source_zone", "")).strip()
        product = d.get("product_id", "")
        need(
            2 <= len(name) <= 120 and mode in ("putaway", "replenishment") and zone,
            "Укажите название, операцию и исходную зону",
        )
        need(
            one(c, "SELECT id FROM locations WHERE warehouse_id=? AND zone=?", (wh, zone)),
            "Исходная зона не найдена",
        )
        if product:
            need(s.product(c, u, product)["owner_id"] == owner, "Товар другого клиента")
        minimum, maximum = dec(d.get("minimum", 0)), dec(d.get("maximum", 1))
        target = d.get("target_id", "")
        target_zone = str(d.get("target_zone", "")).strip()
        if mode == "replenishment":
            need(
                product and 0 <= minimum < maximum <= 100000,
                "Выберите товар и минимум меньше максимума",
            )
            loc = s.get(c, "locations", target, u)
            need(
                loc["warehouse_id"] == wh and loc["kind"] == "storage",
                "Назначение должно быть ячейкой хранения этого склада",
            )
            p = s.product(c, u, product)
            need(
                p["unit"] != "шт"
                or minimum == minimum.to_integral()
                and maximum == maximum.to_integral(),
                "Порог штучного товара должен быть целым",
            )
        else:
            need(
                target_zone
                and target_zone != zone
                and one(
                    c,
                    "SELECT id FROM locations WHERE warehouse_id=? AND zone=? AND kind='storage'",
                    (wh, target_zone),
                ),
                "Выберите другую зону хранения",
            )
        for field in ("active", "automatic"):
            need(isinstance(d.get(field, False), bool), "Неверный переключатель правила")
        rule = {
            "id": ident,
            "owner_id": owner,
            "warehouse_id": wh,
            "name": name,
            "mode": mode,
            "source_zone": zone,
            "target_zone": target_zone,
            "target_id": target,
            "product_id": product,
            "minimum": qty(minimum),
            "maximum": qty(maximum),
            "active": d.get("active", True),
            "automatic": d.get("automatic", False),
            "version": old["version"] + 1 if old else 1,
            "created_by": u["id"],
            "updated": now(),
            "next_run": 0,
        }
        c.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (PREFIX + ident, dumps(rule)),
        )
        s.event(c, u, a, ident, owner, wh, {"before": old, "after": rule})
        return rule
    rule = load(s, c, u, d.get("id"))
    need(
        rule["version"] == int(d.get("version", -1)), "Правило изменилось", 409, "VERSION_CONFLICT"
    )
    result = build(s, c, u, rule)
    rule.update(
        next_run=time.time() + 60,
        last_run=now(),
        last_created=len(result["items"]),
        last_issues=result["issues"],
    )
    c.execute("UPDATE settings SET value=? WHERE key=?", (dumps(rule), PREFIX + rule["id"]))
    s.event(
        c,
        u,
        a,
        rule["id"],
        rule["owner_id"],
        rule["warehouse_id"],
        {"created": len(result["items"]), "issues": result["issues"]},
    )
    return result


def tick(s):
    with s.db.connect() as c:
        due = [
            json.loads(x["value"])
            for x in records(c, "SELECT value FROM settings WHERE key LIKE 'storage.rule:%'")
        ]
    due.sort(key=lambda r: r.get("next_run", 0))
    due = [
        r
        for r in due
        if r.get("active") and r.get("automatic") and r.get("next_run", 0) <= time.time()
    ]
    for rule in due[:100]:
        if (
            not rule.get("automatic")
            or not rule.get("active")
            or rule.get("next_run", 0) > time.time()
        ):
            continue
        with s.db.connect() as c:
            actor = s.parse_user(
                one(c, "SELECT * FROM users WHERE id=? AND active=1", (rule["created_by"],))
            )
        if not actor:
            continue
        try:
            s.act(
                actor,
                {
                    "action": "storage.auto.run",
                    "command_id": "auto:"
                    + rule["id"]
                    + ":"
                    + str(rule["version"])
                    + ":"
                    + str(int(time.time() // 60)),
                    "id": rule["id"],
                    "version": rule["version"],
                },
            )
        except AppError:
            continue
