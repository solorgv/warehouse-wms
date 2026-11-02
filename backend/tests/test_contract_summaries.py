import unittest, csv, io
from datetime import date
import test_system as base
import test_jobs
from app.db import one, records, dec
from app.modules.billing.billing import statement
from app.application.report_definitions import sql
from app.service import AppError


class ContractSummaryTests(unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = base.WarehouseTests.setUp
    tearDown = base.WarehouseTests.tearDown
    for name in ("act", "user", "receive", "order", "state", "doc"):
        locals()[name] = getattr(base.WarehouseTests, name)
    for name in ("prepare", "request", "job", "worker"):
        locals()[name] = getattr(test_jobs.JobBehavior, name)

    def contract(self, tariff, **extra):
        return self.act(
            "billing.contract.save",
            tariff_id=tariff,
            name="Объёмные условия",
            warehouse_id="wh_main",
            start=date.today().isoformat(),
            end="",
            bands=[{"from": "0", "rate": "3"}, {"from": "2", "rate": "1.5"}],
            active=True,
            **extra,
        )

    def service(self):
        ident = self.act(
            "document.create",
            kind="service",
            owner_id="owner_main",
            warehouse_id="wh_main",
            title="Проверка договора",
            service_code="labeling",
            quantity="4",
        )["id"]
        self.act("document.finish", id=ident)
        return ident

    def test_dated_warehouse_band_is_recorded_without_repricing_history(self):
        tariff = self.act(
            "tariff.save", owner_id="owner_main", service="labeling", name="Маркировка", rate="9"
        )["id"]
        rule = self.contract(tariff)
        first = self.service()
        self.act("billing.contract.save", **{**rule, "bands": [{"from": "0", "rate": "2"}]})
        self.service()
        with self.db.connect() as c:
            charges = records(
                c, "SELECT amount,rate FROM charges WHERE service='labeling' ORDER BY amount"
            )
        self.assertEqual(
            {(r["rate"], r["amount"]) for r in charges}, {("1.5", "6.00"), ("2", "8.00")}
        )
        view = statement(self.svc, self.admin, {"period": date.today().strftime("%Y-%m")})
        old = next(r for r in view["charges"] if r["source_number"] == self.doc(first)["number"])
        self.assertEqual(old["pricing"]["version"], 1)

    def test_overlap_stale_version_and_cross_scope_are_rejected(self):
        tariff = self.act(
            "tariff.save", owner_id="owner_main", service="labeling", name="Маркировка", rate="9"
        )["id"]
        rule = self.contract(tariff)
        with self.assertRaises(AppError):
            self.contract(tariff)
        with self.assertRaises(AppError):
            self.act("billing.contract.save", **{**rule, "version": 0})
        with self.assertRaises(AppError):
            self.act("billing.contract.save", self.user("auditor"), **rule)

    def test_decimal_summary_and_csv_export_keep_scope_and_russian_headers(self):
        self.prepare()
        self.receive(quantity="2")
        self.order(quantity="1")
        with self.db.connect() as c:
            self.assertEqual(
                one(
                    c,
                    "SELECT decimal_sum(value) AS total FROM(SELECT '0.1' AS value UNION ALL SELECT '0.2')",
                )["total"],
                "0.3",
            )
            rows = records(
                c,
                "SELECT * FROM("
                + sql("stock_summary", "sqlite")
                + ") r WHERE owner_id=? AND warehouse_id=?",
                ("owner_main", "wh_main"),
            )
            self.assertEqual(dec(rows[0]["quantity"]), 2)
        ident = self.request(table="stock_summary", format="csv")
        worker = self.worker()
        self.assertTrue(worker.run_once())
        job = self.job(ident)
        self.assertEqual(job["status"], "succeeded")
        import json

        content = worker.artifacts.path(json.loads(job["result"])["file"]).read_text(
            encoding="utf-8-sig"
        )
        rows = list(csv.DictReader(io.StringIO(content), delimiter=";"))
        self.assertEqual(rows[0]["Артикул"], "bulk")
        self.assertEqual(rows[0]["Количество"], "2")
