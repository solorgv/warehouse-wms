import json, os, unittest, sqlite3
import test_system as base
import test_postgres as pgbase
from app.db import one, records, uid, dec
from app.service import AppError
from app.pick_exceptions import browse


class PickBehavior:
    def prepare(self, confirmed=1, alternate=True):
        self.receive(quantity="2")
        self.order_id = self.order(quantity="2")
        self.task_id = self.reserve(self.order_id)["task_id"]
        self.picker = self.user("picker")
        self.act("task.claim", self.picker, id=self.task_id)
        self.scan("A-01-01")
        for _ in range(confirmed):
            self.scan("bulk")
        if alternate:
            self.alt = self.act(
                "location.save",
                warehouse_id="wh_main",
                code="EXTRA-01",
                zone="Добор",
                kind="storage",
            )["id"]
            self.receive(quantity="1", location_id=self.alt)
        return self.report()

    def task(self):
        with self.db.connect() as c:
            return one(c, "SELECT * FROM tasks WHERE id=?", (self.task_id,))

    def scan(self, barcode):
        task = self.task()
        return self.act(
            "task.scan",
            self.picker,
            id=task["id"],
            version=task["version"],
            lease=task["lease"],
            barcode=barcode,
        )

    def report(self, **extra):
        task = self.task()
        return self.act(
            "task.shortage",
            self.picker,
            id=task["id"],
            version=task["version"],
            lease=task["lease"],
            reason="Фактически найдена только подтверждённая часть",
            source_barcode="A-01-01",
            destination_barcode="PACK-01",
            physical_checked=True,
            **extra,
        )

    def incident(self):
        with self.db.connect() as c:
            return one(c, "SELECT * FROM pick_incidents WHERE task_id=?", (self.task_id,))

    def inv(self, action, user=None, **values):
        ident = self.incident()["inventory_id"]
        with self.db.connect() as c:
            doc = one(c, "SELECT * FROM documents WHERE id=?", (ident,))
        return self.act(action, user, id=ident, version=doc["version"], **values)

    def count(self, actual="0"):
        first = self.user("counter")
        second = self.user("chief")
        for round_number, user in [(1, first), (2, second)]:
            if round_number == 2:
                self.inv("inventory.recount", reason="Независимый контроль физической недостачи")
                self.inv(
                    "inventory.round.handover",
                    user_id=user["id"],
                    physical_confirmed=True,
                    reason="Передать адрес независимому исполнителю",
                )
            self.inv("inventory.round.claim", user)
            self.inv("inventory.location.select", user, barcode="A-01-01")
            if dec(actual) > 0:
                self.inv(
                    "inventory.scan",
                    user,
                    product_id=self.ids["bulk"],
                    barcode="bulk",
                    quantity=actual,
                )
            self.inv("inventory.location.finish", user, physical_complete=True)
            self.inv("inventory.round.submit", user)
        return self.inv("inventory.approve", reason="Два независимых раунда подтверждают факт")

    def resolve(self):
        row = self.incident()
        return self.act(
            "task.shortage.resolve",
            id=row["id"],
            version=row["version"],
            reason="Пересчёт утверждён, выпустить фактический добор",
        )

    def finish_pick(self):
        self.act("task.claim", self.picker, id=self.task_id)
        for _ in range(100):
            row = self.task()
            body = json.loads(row["body"])
            line = next((x for x in body["lines"] if not x.get("done")), None)
            if not line:
                return
            with self.db.connect() as c:
                stock = one(c, "SELECT * FROM stock WHERE id=?", (line["stock_id"],))
                source = one(c, "SELECT code FROM locations WHERE id=?", (stock["location_id"],))[
                    "code"
                ]
                dest = one(c, "SELECT code FROM locations WHERE id=?", (line["destination_id"],))[
                    "code"
                ]
            self.scan(
                source
                if not line.get("source_verified")
                else "bulk"
                if dec(line["confirmed"]) < dec(line["quantity"])
                else dest
            )
        self.fail("Picking did not finish")

    def deny(self, fn, code=None):
        with self.assertRaises(AppError) as error:
            fn()
        if code:
            self.assertEqual(error.exception.code, code)

    def test_partial_goods_and_reservations_are_preserved_without_stock_writeoff(self):
        result = self.prepare()
        self.assertEqual(result["confirmed_preserved"], "1")
        self.assertEqual(self.total(), 3)
        self.assertEqual(self.doc(self.order_id)["status"], "picking_exception")
        self.assertEqual(self.task()["status"], "held")
        ready = [
            x
            for x in self.state()["reservations"]
            if x["order_id"] == self.order_id and x["stage"] == "ready"
        ]
        self.assertEqual(sum(dec(x["quantity"]) for x in ready), 1)

    def test_old_picker_cannot_resume_or_pack_before_independent_count(self):
        self.prepare()
        self.deny(
            lambda: self.act("task.claim", self.picker, id=self.task_id), "PICK_SHORTAGE_PENDING"
        )
        self.deny(lambda: self.act("order.pack", id=self.order_id, weight_g="100", scans=["bulk"]))
        self.deny(self.resolve, "PICK_COUNT_REQUIRED")

    def test_linked_count_cannot_be_cancelled_to_release_unverified_stock(self):
        self.prepare()
        self.deny(
            lambda: self.inv("inventory.cancel", reason="Попытка снять блокировку"),
            "PICK_COUNT_REQUIRED",
        )

    def test_recount_and_replenishment_finish_original_order_exactly_once(self):
        self.prepare()
        self.count()
        result = self.resolve()
        self.assertEqual(result["status"], "resolved")
        self.finish_pick()
        self.assertEqual(self.doc(self.order_id)["status"], "picked")
        ready = [x for x in self.state()["reservations"] if x["order_id"] == self.order_id]
        self.assertEqual(sum(dec(x["quantity"]) for x in ready), 2)
        parcel = self.act("order.pack", id=self.order_id, weight_g="300", scans=["bulk", "bulk"])
        self.act("parcel.verify", id=parcel["id"], barcode=parcel["barcode"])
        self.act("order.ship", id=self.order_id)
        self.assertEqual(self.total(), 1)
        state = self.state()
        locations = {x["id"]: x for x in state["locations"]}
        remaining = [
            x
            for x in state["stock"]
            if x["product_id"] == self.ids["bulk"] and dec(x["quantity"]) > 0
        ]
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["state"], "quarantine")
        self.assertEqual(locations[remaining[0]["location_id"]]["kind"], "virtual")
        self.assertEqual(remaining[0]["owner_id"], "owner_main")

    def test_waiting_replenishment_does_not_complete_or_free_missing_goods(self):
        self.prepare(alternate=False)
        self.count()
        self.assertEqual(self.resolve()["status"], "awaiting_replenishment")
        self.assertEqual(self.doc(self.order_id)["status"], "picking_exception")
        self.alt = self.act("location.save", warehouse_id="wh_main", code="LATE-01")["id"]
        self.receive(quantity="1", location_id=self.alt)
        self.assertEqual(self.resolve()["status"], "resolved")

    def test_zero_confirmed_quantity_does_not_create_fake_picked_stock(self):
        self.prepare(confirmed=0)
        self.assertEqual(self.incident()["confirmed"], "0")
        self.assertFalse(
            [
                x
                for x in self.state()["reservations"]
                if x["order_id"] == self.order_id and x["stage"] == "ready"
            ]
        )
        self.assertEqual(self.total(), 3)

    def test_picker_cannot_approve_its_own_replenishment(self):
        self.prepare()
        row = self.incident()
        self.deny(
            lambda: self.act(
                "task.shortage.resolve",
                self.picker,
                id=row["id"],
                version=row["version"],
                reason="Самовольный выпуск",
            )
        )

    def test_shortage_facts_are_immutable(self):
        self.prepare()
        ident = self.incident()["id"]
        for sql in (
            "DELETE FROM pick_incidents WHERE id=?",
            "UPDATE pick_incidents SET missing='0'WHERE id=?",
        ):
            with self.assertRaises(sqlite3.IntegrityError):
                with self.db.connect() as c:
                    c.execute(sql, (ident,))

    def test_another_order_cannot_allocate_from_the_locked_source(self):
        self.prepare(alternate=False)
        other = self.order(quantity="1")
        self.assertEqual(self.reserve(other)["status"], "waiting")

    def test_foreign_scope_cannot_read_incident(self):
        self.prepare()
        user = self.user("operator")
        with self.db.connect() as c:
            c.execute("UPDATE users SET owners='[\"foreign\"]'WHERE id=?", (user["id"],))
        self.assertEqual(browse(self.svc, user)["items"], [])


