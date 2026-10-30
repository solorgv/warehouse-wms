import json, os, unittest, sqlite3, io, base64
from PIL import Image
import test_system as base
import test_postgres as pgbase
from app.db import one, records, dec, uid
from app.service import AppError
from app.disposition import browse
from test_returns_v2 import ReturnBehavior


class DispositionBehavior:
    create_case = ReturnBehavior.create_case
    detail = ReturnBehavior.detail
    change = ReturnBehavior.change
    arrival = ReturnBehavior.arrival
    ready = ReturnBehavior.ready
    scan = ReturnBehavior.scan
    submit = ReturnBehavior.submit
    post = ReturnBehavior.post
    deny = ReturnBehavior.deny

    def intake(self, quantity="2", quality="useful"):
        _, ret = self.ready(quantity)
        for _ in range(int(quantity)):
            self.scan(ret)
        self.submit(ret)
        self.change(
            ret,
            "return.post",
            quality_decisions={x["id"]: quality for x in self.detail(ret)["scans"]},
        )
        return ret

    def holds(self, ret):
        return [x for x in browse(self.svc, self.admin)["holds"] if x["return_id"] == ret]

    def plan(self, ret, operation="release", **other):
        return self.act(
            "disposition.request",
            return_id=ret,
            operation=operation,
            reason="Проверенное распоряжение по возврату",
            location_id=self.loc,
            lines=[{"hold_id": h["id"], "quantity": h["remaining"]} for h in self.holds(ret)],
            **other,
        )["id"]

    def info(self, ident):
        return browse(self.svc, self.admin, ident)

    def work(self, ident, action, user=None, **d):
        doc = self.info(ident)["document"]
        return self.act(
            action, user, id=ident, version=doc["version"], lease=doc["body"].get("lease"), **d
        )

    def approve(self, ident):
        return self.work(
            ident,
            "disposition.decide",
            self.user("owner"),
            approve=True,
            reason="Клиент согласовал весь состав и действие",
        )

    def claim(self, ident, user=None):
        self.approve(ident)
        return self.work(ident, "disposition.claim", user)

    def scan_all(self, ident, user=None, **extra):
        for line in self.info(ident)["document"]["body"]["lines"]:
            with self.db.connect() as c:
                stock = one(c, "SELECT * FROM stock WHERE id=?", (line["stock_id"],))
                loc = one(c, "SELECT code FROM locations WHERE id=?", (stock["location_id"],))
            for _ in range(int(dec(line["quantity"]))):
                self.work(
                    ident,
                    "disposition.scan",
                    user,
                    hold_id=line["hold_id"],
                    barcode=stock["mark_raw"] or stock["serial"] or line["sku"],
                    quantity="1",
                    source_barcode=loc["code"],
                    lot=stock["lot"],
                    expiry=stock["expiry"],
                    **extra,
                )

    def photo(self, ident, user=None):
        stream = io.BytesIO()
        picture = Image.new("RGB", (5, 5), "white")
        picture.putpixel((0, 0), tuple(os.urandom(3)))
        picture.save(stream, "PNG")
        return self.act(
            "media.upload",
            user,
            entity_type="document",
            entity_id=ident,
            name="Учебный материал операции.png",
            data=base64.b64encode(stream.getvalue()).decode(),
        )["id"]

    def finish(self, ident, user=None, **d):
        return self.work(
            ident,
            "disposition.finish",
            user,
            physical_complete=True,
            reason="Физическая операция полностью выполнена и проверена",
            **d,
        )

    def destination(self, ident, user=None):
        return self.work(ident, "disposition.target", user, barcode="A-01-01")

    def test_intake_holds_are_exact_and_generic_quality_cannot_release_them(self):
        ret = self.intake()
        self.assertEqual(sum(dec(h["remaining"]) for h in self.holds(ret)), 2)
        stock = self.holds(ret)[0]["stock_id"]
        with self.db.connect() as c:
            self.assertEqual(self.svc.free(c, stock), 0)
        self.deny(
            lambda: self.act(
                "stock.quality",
                id=stock,
                quantity="1",
                quality="useful",
                state="stock",
                reason="Попытка обойти распоряжение",
            ),
            "INSUFFICIENT_STOCK",
        )
        self.deny(lambda: self.act("stock.move", id=stock, quantity="1", location_id=self.loc))
        self.assertEqual(self.total(), 2)

    def test_internal_administrator_cannot_forge_client_consent(self):
        ident = self.plan(self.intake())
        self.deny(
            lambda: self.work(
                ident, "disposition.decide", approve=True, reason="Администратор вместо клиента"
            ),
            "DISPOSITION_CLIENT_REQUIRED",
        )
        self.deny(lambda: self.work(ident, "disposition.claim"))
        self.approve(ident)
        self.assertEqual(self.info(ident)["document"]["status"], "approved")

    def test_allocation_rejection_and_cancel_preserve_quarantine(self):
        ret = self.intake()
        ident = self.plan(ret)
        self.deny(lambda: self.plan(ret), "DISPOSITION_ALLOCATED")
        self.work(
            ident,
            "disposition.decide",
            self.user("owner"),
            approve=False,
            reason="Клиент отклонил предложение",
        )
        other = self.plan(ret)
        self.approve(other)
        self.work(other, "disposition.cancel", reason="Новое распоряжение будет оформлено отдельно")
        self.assertEqual(sum(dec(h["remaining"]) for h in self.holds(ret)), 2)
        self.assertNotEqual(self.plan(ret), other)

    def test_release_requires_physical_composition_and_target_and_is_idempotent(self):
        ret = self.intake()
        ident = self.plan(ret)
        self.claim(ident)
        self.deny(lambda: self.finish(ident), "DISPOSITION_INCOMPLETE")
        self.scan_all(ident)
        self.deny(lambda: self.finish(ident), "DISPOSITION_TARGET")
        self.destination(ident)
        doc = self.info(ident)["document"]
        command = {
            "action": "disposition.finish",
            "command_id": uid(),
            "id": ident,
            "version": doc["version"],
            "lease": doc["body"]["lease"],
            "physical_complete": True,
            "reason": "Годность и физическое размещение подтверждены",
        }
        first = self.svc.act(self.admin, command)
        self.assertEqual(first, self.svc.act(self.admin, command))
        self.assertFalse(first["money_refunded"])
        self.assertEqual(self.total(), 2)
        self.assertEqual(self.holds(ret), [])
        available = sum(
            dec(x["available"])
            for x in self.state()["stock"]
            if x["product_id"] == self.ids["bulk"]
        )
        self.assertEqual(available, 2)

    def test_wrong_physical_address_wrong_barcode_and_excess_are_rejected(self):
        ident = self.plan(self.intake("1"))
        self.claim(ident)
        line = self.info(ident)["document"]["body"]["lines"][0]
        self.deny(
            lambda: self.work(
                ident,
                "disposition.scan",
                hold_id=line["hold_id"],
                barcode="bulk",
                source_barcode="A-01-01",
            ),
            "WRONG_LOCATION",
        )
        self.deny(
            lambda: self.work(
                ident,
                "disposition.scan",
                hold_id=line["hold_id"],
                barcode="wrong",
                source_barcode="RET-01",
            ),
            "WRONG_BARCODE",
        )
        self.scan_all(ident)
        self.deny(lambda: self.scan_all(ident), "DISPOSITION_EXCESS")

    def test_void_scan_keeps_raw_evidence_and_requires_rescan(self):
        ident = self.plan(self.intake("1"))
        self.claim(ident)
        self.scan_all(ident)
        scan = self.info(ident)["scans"][0]
        self.work(
            ident,
            "disposition.scan.void",
            scan_id=scan["id"],
            reason="Ошибочно повторили фактический скан",
        )
        self.assertEqual(self.info(ident)["scans"][0]["voided"], 1)
        self.deny(lambda: self.finish(ident), "DISPOSITION_INCOMPLETE")
        self.scan_all(ident)
        self.destination(ident)
        self.finish(ident)

    def test_revoked_execution_and_handover_fence_old_executor(self):
        ident = self.plan(self.intake())
        self.claim(ident)
        self.scan_all(ident)
        self.work(
            ident,
            "disposition.handover",
            user_id=self.user("quality")["id"],
            reason="Физическая передача другой смене",
            physical_confirmed=True,
        )
        self.deny(lambda: self.destination(ident), "DISPOSITION_CUSTODY")
        self.destination(ident, self.user("quality"))
        self.finish(ident, self.user("quality"))
        self.assertEqual(self.info(ident)["document"]["status"], "completed")

    def test_live_permission_revocation_prevents_execution(self):
        ident = self.plan(self.intake())
        user = self.user("quality")
        self.claim(ident, user)
        with self.db.connect() as c:
            c.execute("UPDATE users SET active=0 WHERE id=?", (user["id"],))
        self.deny(lambda: self.scan_all(ident, user))
        self.assertEqual(len(self.info(ident)["scans"]), 0)

    def test_client_scope_checked_for_read_and_decision(self):
        ident = self.plan(self.intake())
        user = self.user("owner")
        with self.db.connect() as c:
            c.execute("UPDATE users SET owners=? WHERE id=?", ('["foreign"]', user["id"]))
        self.deny(
            lambda: self.work(
                ident,
                "disposition.decide",
                user,
                approve=True,
                reason="Чужой клиент пытается согласовать",
            )
        )
        self.deny(lambda: browse(self.svc, user, ident))
        self.assertEqual(browse(self.svc, user)["items"], [])

    def test_defective_goods_cannot_be_released_without_repack_quality_recheck(self):
        ret = self.intake(quality="defective")
        self.deny(lambda: self.plan(ret), "DISPOSITION_QUALITY")

    def repack_ready(self):
        ret = self.intake("1", "defective")
        material = self.act(
            "product.save",
            owner_id="owner_main",
            sku="MAT-RET",
            name="Коробка возврата",
            type="pack",
            tracking="bulk",
            unit="шт",
        )["id"]
        line = {"product_id": material, "quantity": "3", "location_id": self.loc}
        receipt = self.act(
            "receipt.create", owner_id="owner_main", warehouse_id="wh_main", lines=[line]
        )["id"]
        self.act("receipt.post", id=receipt, lines=[line])
        ident = self.plan(ret, "repack", materials=[{"product_id": material, "quantity": "2"}])
        self.claim(ident)
        return ret, ident, material

    def test_repack_consumes_only_approved_scanned_materials_and_restores_goods(self):
        ret, ident, material = self.repack_ready()
        before = self.photo(ident)
        self.scan_all(ident, before_photo_ids=[before])
        self.destination(ident)
        after = self.photo(ident)
        self.deny(
            lambda: self.finish(ident, after_photo_ids=[after], quality_rechecked=True),
            "DISPOSITION_MATERIALS",
        )
        stock = next(
            x
            for x in self.state()["stock"]
            if x["product_id"] == material and dec(x["quantity"]) > 0
        )
        for _ in range(2):
            self.work(
                ident,
                "disposition.scan",
                material_stock_id=stock["id"],
                barcode="MAT-RET",
                source_barcode="A-01-01",
            )
        self.deny(
            lambda: self.finish(ident, after_photo_ids=[before], quality_rechecked=True),
            "DISPOSITION_EVIDENCE",
        )
        self.finish(ident, after_photo_ids=[after], quality_rechecked=True)
        self.assertEqual(self.total(), 1)
        self.assertEqual(
            sum(dec(x["quantity"]) for x in self.state()["stock"] if x["product_id"] == material), 1
        )
        act = json.loads(self.info(ident)["act"]["snapshot"])
        self.assertEqual(len(act["photos"]), 2)
        self.assertEqual(act["plan"]["operation"], "repack")
        self.assertEqual(len(act["movements"]), 4)
        self.assertFalse(act["money_refunded"])

    def test_repack_before_photo_is_required_before_work_and_cannot_be_archived(self):
        ret, ident, material = self.repack_ready()
        self.deny(lambda: self.scan_all(ident))
        before = self.photo(ident)
        self.scan_all(ident, before_photo_ids=[before])
        self.deny(
            lambda: self.act("media.archive", id=before, reason="Убрать доказательство"),
            "DISPOSITION_PHOTO_IMMUTABLE",
        )

    def test_capacity_failure_rolls_back_holds_stock_and_material_consumption(self):
        ret, ident, material = self.repack_ready()
        before = self.photo(ident)
        self.scan_all(ident, before_photo_ids=[before])
        self.destination(ident)
        stock = next(
            x
            for x in self.state()["stock"]
            if x["product_id"] == material and dec(x["quantity"]) > 0
        )
        for _ in range(2):
            self.work(
                ident,
                "disposition.scan",
                material_stock_id=stock["id"],
                barcode="MAT-RET",
                source_barcode="A-01-01",
            )
        after = self.photo(ident)
        with self.db.connect() as c:
            c.execute("UPDATE locations SET blocked=1 WHERE id=?", (self.loc,))
        self.deny(lambda: self.finish(ident, after_photo_ids=[after], quality_rechecked=True))
        self.assertEqual(self.holds(ret)[0]["remaining"], "1")
        self.assertEqual(self.info(ident)["document"]["status"], "in_progress")
        self.assertEqual(
            sum(dec(x["quantity"]) for x in self.state()["stock"] if x["product_id"] == material), 3
        )

    def test_disposal_requires_independent_pre_authorization_and_after_evidence(self):
        ret = self.intake("1")
        ident = self.plan(ret, "dispose")
        self.claim(ident)
        self.scan_all(ident)
        before = self.photo(ident)
        self.deny(
            lambda: self.finish(
                ident,
                physical_destroyed=True,
                certificate_reference="ACT-1",
                after_photo_ids=[before],
            ),
            "DISPOSITION_AUTHORIZATION",
        )
        self.deny(
            lambda: self.work(
                ident,
                "disposition.authorize",
                authorize_destruction=True,
                reason="Уничтожение согласовано и проверено",
                photo_ids=[before],
            ),
            "DISPOSITION_SEPARATION",
        )
        self.work(
            ident,
            "disposition.authorize",
            self.user("chief"),
            authorize_destruction=True,
            reason="Проверены клиент, состав и основания уничтожения",
            photo_ids=[before],
        )
        self.deny(lambda: self.scan_all(ident), "DISPOSITION_PERMITTED")
        self.deny(
            lambda: self.finish(
                ident,
                physical_destroyed=True,
                certificate_reference="ACT-1",
                after_photo_ids=[before],
            ),
            "DISPOSITION_EVIDENCE",
        )
        after = self.photo(ident)
        self.finish(
            ident, physical_destroyed=True, certificate_reference="ACT-1", after_photo_ids=[after]
        )
        self.assertEqual(self.total(), 0)
        self.assertEqual(self.holds(ret), [])
        snapshot = json.loads(self.info(ident)["act"]["snapshot"])
        self.assertEqual(snapshot["authorization"]["authorized_by"], self.user("chief")["id"])
        self.assertEqual(snapshot["certificate_reference"], "ACT-1")

    def test_handover_invalidates_old_destruction_authorization(self):
        ident = self.plan(self.intake("1"), "dispose")
        self.claim(ident)
        self.scan_all(ident)
        before = self.photo(ident)
        self.work(
            ident,
            "disposition.authorize",
            self.user("chief"),
            authorize_destruction=True,
            reason="Независимая проверка до уничтожения товара",
            photo_ids=[before],
        )
        quality = self.user("quality")
        self.work(
            ident,
            "disposition.handover",
            user_id=quality["id"],
            physical_confirmed=True,
            reason="Физическая передача новому исполнителю",
        )
        self.deny(
            lambda: self.finish(
                ident,
                quality,
                physical_destroyed=True,
                certificate_reference="ACT-2",
                after_photo_ids=[before],
            ),
            "DISPOSITION_AUTHORIZATION",
        )
        self.work(
            ident,
            "disposition.authorize",
            self.user("chief"),
            authorize_destruction=True,
            reason="Повторная проверка после физической передачи",
            photo_ids=[before],
        )
        after = self.photo(ident, quality)
        self.finish(
            ident,
            quality,
            physical_destroyed=True,
            certificate_reference="ACT-2",
            after_photo_ids=[after],
        )

    def test_decisions_scans_hold_provenance_and_final_act_are_immutable(self):
        ret = self.intake("1")
        ident = self.plan(ret)
        self.claim(ident)
        self.scan_all(ident)
        self.destination(ident)
        self.finish(ident)
        for table, set_clause, field, value in [
            ("disposition_decisions", "snapshot='{}'", "document_id", ident),
            ("disposition_scans", "quantity='9'", "document_id", ident),
            ("return_holds", "quantity='9'", "return_id", ret),
            ("disposition_acts", "snapshot='{}'", "document_id", ident),
        ]:
            for query in [
                f"UPDATE {table} SET {set_clause} WHERE {field}=?",
                f"DELETE FROM {table} WHERE {field}=?",
            ]:
                with self.assertRaises(sqlite3.IntegrityError):
                    with self.db.connect() as c:
                        c.execute(query, (value,))
        self.assertEqual(self.total(), 1)

    def test_beginning_work_prevents_silent_cancel(self):
        ident = self.plan(self.intake())
        self.claim(ident)
        self.deny(
            lambda: self.work(ident, "disposition.cancel", reason="Попытка забыть начатую работу")
        )

    def test_whole_piece_and_fractional_limits_are_enforced(self):
        ret = self.intake("1")
        hold = self.holds(ret)[0]
        self.deny(
            lambda: self.act(
                "disposition.request",
                return_id=ret,
                operation="release",
                location_id=self.loc,
                reason="Дробная штука",
                lines=[{"hold_id": hold["id"], "quantity": "0.5"}],
            )
        )

    def test_serial_and_marked_release_require_exact_physical_instance(self):
        for key in ("serial", "marked"):
            serial = "DISP-" + key
            code = (
                "010460000000000021" + serial + "\x1d91DEMO\x1d92NOTLEGAL"
                if key == "marked"
                else serial
            )
            self.receive(
                key=key,
                quantity="1",
                serials=[{"serial": serial, "mark_raw": code if key == "marked" else ""}],
            )
            order = self.order(quantity="1", key=key)
            self.ship(order, scans=[code])
            ret = self.create_case(order, quantity="1", key=key)
            self.arrival(ret)
            self.change(ret, "return.open")
            self.change(ret, "return.scan", barcode=code)
            self.submit(ret)
            self.post(ret)
            ident = self.plan(ret)
            self.claim(ident)
            hold = self.holds(ret)[0]
            self.deny(
                lambda: self.work(
                    ident,
                    "disposition.scan",
                    hold_id=hold["id"],
                    source_barcode="RET-01",
                    barcode=key,
                ),
                "WRONG_BARCODE",
            )
            self.work(
                ident, "disposition.scan", hold_id=hold["id"], source_barcode="RET-01", barcode=code
            )
            self.destination(ident)
            self.finish(ident)
            active = [
                x
                for x in self.state()["stock"]
                if x["product_id"] == self.ids[key] and dec(x["quantity"]) > 0
            ]
            self.assertEqual(len(active), 1)
            self.assertEqual(active[0]["serial"], serial)
            self.assertEqual(active[0]["mark_raw"], code if key == "marked" else "")

    def test_fractional_lot_release_preserves_quantity_batch_and_expiry(self):
        self.receive(key="weight", quantity="1", lot="DISP-LOT", expiry="2027-12-31")
        order = self.order(quantity="1", key="weight")
        self.ship(order, scans=["weight"])
        ret = self.create_case(order, key="weight", quantity="0.375")
        self.arrival(ret)
        self.change(ret, "return.open")
        self.change(
            ret,
            "return.scan",
            barcode="weight",
            quantity="0.375",
            lot="DISP-LOT",
            expiry="2027-12-31",
        )
        self.submit(ret)
        self.post(ret)
        ident = self.plan(ret)
        self.claim(ident)
        hold = self.holds(ret)[0]
        self.deny(
            lambda: self.work(
                ident,
                "disposition.scan",
                hold_id=hold["id"],
                source_barcode="RET-01",
                barcode="weight",
                quantity="0.375",
                lot="WRONG",
                expiry="2027-12-31",
            ),
            "WRONG_LOT",
        )
        self.work(
            ident,
            "disposition.scan",
            hold_id=hold["id"],
            source_barcode="RET-01",
            barcode="weight",
            quantity="0.375",
            lot="DISP-LOT",
            expiry="2027-12-31",
        )
        self.destination(ident)
        self.finish(ident)
        self.assertEqual(self.total("weight"), dec("0.375"))
        stock = next(
            x
            for x in self.state()["stock"]
            if x["product_id"] == self.ids["weight"] and dec(x["quantity"]) > 0
        )
        self.assertEqual(stock["lot"], "DISP-LOT")
        self.assertEqual(stock["expiry"], "2027-12-31")
        self.assertEqual(stock["available"], "0.375")


class DispositionTests(DispositionBehavior, unittest.TestCase):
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


@unittest.skipUnless(
    os.environ.get("WAREHOUSE_TEST_PG_DSN"), "PostgreSQL suite requires an explicit test DSN"
)
class PostgresDispositionTests(DispositionBehavior, unittest.TestCase):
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
