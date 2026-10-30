"""Reproducible, resumable training receipts created through real domain commands.

Refuses a database without the explicit demo marker. Does not rewrite audit times,
force document statuses or delete pre-existing business documents.
"""

import argparse, hashlib, json, random, re
from pathlib import Path
from datetime import date, datetime, time, timedelta, timezone
from app.infrastructure.persistence.sqlite import (
    Database,
    one,
    records,
    now,
    dumps,
    qty,
    dec,
)
from app.application.service import Service
from app.shared.errors import need
from app.interfaces.cli.seed import DEMO_PASSWORD
from app.modules.inbound.receiving import stage, physical_complete, pending_qc

SCENARIOS = (
    "planned",
    "scheduled",
    "arrived",
    "unloading",
    "receiving",
    "partial",
    "quality",
    "completed",
    "hold",
    "canceled",
)
PROFILES = [
    ("MUG", "Термокружка", "bulk", "шт", "good", "ambient"),
    ("COFFEE", "Кофе в зёрнах", "lot", "шт", "good", "ambient"),
    ("SCANNER", "Электронное устройство", "serial", "шт", "good", "ambient"),
    ("SHIRT", "Футболка", "marked", "шт", "good", "ambient"),
    ("HERBS", "Смесь трав", "lot", "кг", "good", "ambient"),
    ("SERUM", "Косметическая сыворотка", "lot", "шт", "good", "cold"),
    ("BERRIES", "Ягоды замороженные", "lot", "кг", "good", "frozen"),
    ("BOX", "Упаковочный короб", "bulk", "шт", "pack", "ambient"),
    ("SET", "Подарочный набор", "bulk", "шт", "kit", "ambient"),
    ("CARD", "Вкладыш с инструкцией", "bulk", "шт", "flyer", "ambient"),
]


