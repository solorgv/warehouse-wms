import json, unittest, os
from concurrent.futures import ThreadPoolExecutor
import test_system as base
import test_postgres as pgbase
from app.db import one, records, dec, uid, dumps
from app.service import AppError
from app.tsd import page


class MultiBehavior:
    def pick(self, order):
        tid = self.reserve(order)["task_id"]
        user = self.user("picker")
        self.act("task.claim", user, id=tid)
        for _ in range(1000):
            st = self.state()
            t = next(t for t in st["tasks"] if t["id"] == tid)
            line = next((l for l in t["body"]["lines"] if not l.get("done")), None)
            if not line:
                return tid
            stock = next(x for x in st["stock"] if x["id"] == line["stock_id"])
            p = next(x for x in st["products"] if x["id"] == stock["product_id"])
            locations = {x["id"]: x["code"] for x in st["locations"]}
            amount = "1"
            if not line.get("source_verified"):
                code = locations[stock["location_id"]]
            elif dec(line["confirmed"]) < dec(line["quantity"]):
                code = stock["mark_raw"] or stock["serial"] or p["sku"]
                amount = (
                    str(dec(line["quantity"]) - dec(line["confirmed"]))
                    if p["unit"] != "шт"
                    else "1"
                )
            else:
                code = locations[line["destination_id"]]
            self.act(
                "task.scan",
                user,
                id=tid,
                version=t["version"],
                lease=t["lease"],
                barcode=code,
                quantity=amount,
            )
        self.fail("Pick loop did not complete")

    def current(self, ident):
        return page(self.svc, self.user("packer"), ident)

    def change(self, ident, action, actor=None, **values):
        row = page(self.svc, actor or self.user("packer"), ident)
        return self.act(
            action, actor or self.user("packer"), id=ident, version=row["version"], **values
        )

    def start(self, quantity="3", key="bulk", **kw):
        self.receive(key=key, quantity=quantity, **kw)
        order = self.order(quantity=quantity, key=key)
        self.pick(order)
        session = self.act(
            "tsd.open", self.user("packer"), kind="packing", document_id=order, mode="multi"
        )["id"]
        return order, session

    def add(self, ident):
        result = self.change(ident, "tsd.pack.place.add")
        self.change(ident, "tsd.pack.place.select", barcode=result["place_barcode"])
        return result

    def item(self, ident, barcode="bulk", quantity="1"):
        return self.change(ident, "tsd.pack.scan", barcode=barcode, quantity=quantity)

    def close(self, ident, p, weight="100"):
        return self.change(
            ident, "tsd.pack.place.close", place_id=p["place_id"], weight_g=weight, material="Короб"
        )

    def commit(self, ident):
        return self.change(ident, "tsd.commit")

    def parcels(self, order):
        return [
            p
            for p in self.state()["parcels"]
            if p["order_id"] == order and p["status"] != "invalid"
        ]

    def deny(self, fn, code=None):
        with self.assertRaises(AppError) as result:
            fn()
        if code:
            self.assertEqual(result.exception.code, code)

    def test_two_places_have_exact_composition_and_single_stock_deduction(self):
        order, session = self.start()
        a = self.add(session)
        self.item(session)
        self.close(session, a, "111")
        b = self.add(session)
        self.item(session)
        self.item(session)
        self.close(session, b, "222")
        result = self.commit(session)
        parcels = self.parcels(order)
        self.assertEqual(len(parcels), 2)
        self.assertEqual(result["result"]["place_count"], 2)
        self.assertEqual(sorted(p["weight_g"] for p in parcels), ["111", "222"])
        self.assertEqual(
            sorted(sum(dec(x["quantity"]) for x in p["body"]["contents"]) for p in parcels), [1, 2]
        )
        self.assertEqual(self.total(), 3)
        self.act("parcel.verify", id=parcels[0]["id"], barcode=parcels[0]["barcode"])
        self.deny(lambda: self.act("order.ship", id=order), "PRINT_NOT_VERIFIED")
        self.act("parcel.verify", id=parcels[1]["id"], barcode=parcels[1]["barcode"])
        self.act("order.ship", id=order)
        self.assertEqual(self.total(), 0)
        self.assertTrue(all(p["status"] == "shipped" for p in self.parcels(order)))
        out = next(e["body"] for e in self.state()["outbox"] if e["kind"] == "orders_shipment")
        self.assertEqual(len(out["parcels"]), 2)
        self.assertEqual(sum(dec(l["quantity"]) for l in out["lines"]), 3)

    def test_no_product_without_place_scan_and_wrong_place(self):
        order, sid = self.start()
        a = self.change(sid, "tsd.pack.place.add")
        self.deny(lambda: self.item(sid))
        self.deny(
            lambda: self.change(sid, "tsd.pack.place.select", barcode="OTHER"),
            "WRONG_PLACE_BARCODE",
        )
        self.change(sid, "tsd.pack.place.select", barcode=a["place_barcode"])
        self.item(sid)

    def test_cannot_overfill_across_places(self):
        _, sid = self.start("2")
        a = self.add(sid)
        self.item(sid)
        self.close(sid, a)
        self.add(sid)
        self.item(sid)
        self.deny(lambda: self.item(sid), "SCAN_EXCESS")

    def test_empty_open_unclosed_and_incomplete_places_block_commit(self):
        _, sid = self.start("2")
        a = self.add(sid)
        self.deny(lambda: self.close(sid, a))
        self.item(sid)
        self.deny(lambda: self.commit(sid), "PACK_PLACES_OPEN")
        self.close(sid, a)
        self.deny(lambda: self.commit(sid), "PACK_INCOMPLETE")

    def test_piece_quantity_cannot_bypass_scan(self):
        _, sid = self.start()
        self.add(sid)
        self.deny(lambda: self.item(sid, quantity="3"))
        self.assertEqual(len(self.current(sid)["body"]["places"][0]["scans"]), 0)

    def test_fractional_quantity_in_multiple_places(self):
        order, sid = self.start(quantity="0.75", key="weight", lot="W")
        a = self.add(sid)
        self.item(sid, "weight", "0.25")
        self.close(sid, a)
        b = self.add(sid)
        self.item(sid, "weight", "0.5")
        self.close(sid, b)
        self.commit(sid)
        self.assertEqual(
            sorted(p["body"]["contents"][0]["quantity"] for p in self.parcels(order)),
            ["0.25", "0.5"],
        )

    def test_serial_and_mark_are_preserved_in_place_and_exchange(self):
        raw = "010460000000000021SERIAL\x1d91DEMO\x1d92NOTLEGAL"
        order, sid = self.start(
            quantity="1", key="marked", serials=[{"serial": "SERIAL", "mark_raw": raw}]
        )
        a = self.add(sid)
        self.deny(lambda: self.item(sid, "marked"), "WRONG_BARCODE")
        self.item(sid, raw)
        self.close(sid, a)
        self.commit(sid)
        p = self.parcels(order)[0]
        self.assertEqual(p["body"]["contents"][0]["mark_raw"], raw)

    def test_packaging_code_can_allocate_across_matching_stock_rows(self):
        self.act(
            "product.save",
            id=self.ids["bulk"],
            owner_id="owner_main",
            sku="bulk",
            name="bulk",
            barcodes=[{"code": "PACK-3", "factor": "3"}],
        )
        self.receive(quantity="1")
        self.receive(quantity="2", lpn="OTHER")
        order = self.order(quantity="3")
        self.pick(order)
        sid = self.act(
            "tsd.open", self.user("packer"), kind="packing", document_id=order, mode="multi"
        )["id"]
        a = self.add(sid)
        self.item(sid, "PACK-3")
        self.close(sid, a)
        self.commit(sid)
        self.assertEqual(len(self.parcels(order)[0]["body"]["contents"]), 2)

    def test_closed_place_reopen_clears_scans_and_keeps_immutable_audit(self):
        order, sid = self.start("2")
        a = self.add(sid)
        self.item(sid)
        self.close(sid, a)
        self.deny(
            lambda: self.change(sid, "tsd.pack.place.select", barcode=a["place_barcode"]),
            "PLACE_CLOSED",
        )
        self.change(
            sid, "tsd.pack.place.reopen", place_id=a["place_id"], reason="Проверяем после вскрытия"
        )
        self.assertEqual(self.current(sid)["body"]["places"][0]["scans"], [])
        self.change(sid, "tsd.pack.place.select", barcode=a["place_barcode"])
        self.item(sid)
        self.item(sid)
        self.close(sid, a)
        self.commit(sid)

    def test_remove_scan_and_empty_place_with_reason(self):
        _, sid = self.start("2")
        a = self.add(sid)
        self.item(sid)
        scan = self.current(sid)["body"]["places"][0]["scans"][0]
        self.change(
            sid,
            "tsd.pack.place.scan_remove",
            place_id=a["place_id"],
            scan_id=scan["id"],
            reason="Товар изъят из места",
        )
        self.change(
            sid, "tsd.pack.place.remove", place_id=a["place_id"], reason="Пустое место снято"
        )
        self.assertEqual(self.current(sid)["body"]["places"][0]["status"], "removed")

    def test_catalogue_changes_block_stale_scans(self):
        _, sid = self.start()
        self.act(
            "product.profile", id=self.ids["bulk"], version=1, profile={"manufacturer": "Changed"}
        )
        self.deny(lambda: self.add(sid), "PACK_COMPOSITION_CHANGED")

    def test_ordinary_mode_cannot_resume_multi_session(self):
        order, sid = self.start()
        self.deny(
            lambda: self.act("tsd.open", self.user("packer"), kind="packing", document_id=order),
            "PACK_MODE_CONFLICT",
        )
        again = self.act(
            "tsd.open", self.user("packer"), kind="packing", document_id=order, mode="multi"
        )
        self.assertEqual(again["id"], sid)

    def test_reopen_committed_place_invalidates_labels_and_retains_other_contents(self):
        order, sid = self.start("2")
        a = self.add(sid)
        self.item(sid)
        self.close(sid, a)
        b = self.add(sid)
        self.item(sid)
        self.close(sid, b)
        self.commit(sid)
        parcels = self.parcels(order)
        target = parcels[0]
        v = self.doc(order)["version"]
        actor = self.user("chief")
        result = self.act(
            "order.repack",
            actor,
            id=order,
            version=v,
            parcel_id=target["id"],
            barcode=target["barcode"],
            reason="Вскрыли один короб",
        )
        self.assertEqual(self.doc(order)["status"], "picked")
        self.assertEqual(self.parcels(order), [])
        new = page(self.svc, actor, result["session_id"])
        self.assertEqual(sum(p["status"] == "closed" for p in new["body"]["places"]), 1)
        opened = next(p for p in new["body"]["places"] if p["status"] == "open")
        self.change(new["id"], "tsd.pack.place.select", actor=actor, barcode=opened["barcode"])
        self.change(new["id"], "tsd.pack.scan", actor=actor, barcode="bulk")
        self.change(
            new["id"],
            "tsd.pack.place.close",
            actor=actor,
            place_id=opened["id"],
            weight_g="123",
            material="Короб",
        )
        self.change(new["id"], "tsd.commit", actor=actor)
        self.assertEqual(len(self.parcels(order)), 2)
        self.assertTrue(all(p["body"]["composition_version"] == 2 for p in self.parcels(order)))

    def test_packer_cannot_reopen_closed_order_without_separate_right(self):
        order, sid = self.start("1")
        a = self.add(sid)
        self.item(sid)
        self.close(sid, a)
        self.commit(sid)
        p = self.parcels(order)[0]
        self.deny(
            lambda: self.act(
                "order.repack",
                self.user("packer"),
                id=order,
                version=self.doc(order)["version"],
                parcel_id=p["id"],
                barcode=p["barcode"],
                reason="Попытка вскрытия",
            )
        )

    def test_fbo_requires_one_unique_code_per_actual_place(self):
        self.receive(quantity="2")
        order = self.order(quantity="2", model="FBO")
        self.pick(order)
        sid = self.act(
            "tsd.open", self.user("packer"), kind="packing", document_id=order, mode="multi"
        )["id"]
        for _ in range(2):
            a = self.add(sid)
            self.item(sid)
            self.close(sid, a)
        self.commit(sid)
        self.assertEqual(self.doc(order)["status"], "waiting_fbo")
        self.deny(lambda: self.act("fbo.complete", id=order, codes=["ONE"]))
        self.act("fbo.complete", id=order, codes=["FBO-A", "FBO-B"])
        self.assertEqual({p["body"]["fbo_code"] for p in self.parcels(order)}, {"FBO-A", "FBO-B"})

    def test_duplicate_final_command_does_not_duplicate_places_or_fees(self):
        order, sid = self.start("1")
        p = self.add(sid)
        self.item(sid)
        self.close(sid, p)
        user = self.user("packer")
        payload = {
            "action": "tsd.commit",
            "command_id": uid("cmd_"),
            "id": sid,
            "version": self.current(sid)["version"],
        }
        first = self.svc.act(user, payload)
        self.assertEqual(first, self.svc.act(user, payload))
        self.assertEqual(len(self.parcels(order)), 1)

    def test_concurrent_packers_one_finalization(self):
        order, sid = self.start("1")
        p = self.add(sid)
        self.item(sid)
        self.close(sid, p)
        user = self.user("packer")
        v = self.current(sid)["version"]

        def finish(_):
            try:
                return self.act("tsd.commit", user, id=sid, version=v)["ok"]
            except AppError:
                return False

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(finish, range(2))), 1)

    def test_revoked_scope_and_lease_version(self):
        order, sid = self.start()
        v = self.current(sid)["version"]
        self.add(sid)
        self.deny(
            lambda: self.act("tsd.pack.place.add", self.user("packer"), id=sid, version=v),
            "VERSION_CONFLICT",
        )
        with self.db.connect() as c:
            c.execute(
                "UPDATE users SET warehouses=? WHERE role=?", (dumps(["foreign_wh"]), "packer")
            )
        self.deny(lambda: self.current(sid), "FORBIDDEN_CONTEXT")

    def test_order_has_one_physical_packing_custodian(self):
        order, sid = self.start()
        self.deny(
            lambda: self.act("tsd.open", kind="packing", document_id=order, mode="multi"),
            "PACKING_IN_USE",
        )
        self.deny(
            lambda: self.act("order.pack", id=order, weight_g="100", verify_all=True),
            "PACKING_IN_USE",
        )

    def test_multi_session_cannot_be_bypassed_with_legacy_pack(self):
        order, sid = self.start("1")
        user = self.user("packer")
        self.deny(
            lambda: self.act(
                "order.pack", user, id=order, source_session_id=sid, weight_g="100", scans=["bulk"]
            ),
            "PACK_MODE_CONFLICT",
        )

    def test_two_packers_cannot_both_claim_same_order(self):
        self.receive()
        order = self.order()
        self.pick(order)
        users = [self.user("packer"), self.admin]

        def claim(user):
            try:
                return self.act("tsd.open", user, kind="packing", document_id=order, mode="multi")[
                    "ok"
                ]
            except AppError:
                return False

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(claim, users)), 1)

    def test_supervised_handover_preserves_places_and_fences_old_packer(self):
        order, sid = self.start("2")
        p = self.add(sid)
        self.item(sid)
        before = self.current(sid)
        chief = self.user("chief")
        self.act(
            "tsd.handover",
            chief,
            id=sid,
            version=before["version"],
            user_id=chief["id"],
            physical_confirmed=True,
            reason="Смена сотрудника с передачей короба",
        )
        after = page(self.svc, chief, sid)
        self.assertEqual(before["body"], after["body"])
        self.deny(lambda: self.current(sid))
        self.change(sid, "tsd.pack.scan", actor=chief, barcode="bulk")
        self.change(
            sid,
            "tsd.pack.place.close",
            actor=chief,
            place_id=p["place_id"],
            weight_g="100",
            material="Короб",
        )
        self.change(sid, "tsd.commit", actor=chief)
        self.assertEqual(self.doc(order)["status"], "packed")

    def test_handover_needs_supervisor_confirmation_and_target_scope(self):
        order, sid = self.start()
        chief = self.user("chief")
        v = self.current(sid)["version"]
        self.deny(
            lambda: self.act(
                "tsd.handover",
                self.user("packer"),
                id=sid,
                version=v,
                user_id=chief["id"],
                physical_confirmed=True,
                reason="Нет полномочий",
            )
        )
        self.deny(
            lambda: self.act(
                "tsd.handover",
                chief,
                id=sid,
                version=v,
                user_id=chief["id"],
                physical_confirmed=False,
                reason="Не подтверждено",
            )
        )
        with self.db.connect() as c:
            c.execute(
                "UPDATE users SET warehouses=? WHERE role=?", (dumps(["foreign_wh"]), "chief")
            )
        self.deny(
            lambda: self.act(
                "tsd.handover",
                self.admin,
                id=sid,
                version=v,
                user_id=chief["id"],
                physical_confirmed=True,
                reason="Чужая площадка",
            ),
            "FORBIDDEN_CONTEXT",
        )

    def test_receiving_handover_retains_unposted_physical_scans(self):
        receiver = self.user("receiver")
        chief = self.user("chief")
        doc = self.act(
            "receipt.create",
            owner_id="owner_main",
            warehouse_id="wh_main",
            lines=[{"product_id": self.ids["bulk"], "quantity": "2"}],
        )["id"]
        sid = self.act("tsd.open", receiver, kind="receipt", document_id=doc)["id"]
        self.act(
            "tsd.receipt.add",
            receiver,
            id=sid,
            version=1,
            product_id=self.ids["bulk"],
            barcode="CODE-bulk",
            quantity="1",
            location_id=self.loc,
            location_barcode="A-01-01",
        )
        self.act(
            "tsd.handover",
            id=sid,
            version=2,
            user_id=chief["id"],
            physical_confirmed=True,
            reason="Передача принятого товара",
        )
        self.act("tsd.commit", chief, id=sid, version=3)
        self.assertEqual(self.total(), 1)
        self.assertEqual(self.doc(doc)["status"], "partial")


class MultiPackTests(MultiBehavior, unittest.TestCase):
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
class PostgresMultiPackTests(MultiPackTests):
    setUp = pgbase.PostgresWarehouseTests.setUp
    tearDown = pgbase.PostgresWarehouseTests.tearDown
