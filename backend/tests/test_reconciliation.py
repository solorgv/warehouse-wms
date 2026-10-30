import json, os, unittest, sqlite3
from datetime import date
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
import test_system as base
import test_postgres as pgbase
from test_disposition import DispositionBehavior
from app.db import one, records, dec, uid
from app.service import AppError


class RecoveryBehavior:
    def inventory(self, location, mode="blocking"):
        return self.act(
            "inventory.plan",
            owner_id="owner_main",
            warehouse_id="wh_main",
            location_ids=[location],
            mode=mode,
            reason="Проверка пересечения с физической работой",
        )["id"]

    def cancel_inventory(self, ident):
        return self.act(
            "inventory.cancel",
            id=ident,
            version=self.doc(ident)["version"],
            reason="Освобождаем адрес после проверки запрета",
        )

    def stop(self, ident, user=None):
        return self.work(
            ident,
            "disposition.reconcile.start",
            user,
            physical_confirmed=True,
            reason="Физическая работа прервана: возвращаем весь товар на исходные адреса",
        )

    def recover_goods(self, ident, user=None):
        for line in self.info(ident)["document"]["body"]["lines"]:
            with self.db.connect() as c:
                stock = one(c, "SELECT * FROM stock WHERE id=?", (line["stock_id"],))
                loc = one(c, "SELECT code FROM locations WHERE id=?", (stock["location_id"],))
            for _ in range(int(dec(line["quantity"]))):
                self.work(
                    ident,
                    "disposition.reconcile.scan",
                    user,
                    hold_id=line["hold_id"],
                    barcode=stock["mark_raw"] or stock["serial"] or line["sku"],
                    source_barcode=loc["code"],
                    quantity="1",
                    lot=stock["lot"],
                    expiry=stock["expiry"],
                )

    def submit_recovery(self, ident, user=None, **extra):
        photo = self.photo(ident, user)
        return self.work(
            ident,
            "disposition.reconcile.submit",
            user,
            physical_complete=True,
            reason="Весь товар физически проверен на исходных адресах карантина",
            photo_ids=[photo],
            **extra,
        )

    def approve_recovery(self, ident, user=None):
        return self.work(
            ident,
            "disposition.reconcile.approve",
            user or self.user("chief"),
            reconciliation_approved=True,
            reason="Независимо проверены исходные товары, упаковка и фактические основания остановки",
        )

    def material_scan(self, ident, material, count=1):
        stock = next(
            x
            for x in self.state()["stock"]
            if x["product_id"] == material and dec(x["quantity"]) > 0
        )
        for _ in range(count):
            self.work(
                ident,
                "disposition.scan",
                material_stock_id=stock["id"],
                barcode="MAT-RET",
                source_barcode="A-01-01",
            )
        return stock["id"]

    def material_return(self, ident, stock, count=1):
        for _ in range(count):
            self.work(
                ident,
                "disposition.reconcile.scan",
                material_stock_id=stock,
                barcode="MAT-RET",
                source_barcode="A-01-01",
            )

    def test_product_type_change_blocks_new_and_already_registered_returns(self):
        order, ret = self.ready("1")
        self.scan(ret)
        self.submit(ret)
        self.act(
            "product.save",
            id=self.ids["bulk"],
            owner_id="owner_main",
            sku="bulk",
            name="Теперь другой тип",
            type="pack",
        )
        self.deny(lambda: self.post(ret), "RETURN_PROFILE_CHANGED")
        self.assertEqual(self.total(), 0)
        with self.db.connect() as c:
            c.execute("UPDATE documents SET status='canceled'WHERE id=?", (ret,))
        self.deny(lambda: self.create_case(order), "RETURN_PROFILE_CHANGED")

    def test_legacy_return_creation_and_post_cannot_bypass_profile_change(self):
        self.receive(quantity="1")
        order = self.order(quantity="1")
        self.ship(order, scans=["bulk"])
        lines = [{"product_id": self.ids["bulk"], "quantity": "1"}]
        from legacy_fixtures import declaration

        old = declaration(self, order, lines)
        self.act(
            "product.save",
            id=self.ids["bulk"],
            owner_id="owner_main",
            sku="bulk",
            name="Сменили тип после старого документа",
            type="pack",
        )
        self.deny(lambda: self.act("return.post", id=old), "LEGACY_RETURN_RECONCILIATION")
        self.assertEqual(self.total(), 0)
        self.deny(
            lambda: self.act(
                "return.create",
                owner_id="owner_main",
                warehouse_id="wh_main",
                order_id=order,
                lines=lines,
            ),
            "RETURN_PROFILE_CHANGED",
        )

    def test_bom_quantity_change_is_rejected_but_equivalent_reordering_is_valid(self):
        original = [
            {"product_id": self.ids["serial"], "quantity": "1"},
            {"product_id": self.ids["weight"], "quantity": "0.5"},
        ]
        self.act(
            "product.save",
            id=self.ids["bulk"],
            owner_id="owner_main",
            sku="bulk",
            name="Физический комплект",
            type="kit",
            bom=original,
        )
        order, ret = self.ready("1")
        self.scan(ret)
        self.submit(ret)
        equivalent = [
            {"product_id": self.ids["weight"], "quantity": "0.50"},
            {"product_id": self.ids["serial"], "quantity": "1.0"},
        ]
        self.act(
            "product.save",
            id=self.ids["bulk"],
            owner_id="owner_main",
            sku="bulk",
            name="Тот же комплект",
            type="kit",
            bom=equivalent,
        )
        self.post(ret)
        self.assertEqual(self.total(), 1)
        self.act(
            "product.save",
            id=self.ids["bulk"],
            owner_id="owner_main",
            sku="bulk",
            name="Изменённый комплект",
            type="kit",
            bom=[{"product_id": self.ids["serial"], "quantity": "2"}],
        )
        self.deny(lambda: self.plan(ret), "RETURN_PROFILE_CHANGED")

    def test_photo_id_shapes_and_document_versions_are_validated_without_mutation(self):
        ret, ident, material = self.repack_ready()
        version = self.info(ident)["document"]["version"]
        line = self.info(ident)["document"]["body"]["lines"][0]
        for values in [[{}], [["bad"]], ["duplicate", "duplicate"]]:
            self.deny(
                lambda: self.work(
                    ident,
                    "disposition.scan",
                    hold_id=line["hold_id"],
                    barcode="bulk",
                    source_barcode="RET-01",
                    before_photo_ids=values,
                )
            )
        for version_value in [{}, [], True, 1.5, "bad"]:
            self.deny(
                lambda: self.act(
                    "disposition.target", id=ident, version=version_value, barcode="A-01-01"
                ),
                "INVALID_VERSION",
            )
        self.assertEqual(self.info(ident)["document"]["version"], version)
        self.assertEqual(self.info(ident)["scans"], [])
        self.assertEqual(self.total(), 1)

    def test_archived_goods_do_not_enter_sale_but_can_be_reconciled_and_disposed(self):
        ret = self.intake("1")
        ident = self.plan(ret)
        self.claim(ident)
        self.scan_all(ident)
        self.destination(ident)
        self.act(
            "product.save",
            id=self.ids["bulk"],
            owner_id="owner_main",
            sku="bulk",
            name="Архивный товар",
            active=False,
        )
        self.deny(lambda: self.finish(ident), "DISPOSITION_PRODUCT_INACTIVE")
        self.stop(ident)
        self.recover_goods(ident)
        self.submit_recovery(ident)
        self.approve_recovery(ident)
        self.deny(lambda: self.plan(ret), "DISPOSITION_PRODUCT_INACTIVE")
        self.assertTrue(self.plan(ret, "dispose"))
        self.assertEqual(self.total(), 1)

    def test_shelf_life_expiry_after_approval_cannot_be_restored_by_repack(self):
        self.receive(key="lot", quantity="1", lot="LIFE", expiry="2027-12-31")
        order = self.order(quantity="1", key="lot")
        self.ship(order, scans=["lot"])
        ret = self.create_case(order, key="lot")
        self.arrival(ret)
        self.change(ret, "return.open")
        self.change(ret, "return.scan", barcode="lot", lot="LIFE", expiry="2027-12-31")
        self.submit(ret)
        self.post(ret)
        ident = self.plan(ret)
        self.claim(ident)
        self.scan_all(ident)
        self.destination(ident)
        with patch("app.disposition.date") as calendar:
            calendar.today.return_value = date(2028, 1, 1)
            self.deny(lambda: self.finish(ident), "DISPOSITION_SHELF_LIFE")
        self.assertEqual(self.holds(ret)[0]["remaining"], "1")
        self.assertEqual(self.total("lot"), 1)

    def test_claim_rejects_blocking_inventory_on_source_and_target(self):
        ret = self.intake("1")
        ident = self.plan(ret)
        self.approve(ident)
        source = self.holds(ret)[0]["location_id"]
        for location in [source, self.loc]:
            inv = self.inventory(location)
            self.deny(lambda: self.work(ident, "disposition.claim"), "INVENTORY_LOCKED")
            self.cancel_inventory(inv)
        self.work(ident, "disposition.claim")
        self.assertEqual(self.info(ident)["document"]["status"], "in_progress")

    def test_active_and_reconciling_work_excludes_control_and_blocking_counts(self):
        ret = self.intake("1")
        ident = self.plan(ret)
        self.claim(ident)
        source = self.holds(ret)[0]["location_id"]
        for location in [source, self.loc]:
            for mode in ["blocking", "control"]:
                self.deny(lambda: self.inventory(location, mode), "DISPOSITION_LOCATION_BUSY")
        self.stop(ident)
        self.deny(lambda: self.inventory(source), "DISPOSITION_LOCATION_BUSY")
        self.recover_goods(ident)
        self.submit_recovery(ident)
        self.deny(lambda: self.inventory(source), "DISPOSITION_LOCATION_BUSY")
        self.approve_recovery(ident)
        self.assertTrue(self.inventory(source))

    def test_count_and_claim_race_cannot_both_lock_same_physical_work(self):
        ret = self.intake("1")
        ident = self.plan(ret)
        self.approve(ident)
        source = self.holds(ret)[0]["location_id"]

        def attempt(fn):
            try:
                return fn()
            except AppError as error:
                return error.code

        with ThreadPoolExecutor(2) as pool:
            results = list(
                pool.map(
                    attempt,
                    [lambda: self.inventory(source), lambda: self.work(ident, "disposition.claim")],
                )
            )
        self.assertEqual(
            sum(
                isinstance(x, dict) or isinstance(x, str) and x.startswith("doc_") for x in results
            ),
            1,
        )
        with self.db.connect() as c:
            locked = bool(
                one(c, "SELECT inventory_id FROM inventory_locks WHERE location_id=?", (source,))
            )
        self.assertNotEqual(locked, self.info(ident)["document"]["status"] == "in_progress")

    def test_scanned_material_is_reserved_from_other_orders_moves_and_counts(self):
        ret, ident, material = self.repack_ready()
        before = self.photo(ident)
        self.scan_all(ident, before_photo_ids=[before])
        sid = self.material_scan(ident, material, 2)
        with self.db.connect() as c:
            self.assertEqual(self.svc.free(c, sid), 1)
        self.deny(
            lambda: self.act("stock.move", id=sid, quantity="2", location_id=self.pack),
            "INSUFFICIENT_STOCK",
        )
        self.deny(lambda: self.inventory(self.loc), "DISPOSITION_LOCATION_BUSY")
        pending = self.act(
            "order.create",
            owner_id="owner_main",
            warehouse_id="wh_main",
            lines=[{"product_id": material, "quantity": "2"}],
        )["id"]
        self.assertEqual(self.reserve(pending)["status"], "waiting")

    def test_voided_material_scan_releases_only_that_unit(self):
        ret, ident, material = self.repack_ready()
        before = self.photo(ident)
        self.scan_all(ident, before_photo_ids=[before])
        sid = self.material_scan(ident, material, 2)
        scan = next(x for x in self.info(ident)["scans"] if x["kind"] == "material")
        self.work(
            ident,
            "disposition.scan.void",
            scan_id=scan["id"],
            reason="Материал физически не был выделен",
        )
        with self.db.connect() as c:
            self.assertEqual(self.svc.free(c, sid), 2)

    def test_changed_material_unit_is_rejected_before_any_physical_reservation(self):
        ret = self.intake("1", "defective")
        material = self.act(
            "product.save",
            owner_id="owner_main",
            sku="MAT-RET",
            name="Материал до физического прихода",
            type="pack",
            unit="шт",
        )["id"]
        ident = self.plan(ret, "repack", materials=[{"product_id": material, "quantity": "2"}])
        self.claim(ident)
        before = self.photo(ident)
        self.scan_all(ident, before_photo_ids=[before])
        # A legitimate catalogue change is possible before any material exists.
        # The later incoming kilograms must not satisfy the old piece consent.
        self.act(
            "product.save",
            id=material,
            owner_id="owner_main",
            sku="MAT-RET",
            name="Новая единица до прихода",
            type="pack",
            unit="кг",
        )
        lines = [{"product_id": material, "quantity": "3", "location_id": self.loc}]
        receipt = self.act(
            "receipt.create", owner_id="owner_main", warehouse_id="wh_main", lines=lines
        )["id"]
        self.act("receipt.post", id=receipt, lines=lines)
        stock = next(
            x
            for x in self.state()["stock"]
            if x["product_id"] == material and dec(x["quantity"]) > 0
        )
        self.deny(
            lambda: self.work(
                ident,
                "disposition.scan",
                material_stock_id=stock["id"],
                barcode="MAT-RET",
                source_barcode="A-01-01",
                quantity="0.5",
            ),
            "DISPOSITION_MATERIAL_PROFILE",
        )
        self.assertFalse(any(x["kind"] == "material" for x in self.info(ident)["scans"]))
        with self.db.connect() as c:
            self.assertEqual(self.svc.free(c, stock["id"]), 3)

    def test_reconciliation_requires_every_original_goods_unit_at_source(self):
        ret = self.intake("2")
        ident = self.plan(ret)
        self.claim(ident)
        self.stop(ident)
        self.deny(lambda: self.submit_recovery(ident), "RECONCILIATION_GOODS_INCOMPLETE")
        self.recover_goods(ident)
        self.submit_recovery(ident)
        self.approve_recovery(ident)
        self.assertEqual(self.total(), 2)
        self.assertEqual(sum(dec(h["remaining"]) for h in self.holds(ret)), 2)
        self.assertEqual(self.info(ident)["document"]["status"], "reconciled")
        self.assertFalse(
            any(
                dec(x["available"]) > 0
                for x in self.state()["stock"]
                if x["product_id"] == self.ids["bulk"]
            )
        )
        self.assertTrue(self.plan(ret))

    def test_old_execution_and_destruction_permit_are_fenced_when_reconciliation_starts(self):
        ident = self.plan(self.intake("1"), "dispose")
        self.claim(ident)
        self.scan_all(ident)
        before = self.photo(ident)
        self.work(
            ident,
            "disposition.authorize",
            self.user("chief"),
            authorize_destruction=True,
            photo_ids=[before],
            reason="Согласие проверено перед уничтожением",
        )
        old = self.info(ident)["document"]["body"]["lease"]
        self.stop(ident)
        self.deny(
            lambda: self.act(
                "disposition.finish",
                id=ident,
                version=self.info(ident)["document"]["version"],
                lease=old,
                physical_complete=True,
                reason="Попытка завершить старое уничтожение",
            ),
            "DISPOSITION_CUSTODY",
        )
        self.recover_goods(ident)
        self.submit_recovery(ident)
        self.approve_recovery(ident)
        self.assertEqual(len(self.info(ident)["authorizations"]), 1)
        snap = json.loads(self.info(ident)["act"]["snapshot"])
        self.assertFalse(snap["original_operation_completed"])
        self.assertEqual(len(snap["prior_authorizations"]), 1)

    def test_same_employee_cannot_confirm_their_own_reconciliation(self):
        ident = self.plan(self.intake("1"))
        self.claim(ident)
        self.stop(ident)
        self.recover_goods(ident)
        self.submit_recovery(ident)
        self.deny(lambda: self.approve_recovery(ident, self.admin), "RECONCILIATION_SEPARATION")
        self.approve_recovery(ident)

    def test_missing_packaging_is_never_automatically_called_consumed(self):
        ret, ident, material = self.repack_ready()
        before = self.photo(ident)
        self.scan_all(ident, before_photo_ids=[before])
        sid = self.material_scan(ident, material, 2)
        self.stop(ident)
        self.recover_goods(ident)
        self.deny(lambda: self.submit_recovery(ident), "RECONCILIATION_MATERIAL_BALANCE")
        self.material_return(ident, sid, 2)
        self.submit_recovery(ident)
        self.approve_recovery(ident)
        with self.db.connect() as c:
            self.assertEqual(
                one(c, "SELECT quantity FROM stock WHERE id=?", (sid,))["quantity"], "3"
            )
            self.assertEqual(self.svc.free(c, sid), 3)
        self.assertEqual(json.loads(self.info(ident)["act"]["snapshot"])["movements"], [])

    def test_partial_material_consumption_is_explicit_independent_atomic_and_idempotent(self):
        ret, ident, material = self.repack_ready()
        before = self.photo(ident)
        self.scan_all(ident, before_photo_ids=[before])
        sid = self.material_scan(ident, material, 2)
        self.stop(ident)
        self.recover_goods(ident)
        self.material_return(ident, sid, 1)
        self.submit_recovery(
            ident,
            consumed_materials=[
                {
                    "stock_id": sid,
                    "quantity": "1",
                    "reason": "Одна коробка фактически израсходована до остановки работ",
                }
            ],
        )
        doc = self.info(ident)["document"]
        cmd = {
            "action": "disposition.reconcile.approve",
            "id": ident,
            "version": doc["version"],
            "command_id": uid(),
            "reconciliation_approved": True,
            "reason": "Независимо сверены возвращённые товары и фактический расход одной коробки",
        }
        chief = self.user("chief")
        first = self.svc.act(chief, cmd)
        self.assertEqual(first, self.svc.act(chief, cmd))
        with self.db.connect() as c:
            self.assertEqual(
                one(c, "SELECT quantity FROM stock WHERE id=?", (sid,))["quantity"], "2"
            )
            self.assertEqual(self.svc.free(c, sid), 2)
        self.assertEqual(self.total(), 1)
        snap = json.loads(self.info(ident)["act"]["snapshot"])
        self.assertEqual(len(snap["movements"]), 1)
        self.assertFalse(snap["money_refunded"])
        self.assertEqual(snap["result"], "reconciled")

    def test_reconciliation_reject_preserves_submission_photos_and_scan_history(self):
        ident = self.plan(self.intake("1"))
        self.claim(ident)
        self.stop(ident)
        self.recover_goods(ident)
        self.submit_recovery(ident)
        photo = self.info(ident)["document"]["body"]["reconciliation"]["submission"]["photos"][0][
            "id"
        ]
        self.work(
            ident,
            "disposition.reconcile.reject",
            self.user("chief"),
            reconciliation_approved=False,
            reason="Недостаточно пояснений о причине возврата на исходный адрес",
        )
        self.assertEqual(self.info(ident)["document"]["status"], "reconciling")
        self.deny(
            lambda: self.act("media.archive", id=photo, reason="Убрать отклонённое доказательство"),
            "DISPOSITION_PHOTO_IMMUTABLE",
        )
        self.submit_recovery(ident)
        self.approve_recovery(ident)
        self.assertEqual(
            len(
                json.loads(self.info(ident)["act"]["snapshot"])["reconciliation"][
                    "previous_submissions"
                ]
            ),
            1,
        )

    def test_recovery_can_stop_after_catalogue_type_change_without_creating_stock(self):
        ret = self.intake("1")
        ident = self.plan(ret)
        self.claim(ident)
        self.scan_all(ident)
        self.destination(ident)
        self.act(
            "product.save",
            id=self.ids["bulk"],
            owner_id="owner_main",
            sku="changed-type",
            name="Сменили тип после начала обработки",
            type="pack",
            barcodes=["new-code"],
        )
        self.deny(lambda: self.finish(ident), "RETURN_PROFILE_CHANGED")
        self.stop(ident)
        self.recover_goods(ident)
        self.submit_recovery(ident)
        self.approve_recovery(ident)
        self.assertEqual(self.total(), 1)
        self.assertEqual(self.holds(ret)[0]["remaining"], "1")

    def test_old_work_photo_cannot_be_used_as_new_reconciliation_evidence(self):
        ret, ident, material = self.repack_ready()
        before = self.photo(ident)
        self.scan_all(ident, before_photo_ids=[before])
        self.stop(ident)
        self.recover_goods(ident)
        self.deny(
            lambda: self.work(
                ident,
                "disposition.reconcile.submit",
                physical_complete=True,
                reason="Попытка использовать прежнее фото до остановки",
                photo_ids=[before],
            ),
            "DISPOSITION_EVIDENCE",
        )

    def test_recovery_scan_void_keeps_evidence_and_requires_repeat_physical_check(self):
        ident = self.plan(self.intake("1"))
        self.claim(ident)
        self.stop(ident)
        self.recover_goods(ident)
        scan = next(x for x in self.info(ident)["scans"] if x["kind"] == "recovery_goods")
        self.work(
            ident,
            "disposition.reconcile.scan.void",
            scan_id=scan["id"],
            reason="Перепроверяем фактический адрес товара",
        )
        self.deny(lambda: self.submit_recovery(ident), "RECONCILIATION_GOODS_INCOMPLETE")
        self.recover_goods(ident)
        self.submit_recovery(ident)
        self.approve_recovery(ident)
        self.assertEqual(len(self.info(ident)["scans"]), 2)

    def test_reconciled_act_and_original_scans_are_immutable(self):
        ident = self.plan(self.intake("1"))
        self.claim(ident)
        self.stop(ident)
        self.recover_goods(ident)
        self.submit_recovery(ident)
        self.approve_recovery(ident)
        for query in [
            "UPDATE disposition_acts SET snapshot='{}'WHERE document_id=?",
            "DELETE FROM disposition_acts WHERE document_id=?",
            "UPDATE disposition_scans SET quantity='9'WHERE document_id=?",
        ]:
            with self.assertRaises(sqlite3.IntegrityError):
                with self.db.connect() as c:
                    c.execute(query, (ident,))


for name in [
    "create_case",
    "detail",
    "change",
    "arrival",
    "ready",
    "scan",
    "submit",
    "post",
    "deny",
    "intake",
    "holds",
    "plan",
    "info",
    "work",
    "approve",
    "claim",
    "scan_all",
    "photo",
    "finish",
    "destination",
    "repack_ready",
]:
    setattr(RecoveryBehavior, name, getattr(DispositionBehavior, name))


class RecoveryTests(RecoveryBehavior, unittest.TestCase):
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
    pick = base.WarehouseTests.pick
    ship = base.WarehouseTests.ship
    total = base.WarehouseTests.total
    doc = base.WarehouseTests.doc


@unittest.skipUnless(
    os.environ.get("WAREHOUSE_TEST_PG_DSN"), "PostgreSQL suite requires explicit test DSN"
)
class PostgresRecoveryTests(RecoveryBehavior, unittest.TestCase):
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
    pick = base.WarehouseTests.pick
    ship = base.WarehouseTests.ship
    total = base.WarehouseTests.total
    doc = base.WarehouseTests.doc
