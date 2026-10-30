import json, unittest, os
import test_system as base
import test_postgres as pgbase
from app.db import one, records
from app.service import AppError
from app.demo_receipts import seed_receipts


class DemoBehavior:
    def enable_demo(self):
        with self.db.connect() as c:
            c.execute(
                "INSERT INTO settings VALUES('demo','true')ON CONFLICT(key)DO UPDATE SET value=excluded.value"
            )

    def test_generator_refuses_normal_database(self):
        with self.assertRaises(AppError) as caught:
            seed_receipts(self.db, 10, "refuse-normal", "2026-10-26")
        self.assertEqual(caught.exception.code, "DEMO_ONLY")
        with self.db.connect() as c:
            self.assertFalse(records(c, "SELECT * FROM documents"))

    def test_diverse_seed_is_idempotent_and_preserves_user_edits(self):
        self.enable_demo()
        first = seed_receipts(self.db, 20, "seed-idempotence", "2026-10-26")
        self.assertEqual(first["receipts"], 20)
        self.assertEqual(first["consistency_errors"], [])
        self.assertTrue({"completed", "canceled", "review", "partial"} <= set(first["statuses"]))
        with self.db.connect() as c:
            before = {r["id"] for r in records(c, "SELECT id FROM documents")}
            doc = one(
                c,
                "SELECT d.* FROM documents d JOIN demo_dataset_items x ON x.document_id=d.id WHERE x.dataset_id=? AND x.ordinal=1",
                ("seed-idempotence",),
            )
        self.act(
            "receipt.plan",
            id=doc["id"],
            version=doc["version"],
            reason="Пользователь уточнил номер",
            reference="Пользовательский номер",
        )
        second = seed_receipts(self.db, 20, "seed-idempotence", "2026-10-26")
        self.assertEqual(second["receipts"], 20)
        with self.db.connect() as c:
            self.assertEqual(before, {r["id"] for r in records(c, "SELECT id FROM documents")})
            self.assertEqual(
                json.loads(one(c, "SELECT body FROM documents WHERE id=?", (doc["id"],))["body"])[
                    "reference"
                ],
                "Пользовательский номер",
            )

    def test_interrupted_seed_resumes_without_duplicate_actions(self):
        self.enable_demo()

        def interrupt(value):
            raise RuntimeError("Test interruption after persisted checkpoint")

        with self.assertRaises(RuntimeError):
            seed_receipts(self.db, 30, "seed-resume", "2026-10-26", interrupt)
        with self.db.connect() as c:
            self.assertEqual(one(c, "SELECT count(*)AS n FROM demo_dataset_items")["n"], 25)
        result = seed_receipts(self.db, 30, "seed-resume", "2026-10-26")
        self.assertEqual(result["receipts"], 30)
        self.assertEqual(result["seeded"], 30)
        self.assertEqual(result["consistency_errors"], [])


class DemoReceiptTests(DemoBehavior, unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = base.WarehouseTests.setUp
    tearDown = base.WarehouseTests.tearDown
    act = base.WarehouseTests.act


@unittest.skipUnless(
    os.environ.get("WAREHOUSE_TEST_PG_DSN"), "PostgreSQL suite requires an explicit test DSN"
)
class PostgresDemoReceiptTests(DemoBehavior, unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = pgbase.PostgresWarehouseTests.setUp
    tearDown = pgbase.PostgresWarehouseTests.tearDown
    act = base.WarehouseTests.act


if __name__ == "__main__":
    unittest.main()
