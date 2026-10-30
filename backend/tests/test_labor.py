import os, unittest
import test_system as base
import test_postgres as pgbase
from test_containers import ContainerBehavior
from app.labor import report, norm_page
from app.db import one, records, uid, dec


class LaborBehavior:
    def norm(self, **extra):
        return self.act(
            "staff.norm.publish",
            code="NORM-" + uid()[:10],
            name="Измеримый норматив приёмки",
            operation="inbound",
            metric="quantity",
            unit="шт",
            seconds="2",
            reason="Утверждённый ручной норматив на принятую единицу",
            **extra,
        )

    def receive_worker(self, quantity="5", role="receiver"):
        lines = [{"product_id": self.ids["bulk"], "quantity": quantity, "location_id": self.loc}]
        doc = self.act(
            "receipt.create", owner_id="owner_main", warehouse_id="wh_main", lines=lines
        )["id"]
        self.act("receipt.post", self.user(role), id=doc, lines=lines)
        return doc

    def result(self, who=None, **query):
        return report(self.svc, who or self.admin, query)

    def outputs(self, result, operation="inbound"):
        return [
            x for x in result["facts"] if x["operation"] == operation and x["category"] == "output"
        ]

    def test_norm_revision_is_frozen_on_actual_output_and_old_activity_is_not_repriced(self):
        norm = self.norm()
        self.receive_worker("5")
        version = norm_page(self.svc, self.admin)["items"][0]
        self.act(
            "staff.norm.publish",
            id=norm["id"],
            version=version["version"],
            code=version["code"],
            name=version["name"],
            operation="inbound",
            metric="quantity",
            unit="шт",
            seconds="10",
            reason="Новая утверждённая версия норматива",
        )
        self.receive_worker("2")
        facts = self.outputs(self.result())
        self.assertEqual(sorted(x["norm_seconds"] for x in facts), ["10", "20"])
        self.assertEqual(len({x["norm_version_id"] for x in facts}), 2)
        self.assertEqual(self.result()["norm_seconds"], "30")

    def test_exact_ack_replay_does_not_duplicate_labor_facts(self):
        self.norm()
        lines = [{"product_id": self.ids["bulk"], "quantity": "2", "location_id": self.loc}]
        doc = self.act(
            "receipt.create", owner_id="owner_main", warehouse_id="wh_main", lines=lines
        )["id"]
        command = {"action": "receipt.post", "command_id": uid(), "id": doc, "lines": lines}
        worker = self.user("receiver")
        first = self.svc.act(worker, command)
        self.assertEqual(self.svc.act(worker, command), first)
        self.assertEqual(len(self.outputs(self.result())), 1)
        self.assertEqual(self.result()["norm_seconds"], "4")

    def test_failed_multi_line_operation_rolls_back_work_facts_and_stock_together(self):
        self.norm()
        lines = [
            {"product_id": self.ids["bulk"], "quantity": "1", "location_id": self.loc},
            {"product_id": self.ids["lot"], "quantity": "1", "location_id": self.loc},
        ]
        doc = self.act(
            "receipt.create", owner_id="owner_main", warehouse_id="wh_main", lines=lines
        )["id"]
        self.deny(lambda: self.act("receipt.post", self.user("receiver"), id=doc, lines=lines))
        self.assertEqual(self.total(), 0)
        self.assertFalse(self.result()["facts"])

    def test_pick_transfer_is_credited_once_not_for_both_stock_movement_legs(self):
        self.receive_worker("2")
        order = self.order(quantity="2")
        self.pick(order)
        facts = self.outputs(self.result(), "picking")
        quantity = sum(dec(x["quantity"]) for x in facts)
        self.assertEqual(quantity, 2)
        scans = [
            x
            for x in self.result()["facts"]
            if x["operation"] == "picking" and x["metric"] == "scans"
        ]
        self.assertEqual(
            {x["snapshot"]["scan_phase"] for x in scans}, {"source", "goods", "destination"}
        )
        locations = {x["id"]: x for x in self.state()["locations"]}
        destination = next(x for x in scans if x["snapshot"]["scan_phase"] == "destination")
        self.assertEqual(destination["zone"], locations[self.pack]["zone"])

    def test_employee_sees_only_own_activity_and_cannot_publish_norms(self):
        self.norm()
        self.receive_worker("2")
        receiver = self.user("receiver")
        mine = self.result(receiver)
        self.assertTrue(mine["facts"])
        self.assertTrue(all(x["user_id"] == receiver["id"] for x in mine["facts"]))
        self.deny(lambda: self.result(receiver, user_id=self.admin["id"]))
        self.deny(
            lambda: self.act(
                "staff.norm.publish",
                receiver,
                code="BAD-NORM",
                name="Самоназначение норматива",
                operation="inbound",
                metric="quantity",
                unit="шт",
                seconds="1",
                reason="Пользователь не имеет такого права",
            )
        )

    def test_scope_filters_client_and_warehouse_without_allocating_clock_time(self):
        self.receive_worker("2")
        chief = self.user("chief")
        self.act(
            "user.save",
            id=chief["id"],
            version=1,
            username=chief["username"],
            name=chief["name"],
            role="chief",
            owners=["owner_main"],
            warehouses=["wh_main"],
            active=True,
        )
        result = self.result(self.user("chief"))
        self.assertTrue(result["facts"])
        self.assertTrue(all(x["owner_id"] == "owner_main" for x in result["facts"]))
        self.assertIsNone(result["actual_time"])
        self.assertIsNone(self.result(owner_id="owner_main")["actual_time"])

    def test_specific_norm_wins_and_ambiguous_equal_scope_is_rejected(self):
        self.norm()
        specific = self.norm(owner_id="owner_main", warehouse_id="wh_main")
        self.receive_worker("1")
        fact = self.outputs(self.result())[0]
        self.assertEqual(fact["norm_version_id"], specific["version_id"])
        self.deny(
            lambda: self.norm(owner_id="owner_main", warehouse_id="wh_main"), "LABOR_NORM_AMBIGUOUS"
        )

    def test_mixed_units_are_not_summed_into_a_fictitious_productivity_total(self):
        self.receive_worker("1")
        self.receive(key="weight", quantity="0.5", lot="MEASURED")
        result = self.result()
        units = {x["unit"] for x in result["items"] if x["metric"] == "quantity"}
        self.assertEqual(units, {"шт", "кг"})
        self.assertFalse(result["money_calculated"])

    def test_norm_history_and_labor_observations_are_immutable(self):
        self.norm()
        self.receive_worker("1")
        for table in ("labor_norm_versions", "labor_facts"):
            with self.assertRaises(Exception):
                with self.db.connect() as c:
                    c.execute("DELETE FROM " + table)

    def test_committed_repacking_is_separate_from_first_pass_output(self):
        order, parcels = self.packed()
        result = self.act(
            "order.repack",
            id=order,
            version=self.doc(order)["version"],
            parcel_id=parcels[0]["id"],
            barcode=parcels[0]["barcode"],
            reason="Повторная работа не является первым полезным проходом",
        )
        session = result["session_id"]
        from app.tsd import page

        row = page(self.svc, self.admin, session)
        self.act(
            "tsd.handover",
            id=session,
            version=row["version"],
            user_id=self.user("packer")["id"],
            physical_confirmed=True,
            reason="Передаём фактическую повторную работу упаковщику",
        )
        p = next(x for x in self.current(session)["body"]["places"] if x["status"] == "open")
        self.change(session, "tsd.pack.place.select", barcode=p["barcode"])
        self.item(session)
        self.close(session, {"place_id": p["id"]})
        self.commit(session)
        packing = [
            x
            for x in self.result()["facts"]
            if x["operation"] == "packing" and x["metric"] == "parcels"
        ]
        self.assertEqual(len(packing), 2)
        self.assertEqual(sorted(x["rework"] for x in packing), [0, 1])

    def test_factor_is_derived_from_confirmed_product_attributes(self):
        product = next(x for x in self.state()["products"] if x["id"] == self.ids["bulk"])
        self.act(
            "product.save",
            id=product["id"],
            version=product["version"],
            owner_id="owner_main",
            sku="bulk",
            name="bulk",
            attributes={"custom": {"fragile_confirmed": True}},
        )
        self.norm(factors={"fragile": "1.5"})
        self.receive_worker("2")
        fact = self.outputs(self.result())[0]
        self.assertEqual(fact["norm_seconds"], "6")
        self.assertEqual(fact["snapshot"]["norm"]["applied_factors"], {"fragile": "1.5"})

    def test_period_is_bounded_and_no_history_is_invented(self):
        self.assertFalse(self.result()["historical_activity_backfilled"])
        self.assertFalse(self.result()["facts"])
        self.deny(
            lambda: self.result(
                since="2026-01-01T00:00:00+00:00", until="2026-03-01T00:00:00+00:00"
            )
        )

    def test_removed_receiving_scan_is_corrected_and_remaining_scan_is_confirmed(self):
        from app.tsd import page

        user = self.user("receiver")
        doc = self.act(
            "receipt.create",
            owner_id="owner_main",
            warehouse_id="wh_main",
            lines=[{"product_id": self.ids["bulk"], "quantity": "2"}],
        )["id"]
        session = self.act("tsd.open", user, kind="receipt", document_id=doc)["id"]

        def command(action, **extra):
            return self.act(
                action, user, id=session, version=page(self.svc, user, session)["version"], **extra
            )

        for _ in range(2):
            command(
                "tsd.receipt.add",
                product_id=self.ids["bulk"],
                barcode="CODE-bulk",
                quantity="1",
                location_id=self.loc,
                location_barcode="A-01-01",
            )
        line = page(self.svc, user, session)["body"]["lines"][0]
        command(
            "tsd.line.remove",
            line_id=line["line_id"],
            reason="Повторное сканирование ошибочно добавленной единицы",
        )
        command("tsd.commit")
        facts = [x for x in self.result()["facts"] if x["metric"] == "scans"]
        self.assertEqual(sorted(x["status"] for x in facts), ["confirmed", "corrected"])
        self.assertEqual(self.total(), 1)

    def test_norm_rejects_fractional_priority_and_non_boolean_activation(self):
        self.deny(lambda: self.norm(priority="1.5"))
        self.deny(lambda: self.norm(active="false"))
        self.assertFalse(norm_page(self.svc, self.admin)["items"])