def seed_receipts(db, count=500, dataset="demo-receipts-500-20261026", as_of=None, progress=None):
    need(1 <= count <= 10000, "Количество от 1 до 10 000")
    need(re.fullmatch("[a-zA-Z0-9_-]{1,80}", dataset), "Некорректный ID учебного набора")
    as_of = date.fromisoformat(as_of) if isinstance(as_of, str) else as_of or date.today()
    svc = Service(db)
    with db.connect() as c:
        marker = one(c, "SELECT value FROM settings WHERE key='demo'")
        need(
            marker and json.loads(marker["value"]) is True,
            "Генератор работает только с явно обозначенной демонстрационной базой",
            403,
            "DEMO_ONLY",
        )
        admin = svc.parse_user(
            one(
                c,
                "SELECT * FROM users WHERE role='admin'AND active=1 ORDER BY created,id LIMIT 1",
            )
        )
        need(
            admin and svc.permitted(admin, "organization.write"),
            "Нужен действующий администратор демобазы",
        )
        existing = one(c, "SELECT * FROM demo_datasets WHERE id=?", (dataset,))
        config = {"count": count, "as_of": as_of.isoformat(), "version": 1}
        if existing:
            need(
                json.loads(existing["manifest"])["config"] == config,
                "Набор уже создан с другими параметрами",
                409,
                "DATASET_CONFLICT",
            )
        else:
            c.execute(
                "INSERT INTO demo_datasets VALUES(?,?,?,?)",
                (dataset, dumps({"config": config, "state": "building"}), now(), now()),
            )

    def act(tag, action, actor=None, **body):
        command_id = "demo-" + hashlib.sha256((dataset + "/" + tag).encode()).hexdigest()
        with db.connect() as c:
            previous = one(
                c,
                "SELECT user_id,result FROM commands WHERE command_id=?",
                (command_id,),
            )
        if previous:
            need(
                previous["user_id"] == (actor or admin)["id"],
                "Команда набора принадлежит другому автору",
                409,
            )
            return json.loads(previous["result"])
        return svc.act(actor or admin, {"action": action, "command_id": command_id, **body})

    def actor(ident):
        with db.connect() as c:
            return svc.parse_user(one(c, "SELECT * FROM users WHERE id=?", (ident,)))

    warehouses = []
    staff = {}
    locations = {}
    clients = []
    parties = {}
    products = {}
    short = hashlib.sha256(dataset.encode()).hexdigest()[:6].upper()
    for index, city in enumerate(("Москва", "Екатеринбург", "Казань", "Новосибирск")):
        wh = act(
            "warehouse/" + str(index),
            "warehouse.create",
            name=city + " · учебный " + short,
            code="DM-" + short + "-W" + str(index + 1),
            address="Учебная площадка, физический адрес не задан",
        )["id"]
        warehouses.append(wh)
        for role in ("receiver", "quality"):
            ident = act(
                "staff/" + str(index) + "/" + role,
                "user.save",
                username="dm_" + short.lower() + "_" + role + "_" + str(index + 1),
                name="Учебный "
                + ("приёмщик" if role == "receiver" else "товаровед")
                + " · "
                + city,
                role=role,
                password=DEMO_PASSWORD,
                owners=[],
                warehouses=[wh],
                active=1,
            )["id"]
            staff[wh, role] = actor(ident)
        for code, kind in (
            ("RCV-01", "receiving"),
            ("PACK-01", "packing"),
            ("RET-01", "returns"),
            ("MISS-01", "virtual"),
        ):
            locations[wh, code] = act(
                "location/" + str(index) + "/" + code,
                "location.save",
                warehouse_id=wh,
                code=code,
                zone={
                    "receiving": "Буфер приёмки",
                    "packing": "Упаковка",
                    "returns": "Возвраты",
                    "virtual": "Учётный карантин",
                }[kind],
                kind=kind,
                max_weight="50000",
                max_volume="500",
            )["id"]
    for index in range(12):
        n = index + 1
        owner = act(
            "owner/" + str(index),
            "owner.create",
            name="Учебный клиент "
            + str(n).zfill(2)
            + " · "
            + ("Вектор", "Линия", "Горизонт", "Сфера")[index % 4],
            code="DM-" + short + "-C" + str(n).zfill(2),
        )["id"]
        client_id = act(
            "client/" + str(index),
            "user.save",
            username="dm_" + short.lower() + "_client_" + str(n).zfill(2),
            name="Учебный оператор клиента " + str(n).zfill(2),
            role="client_operator",
            password=DEMO_PASSWORD,
            owners=[owner],
            warehouses=warehouses,
            active=1,
        )["id"]
        clients.append((owner, actor(client_id)))
        for typ in ("importer", "supplier"):
            for variant in range(2):
                country = (
                    "RU"
                    if typ == "importer"
                    else ("CN", "TR", "IN", "KZ", "BY", "VN")[(index + variant) % 6]
                )
                parties[owner, typ, variant] = act(
                    "party/" + str(index) + "/" + typ + "/" + str(variant),
                    "counterparty.save",
                    owner_id=owner,
                    code=("IMP" if typ == "importer" else "SUP")
                    + "-"
                    + str(n).zfill(2)
                    + "-"
                    + str(variant + 1),
                    name="Учебный "
                    + ("импортёр" if typ == "importer" else "поставщик")
                    + " "
                    + str(n).zfill(2)
                    + "-"
                    + str(variant + 1),
                    legal_name="ДЕМО · "
                    + ("Импортная компания" if typ == "importer" else "Производственная компания")
                    + " "
                    + str(n)
                    + "/"
                    + str(variant + 1),
                    country=country,
                    types=[typ],
                    body={
                        "tax_id": "DEMO-NOT-LEGAL-" + str(n) + "-" + typ + "-" + str(variant),
                        "address": "Учебный адрес",
                        "email": "training-" + str(n) + "@example.test",
                        "notes": "Синтетические реквизиты. Не использовать в юридических документах.",
                    },
                )["id"]
        products[owner] = []
        for j, (sku, name, tracking, unit, typ, temp) in enumerate(PROFILES):
            payload = {
                "owner_id": owner,
                "sku": "DM-" + short + "-" + str(n).zfill(2) + "-" + sku,
                "name": name + " · ДЕМО " + str(n).zfill(2),
                "tracking": tracking,
                "unit": unit,
                "type": typ,
                "temperature": temp,
                "barcodes": [
                    {
                        "code": "DMBC-" + short + "-" + str(n).zfill(2) + "-" + sku,
                        "factor": "1",
                    }
                ],
                "expiry_required": tracking == "lot",
                "min_days": 30 if tracking == "lot" else 0,
                "weight_g": "1000" if unit == "кг" else "250",
                "length_mm": 200,
                "width_mm": 150,
                "height_mm": 8 if typ in ("pack", "flyer") else 100,
                "price": str(100 + j * 125),
            }
            if typ == "kit":
                payload["bom"] = [
                    {"product_id": products[owner][0]["id"], "quantity": "1"},
                    {"product_id": products[owner][1]["id"], "quantity": "1"},
                ]
            product_id = act("product/" + str(index) + "/" + sku, "product.save", **payload)["id"]
            act(
                "profile/" + str(index) + "/" + sku,
                "product.profile",
                id=product_id,
                version=1,
                profile={
                    "brand": "DEMO " + str(n),
                    "manufacturer": "Учебный производитель " + str(n),
                    "origin_country": ("CN", "RU", "TR", "IN")[j % 4],
                    "tnved_code": ("6109100000" if tracking == "marked" else "9999999999"),
                    "hs_code": ("610910" if tracking == "marked" else "999999"),
                    "description": "Синтетическая карточка для проверки складских сценариев. Классификация учебная и юридически не подтверждена.",
                    "net_weight_g": "200",
                    "gross_weight_g": "250",
                    "currency": "RUB",
                    "declared_value": str(100 + j * 50),
                    "storage_conditions": {
                        "ambient": "Сухое помещение",
                        "cold": "+2…+8 °C",
                        "frozen": "−18 °C",
                    }[temp],
                    "certificate_number": "DEMO-CERT-" + str(n) + "-" + sku,
                },
            )
            products[owner].append({"id": product_id, **payload})
        for w, wh in enumerate(warehouses):
            for temp, letter, zone in (
                ("ambient", "A", "Стандартное хранение"),
                ("cold", "C", "Холодильная зона"),
                ("frozen", "F", "Морозильная зона"),
            ):
                code = "DM" + str(n).zfill(2) + "-" + letter + "-01"
                locations[owner, wh, temp] = act(
                    "cell/" + str(index) + "/" + str(w) + "/" + temp,
                    "location.save",
                    warehouse_id=wh,
                    code=code,
                    kind="storage",
                    zone=zone,
                    temperature=temp,
                    max_weight="10000",
                    max_volume="100",
                )["id"]
    for i in range(count):
        with db.connect() as c:
            item = one(
                c,
                "SELECT * FROM demo_dataset_items WHERE dataset_id=? AND ordinal=?",
                (dataset, i + 1),
            )
        if item and item["status"] == "completed":
            continue
        owner, client = clients[i % len(clients)]
        wh = warehouses[(i // len(clients) + i) % len(warehouses)]
        receiver = staff[wh, "receiver"]
        inspector = staff[wh, "quality"]
        scenario = SCENARIOS[i % len(SCENARIOS)]
        variation = i // len(SCENARIOS)
        rng = random.Random(20261026 + i)
        selected = rng.sample(products[owner], 2 + i % 5)
        plan = []
        actual = []
        for j, product in enumerate(selected):
            amount = (
                str(1 + ((i + j) % 4))
                if product["tracking"] in ("serial", "marked")
                else qty(dec(5 + (i + j) % 40) / 4)
                if product["unit"] == "кг"
                else str(5 + (i + j) % 60)
            )
            line = {"product_id": product["id"], "quantity": amount}
            plan.append(line)
            value = {
                **line,
                "location_id": locations[owner, wh, product["temperature"]],
                "lpn": "DMBOX-" + short + "-" + str(i + 1).zfill(4) + "-" + str(j + 1),
                "quality": "defective" if variation % 13 == 0 and j == 0 else "useful",
                "state": "stock",
            }
            if product["tracking"] == "lot":
                value["lot"] = "DML-" + short + "-" + str(i + 1).zfill(4) + "-" + str(j + 1)
                value["expiry"] = (
                    as_of
                    + timedelta(
                        days=-15
                        if variation % 17 == 0
                        else 7
                        if variation % 11 == 0
                        else 180 + (i % 300)
                    )
                ).isoformat()
                value["state"] = "quarantine" if value["expiry"] < as_of.isoformat() else "stock"
            if value["quality"] == "defective":
                value["state"] = "quarantine"
            if product["tracking"] in ("serial", "marked"):
                value["serials"] = [
                    {
                        "serial": "DMS-"
                        + short
                        + "-"
                        + str(i + 1)
                        + "-"
                        + str(j + 1)
                        + "-"
                        + str(k + 1),
                        "mark_raw": (
                            "01"
                            + "04600000000000"
                            + "21"
                            + "DM"
                            + short
                            + str(i + 1).zfill(4)
                            + str(j + 1)
                            + str(k + 1)
                            + "\x1d91DEMO\x1d92NOT-LEGAL"
                        )
                        if product["tracking"] == "marked"
                        else "",
                    }
                    for k in range(int(dec(amount)))
                ]
            actual.append(value)
        expected_day = as_of + timedelta(
            days=(1 + i % 14)
            if scenario in ("planned", "scheduled", "canceled") and variation % 4
            else -(1 + i % 7)
        )
        expected = datetime.combine(
            expected_day, time(12, variation % 60), timezone(timedelta(hours=5))
        ).isoformat()
        requires_qc = (
            scenario == "quality"
            or scenario == "completed"
            and variation % 2 == 0
            or scenario == "hold"
            and variation % 3 == 2
        )
        receipt = act(
            "receipt/" + str(i),
            "receipt.create",
            client,
            owner_id=owner,
            warehouse_id=wh,
            reference="ДЕМО-" + short + "-" + str(i + 1).zfill(4),
            lines=plan,
            inbound={
                "dataset_id": dataset,
                "expected_at": expected,
                "priority": variation % 3,
                "dock_code": "Ворота " + str(1 + i % 6),
                "require_arrival": True,
                "quality_required": requires_qc,
                "importer_id": parties[owner, "importer", variation % 2],
                "supplier_id": parties[owner, "supplier", (variation + 1) % 2],
                "origin_country": ("CN", "TR", "RU", "IN", "KZ", "BY")[i % 6],
                "transport_reference": "DEMO-TRUCK-" + str(1000 + i),
                "invoice_reference": "DEMO-INV-" + str(2000 + i),
                "customs_reference": "DEMO-CUSTOMS-" + str(3000 + i),
                "notes": "Учебная поставка: "
                + scenario
                + ". Все товары и реквизиты синтетические.",
            },
        )["id"]
        with db.connect() as c:
            c.execute(
                "INSERT INTO demo_dataset_items VALUES(?,?,?,?,?,?)ON CONFLICT(dataset_id,ordinal)DO UPDATE SET status=CASE WHEN demo_dataset_items.status='completed'THEN 'completed'ELSE excluded.status END,updated=excluded.updated",
                (dataset, i + 1, receipt, scenario, "building", now()),
            )

        def document():
            with db.connect() as c:
                return one(c, "SELECT * FROM documents WHERE id=?", (receipt,))

        def advance(label, target):
            row = document()
            act(
                "flow/" + str(i) + "/" + label,
                "receipt.stage",
                receiver,
                id=receipt,
                version=row["version"],
                stage=target,
                reason="Учебный этап: " + target,
            )

        if scenario != "planned":
            advance("schedule", "scheduled")
        if scenario == "canceled":
            row = document()
            act(
                "cancel/" + str(i),
                "receipt.cancel",
                client,
                id=receipt,
                version=row["version"],
                reason="Учебная отмена до физического поступления",
            )
        elif scenario not in ("planned", "scheduled"):
            advance("arrival", "arrived")
            if scenario not in ("arrived",):
                advance("unload", "unloading")
                if scenario != "unloading":
                    advance("receive", "receiving")
                    if scenario in ("partial", "quality", "completed", "hold"):
                        identification = scenario == "partial" and variation % 3 == 0
                        if identification:
                            act(
                                "unknown/" + str(i),
                                "unknown.receive",
                                receiver,
                                owner_id=owner,
                                warehouse_id=wh,
                                receipt_id=receipt,
                                incoming_code="DEMO-UNKNOWN-" + short + "-" + str(i + 1),
                                description="Учебное необъявленное вложение — требуется идентификация",
                                quantity="2",
                                unit="шт",
                                location_id=locations[wh, "RCV-01"],
                                location_barcode="RCV-01",
                                weight_g="500",
                            )
                        posted = actual
                        if (
                            scenario == "partial"
                            and not identification
                            or scenario == "hold"
                            and variation % 3 == 1
                        ):
                            posted = [dict(actual[0])]
                            amount = dec(posted[0]["quantity"])
                            product = next(
                                p for p in selected if p["id"] == posted[0]["product_id"]
                            )
                            amount = (
                                max(dec(1), (amount / 2).to_integral_value())
                                if product["unit"] == "шт"
                                else amount / 2
                            )
                            posted[0]["quantity"] = qty(amount)
                            if posted[0].get("serials"):
                                posted[0]["serials"] = posted[0]["serials"][: int(amount)]
                        if not (scenario == "hold" and variation % 3 == 0):
                            act(
                                "post/" + str(i),
                                "receipt.post",
                                receiver,
                                id=receipt,
                                lines=posted,
                            )
                        if requires_qc and scenario in ("quality", "completed"):
                            with db.connect() as c:
                                items = pending_qc(c, document=receipt)
                            decisions = []
                            for index, item in enumerate(
                                items if scenario == "completed" else items[:1]
                            ):
                                amount = dec(item["quantity"])
                                amount = amount if scenario == "completed" else amount / 2
                                with db.connect() as c:
                                    stock = one(
                                        c,
                                        "SELECT * FROM stock WHERE id=?",
                                        (item["stock_id"],),
                                    )
                                    product = one(
                                        c,
                                        "SELECT unit FROM products WHERE id=?",
                                        (stock["product_id"],),
                                    )
                                if product["unit"] == "шт":
                                    amount = max(dec(1), amount.to_integral_value())
                                quality = (
                                    "defective"
                                    if scenario == "completed" and index % 11 == 0
                                    else "useful"
                                )
                                decisions.append(
                                    {
                                        "id": item["id"],
                                        "quantity": qty(amount),
                                        "quality": quality,
                                        "state": "quarantine"
                                        if quality == "defective"
                                        or stock["expiry"]
                                        and stock["expiry"] < as_of.isoformat()
                                        else "stock",
                                    }
                                )
                            if decisions:
                                row = document()
                                act(
                                    "qc/" + str(i),
                                    "receipt.qc",
                                    inspector,
                                    id=receipt,
                                    version=row["version"],
                                    decisions=decisions,
                                    reason="Учебный контроль: состояние и качество проверены",
                                )
                        if scenario == "hold":
                            row = document()
                            act(
                                "hold/" + str(i),
                                "receipt.hold",
                                receiver,
                                id=receipt,
                                version=row["version"],
                                reason=(
                                    "Учебное расхождение документов",
                                    "Учебная проверка повреждения упаковки",
                                    "Учебное ожидание решения клиента",
                                )[variation % 3],
                            )
        with db.connect() as c:
            c.execute(
                "UPDATE demo_dataset_items SET status='completed',updated=? WHERE dataset_id=? AND ordinal=?",
                (now(), dataset, i + 1),
            )
        if progress and (i + 1) % 25 == 0:
            progress({"created": i + 1, "requested": count, "dataset": dataset})
    result = verify_dataset(db, dataset)
    result["config"] = config
    with db.connect() as c:
        c.execute(
            "UPDATE demo_datasets SET manifest=?,updated=? WHERE id=?",
            (
                dumps({"config": config, "state": "completed", "summary": result}),
                now(),
                dataset,
            ),
        )
    return result


def verify_dataset(db, dataset):
    with db.connect() as c:
        rows = records(
            c,
            "SELECT d.*,x.scenario,x.status AS seed_status FROM demo_dataset_items x JOIN documents d ON d.id=x.document_id WHERE x.dataset_id=? ORDER BY x.ordinal",
            (dataset,),
        )
        statuses = {}
        stages = {}
        owners = set()
        warehouses = set()
        importers = set()
        suppliers = set()
        sku = set()
        units = set()
        profiles = set()
        posted_documents = 0
        errors = []
        for doc in rows:
            body = json.loads(doc["body"])
            meta = body.get("inbound", {})
            statuses[doc["status"]] = statuses.get(doc["status"], 0) + 1
            st = stage(doc, body)
            stages[st] = stages.get(st, 0) + 1
            owners.add(doc["owner_id"])
            warehouses.add(doc["warehouse_id"])
            importers.add(meta["importer_id"])
            suppliers.add(meta["supplier_id"])
            posted_documents += bool(body.get("posted"))
            for line in body["lines"]:
                sku.add(line["product_id"])
                p = one(
                    c,
                    "SELECT unit,tracking,owner_id FROM products WHERE id=?",
                    (line["product_id"],),
                )
                units.add(p["unit"])
                profiles.add(p["tracking"])
                need(p["owner_id"] == doc["owner_id"], "Чужой товар в учебной поставке")
            if doc["status"] == "completed" and not (
                physical_complete(c, doc, body) and not pending_qc(c, document=doc["id"])
            ):
                errors.append(doc["id"] + ": false completion")
            if doc["status"] == "canceled" and body.get("posted"):
                errors.append(doc["id"] + ": canceled physical goods")
            moved = {}
            for move in records(
                c,
                "SELECT m.product_id,m.quantity FROM movements m JOIN events e ON e.id=m.event_id WHERE e.object_id=? AND e.action='receipt.post' AND m.to_id<>''",
                (doc["id"],),
            ):
                moved[move["product_id"]] = moved.get(move["product_id"], dec(0)) + dec(
                    move["quantity"]
                )
            if any(
                moved.get(pid, dec(0)) != dec(value)
                for pid, value in body.get("posted", {}).items()
            ):
                errors.append(doc["id"] + ": posted/movement mismatch")
        need(not errors, "Нарушена согласованность набора: " + str(errors[:5]))
        return {
            "dataset": dataset,
            "receipts": len(rows),
            "seeded": sum(r["seed_status"] == "completed" for r in rows),
            "clients": len(owners),
            "warehouses": len(warehouses),
            "importers": len(importers),
            "suppliers": len(suppliers),
            "sku": len(sku),
            "units": sorted(units),
            "tracking_profiles": sorted(profiles),
            "statuses": statuses,
            "stages": stages,
            "posted_documents": posted_documents,
            "consistency_errors": errors,
            "synthetic": True,
        }


def main():
    parser = argparse.ArgumentParser(description="500 разнообразных учебных поставок СкладOS")
    parser.add_argument("--database", required=True)
    parser.add_argument("--count", type=int, default=500)
    parser.add_argument("--dataset", default="demo-receipts-500-20261026")
    parser.add_argument("--as-of", default="2026-10-26")
    parser.add_argument("--report")
    parser.add_argument(
        "--initialize-demo",
        action="store_true",
        help="Создать учебную базу, если она пустая. Рабочая база не преобразуется в учебную.",
    )
    args = parser.parse_args()
    if not args.database.startswith(("postgres://", "postgresql://")):
        need(
            Path(args.database).is_file() or args.initialize_demo,
            "Укажите существующую демонстрационную базу",
        )
        if args.initialize_demo:
            Path(args.database).parent.mkdir(parents=True, exist_ok=True)
    db = Database(args.database)
    try:
        if args.initialize_demo:
            from app.interfaces.cli.seed import seed

            seed(db)
        result = seed_receipts(
            db,
            args.count,
            args.dataset,
            args.as_of,
            progress=lambda value: print(dumps(value), flush=True),
        )
        print(dumps(result), flush=True)
        if args.report:
            Path(args.report).write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
            )
    finally:
        if hasattr(db, "close"):
            db.close()


if __name__ == "__main__":
    main()
