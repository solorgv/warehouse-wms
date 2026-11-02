"""Dated warehouse-specific rate bands; historical charges remain immutable."""

import json
from datetime import date
from app.infrastructure.persistence.sqlite import one, records, uid, dumps, qty, dec
from app.shared.errors import need

PREFIX = "billing.contract:"


def list_contracts(c, tariff):
    return [
        json.loads(r["value"])
        for r in records(c, "SELECT value FROM settings WHERE key LIKE 'billing.contract:%'")
        if json.loads(r["value"])["tariff_id"] == tariff
    ]


def rate(c, tariff, warehouse, quantity):
    today = date.today().isoformat()
    choices = [
        r
        for r in list_contracts(c, tariff["id"])
        if r["active"]
        and r["start"] <= today
        and (not r["end"] or r["end"] >= today)
        and r["warehouse_id"] in ("", warehouse)
    ]
    if not choices:
        return tariff["rate"], None
    choices.sort(key=lambda r: bool(r["warehouse_id"]), reverse=True)
    rule = choices[0]
    band = max(
        (x for x in rule["bands"] if dec(x["from"]) <= quantity), key=lambda x: dec(x["from"])
    )
    return band["rate"], {
        "contract_id": rule["id"],
        "name": rule["name"],
        "version": rule["version"],
        "threshold": band["from"],
        "tariff_id": tariff["id"],
        "unit": tariff["unit"],
    }


def save(s, c, u, d):
    tariff = s.get(c, "tariffs", d.get("tariff_id"), u)
    need(
        not u["warehouses"] and (tariff["owner_id"] or not u["owners"]),
        "Условия тарифа требуют доступа ко всем затрагиваемым областям",
        403,
    )
    ident = d.get("id") or uid("contract_")
    old = one(c, "SELECT value FROM settings WHERE key=?", (PREFIX + ident,))
    old = json.loads(old["value"]) if old else None
    if d.get("id"):
        need(
            old
            and old["tariff_id"] == tariff["id"]
            and old["version"] == int(d.get("version", -1)),
            "Условия изменились",
            409,
            "VERSION_CONFLICT",
        )
    warehouse = d.get("warehouse_id", "")
    s.scope(u, tariff["owner_id"], warehouse)
    need(
        not warehouse or one(c, "SELECT id FROM warehouses WHERE id=?", (warehouse,)),
        "Склад не найден",
    )
    start, end = str(d.get("start", "")), str(d.get("end", ""))
    try:
        date.fromisoformat(start)
        date.fromisoformat(end) if end else None
    except ValueError:
        need(False, "Укажите даты действия тарифа")
    need(not end or start <= end, "Дата окончания раньше начала")
    bands = d.get("bands")
    need(isinstance(bands, list) and 1 <= len(bands) <= 20, "Нужно от 1 до 20 ступеней")
    clean = []
    for band in bands:
        threshold, value = dec(band.get("from")), dec(band.get("rate"))
        need(threshold >= 0 and value >= 0, "Порог и ставка не могут быть отрицательными")
        clean.append({"from": qty(threshold), "rate": qty(value)})
    clean.sort(key=lambda x: dec(x["from"]))
    need(
        dec(clean[0]["from"]) == 0 and len({x["from"] for x in clean}) == len(clean),
        "Первая ступень — от 0; пороги не повторяются",
    )
    active = d.get("active", True)
    need(isinstance(active, bool), "Неверный переключатель")
    for r in list_contracts(c, tariff["id"]):
        if r["id"] == ident or not r["active"] or not active or r["warehouse_id"] != warehouse:
            continue
        need(
            (end and end < r["start"]) or (r["end"] and r["end"] < start),
            "Периоды условий для одного склада пересекаются",
            409,
            "CONTRACT_OVERLAP",
        )
    name = str(d.get("name", "")).strip()
    need(2 <= len(name) <= 120, "Укажите название условий")
    rule = {
        "id": ident,
        "tariff_id": tariff["id"],
        "owner_id": tariff["owner_id"],
        "warehouse_id": warehouse,
        "name": name,
        "start": start,
        "end": end,
        "bands": clean,
        "active": active,
        "version": old["version"] + 1 if old else 1,
    }
    c.execute(
        "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (PREFIX + ident, dumps(rule)),
    )
    s.event(
        c,
        u,
        "billing.contract.save",
        ident,
        tariff["owner_id"],
        warehouse,
        {"before": old, "after": rule},
    )
    return rule
