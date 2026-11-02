import unittest
from app.db import one, records, uid, dec
from app.service import AppError
import test_system as base
from app.modules.storage.planning import preview


class StoragePlanningTests(unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = base.WarehouseTests.setUp
    tearDown = base.WarehouseTests.tearDown
    for _name in ("user", "act", "state", "doc", "receive", "order", "total"):
        locals()[_name] = getattr(base.WarehouseTests, _name)

    def prepare(self, amount="10"):
        self.receive(quantity=amount)
        self.target = self.act(
            "location.save", warehouse_id="wh_main", code="B-02", kind="storage"
        )["id"]
        return next(s for s in self.state()["stock"] if s["product_id"] == self.ids["bulk"])

    def plan(self, stock, quantity="2", **extra):
        return self.act(
            "storage.plan",
            stock_id=stock["id"],
            stock_version=stock["version"],
            destination_id=self.target,
            quantity=quantity,
            reason="Пополнение зоны отбора",
            **extra,
        )

    def test_planned_stock_is_held_and_moves_only_after_all_scans(self):
        stock = self.prepare()
        result = self.plan(stock)
        self.assertEqual(self.total(), 10)
        self.assertEqual(
            next(s for s in self.state()["stock"] if s["id"] == stock["id"])["available"], "8"
        )
        user = self.user("chief")
        self.act("task.claim", user, id=result["task_id"])
        for code in ("A-01-01", "bulk", "bulk", "B-02"):
            task = next(t for t in self.state()["tasks"] if t["id"] == result["task_id"])
            self.act(
                "task.scan",
                user,
                id=task["id"],
                lease=task["lease"],
                version=task["version"],
                barcode=code,
            )
        self.assertEqual(self.doc(result["id"])["status"], "completed")
        self.assertEqual(self.total(), 10)
        self.assertEqual(
            sum(
                dec(s["quantity"]) for s in self.state()["stock"] if s["location_id"] == self.target
            ),
            2,
        )
        with self.db.connect() as c:
            self.assertFalse(
                records(c, "SELECT * FROM reservations WHERE order_id=?", (result["id"],))
            )

    def test_two_plans_cannot_hold_the_same_source_quantity(self):
        stock = self.prepare("3")
        self.plan(stock)
        with self.assertRaises(AppError) as ex:
            self.plan(stock)
        self.assertEqual(ex.exception.code, "INSUFFICIENT_STOCK")

    def test_capacity_and_foreign_stock_are_rejected(self):
        stock = self.prepare()
        self.act(
            "location.save", id=self.target, warehouse_id="wh_main", code="B-02", max_weight="0.001"
        )
        with self.db.connect() as c:
            c.execute("UPDATE products SET weight_g=1000 WHERE id=?", (self.ids["bulk"],))
        with self.assertRaises(AppError) as ex:
            self.plan(stock)
        self.assertEqual(ex.exception.code, "LOCATION_CAPACITY_EXCEEDED")
        with self.assertRaises(AppError):
            self.act("storage.plan", self.user("owner"), stock_id=stock["id"], quantity="1")

    def test_cancel_releases_hold_but_is_blocked_after_source_scan(self):
        stock = self.prepare()
        first = self.plan(stock)
        self.act("storage.cancel", id=first["id"], version=1, reason="Выбрана другая ячейка")
        self.assertEqual(
            next(s for s in self.state()["stock"] if s["id"] == stock["id"])["available"], "10"
        )
        second = self.plan(stock)
        self.act("task.claim", id=second["task_id"])
        task = next(t for t in self.state()["tasks"] if t["id"] == second["task_id"])
        self.act(
            "task.scan",
            id=task["id"],
            lease=task["lease"],
            version=task["version"],
            barcode="A-01-01",
        )
        with self.assertRaises(AppError) as ex:
            self.act(
                "storage.cancel",
                id=second["id"],
                version=1,
                reason="Нельзя потерять физическую работу",
            )
        self.assertEqual(ex.exception.code, "PHYSICAL_WORK_STARTED")

    def test_plan_replay_is_exact_and_preview_is_read_only(self):
        stock = self.prepare()
        options = preview(self.svc, self.admin, {"stock_id": stock["id"], "quantity": "2"})
        self.assertIn(self.target, [l["id"] for l in options["destinations"]])
        command = {
            "action": "storage.plan",
            "command_id": uid(),
            "stock_id": stock["id"],
            "stock_version": stock["version"],
            "destination_id": self.target,
            "quantity": "2",
            "reason": "Проверка безопасного повтора",
        }
        self.assertEqual(self.svc.act(self.admin, command), self.svc.act(self.admin, command))
        with self.db.connect() as c:
            self.assertEqual(one(c, "SELECT count(*) AS n FROM tasks WHERE kind='putaway'")["n"], 1)

    def test_bulk_release_is_independent_and_replay_does_not_duplicate_tasks(self):
        self.receive(quantity="3")
        first, second = self.order(quantity="2"), self.order(quantity="2")
        command = {
            "action": "orders.bulk.reserve",
            "command_id": uid(),
            "items": [
                {"id": first, "version": 1},
                {"id": second, "version": 1},
                {"id": "doc_missing", "version": 1},
            ],
        }
        result = self.svc.act(self.admin, command)
        self.assertEqual((result["released"], result["waiting"], result["failed"]), (1, 1, 1))
        self.assertEqual(result, self.svc.act(self.admin, command))
        self.assertEqual(self.doc(first)["status"], "picking")
        self.assertEqual(self.doc(second)["status"], "waiting")
        self.assertEqual(len([t for t in self.state()["tasks"] if t["kind"] == "pick"]), 1)

    def test_stale_and_duplicate_batch_items_do_not_change_documents(self):
        ident = self.order()
        result = self.act("orders.bulk.reserve", items=[{"id": ident, "version": 99}])
        self.assertFalse(result["items"][0]["ok"])
        self.assertEqual(self.doc(ident)["status"], "new")
        with self.assertRaises(AppError):
            self.act("orders.bulk.reserve", items=[{"id": ident}, {"id": ident}])

    def test_confirmed_goods_can_be_returned_without_creating_phantom_movement(self):
        stock = self.prepare()
        plan = self.plan(stock)
        self.act("task.claim", id=plan["task_id"])
        for code in ("A-01-01", "bulk"):
            task = next(t for t in self.state()["tasks"] if t["id"] == plan["task_id"])
            self.act(
                "task.scan",
                id=task["id"],
                version=task["version"],
                lease=task["lease"],
                barcode=code,
            )
        task = next(t for t in self.state()["tasks"] if t["id"] == plan["task_id"])
        command = {
            "action": "storage.return_to_source",
            "command_id": uid(),
            "id": plan["id"],
            "task_version": task["version"],
            "lease": task["lease"],
            "barcode": "A-01-01",
            "reason": "Назначение временно недоступно",
            "physical_returned": True,
        }
        self.assertEqual(self.svc.act(self.admin, command), self.svc.act(self.admin, command))
        task = next(t for t in self.state()["tasks"] if t["id"] == plan["task_id"])
        self.assertEqual(task["body"]["lines"][0]["confirmed"], "0")
        self.assertFalse(task["body"]["lines"][0]["source_verified"])
        self.assertEqual(self.total(), 10)
        self.assertEqual(
            next(s for s in self.state()["stock"] if s["id"] == stock["id"])["available"], "8"
        )
        self.act(
            "storage.cancel", id=plan["id"], version=1, reason="Перепланирование после возврата"
        )

    def test_retarget_changes_task_version_and_preserves_source_hold(self):
        stock = self.prepare()
        plan = self.plan(stock)
        target = self.act("location.save", warehouse_id="wh_main", code="C-03", kind="storage")[
            "id"
        ]
        self.act(
            "storage.retarget",
            id=plan["id"],
            task_version=1,
            destination_id=target,
            reason="Изменение маршрута до начала работы",
        )
        task = next(t for t in self.state()["tasks"] if t["id"] == plan["task_id"])
        self.assertEqual(task["version"], 2)
        self.assertEqual(task["body"]["lines"][0]["destination_id"], target)
        self.assertEqual(self.doc(plan["id"])["body"]["lines"][0]["destination_id"], target)
        self.assertEqual(self.total(), 10)
        with self.assertRaises(AppError):
            self.act(
                "storage.retarget",
                id=plan["id"],
                task_version=1,
                destination_id=self.target,
                reason="Устаревший экран",
            )