class PickExceptionTests(PickBehavior, unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = base.WarehouseTests.setUp
    tearDown = base.WarehouseTests.tearDown
    act = base.WarehouseTests.act
    state = base.WarehouseTests.state
    user = base.WarehouseTests.user
    doc = base.WarehouseTests.doc
    receive = base.WarehouseTests.receive
    order = base.WarehouseTests.order
    reserve = base.WarehouseTests.reserve
    total = base.WarehouseTests.total


@unittest.skipUnless(
    os.environ.get("WAREHOUSE_TEST_PG_DSN"), "PostgreSQL suite requires an explicit test DSN"
)
class PostgresPickExceptionTests(PickBehavior, unittest.TestCase):
    setUpClass = classmethod(pgbase.PostgresWarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(pgbase.PostgresWarehouseTests.tearDownClass.__func__)
    setUp = pgbase.PostgresWarehouseTests.setUp
    tearDown = pgbase.PostgresWarehouseTests.tearDown
    act = base.WarehouseTests.act
    state = base.WarehouseTests.state
    user = base.WarehouseTests.user
    doc = base.WarehouseTests.doc
    receive = base.WarehouseTests.receive
    order = base.WarehouseTests.order
    reserve = base.WarehouseTests.reserve
    total = base.WarehouseTests.total
