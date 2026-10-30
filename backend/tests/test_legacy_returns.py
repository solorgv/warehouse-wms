import json, os, unittest, hashlib
import test_system as base
import test_postgres as pgbase
from test_returns_v2 import ReturnBehavior
from legacy_fixtures import declaration, posted
from app.db import one, uid, dumps


class LegacyBehavior:
    def old(self, quantity="1", **extra):
        self.receive(quantity=quantity)
        order = self.order(quantity=quantity)
        self.ship(order, scans=["bulk"] * int(quantity))
        return order, declaration(
            self, order, [{"product_id": self.ids["bulk"], "quantity": quantity}], **extra
        )

    def convert(self, ident, **extra):
        return self.act(
            "return.legacy.adopt",
            id=ident,
            version=self.doc(ident)["version"],
            reason="Перевод старой заявки в подтверждаемую физическую приёмку",
            **extra,
        )

    def test_old_api_registers_expected_case_without_implicit_arrival(self):
        self.receive(quantity="1")
        order = self.order(quantity="1")
        self.ship(order, scans=["bulk"])
        result = self.act(
            "return.create",
            owner_id="owner_main",
            warehouse_id="wh_main",
            order_id=order,
            lines=[{"product_id": self.ids["bulk"], "quantity": "1"}],
            physical_received=True,
            opened=True,
            state="stock",
        )
        detail = self.detail(result["id"])
        self.assertEqual(detail["document"]["status"], "expected")
        self.assertFalse(detail["document"]["body"]["physical_received"])
        self.assertFalse(detail["document"]["body"]["opened"])
        self.deny(lambda: self.change(result["id"], "return.post"))
        self.assertEqual(self.total(), 0)

    def test_old_unregistered_post_cannot_create_stock(self):
        _, ident = self.old()
        self.deny(lambda: self.act("return.post", id=ident), "LEGACY_RETURN_RECONCILIATION")
        self.assertEqual(self.total(), 0)
        self.assertEqual(self.doc(ident)["status"], "arrived")

    def test_conversion_keeps_same_id_number_and_exact_immutable_snapshot(self):
        _, ident = self.old(note="Исходный текст не переписывается")
        original = self.doc(ident)
        with self.db.connect() as c:
            raw = one(c, "SELECT * FROM documents WHERE id=?", (ident,))
        result = self.convert(ident)
        detail = self.detail(ident)
        self.assertEqual(result["id"], ident)
        self.assertEqual(detail["document"]["number"], original["number"])
        self.assertEqual(detail["legacy_history"]["original_document"]["body"], raw["body"])
        self.assertEqual(
            detail["legacy_history"]["original_body_sha256"],
            hashlib.sha256(raw["body"].encode()).hexdigest(),
        )
        self.assertEqual(
            result["snapshot_sha256"],
            hashlib.sha256(
                dumps(detail["legacy_history"]["original_document"]).encode()
            ).hexdigest(),
        )
        self.assertEqual(self.total(), 0)
        with self.assertRaises(Exception):
            with self.db.connect() as c:
                c.execute("DELETE FROM events WHERE id=?", (detail["legacy_history"]["id"],))

    def test_conversion_cannot_be_misused_to_cancel_unverified_physical_parcel(self):
        order, ident = self.old()
        self.convert(ident)
        self.deny(
            lambda: self.change(
                ident, "return.cancel", reason="Простая отмена после технического перехода"
            ),
            "LEGACY_RETURN_PRESENCE_UNVERIFIED",
        )
        self.deny(lambda: self.create_case(order), "RETURN_LIMIT")
        self.assertEqual(self.doc(ident)["status"], "expected")

    def test_converted_return_requires_fresh_parcel_scan_then_actual_goods_and_quarantine(self):
        _, ident = self.old()
        self.convert(ident)
        self.deny(lambda: self.change(ident, "return.open"))
        self.deny(
            lambda: self.change(
                ident,
                "return.arrive",
                barcode="OTHER",
                physical_received=True,
                packaging_state="intact",
            ),
            "WRONG_RETURN_PARCEL",
        )
        self.arrival(ident)
        self.assertFalse(self.detail(ident)["document"]["body"]["legacy_presence_unverified"])
        self.change(ident, "return.open")
        self.scan(ident)
        self.submit(ident)
        self.post(ident)
        self.assertEqual(self.total(), 1)
        self.assertTrue(
            all(
                x["state"] == "quarantine"
                for x in self.state()["stock"]
                if x["product_id"] == self.ids["bulk"] and float(x["quantity"]) > 0
            )
        )
        self.assertTrue(self.detail(ident)["legacy_history"])

    def test_completed_legacy_stock_is_never_automatically_converted(self):
        _, ident = self.old()
        posted(self, ident)
        self.deny(lambda: self.convert(ident), "LEGACY_RETURN_POSTED")
        self.assertEqual(self.total(), 1)

    def test_historical_post_event_blocks_conversion_even_with_tampered_document_status(self):
        _, ident = self.old()
        posted(self, ident)
        with self.db.connect() as c:
            c.execute("UPDATE documents SET status='arrived'WHERE id=?", (ident,))
        self.deny(lambda: self.convert(ident), "LEGACY_RETURN_POSTED")
        self.assertEqual(self.total(), 1)

    def test_converted_empty_parcel_still_requires_independent_empty_intake(self):
        _, ident = self.old()
        self.convert(ident)
        self.arrival(ident)
        self.change(ident, "return.open")
        self.submit_empty(ident)
        self.deny(lambda: self.approve_empty(ident, self.admin), "RETURN_EMPTY_SEPARATION")
        self.approve_empty(ident)
        self.assertEqual(self.total(), 0)
        self.assertEqual(self.detail(ident)["document"]["status"], "completed")
        self.assertTrue(self.detail(ident)["legacy_history"])

    def test_any_existing_movement_requires_separate_lineage_reconciliation(self):
        _, ident = self.old()
        with self.db.connect() as c:
            eid = self.svc.event(
                c, self.admin, "historical.manual.receipt", ident, "owner_main", "wh_main"
            )
            product = self.svc.product(c, self.admin, self.ids["bulk"])
            self.svc.stock_add(
                c,
                self.admin,
                product,
                "wh_main",
                self.loc,
                "1",
                eid,
                "Историческое движение с нестандартным типом события",
            )
        self.deny(lambda: self.convert(ident), "LEGACY_RETURN_POSTED")
        self.assertEqual(self.total(), 1)

    def test_stale_version_duplicate_and_changed_command_are_rejected(self):
        _, ident = self.old()
        command = {
            "action": "return.legacy.adopt",
            "command_id": uid(),
            "id": ident,
            "version": self.doc(ident)["version"],
            "reason": "Переходим с сохранением исходных фактов документа",
        }
        result = self.svc.act(self.admin, command)
        self.assertEqual(self.svc.act(self.admin, command), result)
        self.deny(
            lambda: self.svc.act(
                self.admin, {**command, "reason": "Другое основание того же идентификатора команды"}
            ),
            "IDEMPOTENCY_CONFLICT",
        )
        self.deny(
            lambda: self.act(
                "return.legacy.adopt",
                id=ident,
                version=command["version"],
                reason=command["reason"],
            ),
            "VERSION_CONFLICT",
        )
        self.deny(lambda: self.convert(ident), "LEGACY_RETURN_ALREADY_ADOPTED")

    def test_scope_and_right_revocation_checked_inside_transaction(self):
        _, ident = self.old()
        self.deny(
            lambda: self.act(
                "return.legacy.adopt",
                self.user("owner"),
                id=ident,
                version=1,
                reason="Попытка клиента провести технический переход",
            )
        )
        operator = self.user("operator")
        with self.db.connect() as c:
            c.execute("UPDATE users SET owners=? WHERE id=?", (dumps(["foreign"]), operator["id"]))
        self.deny(
            lambda: self.act(
                "return.legacy.adopt",
                operator,
                id=ident,
                version=1,
                reason="Оператор пытается перейти в чужом контексте",
            ),
            "FORBIDDEN_CONTEXT",
        )
        self.assertEqual(self.doc(ident)["status"], "arrived")

    def test_profile_change_and_existing_declarations_cannot_expand_return_limit(self):
        order, ident = self.old()
        self.act(
            "product.save",
            id=self.ids["bulk"],
            owner_id="owner_main",
            sku="bulk",
            name="Изменённая единица",
            unit="кг",
        )
        self.deny(lambda: self.convert(ident), "RETURN_PROFILE_CHANGED")
        self.act(
            "product.save",
            id=self.ids["bulk"],
            owner_id="owner_main",
            sku="bulk",
            name="Единица восстановлена",
            unit="шт",
        )
        other = declaration(self, order, [{"product_id": self.ids["bulk"], "quantity": "1"}])
        self.deny(lambda: self.convert(ident), "RETURN_LIMIT")
        self.assertEqual(self.total(), 0)


for name in (
    "create_case",
    "detail",
    "change",
    "arrival",
    "scan",
    "submit",
    "post",
    "deny",
    "empty_photo",
    "submit_empty",
    "approve_empty",
):
    setattr(LegacyBehavior, name, getattr(ReturnBehavior, name))


class LegacyReturnTests(LegacyBehavior, unittest.TestCase):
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
class PostgresLegacyReturnTests(LegacyBehavior, unittest.TestCase):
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
