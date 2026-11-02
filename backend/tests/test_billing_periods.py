import unittest
from datetime import date
from app.db import one, records, uid
from app.service import AppError
from app.modules.billing.billing import statement, posting_period
import test_system as base


class BillingPeriodTests(unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = base.WarehouseTests.setUp
    tearDown = base.WarehouseTests.tearDown
    for _name in ("user", "act", "state", "doc", "receive", "total"):
        locals()[_name] = getattr(base.WarehouseTests, _name)

    def tariff(self, **extra):
        return self.act("tariff.save", service="receipt", name="Приёмка", rate="4", **extra)

    def test_tariff_updates_are_versioned_and_do_not_reprice_existing_charges(self):
        tariff = self.tariff()
        self.receive(quantity="2")
        self.act(
            "tariff.save",
            id=tariff["id"],
            version=1,
            service="receipt",
            name="Новая ставка",
            rate="5",
            owner_id="",
        )
        self.receive(quantity="2")
        with self.db.connect() as c:
            self.assertEqual(
                sorted(x["amount"] for x in records(c, "SELECT amount FROM charges")),
                ["10.00", "8.00"],
            )
        with self.assertRaises(AppError) as ex:
            self.act(
                "tariff.save",
                id=tariff["id"],
                version=1,
                service="receipt",
                name="Устаревшая карточка",
                rate="6",
            )
        self.assertEqual(ex.exception.code, "VERSION_CONFLICT")

    def test_duplicate_active_tariff_is_rejected_and_can_be_disabled(self):
        tariff = self.tariff()
        with self.assertRaises(AppError) as ex:
            self.tariff()
        self.assertEqual(ex.exception.code, "TARIFF_DUPLICATE")
        self.act(
            "tariff.save",
            id=tariff["id"],
            version=1,
            service="receipt",
            name="Архивный тариф",
            rate="4",
            active=False,
        )
        self.act(
            "tariff.save",
            id=tariff["id"],
            version=2,
            service="receipt",
            name="Возобновлённый тариф",
            rate="5",
            active=True,
        )

    def test_closed_period_moves_future_accruals_without_blocking_warehouse(self):
        self.tariff()
        self.receive(quantity="2")
        period = date.today().strftime("%Y-%m")
        self.act("billing.close", period=period, owner_id="owner_main", warehouse_id="wh_main")
        self.receive(quantity="1")
        with self.db.connect() as c:
            charges = records(c, "SELECT * FROM charges")
        self.assertEqual(len(charges), 2)
        closed = next(r for r in charges if r["status"] == "closed")
        opened = next(r for r in charges if r["status"] == "open")
        self.assertEqual(closed["period"], period)
        self.assertNotEqual(opened["period"], period)
        self.assertEqual(self.total(), 3)

    def test_close_is_scoped_and_foreign_closed_period_does_not_block_calculation(self):
        self.tariff()
        self.receive(quantity="2")
        period = date.today().strftime("%Y-%m")
        self.act("billing.close", period=period, owner_id="foreign", warehouse_id="foreign_wh")
        total = self.act(
            "billing.calculate", period=period, owner_id="owner_main", warehouse_id="wh_main"
        )
        self.assertEqual(total["total"], "8")
        with self.db.connect() as c:
            self.assertEqual(one(c, "SELECT status FROM charges")["status"], "open")
            self.assertEqual(posting_period(c, "owner_main", "wh_main", period), period)

    def test_custom_service_and_adjustment_keep_closed_history(self):
        self.act(
            "tariff.save", owner_id="owner_main", service="labeling", name="Маркировка", rate="2.50"
        )
        service = self.act(
            "document.create",
            kind="service",
            owner_id="owner_main",
            warehouse_id="wh_main",
            title="Перемаркировка",
            service_code="labeling",
            quantity="3",
        )["id"]
        self.act("document.finish", id=service)
        period = date.today().strftime("%Y-%m")
        self.act("billing.close", period=period, owner_id="owner_main", warehouse_id="wh_main")
        command = {
            "action": "billing.adjust",
            "command_id": uid(),
            "owner_id": "owner_main",
            "warehouse_id": "wh_main",
            "period": period,
            "amount": "-1.25",
            "reason": "Согласованная корректировка услуги",
        }
        result = self.svc.act(self.admin, command)
        self.assertEqual(result, self.svc.act(self.admin, command))
        self.assertNotEqual(result["period"], period)
        summary = statement(
            self.svc,
            self.user("owner"),
            {"period": period, "owner_id": "owner_main", "warehouse_id": "wh_main"},
        )
        self.assertEqual(summary["closed"], "7.5")
        self.assertEqual(summary["groups"][0]["service"], "labeling")
        self.assertEqual(summary["charges"][0]["source_number"], self.doc(service)["number"])
        self.assertNotIn("source_details", summary["charges"][0])
        correction = statement(
            self.svc,
            self.user("owner"),
            {"period": result["period"], "owner_id": "owner_main", "warehouse_id": "wh_main"},
        )
        self.assertEqual(correction["charges"][0]["note"], "Согласованная корректировка услуги")
        with self.db.connect() as c:
            self.assertEqual(len(records(c, "SELECT * FROM charges WHERE service='adjustment'")), 1)

    def test_invalid_month_and_cross_owner_statement_are_rejected(self):
        for period in ("2026-13", "2026-00", "wrong"):
            with self.assertRaises(AppError):
                self.act("billing.close", period=period)
        with self.assertRaises(AppError):
            statement(self.svc, self.user("owner"), {"period": "2026-11", "owner_id": "foreign"})

    def test_service_picker_hides_rates_and_disabled_tariff_blocks_completion(self):
        from app.modules.billing.billing import service_choices

        tariff = self.act(
            "tariff.save", owner_id="owner_main", service="labeling", name="Маркировка", rate="2.50"
        )
        with self.db.connect() as c:
            choices = service_choices(self.svc, c, self.user("chief"), "owner_main")
        choice = next(x for x in choices if x["service"] == "labeling")
        self.assertNotIn("rate", choice)
        self.assertNotIn("receipt", [x["service"] for x in choices])
        service = self.act(
            "document.create",
            kind="service",
            owner_id="owner_main",
            warehouse_id="wh_main",
            title="Маркировка товара",
            service_code="labeling",
            quantity="1",
        )["id"]
        self.assertEqual(self.doc(service)["body"]["service_name"], "Маркировка")
        self.assertEqual(self.doc(service)["body"]["service_unit"], "операция")
        self.act(
            "tariff.save",
            id=tariff["id"],
            version=1,
            owner_id="owner_main",
            service="labeling",
            name="Маркировка",
            rate="2.50",
            active=False,
        )
        with self.assertRaises(AppError) as error:
            self.act("document.finish", id=service)
        self.assertEqual(error.exception.code, "SERVICE_TARIFF_REQUIRED")
        self.assertEqual(self.doc(service)["status"], "open")
        self.act(
            "tariff.save",
            id=tariff["id"],
            version=2,
            owner_id="owner_main",
            service="labeling",
            name="Маркировка",
            rate="3",
            active=True,
        )
        self.act("document.finish", id=service)
        with self.db.connect() as c:
            self.assertEqual(
                one(c, "SELECT amount FROM charges WHERE service='labeling'")["amount"], "3.00"
            )
