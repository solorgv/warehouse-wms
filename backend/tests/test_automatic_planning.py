import unittest
import test_system as base
from app.db import one, dec
from app.service import AppError
from app.modules.storage.automatic import page, tick


class AutomaticPlanningTests(unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = base.WarehouseTests.setUp
    tearDown = base.WarehouseTests.tearDown
    for name in ("act", "state", "user", "receive", "total", "doc"):
        locals()[name] = getattr(base.WarehouseTests, name)

    def prepare(self, **extra):
        self.receive(quantity="10")
        self.target = self.act(
            "location.save",
            warehouse_id="wh_main",
            code="AUTO-01",
            zone="AUTO",
            kind="storage",
            max_weight="3",
        )["id"]
        with self.db.connect() as c:
            zone = one(c, "SELECT zone FROM locations WHERE id=?", (self.loc,))["zone"]
            c.execute("UPDATE products SET weight_g=1000 WHERE id=?", (self.ids["bulk"],))
        return self.act(
            "storage.rule.save",
            name="Пополнить адрес",
            owner_id="owner_main",
            warehouse_id="wh_main",
            mode="replenishment",
            source_zone=zone,
            target_id=self.target,
            product_id=self.ids["bulk"],
            minimum="1",
            maximum="3",
            active=True,
            automatic=False,
            **extra,
        )

    def test_preview_is_read_only_and_repeated_run_cannot_overbook_target(self):
        rule = self.prepare()
        before = len(self.state()["documents"])
        p = page(self.svc, self.admin, {"id": rule["id"]})
        self.assertEqual(len(self.state()["documents"]), before)
        self.assertEqual(p["items"][0]["quantity"], "3")
        result = self.act("storage.auto.run", id=rule["id"], version=1)
        self.assertEqual(result["items"][0]["quantity"], "3")
        self.assertEqual(self.act("storage.auto.run", id=rule["id"], version=1)["items"], [])
        stock = next(x for x in self.state()["stock"] if x["product_id"] == self.ids["bulk"])
        with self.assertRaises(AppError):
            self.act(
                "storage.plan",
                stock_id=stock["id"],
                stock_version=stock["version"],
                destination_id=self.target,
                quantity="1",
                reason="Переполнить адрес нельзя",
            )
        self.assertEqual(self.total(), 10)

    def test_scheduler_rechecks_author_and_rule_version(self):
        from app.application.planning_worker import PlanningWorker

        rule = self.prepare()
        self.act("storage.rule.save", **{**rule, "automatic": True})
        PlanningWorker(self.db).run_once()
        self.assertEqual(len([t for t in self.state()["tasks"] if t["kind"] == "replenishment"]), 1)
        tick(self.svc)
        self.assertEqual(len([t for t in self.state()["tasks"] if t["kind"] == "replenishment"]), 1)
        with self.assertRaises(AppError):
            self.act("storage.auto.run", id=rule["id"], version=1)

    def test_source_and_target_held_capacity_are_released_on_cancel(self):
        rule = self.prepare()
        r = self.act("storage.auto.run", id=rule["id"], version=1)["items"][0]
        self.act(
            "storage.cancel",
            id=r["id"],
            version=self.doc(r["id"])["version"],
            reason="Отменено планирование",
        )
        self.assertEqual(
            self.act("storage.auto.run", id=rule["id"], version=1)["items"][0]["quantity"], "3"
        )

    def test_scheduler_does_not_use_disabled_author(self):
        rule = self.prepare()
        self.act("storage.rule.save", **{**rule, "automatic": True})
        with self.db.connect() as c:
            c.execute("UPDATE users SET active=0 WHERE id=?", (self.admin["id"],))
        tick(self.svc)
        with self.db.connect() as c:
            self.assertEqual(one(c, "SELECT COUNT(*) AS n FROM tasks")["n"], 0)

    def test_same_zone_rule_skips_its_own_target_and_concurrent_runs_share_capacity(self):
        from concurrent.futures import ThreadPoolExecutor

        rule = self.prepare()
        with self.db.connect() as c:
            c.execute("UPDATE locations SET zone=? WHERE id=?", (rule["source_zone"], self.target))
        updated = self.act("storage.rule.save", **rule)

        def run(_):
            return self.act("storage.auto.run", id=rule["id"], version=updated["version"])

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(run, range(2)))
        self.assertEqual(sum(len(r["items"]) for r in results), 1)
        self.assertEqual(sum(dec(x["quantity"]) for r in results for x in r["items"]), 3)
