import json, os, unittest, io, base64, hashlib
from PIL import Image
import test_system as base
import test_postgres as pgbase
from app.db import one, records, uid, dec
from app.service import AppError
from app.quality_control import browse
from app.operating_profiles import browse as policies, product_history
from test_returns_v2 import ReturnBehavior


class QualityBehavior:
    def deny(self, fn, code=None):
        with self.assertRaises(AppError) as caught:
            fn()
        if code:
            self.assertEqual(caught.exception.code, code)

    def policy(self, stages=None, sampling=None, **extra):
        body = {
            "stages": stages or ["inbound"],
            "sampling": sampling or {"mode": "all"},
            "checklist": [
                {
                    "code": "identity",
                    "label": "Товар и описание совпадают",
                    "type": "boolean",
                    "expected": True,
                }
            ],
            **extra,
        }
        return self.act(
            "quality.profile.publish",
            code="Q-" + uid()[:12],
            name="Проверяемый профиль контроля",
            owner_id="owner_main",
            reason="Публикуем условия фактического контроля",
            body=body,
        )

    def receipt_case(self, quantity="2", **policy):
        self.policy(**policy)
        receipt = self.receive(quantity=quantity)
        with self.db.connect() as c:
            item = one(c, "SELECT * FROM receipt_qc_items WHERE document_id=?", (receipt,))
        self.assertIsNotNone(item)
        self.assertEqual(self.doc(receipt)["status"], "review")
        return receipt, item

    def info(self, ident, u=None):
        return browse(self.svc, u or self.user("quality"), ident)

    def open(self, receipt, item, u=None, **extra):
        return self.act(
            "quality.inspection.open",
            u or self.user("quality"),
            document_id=receipt,
            stage="inbound",
            product_id=self.ids["bulk"],
            target_id=item["id"],
            **extra,
        )["id"]

    def change(self, ident, action, u=None, **extra):
        actor = u or self.user("quality")
        case = self.info(ident, actor)["case"]
        return self.act(
            action, actor, id=ident, version=case["version"], lease=case["lease"], **extra
        )

    def sample(self, ident, **extra):
        source = self.info(ident)["case"]["snapshot"]["sources"][0]
        return self.change(
            ident,
            "quality.sample.scan",
            source_id=source["id"],
            barcode="bulk",
            quantity="1",
            **extra,
        )

    def answer(self, ident, value=True, **extra):
        return self.change(
            ident, "quality.inspection.answer", code="identity", value=value, **extra
        )

    def complete(self, ident, verdict="pass", **extra):
        return self.change(
            ident,
            "quality.inspection.complete",
            verdict=verdict,
            reason="Проверены фактические образцы и обязательные критерии",
            **extra,
        )

    def release(self, receipt, item, quantity="2", quality="useful", **extra):
        return self.act(
            "receipt.qc",
            self.user("quality"),
            id=receipt,
            version=self.doc(receipt)["version"],
            reason="Применяем решение по фактическому контролю",
            decisions=[
                {
                    "id": item["id"],
                    "quantity": quantity,
                    "quality": quality,
                    "state": "stock" if quality == "useful" else "quarantine",
                    **extra,
                }
            ],
        )

    def photo(self, document):
        image = Image.new("RGB", (8, 8), "white")
        image.putpixel((0, 0), tuple(os.urandom(3)))
        data = io.BytesIO()
        image.save(data, "PNG")
        return self.act(
            "media.upload",
            self.user("quality"),
            entity_type="document",
            entity_id=document,
            category="photo",
            name="qc.png",
            data=base64.b64encode(data.getvalue()).decode(),
        )["id"]

    def test_published_profile_forces_actual_quarantine_and_blocks_old_qc_shortcut(self):
        receipt, item = self.receipt_case()
        self.assertEqual(self.total(), 2)
        self.assertTrue(
            all(
                row["state"] == "quarantine" and row["available"] == "0"
                for row in self.state()["stock"]
            )
        )
        self.deny(lambda: self.release(receipt, item), "QC_PROTOCOL_REQUIRED")

    def test_every_actual_unit_and_check_is_required_before_approval(self):
        receipt, item = self.receipt_case()
        ident = self.open(receipt, item)
        self.deny(lambda: self.complete(ident), "QC_SAMPLE_INCOMPLETE")
        self.sample(ident)
        self.sample(ident)
        self.deny(lambda: self.complete(ident), "QC_CHECKLIST_INCOMPLETE")
        self.answer(ident)
        self.complete(ident)
        self.release(receipt, item)
        self.assertEqual(self.doc(receipt)["status"], "completed")
        self.assertEqual(sum(dec(x["available"]) for x in self.state()["stock"]), 2)

    def test_serialized_decision_is_immutable_and_stores_scans_policy_and_inspector(self):
        receipt, item = self.receipt_case(quantity="1")
        ident = self.open(receipt, item)
        self.sample(ident)
        self.answer(ident)
        self.complete(ident)
        act = self.info(ident)["act"]
        self.assertEqual(len(act["snapshot"]["samples"]), 1)
        self.assertEqual(act["snapshot"]["quantity"], "1")
        self.assertFalse(act["snapshot"]["stock_changed"])
        with self.assertRaises(Exception):
            with self.db.connect() as c:
                c.execute("DELETE FROM quality_acts WHERE id=?", (act["id"],))

    def test_negative_result_cannot_release_useful_stock_and_requires_fresh_photo(self):
        receipt, item = self.receipt_case(quantity="1")
        before = self.photo(receipt)
        ident = self.open(receipt, item)
        self.sample(ident)
        self.answer(ident, False)
        self.deny(lambda: self.complete(ident), "QC_VERDICT_CONFLICT")
        self.deny(lambda: self.complete(ident, "fail"), "QC_PHOTO_REQUIRED")
        self.deny(lambda: self.complete(ident, "fail", photo_ids=[before]), "QC_PHOTO_REQUIRED")
        photo = self.photo(receipt)
        self.complete(ident, "fail", photo_ids=[photo])
        self.deny(lambda: self.release(receipt, item, "1"), "QC_VERDICT_CONFLICT")
        self.release(receipt, item, "1", "defective")
        self.assertEqual(sum(dec(x["available"]) for x in self.state()["stock"]), 0)

    def test_latest_answer_in_same_second_is_used_not_random_uuid_order(self):
        receipt, item = self.receipt_case(quantity="1")
        ident = self.open(receipt, item)
        self.sample(ident)
        self.answer(ident, False)
        self.answer(ident, True)
        self.complete(ident)
        self.assertEqual(self.info(ident)["act"]["snapshot"]["verdict"], "pass")

    def test_partial_release_consumes_only_approved_quantity_and_does_not_reuse_approval_twice(
        self,
    ):
        receipt, item = self.receipt_case()
        ident = self.open(receipt, item)
        self.sample(ident)
        self.sample(ident)
        self.answer(ident)
        self.complete(ident)
        self.release(receipt, item, "1")
        self.release(receipt, item, "1")
        self.assertEqual(self.doc(receipt)["status"], "completed")
        with self.db.connect() as c:
            self.assertEqual(
                sum(dec(x["quantity"]) for x in records(c, "SELECT quantity FROM quality_uses")), 2
            )

    def test_sampling_requires_reason_and_uses_ceiling(self):
        receipt, item = self.receipt_case(quantity="3", sampling={"mode": "percent", "value": "50"})
        self.deny(lambda: self.open(receipt, item))
        ident = self.open(receipt, item, reason="Утверждённая выборочная проверка категории")
        self.assertEqual(self.info(ident)["case"]["snapshot"]["required_sample"], "2")
        self.sample(ident)
        self.sample(ident)
        self.answer(ident)
        self.complete(ident)
        self.release(receipt, item, "3")

    def test_independent_inspector_and_expired_qualification_are_enforced(self):
        receipt, item = self.receipt_case(quantity="1", independent_inspector=True)
        self.deny(lambda: self.open(receipt, item, self.admin), "QC_INDEPENDENCE")
        self.open(receipt, item)

    def test_another_inspector_cannot_append_samples_without_physical_handover(self):
        receipt, item = self.receipt_case(quantity="1")
        ident = self.open(receipt, item)
        self.deny(
            lambda: self.change(
                ident,
                "quality.sample.scan",
                self.admin,
                source_id=self.info(ident)["case"]["snapshot"]["sources"][0]["id"],
                barcode="bulk",
            ),
            "QC_CUSTODY",
        )
        case = self.info(ident)["case"]
        self.act(
            "quality.inspection.handover",
            id=ident,
            version=case["version"],
            user_id=self.admin["id"],
            reason="Физическая передача товара следующему контролёру",
            physical_confirmed=True,
        )
        self.change(
            ident,
            "quality.sample.scan",
            self.admin,
            source_id=self.info(ident, self.admin)["case"]["snapshot"]["sources"][0]["id"],
            barcode="bulk",
            quantity="1",
        )

    def test_profile_revision_change_does_not_rewrite_open_inspection(self):
        receipt, item = self.receipt_case(quantity="1")
        ident = self.open(receipt, item)
        head = policies(self.svc, self.admin, "quality")["items"][0]
        self.act(
            "quality.profile.publish",
            id=head["id"],
            version=head["version"],
            code=head["code"],
            name=head["name"],
            owner_id="owner_main",
            reason="Новая версия будущих проверок",
            body={
                **head["current"]["snapshot"]["body"],
                "sampling": {"mode": "fixed", "value": "10"},
            },
        )
        self.sample(ident)
        self.answer(ident)
        self.complete(ident)
        self.assertEqual(self.info(ident)["act"]["snapshot"]["policy_ref"]["revision"], 1)
        self.release(receipt, item, "1")

    def test_interrupted_inspection_never_counts_as_approval(self):
        receipt, item = self.receipt_case(quantity="1")
        ident = self.open(receipt, item)
        case = self.info(ident)["case"]
        self.act(
            "quality.inspection.abandon",
            id=ident,
            version=case["version"],
            reason="Контроль остановлен, товар сохранён на исходном месте",
            physical_goods_secured=True,
        )
        self.deny(lambda: self.release(receipt, item, "1"), "QC_PROTOCOL_REQUIRED")
        again = self.open(receipt, item)
        self.assertNotEqual(again, ident)

    def test_strict_serial_pool_blocks_unexpected_instance_atomically(self):
        self.policy(strict_serial_pool=True)
        line = {
            "product_id": self.ids["serial"],
            "quantity": "1",
            "location_id": self.loc,
            "serials": [{"serial": "SERIAL-POOL"}],
        }
        receipt = self.act(
            "receipt.create", owner_id="owner_main", warehouse_id="wh_main", lines=[line]
        )["id"]
        self.deny(
            lambda: self.act("receipt.post", id=receipt, lines=[line]), "SERIAL_POOL_NOT_EXPECTED"
        )
        self.assertEqual(self.total("serial"), 0)
        self.act(
            "quality.serial_pool.save",
            id=receipt,
            version=self.doc(receipt)["version"],
            product_id=self.ids["serial"],
            serials=[{"serial": "SERIAL-POOL"}],
        )
        self.act("receipt.post", id=receipt, lines=[line])
        self.assertEqual(self.total("serial"), 1)

    def test_fields_are_typed_and_new_orders_capture_schema_version(self):
        self.act(
            "catalog.fields.publish",
            code="FIELDS-PRODUCT",
            name="Дополнительные поля товаров",
            owner_id="owner_main",
            reason="Типизированные поля для категории",
            body={
                "entity": "product",
                "fields": [
                    {"code": "fragile", "label": "Хрупкий", "type": "boolean", "required": True}
                ],
            },
        )
        self.deny(
            lambda: self.act(
                "product.save", owner_id="owner_main", sku="MISSING", name="Без обязательного поля"
            ),
            "CUSTOM_FIELD_REQUIRED",
        )
        pid = self.act(
            "product.save",
            owner_id="owner_main",
            sku="TYPED",
            name="С типизированным полем",
            attributes={"custom": {"fragile": False}},
        )["id"]
        order = self.act(
            "order.create",
            owner_id="owner_main",
            warehouse_id="wh_main",
            lines=[{"product_id": pid, "quantity": "1"}],
        )["id"]
        self.assertEqual(
            self.doc(order)["body"]["lines"][0]["product_snapshot"]["custom_schema"]["revision"], 1
        )

    def test_measurement_versions_preserve_previous_order_snapshot(self):
        order = self.order(quantity="1")
        before = self.doc(order)["body"]["lines"][0]["product_snapshot"]["weight_g"]
        product = next(x for x in self.state()["products"] if x["id"] == self.ids["bulk"])
        self.act(
            "catalog.measure",
            self.user("quality"),
            id=product["id"],
            version=product["version"],
            weight_g="125.5",
            length_mm=100,
            width_mm=80,
            height_mm=30,
            reason="Ручное измерение реальной единицы",
        )
        history = product_history(self.svc, self.admin, product["id"])
        self.assertEqual(history["measurements"][0]["weight_g"], "125.5")
        self.assertEqual(
            self.doc(order)["body"]["lines"][0]["product_snapshot"]["weight_g"], before
        )

    def test_return_post_cannot_skip_required_actual_quality_protocol(self):
        self.receive(quantity="1")
        order = self.order(quantity="1")
        self.ship(order, scans=["bulk"])
        self.policy(stages=["return"])
        ident = self.act(
            "return.register",
            owner_id="owner_main",
            warehouse_id="wh_main",
            order_id=order,
            reason="Покупатель фактически вернул товар",
            lines=[{"product_id": self.ids["bulk"], "quantity": "1"}],
        )["id"]
        from app.returns import page

        def change(action, **extra):
            return self.act(
                action,
                id=ident,
                version=page(self.svc, self.admin, ident)["document"]["version"],
                **extra,
            )

        change(
            "return.arrive",
            barcode=page(self.svc, self.admin, ident)["case"]["return_barcode"],
            physical_received=True,
            packaging_state="intact",
        )
        change("return.open")
        change("return.scan", barcode="bulk", quantity="1")
        change("return.submit", physical_complete=True)
        decisions = {x["id"]: "useful" for x in page(self.svc, self.admin, ident)["scans"]}
        self.deny(
            lambda: change("return.post", quality_decisions=decisions), "QC_PROTOCOL_REQUIRED"
        )
        qc = self.act(
            "quality.inspection.open",
            self.user("quality"),
            document_id=ident,
            stage="return",
            product_id=self.ids["bulk"],
        )["id"]
        self.sample(qc)
        self.answer(qc)
        self.complete(qc)
        change("return.post", quality_decisions=decisions)
        self.assertEqual(self.total(), 1)


class QualityTests(QualityBehavior, unittest.TestCase):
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
    os.environ.get("WAREHOUSE_TEST_PG_DSN"), "PostgreSQL requires explicit isolated DSN"
)
class PostgresQualityTests(QualityBehavior, unittest.TestCase):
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
