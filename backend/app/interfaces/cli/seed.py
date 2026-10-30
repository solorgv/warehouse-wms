"""Synthetic demo. Never invoked for a normal database."""

from app.infrastructure.persistence.sqlite import *
from app.application.service import Service
from app.modules.identity.roles import ROLE_NAMES
from datetime import date, timedelta
import json

DEMO_PASSWORD = "WarehouseDemo26!"


def seed(db):
    with db.connect() as c:
        if one(c, "SELECT id FROM users LIMIT 1"):
            return
    svc = Service(db)
    svc.setup({"username": "admin", "password": DEMO_PASSWORD, "name": "Анна Волкова"})
    with db.connect() as c:
        c.execute("INSERT INTO settings VALUES(?,?)", ("demo", "true"))
        c.execute(
            "UPDATE owners SET name='NOVA · товары для жизни',code='NOVA' WHERE id='owner_main'"
        )
        c.execute(
            "UPDATE warehouses SET name='Москва · Север',code='MSK-01',address='Демонстрационный склад' WHERE id='wh_main'"
        )
        c.execute(
            "INSERT INTO owners VALUES(?,?,?)",
            ("owner_second", "GreenLab · косметика", "GREEN"),
        )
        c.execute(
            "INSERT INTO warehouses VALUES(?,?,?,?)",
            ("wh_second", "Екатеринбург · Восток", "EKB-01", "Демонстрационный склад"),
        )
        for role in ROLE_NAMES:
            if role == "admin":
                continue
            c.execute(
                "INSERT INTO users VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    "usr_" + role,
                    role,
                    ROLE_NAMES[role],
                    role,
                    password_hash(DEMO_PASSWORD),
                    dumps(["owner_main"])
                    if role in ("owner", "client_operator", "client_viewer")
                    else "[]",
                    dumps(["wh_main"])
                    if role in ("owner", "client_operator", "client_viewer")
                    else "[]",
                    1,
                    now(),
                ),
            )
        for wh in ("wh_main", "wh_second"):
            for code, kind, zone, temp in [
                ("A-02-01", "storage", "Основное хранение", "ambient"),
                ("A-02-02", "storage", "Основное хранение", "ambient"),
                ("A-03-01", "storage", "Основное хранение", "ambient"),
                ("C-01-01", "storage", "Холодная зона", "cold"),
                ("L-01-01", "long", "Длительное хранение", "ambient"),
            ]:
                c.execute(
                    "INSERT INTO locations(id,warehouse_id,code,zone,kind,temperature,max_weight,max_volume)VALUES(?,?,?,?,?,?,?,?)",
                    (uid("loc_"), wh, code, zone, kind, temp, "1500", "8"),
                )
            if wh == "wh_second":
                for code, kind in [
                    ("RCV-01", "receiving"),
                    ("PACK-01", "packing"),
                    ("RET-01", "returns"),
                    ("MISS-01", "virtual"),
                ]:
                    c.execute(
                        "INSERT INTO locations(id,warehouse_id,code,zone,kind)VALUES(?,?,?,?,?)",
                        (uid("loc_"), wh, code, kind, kind),
                    )
    admin = svc.login("admin", DEMO_PASSWORD)[2]

    def act(action, **d):
        return svc.act(admin, {"action": action, "command_id": uid("cmd_"), **d})

    items = [
        (
            "NVA-001",
            "Термокружка NOVA · 450 мл",
            "bulk",
            "шт",
            "good",
            480,
            "4607000000011",
            False,
        ),
        (
            "NVA-002",
            "Кофе в зёрнах · Бразилия 1 кг",
            "lot",
            "шт",
            "good",
            1020,
            "4607000000028",
            True,
        ),
        (
            "NVA-003",
            "Наушники беспроводные Air S",
            "serial",
            "шт",
            "good",
            210,
            "4607000000035",
            False,
        ),
        (
            "NVA-004",
            "Футболка базовая · графит M",
            "marked",
            "шт",
            "good",
            180,
            "4607000000042",
            False,
        ),
        (
            "NVA-005",
            "Чай травяной · весовой",
            "lot",
            "кг",
            "good",
            1000,
            "4607000000059",
            True,
        ),
        (
            "PKG-001",
            "Короб самосборный · M",
            "bulk",
            "шт",
            "pack",
            80,
            "4607000000066",
            False,
        ),
        (
            "NVA-006",
            "Подарочный набор «Утро»",
            "bulk",
            "шт",
            "kit",
            1600,
            "4607000000073",
            False,
        ),
        (
            "NVA-007",
            "Открытка «Спасибо за заказ»",
            "bulk",
            "шт",
            "flyer",
            4,
            "4607000000080",
            False,
        ),
        (
            "SVC-001",
            "Индивидуальная подарочная упаковка",
            "bulk",
            "шт",
            "service",
            0,
            "SVC001",
            False,
        ),
    ]
    ids = []
    for sku, name, tracking, unit, typ, weight, bar, expiry in items:
        p = act(
            "product.save",
            owner_id="owner_main",
            sku=sku,
            name=name,
            tracking=tracking,
            unit=unit,
            type=typ,
            weight_g=weight,
            barcodes=[bar],
            expiry_required=expiry,
            min_days=30 if expiry else 0,
            price="1290",
            length_mm=200,
            width_mm=120,
            height_mm=100,
        )["id"]
        ids.append(p)
    act(
        "product.save",
        owner_id="owner_second",
        sku="GL-001",
        name="Крем для рук GreenLab",
        tracking="lot",
        barcodes=["4607999999991"],
        expiry_required=True,
    )
    with db.connect() as c:
        c.execute(
            "UPDATE products SET bom=? WHERE id=?",
            (
                dumps(
                    [
                        {"product_id": ids[0], "quantity": "1"},
                        {"product_id": ids[1], "quantity": "1"},
                    ]
                ),
                ids[6],
            ),
        )
        loc = one(
            c,
            "SELECT id FROM locations WHERE warehouse_id='wh_main' AND code='A-02-01'",
        )["id"]
        loc2 = one(
            c,
            "SELECT id FROM locations WHERE warehouse_id='wh_main' AND code='A-02-02'",
        )["id"]
    expiry = (date.today() + timedelta(days=300)).isoformat()
    ls = [
        {
            "product_id": ids[0],
            "quantity": "320",
            "location_id": loc,
            "lpn": "LPN-1001",
        },
        {
            "product_id": ids[1],
            "quantity": "168",
            "location_id": loc2,
            "lot": "BR-2609",
            "expiry": expiry,
        },
        {
            "product_id": ids[2],
            "quantity": "8",
            "location_id": loc,
            "serials": ["AIR-S-" + str(i).zfill(4) for i in range(1, 9)],
        },
        {
            "product_id": ids[3],
            "quantity": "3",
            "location_id": loc,
            "serials": [
                {
                    "serial": "TSH-" + str(i),
                    "mark_raw": "010460700000004221TSH-" + str(i) + "\x1d91DEMO",
                }
                for i in range(1, 4)
            ],
        },
        {
            "product_id": ids[4],
            "quantity": "56.25",
            "lot": "TEA-10",
            "expiry": expiry,
            "location_id": loc2,
        },
        {"product_id": ids[5], "quantity": "800", "location_id": loc},
        {"product_id": ids[7], "quantity": "1500", "location_id": loc},
    ]
    receipt = act(
        "receipt.create",
        owner_id="owner_main",
        warehouse_id="wh_main",
        lines=ls,
        reference="Стартовая поставка",
    )["id"]
    act("receipt.post", id=receipt, lines=ls)
    for i, model in enumerate(["FBS", "DBS", "FBO", "B2B", "FBS", "FBS"]):
        order = act(
            "order.create",
            owner_id="owner_main",
            warehouse_id="wh_main",
            model=model,
            channel=["Ozon", "Wildberries", "Интернет-магазин"][i % 3],
            customer="Покупатель " + str(i + 1),
            lines=[
                {"product_id": ids[0], "quantity": str(i % 3 + 1)},
                {"product_id": ids[1], "quantity": "1"},
            ],
            reference="DEMO-" + str(1041 + i),
        )["id"]
        if i < 3:
            act("order.reserve", id=order)
    act(
        "receipt.create",
        owner_id="owner_main",
        warehouse_id="wh_main",
        reference="Поставка поставщика · 28 октября",
        lines=[
            {"product_id": ids[0], "quantity": "120"},
            {"product_id": ids[1], "quantity": "80"},
        ],
    )
    for key, name, rate in [
        ("receipt", "Приёмка единицы", "4"),
        ("pick", "Отбор единицы", "7"),
        ("pack", "Упаковка места", "24"),
        ("ship", "Передача перевозчику", "12"),
        ("return", "Обработка возврата", "18"),
        ("service", "Дополнительная операция", "30"),
    ]:
        act("tariff.save", service=key, name=name, rate=rate)
    act(
        "claim.create",
        owner_id="owner_main",
        warehouse_id="wh_main",
        title="Повреждённая внешняя упаковка",
        description="Демонстрационная претензия, требуется осмотр",
    )
    act(
        "connector.save",
        name="FBox · обмен документами",
        kind="FBox",
        environment="test",
        notes="Адаптер требует подключения к реальному API",
    )
    act("connector.save", name="Ozon Seller", kind="Marketplace", environment="test")
