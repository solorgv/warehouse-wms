import json, os, unittest
import test_system as base
import test_postgres as pgbase
from test_multi_pack import MultiBehavior
from app.db import one, records, dec, uid
from app.tsd import page as session_page
from app.quality_control import browse as qc_page
from app.operating_profiles import browse as profile_page


class PackingPolicyBehavior:
    def prepare(self, quantity="2", norms=None, quality=False):
        product = next(x for x in self.state()["products"] if x["id"] == self.ids["bulk"])
        self.act(
            "product.save",
            id=product["id"],
            owner_id="owner_main",
            sku="bulk",
            name="Товар с фактическими габаритами",
            weight_g="100",
            length_mm=50,
            width_mm=50,
            height_mm=50,
        )
        self.box = self.act(
            "product.save",
            owner_id="owner_main",
            sku="BOX-M",
            name="Короб по профилю",
            type="pack",
            weight_g="10",
            length_mm=100,
            width_mm=100,
            height_mm=100,
            barcodes=["BOX-M"],
        )["id"]
        line = {"product_id": self.box, "quantity": "10", "location_id": self.loc}
        receipt = self.act(
            "receipt.create", owner_id="owner_main", warehouse_id="wh_main", lines=[line]
        )["id"]
        self.act("receipt.post", id=receipt, lines=[line])
        self.box_stock = next(
            x
            for x in self.state()["stock"]
            if x["product_id"] == self.box and dec(x["quantity"]) > 0
        )["id"]
        self.policy_body = {
            "materials": [
                {
                    "product_id": self.box,
                    "inner_length_mm": 100,
                    "inner_width_mm": 100,
                    "inner_height_mm": 100,
                    "tare_g": "10",
                    "max_weight_g": "1000",
                }
            ],
            "tolerance": {"absolute_g": "2", "percent": "0"},
            "norms": norms or [],
        }
        self.profile = self.act(
            "packing.profile.publish",
            owner_id="owner_main",
            code="PACK-TEST",
            name="Проверяемые правила упаковки",
            reason="Утверждённая упаковка и фактическая масса",
            body=self.policy_body,
        )
        if quality:
            self.act(
                "quality.profile.publish",
                owner_id="owner_main",
                code="QC-PACK",
                name="Контроль перед упаковкой",
                reason="Контроль фактического товара до закрытия места",
                body={
                    "stages": ["packing"],
                    "sampling": {"mode": "all"},
                    "checklist": [
                        {
                            "code": "identity",
                            "label": "Товар соответствует заказу",
                            "type": "boolean",
                            "expected": True,
                        }
                    ],
                },
            )
        return self.start(quantity)

    def close_checked(self, session, place, weight="110", **extra):
        return self.change(
            session,
            "tsd.pack.place.close",
            place_id=place["place_id"],
            weight_g=weight,
            material="Короб",
            material_stock_id=self.box_stock,
            material_barcode="BOX-M",
            material_location_barcode="A-01-01",
            physical_fit_confirmed=True,
            **extra,
        )

    def material_total(self, pid=None):
        return sum(
            (
                dec(x["quantity"])
                for x in self.state()["stock"]
                if x["product_id"] == (pid or self.box)
            ),
            dec(0),
        )

    def inspect(self, order):
        quality = self.user("quality")
        ident = self.act(
            "quality.inspection.open",
            quality,
            document_id=order,
            stage="packing",
            product_id=self.ids["bulk"],
        )["id"]

        def change(action, **data):
            case = qc_page(self.svc, quality, ident)["case"]
            return self.act(
                action, quality, id=ident, version=case["version"], lease=case["lease"], **data
            )

        case = qc_page(self.svc, quality, ident)["case"]
        for source in case["snapshot"]["sources"]:
            for _ in range(int(dec(source["quantity"]))):
                change("quality.sample.scan", source_id=source["id"], barcode="bulk", quantity="1")
        change("quality.inspection.answer", code="identity", value=True)
        change(
            "quality.inspection.complete",
            verdict="pass",
            reason="Фактический состав соответствует заказу",
        )
        return ident

    def test_close_consumes_material_once_before_whole_order_commit(self):
        order, session = self.prepare()
        place = self.add(session)
        self.item(session)
        self.close_checked(session, place)
        self.assertEqual(self.material_total(), 9)
        self.assertEqual(self.doc(order)["status"], "picked")
        self.assertEqual(self.total(), 2)
        with self.db.connect() as c:
            self.assertEqual(len(records(c, "SELECT id FROM packing_consumptions")), 1)

    def test_wrong_weight_or_material_barcode_does_not_consume_stock(self):
        _, session = self.prepare()
        place = self.add(session)
        self.item(session)
        self.deny(lambda: self.close_checked(session, place, "999"), "PACK_WEIGHT_CONFLICT")
        self.assertEqual(self.material_total(), 10)
        values = {
            "place_id": place["place_id"],
            "weight_g": "110",
            "material": "Короб",
            "material_stock_id": self.box_stock,
            "material_barcode": "WRONG",
            "material_location_barcode": "A-01-01",
            "physical_fit_confirmed": True,
        }
        self.deny(
            lambda: self.change(session, "tsd.pack.place.close", **values), "PACK_MATERIAL_BARCODE"
        )
        self.assertEqual(self.material_total(), 10)

    def test_missing_physical_fit_confirmation_blocks_closing(self):
        _, session = self.prepare()
        place = self.add(session)
        self.item(session)
        self.deny(
            lambda: self.change(
                session,
                "tsd.pack.place.close",
                place_id=place["place_id"],
                weight_g="110",
                material="Короб",
                material_stock_id=self.box_stock,
                material_barcode="BOX-M",
                material_location_barcode="A-01-01",
            ),
            "PACK_PHYSICAL_FIT_REQUIRED",
        )

    def test_material_reservation_for_another_order_is_respected(self):
        _, session = self.prepare()
        other = self.act(
            "order.create",
            owner_id="owner_main",
            warehouse_id="wh_main",
            lines=[{"product_id": self.box, "quantity": "10"}],
        )["id"]
        self.reserve(other)
        place = self.add(session)
        self.item(session)
        self.deny(lambda: self.close_checked(session, place), "PACK_MATERIAL_SHORTAGE")
        self.assertEqual(self.material_total(), 10)

    def test_reopen_spends_new_packaging_and_never_refunds_old_material(self):
        _, session = self.prepare("1")
        place = self.add(session)
        self.item(session)
        self.close_checked(session, place)
        self.change(
            session,
            "tsd.pack.place.reopen",
            place_id=place["place_id"],
            reason="Фактически вскрыли место для повторного контроля",
        )
        self.assertEqual(self.material_total(), 9)
        self.change(session, "tsd.pack.place.select", barcode=place["place_barcode"])
        self.item(session)
        self.close_checked(session, place)
        self.assertEqual(self.material_total(), 8)
        self.commit(session)

    def test_session_cancel_keeps_spent_material_and_requires_goods_secured(self):
        order, session = self.prepare("1")
        place = self.add(session)
        self.item(session)
        self.close_checked(session, place)
        self.deny(
            lambda: self.change(session, "tsd.cancel", reason="Фактически прекращаем упаковку"),
            "PACK_PHYSICAL_CANCEL_REQUIRED",
        )
        self.change(
            session,
            "tsd.cancel",
            reason="Товар физически сохранён на месте упаковки",
            physical_goods_secured=True,
        )
        self.assertEqual(self.material_total(), 9)
        self.assertEqual(self.total(), 1)
        self.assertEqual(self.doc(order)["status"], "picked")

    def test_published_new_version_does_not_change_frozen_session_rules(self):
        _, session = self.prepare("1")
        head = profile_page(self.svc, self.admin, "packing")["items"][0]
        changed = {
            **self.policy_body,
            "materials": [{**self.policy_body["materials"][0], "tare_g": "100"}],
        }
        self.act(
            "packing.profile.publish",
            id=head["id"],
            version=head["version"],
            owner_id="owner_main",
            code=head["code"],
            name=head["name"],
            reason="Следующая версия для будущих заказов",
            body=changed,
        )
        place = self.add(session)
        self.item(session)
        self.close_checked(session, place, "110")
        self.commit(session)

    def test_single_pack_cannot_use_aggregate_box_count_to_evade_exact_profile(self):
        order, session = self.prepare()
        self.change(session, "tsd.cancel", reason="Проверка прямого пути упаковки")
        self.deny(
            lambda: self.act(
                "order.pack",
                self.user("packer"),
                id=order,
                scans=["bulk", "bulk"],
                boxes=2,
                weight_g="210",
            ),
            "PACK_EXACT_PLACES_REQUIRED",
        )
        self.assertEqual(self.material_total(), 10)

    def test_single_pack_obeys_same_material_and_weight_rules(self):
        order, session = self.prepare("1")
        self.change(session, "tsd.cancel", reason="Проверка прямого пути упаковки")
        result = self.act(
            "order.pack",
            self.user("packer"),
            id=order,
            scans=["bulk"],
            weight_g="110",
            material_stock_id=self.box_stock,
            material_barcode="BOX-M",
            material_location_barcode="A-01-01",
            physical_fit_confirmed=True,
        )
        self.assertEqual(self.material_total(), 9)
        parcel = next(x for x in self.state()["parcels"] if x["id"] == result["id"])
        self.assertTrue(parcel["body"]["material_consumption"]["id"])

    def test_qc_approval_is_consumed_per_actual_closed_place_not_twice_at_commit(self):
        order, session = self.prepare(quality=True)
        a = self.add(session)
        self.item(session)
        self.deny(lambda: self.close_checked(session, a), "QC_PROTOCOL_REQUIRED")
        self.assertEqual(self.material_total(), 10)
        self.inspect(order)
        self.close_checked(session, a)
        b = self.add(session)
        self.item(session)
        self.close_checked(session, b)
        self.commit(session)
        with self.db.connect() as c:
            self.assertEqual(
                sum(
                    dec(x["quantity"])
                    for x in records(
                        c, "SELECT quantity FROM quality_uses WHERE document_id=?", (order,)
                    )
                ),
                2,
            )

    def test_repack_keeps_unopened_place_proofs_and_rechecks_only_opened_goods(self):
        order, session = self.prepare(quality=True)
        self.inspect(order)
        a = self.add(session)
        self.item(session)
        self.close_checked(session, a)
        b = self.add(session)
        self.item(session)
        self.close_checked(session, b)
        self.commit(session)
        parcels = self.parcels(order)
        target = parcels[0]
        result = self.act(
            "order.repack",
            id=order,
            version=self.doc(order)["version"],
            parcel_id=target["id"],
            barcode=target["barcode"],
            reason="Физически вскрываем одно место, другое остаётся закрытым",
        )
        new = result["session_id"]
        row = session_page(self.svc, self.admin, new)
        self.act(
            "tsd.handover",
            id=new,
            version=row["version"],
            user_id=self.user("packer")["id"],
            reason="Фактически передали открытую часть упаковщику",
            physical_confirmed=True,
        )
        body = self.current(new)["body"]
        opened = next(x for x in body["places"] if x["status"] == "open")
        self.change(new, "tsd.pack.place.select", barcode=opened["barcode"])
        self.item(new)
        self.deny(lambda: self.close_checked(new, {"place_id": opened["id"]}), "QC_TARGET_CHANGED")
        ident = self.inspect(order)
        self.assertEqual(
            qc_page(self.svc, self.user("quality"), ident)["case"]["snapshot"]["quantity"], "1"
        )
        self.close_checked(new, {"place_id": opened["id"]})
        self.commit(new)
        self.assertEqual(self.material_total(), 7)
        self.assertEqual(len(self.parcels(order)), 2)

    def test_material_consumption_document_is_immutable(self):
        _, session = self.prepare("1")
        place = self.add(session)
        self.item(session)
        self.close_checked(session, place)
        with self.assertRaises(Exception):
            with self.db.connect() as c:
                c.execute("DELETE FROM packing_consumptions")


for name in ("current", "change", "start", "add", "item", "commit", "parcels", "deny", "pick"):
    setattr(PackingPolicyBehavior, name, getattr(MultiBehavior, name))


class PackingPolicyTests(PackingPolicyBehavior, unittest.TestCase):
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
class PostgresPackingPolicyTests(PackingPolicyBehavior, unittest.TestCase):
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
