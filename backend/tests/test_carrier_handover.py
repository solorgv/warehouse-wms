import os, json, unittest
import test_system as base
import test_postgres as pgbase
from test_multi_pack import MultiBehavior
from app.db import records, dec, uid
from app.carrier_handover import page


class CarrierBehavior:
    def packed(self):
        order, session = self.start("2")
        for _ in range(2):
            p = self.add(session)
            self.item(session)
            self.close(session, p)
        self.commit(session)
        parcels = self.parcels(order)
        for p in parcels:
            self.act("parcel.verify", self.user("packer"), id=p["id"], barcode=p["barcode"])
        return order, self.parcels(order)

    def handover(self, parcels):
        return self.act(
            "shipment.handover.open",
            self.user("loader"),
            parcel_ids=[x["id"] for x in parcels],
            carrier="Проверяемый перевозчик",
            reference="Фактическая передача",
        )["id"]

    def operate(self, ident, action, **kw):
        row = page(self.svc, self.user("loader"), ident)["handover"]
        return self.act(action, self.user("loader"), id=ident, version=row["version"], **kw)

    def scan_carrier(self, ident, parcel, decision="accepted"):
        return self.operate(
            ident,
            "shipment.handover.scan",
            barcode=parcel["barcode"],
            decision=decision,
            physical_confirmed=True,
            reason="Фактически передано перевозчику"
            if decision == "accepted"
            else "Перевозчик отказал из-за повреждения упаковки",
        )

    def close_carrier(self, ident):
        return self.operate(
            ident,
            "shipment.handover.close",
            physical_confirmed=True,
            reason="Фактический результат сверили с перевозчиком",
        )

    def resolve(self, parcel):
        return self.act(
            "shipment.refusal.resolve",
            self.user("loader"),
            parcel_id=parcel["id"],
            barcode=parcel["barcode"],
            physical_goods_secured=True,
            reason="Причина отказа устранена, товар сохранён и назначена повторная передача",
        )

    def test_accept_one_parcel_deducts_only_its_actual_stock_and_reservation(self):
        order, parcels = self.packed()
        h = self.handover(parcels)
        self.scan_carrier(h, parcels[0])
        self.assertEqual(self.total(), 1)
        self.assertEqual(self.doc(order)["status"], "partially_shipped")
        self.assertEqual(
            sum(dec(x["quantity"]) for x in self.state()["reservations"] if x["order_id"] == order),
            1,
        )
        self.assertEqual(self.doc(order)["body"]["shipped_lines"][0]["quantity"], "1")

    def test_refusal_never_moves_stock_and_requires_separate_resolution(self):
        order, parcels = self.packed()
        h = self.handover(parcels)
        self.scan_carrier(h, parcels[0], "refused")
        self.assertEqual(self.total(), 2)
        self.scan_carrier(h, parcels[1])
        self.close_carrier(h)
        self.deny(lambda: self.handover([parcels[0]]), "CARRIER_REFUSAL_UNRESOLVED")
        self.resolve(parcels[0])
        other = self.handover([parcels[0]])
        self.scan_carrier(other, parcels[0])
        self.close_carrier(other)
        self.assertEqual(self.total(), 0)
        self.assertEqual(self.doc(order)["status"], "shipped")

    def test_old_bulk_ship_and_repack_cannot_bypass_active_partial_handover(self):
        order, parcels = self.packed()
        h = self.handover(parcels)
        self.deny(lambda: self.act("order.ship", id=order), "CARRIER_PROTOCOL_REQUIRED")
        self.deny(
            lambda: self.act(
                "order.repack",
                id=order,
                version=self.doc(order)["version"],
                parcel_id=parcels[0]["id"],
                barcode=parcels[0]["barcode"],
                reason="Попытка обойти передачу",
            ),
            "ORDER_ON_HANDOVER",
        )
        self.deny(lambda: self.act("order.cancel", id=order), "ORDER_ON_HANDOVER")

    def test_repeated_exact_ack_does_not_deduct_a_second_time(self):
        order, parcels = self.packed()
        h = self.handover(parcels)
        row = page(self.svc, self.user("loader"), h)["handover"]
        command = {
            "action": "shipment.handover.scan",
            "command_id": uid(),
            "id": h,
            "version": row["version"],
            "barcode": parcels[0]["barcode"],
            "decision": "accepted",
            "physical_confirmed": True,
            "reason": "Фактическая передача первой коробки",
        }
        a = self.svc.act(self.user("loader"), command)
        self.assertEqual(a, self.svc.act(self.user("loader"), command))
        self.assertEqual(self.total(), 1)
        self.deny(lambda: self.scan_carrier(h, parcels[0]), "CARRIER_WRONG_PLACE")

    def test_close_requires_decision_for_every_place_and_cancel_keeps_accepted_fact(self):
        order, parcels = self.packed()
        h = self.handover(parcels)
        self.scan_carrier(h, parcels[0])
        self.deny(lambda: self.close_carrier(h), "CARRIER_PLACES_PENDING")
        self.operate(
            h,
            "shipment.handover.cancel",
            reason="Перевозчик уехал, остаток сохранён на складе",
            physical_confirmed=True,
            remaining_goods_secured=True,
        )
        self.assertEqual(self.total(), 1)
        self.assertEqual(self.doc(order)["status"], "partially_shipped")
        new = self.handover([parcels[1]])
        self.scan_carrier(new, parcels[1])
        self.close_carrier(new)
        self.assertEqual(self.total(), 0)

    def test_partial_return_limit_is_actual_shipped_quantity_not_order_plan(self):
        order, parcels = self.packed()
        h = self.handover(parcels)
        self.scan_carrier(h, parcels[0])
        self.deny(
            lambda: self.act(
                "return.register",
                owner_id="owner_main",
                warehouse_id="wh_main",
                order_id=order,
                reason="Возврат покупателя по частичной передаче",
                lines=[{"product_id": self.ids["bulk"], "quantity": "2"}],
            ),
            "RETURN_LIMIT",
        )
        self.act(
            "return.register",
            owner_id="owner_main",
            warehouse_id="wh_main",
            order_id=order,
            reason="Возврат фактически переданной единицы",
            lines=[{"product_id": self.ids["bulk"], "quantity": "1"}],
        )

    def test_partial_repack_never_invalidates_already_shipped_label(self):
        order, parcels = self.packed()
        h = self.handover(parcels)
        self.scan_carrier(h, parcels[0])
        self.scan_carrier(h, parcels[1], "refused")
        self.close_carrier(h)
        result = self.act(
            "order.repack",
            id=order,
            version=self.doc(order)["version"],
            parcel_id=parcels[1]["id"],
            barcode=parcels[1]["barcode"],
            reason="Физически вскрываем только оставшуюся коробку",
        )
        session = result["session_id"]
        from app.tsd import page as tsd_page

        row = tsd_page(self.svc, self.admin, session)
        self.act(
            "tsd.handover",
            id=session,
            version=row["version"],
            user_id=self.user("packer")["id"],
            physical_confirmed=True,
            reason="Физически передали открытую коробку упаковщику",
        )
        body = self.current(session)["body"]
        p = next(x for x in body["places"] if x["status"] == "open")
        self.change(session, "tsd.pack.place.select", barcode=p["barcode"])
        self.item(session)
        self.close(session, {"place_id": p["id"]})
        self.commit(session)
        shipped = next(x for x in self.state()["parcels"] if x["id"] == parcels[0]["id"])
        self.assertEqual(shipped["status"], "shipped")
        self.assertEqual(self.total(), 1)
        new = next(x for x in self.parcels(order) if x["status"] != "shipped")
        self.act("parcel.verify", self.user("packer"), id=new["id"], barcode=new["barcode"])
        h2 = self.handover([new])
        self.scan_carrier(h2, new)
        self.close_carrier(h2)
        self.assertEqual(self.total(), 0)

    def test_cancel_remaining_physically_reverses_only_unshipped_stock(self):
        order, parcels = self.packed()
        h = self.handover(parcels)
        self.scan_carrier(h, parcels[0])
        self.operate(
            h,
            "shipment.handover.cancel",
            reason="Оставшиеся товары сохранены для отмены",
            physical_confirmed=True,
            remaining_goods_secured=True,
        )
        result = self.act(
            "order.cancel",
            id=order,
            version=self.doc(order)["version"],
            physical_goods_secured=True,
            reason="Клиент отменил только оставшуюся неотгруженную часть",
        )
        self.finish_task(result["task_id"])
        self.assertEqual(self.doc(order)["status"], "partially_canceled")
        self.assertEqual(self.total(), 1)
        self.assertEqual(
            next(x for x in self.state()["parcels"] if x["id"] == parcels[0]["id"])["status"],
            "shipped",
        )
        self.assertFalse([x for x in self.state()["reservations"] if x["order_id"] == order])

    def finish_task(self, tid):
        user = self.user("picker")
        self.act("task.claim", user, id=tid)
        for _ in range(50):
            st = self.state()
            t = next(x for x in st["tasks"] if x["id"] == tid)
            line = next((x for x in t["body"]["lines"] if not x.get("done")), None)
            if not line:
                return
            stock = next(x for x in st["stock"] if x["id"] == line["stock_id"])
            p = next(x for x in st["products"] if x["id"] == stock["product_id"])
            locations = {x["id"]: x["code"] for x in st["locations"]}
            code = (
                locations[stock["location_id"]]
                if not line.get("source_verified")
                else (stock["mark_raw"] or stock["serial"] or p["sku"])
                if dec(line["confirmed"]) < dec(line["quantity"])
                else locations[line["destination_id"]]
            )
            self.act(
                "task.scan",
                user,
                id=tid,
                version=t["version"],
                lease=t["lease"],
                barcode=code,
                quantity="1",
            )
        self.fail("Reverse task did not finish")

    def test_operator_custody_and_shift_end_cannot_be_bypassed(self):
        order, parcels = self.packed()
        h = self.handover(parcels)
        self.deny(
            lambda: self.act(
                "shipment.handover.scan",
                id=h,
                version=1,
                barcode=parcels[0]["barcode"],
                decision="accepted",
                physical_confirmed=True,
                reason="Другой сотрудник",
            ),
            "CARRIER_CUSTODY",
        )
        self.act("work.clock.start", self.user("loader"), warehouse_id="wh_main")
        clock = self.state(self.user("loader"))["work"]["clock"]
        self.deny(
            lambda: self.act("work.clock.end", self.user("loader"), version=clock["version"]),
            "WORK_CUSTODY_OPEN",
        )

    def test_carrier_decisions_and_act_are_immutable(self):
        order, parcels = self.packed()
        h = self.handover(parcels)
        self.scan_carrier(h, parcels[0])
        self.scan_carrier(h, parcels[1])
        self.close_carrier(h)
        for table in ("carrier_decisions", "carrier_handover_acts"):
            with self.assertRaises(Exception):
                with self.db.connect() as c:
                    c.execute("DELETE FROM " + table)


for name in (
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
):
    setattr(CarrierBehavior, name, getattr(MultiBehavior, name))


class CarrierTests(CarrierBehavior, unittest.TestCase):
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
    os.environ.get("WAREHOUSE_TEST_PG_DSN"), "PostgreSQL requires explicit isolated DSN"
)
class PostgresCarrierTests(CarrierBehavior, unittest.TestCase):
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
