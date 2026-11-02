import unittest
import test_system as base
from test_multi_pack import MultiBehavior
from test_carrier_handover import CarrierBehavior
from app.db import dec
from app.service import AppError


class PartialSupplyTests(unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = base.WarehouseTests.setUp
    tearDown = base.WarehouseTests.tearDown
    for name in ("act", "state", "user", "receive", "order", "total", "doc"):
        locals()[name] = getattr(base.WarehouseTests, name)
    for name in ("pick", "current", "change", "add", "item", "close", "commit", "parcels", "deny"):
        locals()[name] = getattr(MultiBehavior, name)
    for name in ("handover", "operate", "scan_carrier", "close_carrier"):
        locals()[name] = getattr(CarrierBehavior, name)

    def reserve(self, order):
        task = next(
            (
                t
                for t in self.state()["tasks"]
                if t["document_id"] == order
                and t["kind"] == "pick"
                and t["status"] not in ("completed", "canceled")
            ),
            None,
        )
        return {"task_id": task["id"]} if task else self.release(order)

    def release(self, order):
        return self.act(
            "order.reserve.partial",
            id=order,
            version=self.doc(order)["version"],
            reason="Отправляем доступное сейчас",
        )

    def pass_batch(self, order, quantity):
        self.pick(order)
        session = self.act(
            "tsd.open", self.user("packer"), kind="packing", document_id=order, mode="multi"
        )["id"]
        p = self.add(session)
        for _ in range(quantity):
            self.item(session)
        self.close(session, p)
        self.commit(session)
        parcel = next(p for p in self.parcels(order) if p["status"] != "shipped")
        self.act("parcel.verify", self.user("packer"), id=parcel["id"], barcode=parcel["barcode"])
        h = self.handover([parcel])
        self.scan_carrier(h, parcel)
        self.close_carrier(h)

    def test_two_physical_batches_keep_original_plan_and_deduct_only_once(self):
        self.receive(quantity="2")
        order = self.order(quantity="5")
        self.assertEqual(self.release(order)["status"], "picking")
        self.deny(lambda: self.release(order))
        self.pass_batch(order, 2)
        self.assertEqual(self.doc(order)["status"], "partially_shipped")
        self.assertEqual(self.total(), 0)
        self.assertNotIn("task_id", self.release(order))
        self.receive(quantity="3")
        self.release(order)
        self.pass_batch(order, 3)
        doc = self.doc(order)
        self.assertEqual(doc["status"], "shipped")
        self.assertEqual(doc["body"]["lines"][0]["quantity"], "5")
        self.assertEqual(sum(dec(x["quantity"]) for x in doc["body"]["shipped_lines"]), 5)
        self.assertEqual(len(self.parcels(order)), 2)
        self.assertEqual(self.total(), 0)

    def test_unprovided_remainder_can_be_canceled_without_empty_reverse_task(self):
        self.receive(quantity="1")
        order = self.order(quantity="3")
        self.release(order)
        self.pass_batch(order, 1)
        r = self.act(
            "order.cancel",
            id=order,
            version=self.doc(order)["version"],
            physical_goods_secured=True,
            reason="Отменяем недоступный остаток по согласованию",
        )
        self.assertEqual(r["status"], "partially_canceled")
        self.assertFalse(
            any(t["kind"] == "reverse" for t in self.state()["tasks"] if t["document_id"] == order)
        )
        self.assertEqual(self.doc(order)["body"]["shipped_lines"][0]["quantity"], "1")

    def test_stale_version_wrong_role_and_shortage_do_not_create_extra_tasks(self):
        order = self.order(quantity="2")
        version = self.doc(order)["version"]
        self.release(order)
        with self.assertRaises(AppError):
            self.act(
                "order.reserve.partial",
                id=order,
                version=version,
                reason="Повтор устаревшего решения",
            )
        with self.assertRaises(AppError):
            self.act(
                "order.reserve.partial",
                self.user("auditor"),
                id=order,
                version=self.doc(order)["version"],
                reason="Нет права выпуска",
            )
        self.assertFalse(any(t["document_id"] == order for t in self.state()["tasks"]))