for name in (
    "register",
    "container",
    "current",
    "change",
    "start",
    "add",
    "item",
    "commit",
    "parcels",
    "deny",
    "pick",
    "close",
    "packed",
    "handover",
    "scan_carrier",
    "operate",
    "close_carrier",
):
    setattr(LaborBehavior, name, getattr(ContainerBehavior, name))


class LaborTests(LaborBehavior, unittest.TestCase):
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
    ship = base.WarehouseTests.ship
    total = base.WarehouseTests.total
    doc = base.WarehouseTests.doc


@unittest.skipUnless(
    os.environ.get("WAREHOUSE_TEST_PG_DSN"), "Explicit isolated PostgreSQL DSN required"
)
class PostgresLaborTests(LaborBehavior, unittest.TestCase):
    setUpClass = classmethod(pgbase.PostgresWarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(pgbase.PostgresWarehouseTests.tearDownClass.__func__)
    setUp = pgbase.PostgresWarehouseTests.setUp
    tearDown = pgbase.PostgresWarehouseTests.tearDown
    act = base.WarehouseTests.act
    state = base.WarehouseTests.state
    user = base.WarehouseTests.user
    receive = base.WarehouseTests.receive
    order = base.WarehouseTests.order
    reserve = base.WarehouseTests.reserve
    ship = base.WarehouseTests.ship
    total = base.WarehouseTests.total
    doc = base.WarehouseTests.doc
