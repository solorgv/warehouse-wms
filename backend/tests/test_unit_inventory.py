import os, unittest, json
import test_system as base
import test_postgres as pgbase
from test_containers import ContainerBehavior
from app.unit_inventory import page
from app.db import one, records


class UnitInventoryBehavior:
    def prepare(self, mode="contents"):
        order, parcels = self.packed()
        unit = self.register()
        for parcel in parcels:
            self.container(unit, "container.attach", parcel_barcode=parcel["barcode"])
        case = self.act(
            "unit_inventory.plan",
            unit_id=unit,
            owner_id="owner_main",
            barcode="TOTE-TEST",
            mode=mode,
            physical_confirmed=True,
            reason="Физическая проверка тары, коробок и содержимого",
        )["id"]
        return order, parcels, unit, case

    def ui(self, case, user=None):
        return page(self.svc, user or self.user("counter"), case)

    def change_count(self, case, action, user=None, **data):
        actor = user or self.user("counter")
        view = self.ui(case, actor)
        return self.act(
            action,
            actor,
            id=case,
            version=view["document"]["version"],
            lease=view["round"].get("lease", ""),
            **data,
        )

    def claim_count(self, case, user=None):
        return self.change_count(
            case, "unit_inventory.claim", user, barcode="TOTE-TEST", physical_confirmed=True
        )

    def count_all(self, case, parcels, user=None, contents=True):
        self.claim_count(case, user)
        self.change_count(case, "unit_inventory.scan", user, kind="unit", barcode="TOTE-TEST")
        for parcel in parcels:
            self.change_count(
                case,
                "unit_inventory.scan",
                user,
                kind="parcel",
                barcode=parcel["barcode"],
                parent_barcode="TOTE-TEST",
            )
            if contents:
                if parcel["barcode"] not in self.ui(case, user)["opened_barcodes"]:
                    self.change_count(
                        case,
                        "unit_inventory.parcel.open",
                        user,
                        barcode=parcel["barcode"],
                        physical_confirmed=True,
                        tamper_confirmed=True,
                        reason="Физически вскрыта коробка для полного пересчёта",
                    )
                self.change_count(
                    case,
                    "unit_inventory.scan",
                    user,
                    kind="goods",
                    barcode="bulk",
                    parcel_barcode=parcel["barcode"],
                    product_id=self.ids["bulk"],
                    quantity="1",
                )
        self.change_count(
            case, "unit_inventory.submit", user, physical_confirmed=True, empty_checked=True
        )

    def approve(self, case):
        return self.change_count(
            case,
            "unit_inventory.approve",
            self.admin,
            reason="Независимое подтверждение физических сканов",
            physical_confirmed=True,
        )

    def test_contents_count_is_blind_keeps_stock_and_forces_repacking(self):
        order, parcels, unit, case = self.prepare()
        before = self.state()["stock"]
        self.count_all(case, parcels)
        self.assertNotIn("comparison", self.ui(case))
        result = self.approve(case)
        self.assertFalse(result["stock_changed"])
        self.assertTrue(result["repacking_required"])
        self.assertEqual(self.state()["stock"], before)
        self.assertTrue(
            all(
                x["status"] == "counted_open"
                for x in self.state()["parcels"]
                if x["order_id"] == order
            )
        )
        self.deny(lambda: self.handover(parcels), "PLACE_NOT_READY")
        self.assertFalse(self.ui(case)["act"]["snapshot"]["stock_changed"])

    def test_places_only_act_never_claims_contents_checked_or_opens_labels(self):
        order, parcels, unit, case = self.prepare("places")
        self.count_all(case, parcels, contents=False)
        self.approve(case)
        self.assertFalse(self.ui(case)["act"]["snapshot"]["contents_checked"])
        self.assertTrue(
            all(
                x["status"] == "verified" for x in self.state()["parcels"] if x["order_id"] == order
            )
        )

    def test_shortage_remains_locked_until_independent_matching_round(self):
        order, parcels, unit, case = self.prepare()
        self.count_all(case, parcels[:1])
        self.deny(lambda: self.approve(case), "UNIT_INVENTORY_DIFFERENCES")
        self.deny(
            lambda: self.container(
                unit, "container.move", location_id=self.loc, location_barcode="A-01-01"
            ),
            "UNIT_INVENTORY_LOCKED",
        )
        self.deny(
            lambda: self.change_count(
                case,
                "unit_inventory.recount",
                self.admin,
                user_id=self.user("counter")["id"],
                reason="Нельзя пересчитать собственное расхождение",
                physical_confirmed=True,
            ),
            "UNIT_RECOUNT_NOT_INDEPENDENT",
        )
        self.change_count(
            case,
            "unit_inventory.recount",
            self.admin,
            user_id=self.user("chief")["id"],
            reason="Передаём область независимому счётчику",
            physical_confirmed=True,
        )
        self.count_all(case, parcels, self.user("chief"))
        self.approve(case)
        self.assertEqual(self.total(), 2)
        self.assertEqual(len(self.ui(case)["act"]["snapshot"]["rounds"]), 2)

    def test_current_expected_disclosure_disqualifies_counter_before_first_claim(self):
        order, parcels, unit, case = self.prepare()
        chief = self.user("chief")
        self.assertIn("comparison", page(self.svc, chief, case, reveal=True))
        self.deny(lambda: self.claim_count(case, chief), "UNIT_RECOUNT_DISCLOSED")

    def test_counter_cannot_approve_own_count_even_with_added_approval_permission(self):
        order, parcels, unit, case = self.prepare()
        chief = self.user("chief")
        self.count_all(case, parcels, chief)
        self.deny(
            lambda: self.change_count(
                case,
                "unit_inventory.approve",
                chief,
                reason="Нельзя утвердить собственный результат",
                physical_confirmed=True,
            ),
            "SEPARATION_OF_DUTIES",
        )

    def test_goods_cannot_be_scanned_through_sealed_box(self):
        order, parcels, unit, case = self.prepare()
        self.claim_count(case)
        self.change_count(case, "unit_inventory.scan", kind="unit", barcode="TOTE-TEST")
        self.change_count(
            case,
            "unit_inventory.scan",
            kind="parcel",
            barcode=parcels[0]["barcode"],
            parent_barcode="TOTE-TEST",
        )
        self.deny(
            lambda: self.change_count(
                case,
                "unit_inventory.scan",
                kind="goods",
                barcode="bulk",
                parcel_barcode=parcels[0]["barcode"],
                product_id=self.ids["bulk"],
                quantity="1",
            ),
            "UNIT_PARCEL_SEALED",
        )

    def test_locks_fence_bulk_shipping_material_changes_and_legacy_inventory_api(self):
        order, parcels, unit, case = self.prepare()
        self.deny(lambda: self.act("order.ship", id=order), "UNIT_INVENTORY_LOCKED")
        self.deny(
            lambda: self.act("inventory.count", id=case, counts={}), "UNIT_INVENTORY_PROTOCOL"
        )
        self.deny(
            lambda: self.act(
                "container.capacity.save",
                id=unit,
                version=1,
                barcode="TOTE-TEST",
                physical_confirmed=True,
                reason="Нельзя менять параметры во время пересчёта",
                capacity={},
            ),
            "UNIT_INVENTORY_LOCKED",
        )
        self.deny(lambda: self.handover(parcels), "UNIT_INVENTORY_LOCKED")

    def test_cancel_before_opening_releases_locks_without_erasing_scans(self):
        order, parcels, unit, case = self.prepare()
        self.claim_count(case)
        self.change_count(case, "unit_inventory.scan", kind="unit", barcode="TOTE-TEST")
        self.change_count(
            case,
            "unit_inventory.cancel",
            self.admin,
            reason="Область сохранена, пересчёт назначен ошибочно",
            physical_confirmed=True,
        )
        self.assertEqual(self.ui(case)["document"]["status"], "canceled")
        self.assertEqual(len(self.ui(case)["scans"]), 1)
        self.container(unit, "container.move", location_id=self.loc, location_barcode="A-01-01")

    def test_opened_or_submitted_count_cannot_be_canceled_to_restore_shipping(self):
        order, parcels, unit, case = self.prepare()
        self.count_all(case, parcels[:1])
        self.deny(
            lambda: self.change_count(
                case,
                "unit_inventory.cancel",
                self.admin,
                reason="Нельзя снять расхождения обычной отменой",
                physical_confirmed=True,
            )
        )
        self.assertEqual(self.doc(case)["status"], "review")

    def test_immutable_voided_scans_do_not_increase_actual_quantity(self):
        order, parcels, unit, case = self.prepare("places")
        self.claim_count(case)
        self.change_count(case, "unit_inventory.scan", kind="unit", barcode="TOTE-TEST")
        scan = self.change_count(
            case,
            "unit_inventory.scan",
            kind="parcel",
            barcode="MISTAKEN",
            parent_barcode="TOTE-TEST",
        )
        self.change_count(
            case,
            "unit_inventory.scan.void",
            scan_id=scan["scan_id"],
            reason="Фактически проверен ошибочно считанный ярлык",
            physical_confirmed=True,
        )
        for p in parcels:
            self.change_count(
                case,
                "unit_inventory.scan",
                kind="parcel",
                barcode=p["barcode"],
                parent_barcode="TOTE-TEST",
            )
        self.change_count(
            case, "unit_inventory.submit", physical_confirmed=True, empty_checked=True
        )
        self.approve(case)
        self.assertTrue(
            any(x["void_id"] for x in self.ui(case)["act"]["snapshot"]["rounds"][0]["scans"])
        )
        with self.assertRaises(Exception):
            with self.db.connect() as c:
                c.execute("DELETE FROM unit_inventory_scans")

    def test_shift_cannot_end_while_count_custody_remains(self):
        order, parcels, unit, case = self.prepare()
        counter = self.user("counter")
        self.act("work.clock.start", counter, warehouse_id="wh_main")
        self.claim_count(case)
        clock = self.state(counter)["work"]["clock"]
        self.deny(
            lambda: self.act("work.clock.end", counter, version=clock["version"]),
            "WORK_CUSTODY_OPEN",
        )

    def test_counting_persona_hides_other_expected_data_and_restores_after_submission(self):
        from app.containers import page as containers

        order, parcels, unit, case = self.prepare()
        chief = self.user("chief")
        self.claim_count(case, chief)
        state = self.state(chief)
        self.assertNotIn("stock.read", state["permissions"])
        self.assertNotIn("order.read", state["permissions"])
        self.assertFalse(state["stock"])
        self.assertFalse([x for x in state["documents"] if x["kind"] == "order"])
        self.deny(lambda: containers(self.svc, chief, unit))
        self.deny(lambda: page(self.svc, chief, case, reveal=True), "BLIND_UNIT_COUNT")

    def test_reading_global_stock_disqualifies_an_otherwise_eligible_counter(self):
        order, parcels, unit, case = self.prepare()
        chief = self.user("chief")
        self.state(chief)
        self.deny(lambda: self.claim_count(case, chief), "UNIT_RECOUNT_DISCLOSED")

    def test_blind_counter_cannot_read_container_plan_before_claim(self):
        from app.containers import page as containers

        order, parcels, unit, case = self.prepare()
        self.deny(lambda: containers(self.svc, self.user("counter"), unit), "BLIND_UNIT_COUNT")

    def test_catalog_identity_and_measurement_cannot_change_during_count(self):
        order, parcels, unit, case = self.prepare()
        product = next(x for x in self.state()["products"] if x["id"] == self.ids["bulk"])
        self.deny(
            lambda: self.act(
                "catalog.measure",
                id=product["id"],
                version=product["version"],
                weight_g="10",
                length_mm=10,
                width_mm=10,
                height_mm=10,
                reason="Карточка удерживается физическим пересчётом",
                source="manual",
            ),
            "UNIT_INVENTORY_LOCKED",
        )

    def test_all_physically_opened_boxes_require_fresh_repacking_scans(self):
        from app.tsd import page as session_page

        order, parcels, unit, case = self.prepare()
        self.count_all(case, parcels)
        self.approve(case)
        for parcel in parcels:
            self.deny(lambda: self.act("parcel.verify", id=parcel["id"], barcode=parcel["barcode"]))
            self.container(unit, "container.detach", parcel_barcode=parcel["barcode"])
        result = self.act(
            "order.repack",
            id=order,
            version=self.doc(order)["version"],
            parcel_id=parcels[0]["id"],
            barcode=parcels[0]["barcode"],
            reason="Все коробки вскрывались в физическом пересчёте",
        )
        places = session_page(self.svc, self.admin, result["session_id"])["body"]["places"]
        self.assertEqual(len(places), 2)
        self.assertTrue(
            all(
                x["status"] == "open" and not x["scans"] and not x["inherited_closed"]
                for x in places
            )
        )

    def test_unknown_physical_object_is_preserved_as_an_unresolved_difference(self):
        order, parcels, unit, case = self.prepare("places")
        self.claim_count(case)
        self.change_count(case, "unit_inventory.scan", kind="unit", barcode="TOTE-TEST")
        self.change_count(
            case,
            "unit_inventory.scan",
            kind="unknown",
            barcode="UNIDENTIFIED-OBJECT",
            parent_barcode="TOTE-TEST",
            reason="Фактически обнаружен неопознанный предмет",
        )
        for p in parcels:
            self.change_count(
                case,
                "unit_inventory.scan",
                kind="parcel",
                barcode=p["barcode"],
                parent_barcode="TOTE-TEST",
            )
        self.change_count(
            case, "unit_inventory.submit", physical_confirmed=True, empty_checked=True
        )
        self.deny(lambda: self.approve(case), "UNIT_INVENTORY_DIFFERENCES")
        self.assertEqual(self.total(), 2)

    def test_current_round_photos_are_bound_to_act_and_cannot_be_archived_after_approval(self):
        import io, base64
        from PIL import Image

        order, parcels, unit, case = self.prepare("places")
        self.claim_count(case)
        buf = io.BytesIO()
        Image.new("RGB", (20, 20), "yellow").save(buf, "PNG")
        photo = self.act(
            "media.upload",
            self.user("counter"),
            entity_type="unit_inventory_round",
            entity_id=self.ui(case)["round"]["id"],
            category="photo",
            name="physical-count.png",
            data=base64.b64encode(buf.getvalue()).decode(),
        )["id"]
        self.change_count(case, "unit_inventory.scan", kind="unit", barcode="TOTE-TEST")
        for p in parcels:
            self.change_count(
                case,
                "unit_inventory.scan",
                kind="parcel",
                barcode=p["barcode"],
                parent_barcode="TOTE-TEST",
            )
        self.change_count(
            case, "unit_inventory.submit", physical_confirmed=True, empty_checked=True
        )
        self.approve(case)
        self.assertEqual(self.ui(case)["act"]["snapshot"]["rounds"][0]["photos"][0]["id"], photo)
        self.deny(
            lambda: self.act(
                "media.archive",
                self.user("counter"),
                id=photo,
                reason="Акт уже зафиксирован и не редактируется",
            )
        )

    def test_default_review_hides_previous_results_and_openings_from_future_counter(self):
        order, parcels, unit, case = self.prepare()
        self.count_all(case, parcels)
        chief = self.user("chief")
        view = page(self.svc, chief, case)
        self.assertFalse(view["scans"])
        self.assertFalse(view["opened_barcodes"])
        self.assertNotIn("comparison", view)
        self.change_count(
            case,
            "unit_inventory.recount",
            self.admin,
            user_id=chief["id"],
            reason="Новый счётчик ещё не видел фактические результаты",
            physical_confirmed=True,
        )
        self.assertFalse(page(self.svc, chief, case)["opened_barcodes"])
        self.claim_count(case, chief)
        self.assertFalse(page(self.svc, chief, case)["opened_barcodes"])

    def test_reading_other_round_photos_disqualifies_future_counter(self):
        from app.unit_inventory import media_access

        order, parcels, unit, case = self.prepare()
        self.count_all(case, parcels)
        chief = self.user("chief")
        round_id = self.ui(case)["round"]["id"]
        with self.db.connect() as c:
            media_access(self.svc, c, chief, round_id)
        self.deny(
            lambda: self.change_count(
                case,
                "unit_inventory.recount",
                self.admin,
                user_id=chief["id"],
                reason="Просмотр материалов исключает независимость пересчёта",
                physical_confirmed=True,
            ),
            "UNIT_RECOUNT_DISCLOSED",
        )

    def test_mixed_serial_mark_lot_expiry_lpn_and_fractional_contents_are_compared_exactly(self):
        from datetime import date, timedelta

        expiry = (date.today() + timedelta(days=365)).isoformat()
        mark = "010460000000000021COUNT-MARK\x1d91TEST\x1d92SIGN"
        cases = [
            ("serial", "1", {"serial": "COUNT-SERIAL"}),
            ("marked", "1", {"serial": "COUNT-MARK", "mark_raw": mark}),
            ("lot", "1", {"lot": "COUNT-LOT", "expiry": expiry, "lpn": "COUNT-LPN"}),
            ("weight", "0.75", {"lot": "COUNT-WEIGHT"}),
        ]
        unit = self.register()
        boxes = []
        for key, quantity, analytics in cases:
            receipt_analytics = (
                {"serials": [analytics]} if key in ("serial", "marked") else analytics
            )
            order, session = self.start(quantity, key, **receipt_analytics)
            place = self.add(session)
            self.item(
                session,
                barcode=analytics.get("mark_raw") or analytics.get("serial") or key,
                quantity=quantity,
            )
            self.close(session, place)
            self.commit(session)
            parcel = self.parcels(order)[0]
            self.act("parcel.verify", id=parcel["id"], barcode=parcel["barcode"])
            self.container(unit, "container.attach", parcel_barcode=parcel["barcode"])
            boxes.append((parcel, key, quantity, analytics))
        case = self.act(
            "unit_inventory.plan",
            unit_id=unit,
            owner_id="owner_main",
            barcode="TOTE-TEST",
            mode="contents",
            physical_confirmed=True,
            reason="Проверка разных аналитик в одной физической таре",
        )["id"]
        self.claim_count(case)
        self.change_count(case, "unit_inventory.scan", kind="unit", barcode="TOTE-TEST")
        for parcel, key, quantity, analytics in boxes:
            self.change_count(
                case,
                "unit_inventory.scan",
                kind="parcel",
                barcode=parcel["barcode"],
                parent_barcode="TOTE-TEST",
            )
            self.change_count(
                case,
                "unit_inventory.parcel.open",
                barcode=parcel["barcode"],
                physical_confirmed=True,
                tamper_confirmed=True,
                reason="Физический пересчёт разных товарных аналитик",
            )
            values = dict(
                kind="goods",
                barcode=key,
                parcel_barcode=parcel["barcode"],
                product_id=self.ids[key],
                quantity=quantity,
                serial_barcode=analytics.get("mark_raw") or analytics.get("serial") or "",
                **analytics,
            )
            self.change_count(case, "unit_inventory.scan", **values)
            if key in ("serial", "marked"):
                self.deny(
                    lambda: self.change_count(case, "unit_inventory.scan", **values),
                    "DUPLICATE_SCAN",
                )
        self.change_count(
            case, "unit_inventory.submit", physical_confirmed=True, empty_checked=True
        )
        self.approve(case)
        act = self.ui(case)["act"]["snapshot"]
        self.assertTrue(act["contents_checked"])
        self.assertFalse(act["stock_changed"])
        self.assertTrue(
            any(x["analytics"].get("mark_raw") == mark for x in act["rounds"][0]["scans"])
        )
        from app.unit_inventory import render

        form = render(self.svc, self.admin, case)
        self.assertIn("Серийный номер", form)
        self.assertIn("COUNT-LPN", form)
        self.assertIn("Раунд 1", form)
        self.assertIn(act["approved_by"], form)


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
    setattr(UnitInventoryBehavior, name, getattr(ContainerBehavior, name))


class UnitInventoryTests(UnitInventoryBehavior, unittest.TestCase):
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
class PostgresUnitInventoryTests(UnitInventoryBehavior, unittest.TestCase):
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
