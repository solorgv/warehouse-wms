import json, unittest, os
from datetime import date, timedelta
from concurrent.futures import ThreadPoolExecutor
import test_system as base
import test_postgres as pgbase
from app.db import one, records, uid, dec, dumps
from app.service import AppError
from app.inbound import detail, browse, parties, pending_qc


class InboundBehavior:
    def make_party(self, owner="owner_main", kind="importer", user=None, **extra):
        return self.act(
            "counterparty.save",
            user,
            **{
                "owner_id": owner,
                "name": "Учебный импортёр",
                "code": uid("IMP_"),
                "legal_name": "Учебная компания",
                "country": "RU",
                "types": [kind],
                **extra,
            },
        )["id"]

    def inbound(self, quantity="4", key="bulk", **config):
        return self.act(
            "receipt.create",
            owner_id="owner_main",
            warehouse_id="wh_main",
            lines=[{"product_id": self.ids[key], "quantity": quantity}],
            inbound=config,
        )["id"]

    def flow(self, ident, target, user=None):
        doc = self.doc(ident)
        return self.act(
            "receipt.stage",
            user or self.user("receiver"),
            id=ident,
            version=doc["version"],
            stage=target,
            reason="Учебное продвижение этапа",
        )

    def post(self, ident, quantity="4", key="bulk", **extra):
        return self.act(
            "receipt.post",
            self.user("receiver"),
            id=ident,
            lines=[
                {
                    "product_id": self.ids[key],
                    "quantity": quantity,
                    "location_id": self.loc,
                    **extra,
                }
            ],
        )

    def decision(self, ident, amount=None, user=None, **extra):
        doc = self.doc(ident)
        items = detail(self.svc, self.admin, ident)["qc_items"]
        item = next(row for row in items if row["status"] in ("pending", "partial"))
        return self.act(
            "receipt.qc",
            user or self.user("quality"),
            id=ident,
            version=doc["version"],
            reason="Учебная проверка качества",
            decisions=[
                {
                    "id": item["id"],
                    "quantity": amount or str(dec(item["quantity"]) - dec(item["reviewed"])),
                    "quality": "useful",
                    "state": "stock",
                    **extra,
                }
            ],
        )

    def denied(self, fn, code=None):
        with self.assertRaises(AppError) as caught:
            fn()
        if code:
            self.assertEqual(caught.exception.code, code)

    def test_party_client_scope_and_snapshot(self):
        ident = self.make_party()
        receipt = self.inbound(importer_id=ident)
        p = next(x for x in parties(self.svc, self.user("owner"), {})["items"] if x["id"] == ident)
        self.act(
            "counterparty.save",
            id=ident,
            version=p["version"],
            owner_id=p["owner_id"],
            code=p["code"],
            name="Новое название",
            legal_name=p["legal_name"],
            country=p["country"],
            types=p["types"],
            body=p["body"],
        )
        self.assertEqual(
            self.doc(receipt)["body"]["inbound"]["importer"]["name"], "Учебный импортёр"
        )

    def test_cross_tenant_party_assignment_rejected(self):
        foreign = self.make_party(owner="foreign")
        self.denied(lambda: self.inbound(importer_id=foreign), "FORBIDDEN_CONTEXT")
        self.assertFalse(
            any(p["id"] == foreign for p in parties(self.svc, self.user("owner"), {})["items"])
        )

    def test_party_type_and_inactive_assignment(self):
        supplier = self.make_party(kind="supplier")
        self.denied(lambda: self.inbound(importer_id=supplier))
        p = parties(self.svc, self.admin, {})["items"][0]
        self.act("counterparty.save", **{**p, "active": False})
        self.denied(lambda: self.inbound(supplier_id=supplier))

    def test_client_cannot_edit_foreign_party(self):
        ident = self.make_party(owner="foreign")
        p = next(x for x in parties(self.svc, self.admin, {})["items"] if x["id"] == ident)
        self.denied(
            lambda: self.act("counterparty.save", self.user("owner"), **p), "FORBIDDEN_CONTEXT"
        )

    def test_counterparty_version_conflict(self):
        ident = self.make_party()
        p = parties(self.svc, self.admin, {})["items"][0]
        self.act("counterparty.save", **p)
        self.denied(lambda: self.act("counterparty.save", **p), "VERSION_CONFLICT")

    def test_schedule_requires_time_and_offset(self):
        ident = self.inbound()
        self.denied(lambda: self.flow(ident, "scheduled"))
        self.denied(lambda: self.inbound(expected_at="2026-10-26T12:00:00"))

    def test_stage_order_and_arrival_required(self):
        ident = self.inbound(require_arrival=True, expected_at="2026-10-26T12:00:00+05:00")
        self.denied(lambda: self.post(ident), "ARRIVAL_REQUIRED")
        self.denied(lambda: self.flow(ident, "receiving"), "INVALID_TRANSITION")
        self.flow(ident, "scheduled")
        self.flow(ident, "arrived")
        self.flow(ident, "unloading")
        self.flow(ident, "receiving")
        self.post(ident)
        self.assertEqual(self.doc(ident)["status"], "completed")

    def test_client_cannot_fake_stage_on_create(self):
        ident = self.inbound(stage="completed", arrival_at="fake")
        self.assertEqual(self.doc(ident)["body"]["inbound"]["stage"], "planned")
        self.denied(lambda: self.flow(ident, "arrived", self.user("owner")))

    def test_partial_status_and_profile_are_synchronized(self):
        ident = self.inbound()
        self.post(ident, "2")
        self.assertEqual(self.doc(ident)["status"], "partial")
        with self.db.connect() as c:
            self.assertEqual(
                one(c, "SELECT stage FROM receipt_profiles WHERE document_id=?", (ident,))["stage"],
                "receiving",
            )

    def test_hold_resume_and_version(self):
        ident = self.inbound()
        self.post(ident, "2")
        doc = self.doc(ident)
        self.act(
            "receipt.hold", id=ident, version=doc["version"], reason="Повреждена внешняя упаковка"
        )
        self.denied(lambda: self.post(ident, "2"), "RECEIPT_STAGE_BLOCKED")
        self.denied(
            lambda: self.act(
                "receipt.resume", id=ident, version=doc["version"], reason="Повторный осмотр"
            ),
            "VERSION_CONFLICT",
        )
        doc = self.doc(ident)
        self.act("receipt.resume", id=ident, version=doc["version"], reason="Причина устранена")
        self.post(ident, "2")
        self.assertEqual(self.doc(ident)["status"], "completed")

    def test_client_cancel_before_arrival_only(self):
        ident = self.inbound()
        self.act(
            "receipt.cancel",
            self.user("owner"),
            id=ident,
            version=self.doc(ident)["version"],
            reason="Поставка поставщика отменена",
        )
        self.assertEqual(self.doc(ident)["status"], "canceled")
        other = self.inbound()
        self.flow(other, "arrived")
        self.denied(
            lambda: self.act(
                "receipt.cancel",
                self.user("owner"),
                id=other,
                version=self.doc(other)["version"],
                reason="Уже есть машина",
            ),
            "PHYSICAL_RECEIPT_EXISTS",
        )

    def test_cancel_cannot_abandon_physical_tsd_scans(self):
        ident = self.inbound()
        u = self.user("receiver")
        session = self.act("tsd.open", u, kind="receipt", document_id=ident)["id"]
        self.act(
            "tsd.receipt.add",
            u,
            id=session,
            version=1,
            product_id=self.ids["bulk"],
            barcode="CODE-bulk",
            quantity="1",
            location_id=self.loc,
            location_barcode="A-01-01",
        )
        self.denied(
            lambda: self.act(
                "receipt.cancel",
                id=ident,
                version=self.doc(ident)["version"],
                reason="Нельзя оставить товар без процесса",
            ),
            "PHYSICAL_SCAN_EXISTS",
        )

    def test_hold_blocks_tsd_open_and_commits(self):
        ident = self.inbound()
        session = self.act("tsd.open", self.user("receiver"), kind="receipt", document_id=ident)[
            "id"
        ]
        self.act(
            "receipt.hold",
            id=ident,
            version=self.doc(ident)["version"],
            reason="Ожидание документов",
        )
        self.denied(
            lambda: self.act(
                "tsd.receipt.add",
                self.user("receiver"),
                id=session,
                version=1,
                product_id=self.ids["bulk"],
                barcode="CODE-bulk",
                quantity="1",
                location_id=self.loc,
                location_barcode="A-01-01",
            ),
            "RECEIPT_STAGE_BLOCKED",
        )

    def test_plan_edit_before_arrival_and_line_index(self):
        ident = self.inbound()
        self.act(
            "receipt.plan",
            self.user("owner"),
            id=ident,
            version=self.doc(ident)["version"],
            reason="Клиент уточнил поставку",
            lines=[{"product_id": self.ids["serial"], "quantity": "2"}],
            inbound={"dock_code": "Ворота 3"},
        )
        self.assertEqual(
            browse(self.svc, self.admin, {"search": "serial"})["items"][0]["id"], ident
        )
        self.flow(ident, "arrived")
        self.denied(
            lambda: self.act(
                "receipt.plan",
                id=ident,
                version=self.doc(ident)["version"],
                reason="Позднее изменение",
                lines=[{"product_id": self.ids["bulk"], "quantity": "3"}],
            )
        )

    def test_qc_keeps_goods_unavailable_until_review(self):
        ident = self.inbound(quality_required=True)
        self.post(ident)
        doc = self.doc(ident)
        self.assertEqual(doc["status"], "review")
        self.assertEqual(doc["body"]["inbound"]["stage"], "quality")
        stock = self.state()["stock"][0]
        self.assertEqual(stock["state"], "quarantine")
        self.assertEqual(stock["available"], "0")
        self.assertEqual(self.reserve(self.order())["status"], "waiting")
        self.decision(ident)
        self.assertEqual(self.doc(ident)["status"], "completed")
        self.assertEqual(self.reserve(self.order())["status"], "picking")

    def test_qc_releases_only_own_receipt_in_shared_stock(self):
        first = self.inbound(quality_required=True)
        second = self.inbound(quality_required=True)
        self.post(first)
        self.post(second)
        self.assertEqual(len([s for s in self.state()["stock"] if dec(s["quantity"]) > 0]), 1)
        self.decision(first)
        st = self.state()["stock"]
        self.assertEqual(sum(dec(s["quantity"]) for s in st if s["state"] == "stock"), 4)
        self.assertEqual(sum(dec(s["quantity"]) for s in st if s["state"] == "quarantine"), 4)
        self.assertEqual(self.doc(second)["status"], "review")

    def test_qc_partial_review(self):
        ident = self.inbound(quality_required=True)
        self.post(ident)
        self.decision(ident, "1")
        self.assertEqual(self.doc(ident)["status"], "review")
        self.decision(ident, "3")
        self.assertEqual(self.doc(ident)["status"], "completed")

    def test_qc_preserves_serial_mark_and_expiry(self):
        ident = self.inbound(quantity="1", key="marked", quality_required=True)
        mark = "01TEST\x1d91SIGN"
        self.post(
            ident, quantity="1", key="marked", serials=[{"serial": "QC-MARK", "mark_raw": mark}]
        )
        self.decision(ident)
        row = next(s for s in self.state()["stock"] if dec(s["quantity"]) > 0)
        self.assertEqual(row["mark_raw"], mark)
        self.assertEqual(row["serial"], "QC-MARK")

    def test_rejected_quality_can_complete_receipt_without_available_stock(self):
        ident = self.inbound(quality_required=True)
        self.post(ident)
        self.decision(ident, quality="defective", state="quarantine")
        self.assertEqual(self.doc(ident)["status"], "completed")
        self.assertEqual(sum(dec(s["available"]) for s in self.state()["stock"]), 0)

    def test_manual_quality_cannot_bypass_pending_qc(self):
        ident = self.inbound(quality_required=True)
        self.post(ident)
        stock = self.state()["stock"][0]
        self.denied(
            lambda: self.act(
                "stock.quality",
                id=stock["id"],
                quantity="4",
                quality="useful",
                state="stock",
                reason="Ручной обход",
            ),
            "QC_HOLD",
        )
        self.denied(
            lambda: self.act(
                "stock.move",
                id=stock["id"],
                quantity="4",
                location_id=self.pack,
                reason="Контроль качества поставки",
            ),
            "QC_HOLD",
        )

    def test_wrong_receipt_qc_decision_and_atomic_batch(self):
        ident = self.inbound(quality_required=True)
        self.post(ident)
        item = detail(self.svc, self.admin, ident)["qc_items"][0]
        other = self.inbound(quality_required=True)
        self.denied(
            lambda: self.act(
                "receipt.qc",
                id=other,
                version=self.doc(other)["version"],
                reason="Чужая строка",
                decisions=[{"id": item["id"], "quantity": "1"}],
            )
        )
        before = self.total()
        self.denied(
            lambda: self.act(
                "receipt.qc",
                id=ident,
                version=self.doc(ident)["version"],
                reason="Проверка отката",
                decisions=[{"id": item["id"], "quantity": "1"}, {"id": "wrong", "quantity": "1"}],
            )
        )
        self.assertEqual(self.total(), before)
        self.assertEqual(detail(self.svc, self.admin, ident)["qc_items"][0]["reviewed"], "0")

    def test_qc_requires_quality_permission_and_scope(self):
        ident = self.inbound(quality_required=True)
        self.post(ident)
        self.denied(lambda: self.decision(ident, user=self.user("receiver")))
        self.denied(lambda: self.decision(ident, user=self.user("owner")))

    def test_concurrent_qc_decisions_one_wins(self):
        ident = self.inbound(quality_required=True)
        self.post(ident)
        item = detail(self.svc, self.admin, ident)["qc_items"][0]
        version = self.doc(ident)["version"]

        def review(_):
            try:
                return self.act(
                    "receipt.qc",
                    self.user("quality"),
                    id=ident,
                    version=version,
                    reason="Параллельный осмотр",
                    decisions=[{"id": item["id"], "quantity": "4"}],
                )["ok"]
            except AppError:
                return False

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(review, range(2)))
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual(self.total(), 4)

    def test_browse_keyset_has_no_duplicate_pages_and_tenant_scope(self):
        ids = [self.inbound(reference=str(i)) for i in range(7)]
        first = browse(self.svc, self.user("owner"), {"limit": 3})
        second = browse(self.svc, self.user("owner"), {"limit": 3, "before": first["next"]})
        self.assertEqual(first["total"], 7)
        self.assertFalse({r["id"] for r in first["items"]} & {r["id"] for r in second["items"]})
        foreign = self.act(
            "receipt.create",
            owner_id="foreign",
            warehouse_id="foreign_wh",
            lines=[{"product_id": self.ids["foreign"], "quantity": "1"}],
        )["id"]
        self.assertFalse(
            any(r["id"] == foreign for r in browse(self.svc, self.user("owner"), {})["items"])
        )

    def test_browse_importer_stage_priority_and_casefold(self):
        party = self.make_party(name="ИМПОРТЁР ДЕМО")
        ident = self.inbound(importer_id=party, priority=2, dataset_id="sample")
        self.flow(ident, "arrived")
        self.assertEqual(
            browse(
                self.svc,
                self.admin,
                {"search": "импортёр", "stage": "arrived", "priority": "2", "dataset_id": "sample"},
            )["items"][0]["id"],
            ident,
        )

    def test_progress_keeps_units_separate(self):
        ident = self.act(
            "receipt.create",
            owner_id="owner_main",
            warehouse_id="wh_main",
            lines=[
                {"product_id": self.ids["bulk"], "quantity": "5"},
                {"product_id": self.ids["weight"], "quantity": "1.25"},
            ],
        )["id"]
        self.post(ident, "2")
        row = browse(self.svc, self.admin, {})["items"][0]
        self.assertEqual(
            row["progress"]["by_unit"],
            {"шт": {"planned": "5", "received": "2"}, "кг": {"planned": "1.25", "received": "0"}},
        )

    def test_client_cannot_spoof_qc_off_after_receiving(self):
        ident = self.inbound(quality_required=True)
        self.post(ident, "1")
        self.denied(
            lambda: self.act(
                "receipt.plan",
                self.user("owner"),
                id=ident,
                version=self.doc(ident)["version"],
                reason="Обход контроля",
                inbound={"quality_required": False},
            )
        )
        self.assertTrue(self.doc(ident)["body"]["inbound"]["quality_required"])

    def test_unknown_conversion_inherits_qc_and_cannot_bypass(self):
        ident = self.inbound(quantity="1", quality_required=True)
        temp = self.act(
            "unknown.receive",
            owner_id="owner_main",
            warehouse_id="wh_main",
            receipt_id=ident,
            quantity="1",
            description="Неизвестный товар",
            location_id=self.loc,
            location_barcode="A-01-01",
        )["id"]
        self.act(
            "unknown.propose",
            self.user("owner"),
            id=temp,
            version=1,
            lines=[{"product_id": self.ids["bulk"], "quantity": "1"}],
            reason="Клиент опознал",
        )
        self.act(
            "unknown.post",
            self.user("receiver"),
            id=temp,
            version=2,
            source_barcode="A-01-01",
            barcode=self.unknown_number(temp),
            location_id=self.loc,
            location_barcode="A-01-01",
            reason="Физически размещено",
        )
        self.assertEqual(self.doc(ident)["status"], "review")
        self.assertEqual(self.state()["stock"][0]["state"], "quarantine")
        self.decision(ident)
        self.assertEqual(self.doc(ident)["status"], "completed")

    def unknown_number(self, ident):
        with self.db.connect() as c:
            return one(c, "SELECT number FROM unknown_items WHERE id=?", (ident,))["number"]

    def test_qc_failure_does_not_emit_final_receipt(self):
        ident = self.inbound(quality_required=True)
        self.post(ident)
        self.assertFalse(
            next(x["body"]["final"] for x in self.state()["outbox"] if x["kind"] == "goods_supply")
        )
        self.decision(ident)
        result = next(
            x["body"] for x in self.state()["outbox"] if x["kind"] == "goods_supply_quality"
        )
        self.assertTrue(result["final"])
        self.assertEqual(result["lines"][0]["quantity"], "4")
        self.assertEqual(result["lines"][0]["state"], "stock")
        self.assertEqual(result["inbound"]["stage"], "completed")
        self.assertEqual(result["lines"][0]["product_snapshot"]["id"], self.ids["bulk"])


class InboundTests(InboundBehavior, unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = base.WarehouseTests.setUp
    tearDown = base.WarehouseTests.tearDown
    for _name in (
        "user",
        "act",
        "state",
        "doc",
        "receive",
        "order",
        "reserve",
        "pick",
        "ship",
        "total",
    ):
        locals()[_name] = getattr(base.WarehouseTests, _name)


@unittest.skipUnless(
    os.environ.get("WAREHOUSE_TEST_PG_DSN"), "PostgreSQL suite requires an explicit test DSN"
)
class PostgresInboundTests(InboundBehavior, unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = pgbase.PostgresWarehouseTests.setUp
    tearDown = pgbase.PostgresWarehouseTests.tearDown
    for _name in (
        "user",
        "act",
        "state",
        "doc",
        "receive",
        "order",
        "reserve",
        "pick",
        "ship",
        "total",
    ):
        locals()[_name] = getattr(base.WarehouseTests, _name)


if __name__ == "__main__":
    unittest.main()
