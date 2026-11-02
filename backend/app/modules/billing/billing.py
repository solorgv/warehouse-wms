import json
import re
from datetime import date
from decimal import Decimal
from app.infrastructure.persistence.sqlite import one, records, uid, dumps, dec, qty
from app.shared.errors import need


def month(value):
    need(isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}", value), "Укажите период ГГГГ-ММ")
    try:
        date.fromisoformat(value + "-01")
    except ValueError:
        need(False, "Такого месяца не существует")
    return value


def period_key(owner, warehouse, period):
    return "billing.closed:" + dumps([owner, warehouse, period])


def posting_period(c, owner, warehouse, proposed=None):
    period = month(proposed or date.today().strftime("%Y-%m"))
    for _ in range(120):
        if not one(
            c, "SELECT key FROM settings WHERE key=?", (period_key(owner, warehouse, period),)
        ) and not one(
            c,
            "SELECT id FROM charges WHERE owner_id=? AND warehouse_id=? AND period=? AND status='closed' LIMIT 1",
            (owner, warehouse, period),
        ):
            return period
        year, number = map(int, period.split("-"))
        period = f"{year + (number == 12):04d}-{number % 12 + 1:02d}"
    need(False, "Нет открытого периода в пределах десяти лет", 409)


def scoped(s, c, u, d, period):
    owner, warehouse = d.get("owner_id"), d.get("warehouse_id")
    s.scope(u, owner, warehouse)
    return [
        r
        for r in records(
            c,
            "SELECT ch.*,e.details AS source_details,pricing.details AS pricing_details,d.number AS source_number FROM charges ch LEFT JOIN events e ON e.id=ch.event_id LEFT JOIN events pricing ON pricing.object_id=ch.id AND pricing.action='billing.pricing' LEFT JOIN tasks t ON t.id=e.object_id LEFT JOIN documents d ON d.id=COALESCE(t.document_id,e.object_id) AND d.owner_id=ch.owner_id AND d.warehouse_id=ch.warehouse_id WHERE ch.period=? ORDER BY ch.id",
            (period,),
        )
        if s.visible(u, r)
        and (not owner or r["owner_id"] == owner)
        and (not warehouse or r["warehouse_id"] == warehouse)
    ]


def statement(s, u, query):
    from app.modules.billing.contracts import list_contracts

    with s.db.connect() as c:
        from app.modules.workforce.staff import fresh

        u = fresh(s, c, u)
        need(s.permitted(u, "billing.read"), "Нет доступа к начислениям", 403)
        period = month(query.get("period", date.today().strftime("%Y-%m")))
        charges = scoped(s, c, u, query, period)
        for row in charges:
            details = json.loads(row.pop("source_details") or "{}")
            row["note"] = str(details.get("reason", "")) if row["service"] == "adjustment" else ""
            row["reference_period"] = (
                details.get("reference_period", "") if row["service"] == "adjustment" else ""
            )
            row["pricing"] = (
                json.loads(row.pop("pricing_details") or "{}")
                .get("pricing", {})
                .get(row["service"])
            )
        groups = {}
        for row in charges:
            key = row["service"]
            group = groups.setdefault(
                key, {"service": key, "quantity": Decimal(0), "amount": Decimal(0), "count": 0}
            )
            group["quantity"] += dec(row["quantity"])
            group["amount"] += dec(row["amount"])
            group["count"] += 1
        return {
            "period": period,
            "contracts": [
                r
                for t in records(c, "SELECT id,owner_id FROM tariffs")
                if s.visible(u, t)
                for r in list_contracts(c, t["id"])
                if s.visible(u, r)
                and (
                    not query.get("owner_id")
                    or not r["owner_id"]
                    or r["owner_id"] == query["owner_id"]
                )
                and (
                    not query.get("warehouse_id")
                    or not r["warehouse_id"]
                    or r["warehouse_id"] == query["warehouse_id"]
                )
            ],
            "charges": charges,
            "groups": [
                {**g, "quantity": qty(g["quantity"]), "amount": qty(g["amount"])}
                for g in groups.values()
            ],
            "total": qty(sum((dec(x["amount"]) for x in charges), Decimal(0))),
            "open": qty(
                sum((dec(x["amount"]) for x in charges if x["status"] == "open"), Decimal(0))
            ),
            "closed": qty(
                sum((dec(x["amount"]) for x in charges if x["status"] == "closed"), Decimal(0))
            ),
        }


def service_choices(s, c, u, owner):
    need(
        s.permitted(u, "service.write") or s.permitted(u, "billing.read"),
        "Нет доступа к услугам",
        403,
    )
    s.scope(u, owner)
    need(owner and one(c, "SELECT id FROM owners WHERE id=?", (owner,)), "Выберите клиента")
    choices = {}
    for tariff in records(
        c,
        "SELECT id,owner_id,service,name,unit,version FROM tariffs WHERE active=1 AND owner_id IN(?,?) ORDER BY owner_id DESC,name",
        (owner, ""),
    ):
        if tariff["service"] not in ("receipt", "pick", "pack", "ship", "return"):
            choices.setdefault(
                tariff["service"],
                {k: tariff[k] for k in ("id", "service", "name", "unit", "version")},
            )
    return list(choices.values())


def catalog(s, u, query):
    with s.db.connect() as c:
        from app.modules.workforce.staff import fresh

        return {"items": service_choices(s, c, fresh(s, c, u), query.get("owner_id"))}


