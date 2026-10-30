import unittest, importlib.util, hashlib
from pathlib import Path
import test_system as base
from legacy_fixtures import declaration, posted

spec = importlib.util.spec_from_file_location(
    "legacy_return_audit", Path(__file__).resolve().parents[1] / "tools/audit_legacy_returns.py"
)
audit_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit_module)


class LegacyReturnAuditTests(unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = base.WarehouseTests.setUp
    tearDown = base.WarehouseTests.tearDown
    act = base.WarehouseTests.act
    state = base.WarehouseTests.state
    user = base.WarehouseTests.user
    receive = base.WarehouseTests.receive
    order = base.WarehouseTests.order
    reserve = base.WarehouseTests.reserve
    pick = base.WarehouseTests.pick
    ship = base.WarehouseTests.ship
    total = base.WarehouseTests.total
    doc = base.WarehouseTests.doc

    def draft(self, order=None):
        if not order:
            self.receive(quantity="2")
            order = self.order(quantity="2")
            self.ship(order)
        return declaration(self, order, [{"product_id": self.ids["bulk"], "quantity": "1"}]), order

    def report(self, **scope):
        with audit_module.open_reader(self.db.path) as reader:
            return audit_module.audit(reader, **scope)

    def test_unposted_legacy_declaration_is_not_evidence_of_goods(self):
        ident, _ = self.draft()
        report = self.report()
        row = next(x for x in report["documents"] if x["return_id"] == ident)
        self.assertTrue(row["expected_return_capacity_held"])
        self.assertEqual(row["physical_presence"], "not_proven_by_legacy_declaration")
        self.assertEqual(row["stock_rows"], [])
        self.assertEqual(self.total(), 0)

    def test_two_returns_merging_in_one_row_have_no_fictional_individual_balance(self):
        first, order = self.draft()
        posted(self, first)
        second, _ = self.draft(order)
        posted(self, second)
        report = self.report()
        self.assertEqual(report["summary"]["nonexclusive_posting_stock_rows"], 2)
        for doc in report["documents"]:
            row = doc["stock_rows"][0]
            self.assertEqual(row["current_row"]["quantity"], "2")
            self.assertIsNone(row["attributable_quantity_at_original_row_only"])
            self.assertFalse(row["is_total_return_balance"])

    def test_moved_goods_are_not_reported_as_lost_from_the_return(self):
        ident, _ = self.draft()
        posted(self, ident)
        before = self.report()["documents"][0]["stock_rows"][0]
        self.assertEqual(before["attributable_quantity_at_original_row_only"], "1")
        destination = self.act(
            "location.save", warehouse_id="wh_main", code="AUDIT-OTHER", kind="storage"
        )["id"]
        self.act(
            "stock.move",
            id=before["posting_stock_id"],
            quantity="1",
            location_id=destination,
            reason="Физическое перемещение для проверки аудита",
        )
        row = self.report()["documents"][0]["stock_rows"][0]
        self.assertEqual(row["attributable_quantity_at_original_row_only"], "0")
        self.assertTrue(row["outgoing_movements"])
        self.assertFalse(row["is_total_return_balance"])
        self.assertEqual(self.total(), 1)

    def test_audit_is_readonly_scoped_and_preserves_database_bytes(self):
        self.draft()
        before = hashlib.sha256(self.db.path.read_bytes()).hexdigest()
        self.assertEqual(self.report(owner="foreign")["summary"]["legacy_documents"], 0)
        with audit_module.open_reader(self.db.path) as reader:
            self.assertFalse(audit_module.audit(reader)["stock_changed"])
            with self.assertRaises(Exception):
                reader.connection.execute("UPDATE documents SET status='canceled'")
        self.assertEqual(hashlib.sha256(self.db.path.read_bytes()).hexdigest(), before)
