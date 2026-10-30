import unittest, os, base64, io
from datetime import datetime, timezone, timedelta
from PIL import Image
import test_system as base
import test_postgres as pgbase
from test_quality_control import QualityBehavior
from app.db import one
from app.storage import browse as storage
from app.staff import directory


class DepartmentBoundaryBehavior:
    def upload_as(self, user, typ, ident):
        image = Image.new("RGB", (30, 30), "green")
        blob = io.BytesIO()
        image.save(blob, "PNG")
        return self.act(
            "media.upload",
            user,
            entity_type=typ,
            entity_id=ident,
            category="photo",
            name="department-proof.png",
            data=base64.b64encode(blob.getvalue()).decode(),
        )

    def packing_order(self):
        self.receive(quantity="1")
        order = self.order(quantity="1")
        self.pick(order)
        session = self.act(
            "tsd.open", self.user("packer"), kind="packing", document_id=order, mode="multi"
        )["id"]
        return order, session

    def test_receiver_can_append_catalog_evidence_but_cannot_archive_it(self):
        receiver = self.user("receiver")
        self.act(
            "staff.profile.save",
            user_id=receiver["id"],
            version=0,
            departments=["inbound"],
            reason="Приёмщик добавляет фактические фотографии товара",
        )
        photo = self.upload_as(receiver, "product", self.ids["bulk"])
        self.deny(
            lambda: self.act(
                "media.archive",
                receiver,
                id=photo["id"],
                reason="Приёмщик не снимает каталожные материалы",
            ),
            "CATALOG_MEDIA_FORBIDDEN",
        )

    def test_packer_can_upload_evidence_only_to_own_active_packing_session(self):
        order, session = self.packing_order()
        packer = self.user("packer")
        self.act(
            "staff.profile.save",
            user_id=packer["id"],
            version=0,
            departments=["packing"],
            reason="Проверка ограниченного доступа упаковщика",
        )
        self.upload_as(packer, "document", order)
        self.deny(
            lambda: self.upload_as(packer, "product", self.ids["bulk"]), "CATALOG_MEDIA_FORBIDDEN"
        )
        other = self.order(quantity="1")
        self.deny(lambda: self.upload_as(packer, "document", other), "PACK_MEDIA_CUSTODY")
        from app.tsd import page

        row = page(self.svc, packer, session)
        self.act(
            "tsd.cancel",
            packer,
            id=session,
            version=row["version"],
            reason="Сессия прекращена, история сохранена",
        )
        self.deny(lambda: self.upload_as(packer, "document", order), "PACK_MEDIA_CUSTODY")

    def test_control_act_photo_cannot_be_archived_even_by_moderator(self):
        receipt, item = self.receipt_case(quantity="1")
        case = self.open(receipt, item)
        self.sample(case)
        photo = self.photo(receipt)
        self.answer(case, photo_ids=[photo])
        self.complete(case, photo_ids=[photo])
        self.deny(
            lambda: self.act(
                "media.archive", id=photo, reason="Попытка скрыть доказательство принятого решения"
            ),
            "QC_PHOTO_IMMUTABLE",
        )

    def test_direct_storage_api_obeys_work_zones_and_denies_foreign_cell(self):
        self.receive(quantity="1")
        receiver = self.user("receiver")
        self.act(
            "staff.profile.save",
            user_id=receiver["id"],
            version=0,
            departments=["inbound"],
            zones=[{"warehouse_id": "wh_main", "zone": "Приёмка"}],
            reason="Работа только на выделенной зоне приёмки",
        )
        result = storage(self.svc, receiver, {})
        self.assertTrue(
            all(x["zone"] == "Приёмка" and x["warehouse_id"] == "wh_main" for x in result["cells"])
        )
        self.assertFalse(result["stock"])
        self.deny(lambda: storage(self.svc, receiver, {"cell_id": self.loc}), "WORK_ZONE_FORBIDDEN")

    def test_direct_inspection_api_does_not_expose_another_zone(self):
        receipt, item = self.receipt_case(quantity="1")
        case = self.open(receipt, item)
        quality = self.user("quality")
        self.act(
            "staff.profile.save",
            user_id=quality["id"],
            version=0,
            departments=["quality"],
            zones=[{"warehouse_id": "wh_main", "zone": "Приёмка"}],
            reason="Товаровед переведён на другой участок",
        )
        self.deny(lambda: self.info(case), "WORK_ZONE_FORBIDDEN")

    def test_client_declares_own_serial_pool_without_being_granted_warehouse_posting(self):
        line = {"product_id": self.ids["serial"], "quantity": "1"}
        receipt = self.act(
            "receipt.create", owner_id="owner_main", warehouse_id="wh_main", lines=[line]
        )["id"]
        client = self.user("client_operator")
        result = self.act(
            "quality.serial_pool.save",
            client,
            id=receipt,
            version=self.doc(receipt)["version"],
            product_id=self.ids["serial"],
            serials=[{"serial": "EXPECTED-ONLY", "mark_raw": ""}],
        )
        self.assertEqual(result["count"], 1)
        self.assertEqual(self.total(), 0)
        self.deny(
            lambda: self.act(
                "receipt.post",
                client,
                id=receipt,
                lines=[{**line, "location_id": self.loc, "serials": ["EXPECTED-ONLY"]}],
            )
        )

    def test_fractional_dimensions_are_rejected_instead_of_silently_truncated(self):
        product = next(x for x in self.state()["products"] if x["id"] == self.ids["bulk"])
        self.deny(
            lambda: self.act(
                "catalog.measure",
                id=product["id"],
                version=product["version"],
                weight_g="100",
                length_mm="50.5",
                width_mm=50,
                height_mm=50,
                source="manual",
                reason="Проверка точности фактических измерений",
            )
        )

    def test_future_planned_shift_remains_visible_before_it_starts(self):
        point = datetime.now(timezone.utc) + timedelta(days=2)
        result = self.act(
            "staff.shift.plan",
            warehouse_id="wh_main",
            department="packing",
            members=[self.user("packer")["id"]],
            name="Будущая назначенная смена",
            start_at=point.isoformat(),
            end_at=(point + timedelta(hours=8)).isoformat(),
        )
        self.assertIn(result["id"], [x["id"] for x in directory(self.svc, self.admin)["shifts"]])

    def test_extending_shift_cannot_overlap_next_assigned_shift(self):
        point = datetime.now(timezone.utc) + timedelta(days=1)
        person = self.user("packer")["id"]
        first = self.act(
            "staff.shift.plan",
            warehouse_id="wh_main",
            department="packing",
            members=[person],
            name="Первая смена",
            start_at=point.isoformat(),
            end_at=(point + timedelta(hours=4)).isoformat(),
        )["id"]
        self.act(
            "staff.shift.plan",
            warehouse_id="wh_main",
            department="packing",
            members=[person],
            name="Следующая смена",
            start_at=(point + timedelta(hours=5)).isoformat(),
            end_at=(point + timedelta(hours=8)).isoformat(),
        )
        row = next(x for x in directory(self.svc, self.admin)["shifts"] if x["id"] == first)
        self.deny(
            lambda: self.act(
                "staff.shift.extend",
                id=first,
                version=row["version"],
                end_at=(point + timedelta(hours=6)).isoformat(),
                reason="Попытка продлить в следующую смену",
            ),
            "SHIFT_OVERLAP",
        )


for name in (
    "deny",
    "policy",
    "receipt_case",
    "info",
    "open",
    "change",
    "sample",
    "answer",
    "complete",
    "photo",
):
    setattr(DepartmentBoundaryBehavior, name, getattr(QualityBehavior, name))


class DepartmentBoundaryTests(DepartmentBoundaryBehavior, unittest.TestCase):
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
    total = base.WarehouseTests.total
    doc = base.WarehouseTests.doc


@unittest.skipUnless(
    os.environ.get("WAREHOUSE_TEST_PG_DSN"), "PostgreSQL requires explicit isolated DSN"
)
class PostgresDepartmentBoundaryTests(DepartmentBoundaryBehavior, unittest.TestCase):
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
    total = base.WarehouseTests.total
    doc = base.WarehouseTests.doc