def command(s, c, u, action, d):
    if action == "billing.contract.save":
        from app.modules.billing.contracts import save

        return save(s, c, u, d)
    if action == "tariff.save":
        ident = d.get("id")
        old = s.get(c, "tariffs", ident, u) if ident else None
        owner = d.get("owner_id", "")
        s.scope(u, owner)
        need(
            not owner or one(c, "SELECT id FROM owners WHERE id=?", (owner,)),
            "Клиент не найден",
            404,
        )
        need(
            not u["warehouses"] and (owner or not u["owners"]),
            "Общий тариф требует доступа ко всем затрагиваемым складам и клиентам",
            403,
        )
        if old:
            need(
                int(d.get("version", -1)) == old["version"],
                "Тариф изменился. Обновите карточку",
                409,
                "VERSION_CONFLICT",
            )
            need(
                owner == old["owner_id"] and d.get("service") == old["service"],
                "Владельца и код существующего тарифа менять нельзя. Создайте другой тариф",
            )
        rate = dec(d.get("rate"))
        need(rate >= 0, "Ставка не может быть отрицательной")
        code, name, unit = (
            str(d.get("service", "")).strip(),
            str(d.get("name", "")).strip(),
            str(d.get("unit", "операция")).strip(),
        )
        need(
            re.fullmatch(r"[a-z][a-z0-9_.-]{0,79}", code)
            and 1 <= len(name) <= 200
            and 1 <= len(unit) <= 80,
            "Проверьте код, название и единицу тарифа",
        )
        active = d.get("active", 1)
        need(active in (0, 1, False, True), "Неверная активность тарифа")
        duplicate = one(
            c,
            "SELECT id FROM tariffs WHERE owner_id=? AND service=? AND id<>?",
            (owner, code, ident or ""),
        )
        need(
            not duplicate,
            "Для этой услуги уже есть тариф клиента. Измените или включите существующий",
            409,
            "TARIFF_DUPLICATE",
        )
        ident = ident or uid("tar_")
        c.execute(
            "INSERT INTO tariffs VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id)DO UPDATE SET rate=excluded.rate,name=excluded.name,active=excluded.active,unit=excluded.unit,version=tariffs.version+1",
            (ident, owner, code, name, qty(rate), unit, int(active), 1),
        )
        s.event(
            c,
            u,
            action,
            ident,
            owner,
            details={
                "before": old,
                "after": {
                    "service": code,
                    "name": name,
                    "rate": qty(rate),
                    "unit": unit,
                    "active": int(active),
                },
            },
        )
        return {"id": ident, "version": (old["version"] if old else 0) + 1}
    period = month(d.get("period", date.today().strftime("%Y-%m")))
    charges = scoped(s, c, u, d, period)
    if action == "billing.calculate":
        return {
            "period": period,
            "total": qty(sum((dec(x["amount"]) for x in charges), Decimal(0))),
            "count": len(charges),
        }
    if action == "billing.close":
        contexts = {(r["owner_id"], r["warehouse_id"]) for r in charges}
        if d.get("owner_id") and d.get("warehouse_id"):
            contexts.add((d["owner_id"], d["warehouse_id"]))
        need(contexts, "Выберите владельца и склад либо период с начислениями")
        for owner, warehouse in contexts:
            need(
                one(c, "SELECT id FROM owners WHERE id=?", (owner,))
                and one(c, "SELECT id FROM warehouses WHERE id=?", (warehouse,)),
                "Контекст не найден",
                404,
            )
            key = period_key(owner, warehouse, period)
            if not one(c, "SELECT key FROM settings WHERE key=?", (key,)):
                event = s.event(
                    c,
                    u,
                    action,
                    period,
                    owner,
                    warehouse,
                    {
                        "period": period,
                        "charge_ids": [
                            r["id"]
                            for r in charges
                            if r["owner_id"] == owner and r["warehouse_id"] == warehouse
                        ],
                    },
                )
                c.execute(
                    "INSERT INTO settings VALUES(?,?)",
                    (key, dumps({"event_id": event, "period": period})),
                )
        for row in charges:
            if row["status"] == "open":
                c.execute("UPDATE charges SET status='closed' WHERE id=?", (row["id"],))
        return {"period": period, "closed": len(charges)}
    if action == "billing.adjust":
        owner, warehouse = d.get("owner_id"), d.get("warehouse_id")
        need(
            one(c, "SELECT id FROM owners WHERE id=?", (owner,))
            and one(c, "SELECT id FROM warehouses WHERE id=?", (warehouse,)),
            "Выберите владельца и склад",
        )
        reason = str(d.get("reason", "")).strip()
        need(3 <= len(reason) <= 1000, "Укажите основание корректировки")
        amount = dec(d.get("amount")).quantize(Decimal(".01"))
        need(amount != 0, "Сумма корректировки не должна быть нулевой")
        posted = posting_period(c, owner, warehouse)
        event = s.event(
            c,
            u,
            action,
            period,
            owner,
            warehouse,
            {
                "reason": reason,
                "reference_period": period,
                "posted_period": posted,
                "amount": qty(amount),
            },
        )
        c.execute(
            "INSERT INTO charges VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                uid("chg_"),
                event,
                owner,
                warehouse,
                "adjustment",
                "1",
                qty(amount),
                qty(amount),
                posted,
                "open",
            ),
        )
        return {"period": posted, "reference_period": period, "amount": qty(amount)}
