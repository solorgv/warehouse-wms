import json, unittest, os
import test_system as base
import test_postgres as pgbase
from test_multi_pack import MultiBehavior
from test_packing_policies import PackingPolicyBehavior
from app.db import one, records, dec, uid
from app.instructions import page, print_form


class InstructionBehavior:
    def profile(self, steps):
        return self.act(
            "instruction.profile.publish",
            owner_id="owner_main",
            code="SOP-TEST",
            name="Обязательные операции упаковки",
            reason="Утверждённая технология обработки заказа",
            body={"stages": ["packing"], "steps": steps},
        )

    def service(self, **kw):
        return {
            "code": "photo_check",
            "name": "Фактическая проверка вложения",
            "kind": "service",
            "scope": "order",
            "required": True,
            "sop": "Физически проверьте вложение и подтвердите результат",
            **kw,
        }

    def reqs(self, order, session, place=None):
        return page(
            self.svc,
            self.user("packer"),
            {
                "document_id": order,
                "session_id": session,
                **({"place_id": place["place_id"]} if place else {}),
            },
        )

    def do(self, order, session, requirement, action="instruction.complete", place=None, **extra):
        row = self.current(session)
        return self.act(
            action,
            self.user("packer"),
            document_id=order,
            session_id=session,
            session_version=row["version"],
            profile_version_id=requirement["profile"]["version_id"],
            code=requirement["step"]["code"],
            scope_key=requirement["scope_key"],
            reason="Фактически выполнено и проверено на рабочем месте",
            physical_confirmed=True,
            **({"place_id": place["place_id"]} if place else {}),
            **extra,
        )

    def advertising(self, **kw):
        self.ad = self.act(
            "product.save",
            owner_id="owner_main",
            sku="AD-LEAFLET",
            name="Рекламная листовка",
            weight_g="5",
            length_mm=40,
            width_mm=40,
            height_mm=1,
            barcodes=["AD-LEAFLET"],
        )["id"]
        line = {"product_id": self.ad, "quantity": "10", "location_id": self.pack}
        rid = self.act(
            "receipt.create", owner_id="owner_main", warehouse_id="wh_main", lines=[line]
        )["id"]
        self.act("receipt.post", id=rid, lines=[line])
        self.ad_stock = next(x for x in self.state()["stock"] if x["product_id"] == self.ad)["id"]
        return self.service(
            code="advertising",
            name="Рекламное вложение",
            kind="advertising",
            product_id=self.ad,
            quantity="1",
            **kw,
        )

    def ad_total(self):
        return sum(
            (dec(x["quantity"]) for x in self.state()["stock"] if x["product_id"] == self.ad),
            dec(0),
        )

    def test_required_service_cannot_be_skipped_by_place_close_or_pack_override(self):
        self.profile([self.service()])
        order, session = self.start("1")
        p = self.add(session)
        self.item(session)
        self.deny(lambda: self.close(session, p), "INSTRUCTION_REQUIRED")
        self.do(order, session, self.reqs(order, session, p)["items"][0], place=p)
        self.close(session, p)
        self.commit(session)

    def test_direct_single_path_enforces_same_required_operation(self):
        self.profile([self.service()])
        self.receive(quantity="1")
        order = self.order(quantity="1")
        self.pick(order)
        self.deny(
            lambda: self.act("order.pack", id=order, verify_all=True, weight_g="500"),
            "INSTRUCTION_REQUIRED",
        )

    def test_service_completion_is_unique_and_immutable(self):
        self.profile([self.service()])
        order, session = self.start("1")
        p = self.add(session)
        self.item(session)
        req = self.reqs(order, session, p)["items"][0]
        result = self.do(order, session, req, place=p)
        self.deny(lambda: self.do(order, session, req, place=p), "INSTRUCTION_ALREADY_COMPLETED")
        with self.assertRaises(Exception):
            with self.db.connect() as c:
                c.execute("DELETE FROM instruction_runs WHERE id=?", (result["id"],))

    def test_preparing_print_does_not_confirm_actual_print_and_wrong_scan_is_rejected(self):
        self.profile(
            [self.service(kind="print", template="Заказ {order_number}\nПерсональное вложение")]
        )
        order, session = self.start("1")
        p = self.add(session)
        self.item(session)
        req = self.reqs(order, session, p)["items"][0]
        job = self.do(order, session, req, "instruction.print.prepare", p)
        self.assertIn(
            self.doc(order)["number"], print_form(self.svc, self.user("packer"), job["id"])
        )
        self.deny(lambda: self.close(session, p), "INSTRUCTION_REQUIRED")
        self.deny(
            lambda: self.do(order, session, req, place=p, job_id=job["id"], barcode="WRONG"),
            "INSTRUCTION_PRINT_SCAN",
        )
        self.do(order, session, req, place=p, job_id=job["id"], barcode=job["barcode"])
        self.close(session, p)
        self.commit(session)

    def test_stale_session_cannot_complete_another_step(self):
        self.profile([self.service(), self.service(code="second_check")])
        order, session = self.start("1")
        p = self.add(session)
        self.item(session)
        reqs = self.reqs(order, session, p)["items"]
        old = self.current(session)["version"]
        self.do(order, session, reqs[0], place=p)
        self.deny(
            lambda: self.act(
                "instruction.complete",
                self.user("packer"),
                document_id=order,
                session_id=session,
                session_version=old,
                place_id=p["place_id"],
                profile_version_id=reqs[1]["profile"]["version_id"],
                code=reqs[1]["step"]["code"],
                scope_key=reqs[1]["scope_key"],
                reason="Физически выполненная следующая операция",
                physical_confirmed=True,
            ),
            "VERSION_CONFLICT",
        )

    def test_advertising_is_issued_once_and_cancel_never_refunds_it(self):
        self.profile([self.advertising()])
        order, session = self.start("1")
        p = self.add(session)
        self.item(session)
        req = self.reqs(order, session, p)["items"][0]
        self.do(
            order,
            session,
            req,
            place=p,
            stock_id=self.ad_stock,
            barcode="AD-LEAFLET",
            location_barcode="PACK-01",
        )
        self.assertEqual(self.ad_total(), 9)
        self.deny(
            lambda: self.change(session, "tsd.cancel", reason="Отменяем работу с товаром"),
            "PACK_PHYSICAL_CANCEL_REQUIRED",
        )
        self.change(
            session,
            "tsd.cancel",
            reason="Товары и вложения физически сохранены",
            physical_goods_secured=True,
        )
        self.assertEqual(self.ad_total(), 9)

    def test_same_issued_enclosure_cannot_be_placed_in_two_live_boxes(self):
        self.profile([self.advertising()])
        order, session = self.start("2")
        a = self.add(session)
        self.item(session)
        req = self.reqs(order, session, a)["items"][0]
        run = self.do(
            order,
            session,
            req,
            place=a,
            stock_id=self.ad_stock,
            barcode="AD-LEAFLET",
            location_barcode="PACK-01",
        )
        b = self.add(session)
        self.item(session)
        self.deny(
            lambda: self.do(
                order, session, req, "instruction.place", b, run_id=run["id"], barcode="AD-LEAFLET"
            ),
            "INSTRUCTION_ENCLOSURE_IN_USE",
        )
        self.assertEqual(self.ad_total(), 9)

    def test_order_enclosure_in_one_box_does_not_require_duplicate_in_other_box(self):
        self.profile([self.advertising()])
        order, session = self.start("2")
        a = self.add(session)
        self.item(session)
        req = self.reqs(order, session, a)["items"][0]
        self.do(
            order,
            session,
            req,
            place=a,
            stock_id=self.ad_stock,
            barcode="AD-LEAFLET",
            location_barcode="PACK-01",
        )
        self.close(session, a)
        b = self.add(session)
        self.item(session)
        self.close(session, b)
        self.commit(session)
        self.assertEqual(self.ad_total(), 9)

    def test_place_scoped_instruction_is_required_for_each_actual_box(self):
        self.profile([self.service(scope="place")])
        order, session = self.start("2")
        a = self.add(session)
        self.item(session)
        self.do(order, session, self.reqs(order, session, a)["items"][0], place=a)
        self.close(session, a)
        b = self.add(session)
        self.item(session)
        self.deny(lambda: self.close(session, b), "INSTRUCTION_REQUIRED")
        self.do(order, session, self.reqs(order, session, b)["items"][0], place=b)
        self.close(session, b)
        self.commit(session)

    def test_reopen_reuses_actual_issued_enclosure_after_rescan_without_stock_credit(self):
        self.profile([self.advertising(scope="place")])
        order, session = self.start("1")
        a = self.add(session)
        self.item(session)
        req = self.reqs(order, session, a)["items"][0]
        run = self.do(
            order,
            session,
            req,
            place=a,
            stock_id=self.ad_stock,
            barcode="AD-LEAFLET",
            location_barcode="PACK-01",
        )
        self.close(session, a)
        self.change(
            session,
            "tsd.pack.place.reopen",
            place_id=a["place_id"],
            reason="Физически вскрываем коробку для исправления",
        )
        self.change(session, "tsd.pack.place.select", barcode=a["place_barcode"])
        self.item(session)
        req = self.reqs(order, session, a)["items"][0]
        self.deny(lambda: self.close(session, a), "INSTRUCTION_REQUIRED")
        self.do(order, session, req, "instruction.place", a, run_id=run["id"], barcode="AD-LEAFLET")
        self.close(session, a)
        self.commit(session)
        self.assertEqual(self.ad_total(), 9)

    def test_physical_unplace_releases_one_box_allocation_without_crediting_stock(self):
        self.profile([self.advertising()])
        order, session = self.start("2")
        a = self.add(session)
        self.item(session)
        req = self.reqs(order, session, a)["items"][0]
        run = self.do(
            order,
            session,
            req,
            place=a,
            stock_id=self.ad_stock,
            barcode="AD-LEAFLET",
            location_barcode="PACK-01",
        )
        self.do(
            order, session, req, "instruction.unplace", a, run_id=run["id"], barcode="AD-LEAFLET"
        )
        self.assertEqual(self.ad_total(), 9)
        self.deny(
            lambda: self.do(
                order,
                session,
                req,
                "instruction.unplace",
                a,
                run_id=run["id"],
                barcode="AD-LEAFLET",
            )
        )
        b = self.add(session)
        self.item(session)
        self.do(order, session, req, "instruction.place", b, run_id=run["id"], barcode="AD-LEAFLET")
        self.assertEqual(self.ad_total(), 9)

    def test_advertising_weight_is_included_in_package_tolerance(self):
        self.profile([self.advertising()])
        order, session = self.prepare("1")
        a = self.add(session)
        self.item(session)
        req = self.reqs(order, session, a)["items"][0]
        self.do(
            order,
            session,
            req,
            place=a,
            stock_id=self.ad_stock,
            barcode="AD-LEAFLET",
            location_barcode="PACK-01",
        )
        self.deny(lambda: self.close_checked(session, a, "110"), "PACK_WEIGHT_CONFLICT")
        self.close_checked(session, a, "115")
        self.commit(session)

    def test_unrelated_department_cannot_complete_or_read_personal_print(self):
        self.profile([self.service(kind="print", template="Приветствие для {order_number}")])
        order, session = self.start("1")
        a = self.add(session)
        self.item(session)
        req = self.reqs(order, session, a)["items"][0]
        job = self.do(order, session, req, "instruction.print.prepare", a)
        self.deny(lambda: print_form(self.svc, self.user("picker"), job["id"]))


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
    setattr(InstructionBehavior, name, getattr(MultiBehavior, name))
for name in ("prepare", "close_checked"):
    setattr(InstructionBehavior, name, getattr(PackingPolicyBehavior, name))


class InstructionTests(InstructionBehavior, unittest.TestCase):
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
class PostgresInstructionTests(InstructionBehavior, unittest.TestCase):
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
