import os, json, sqlite3, unittest
from concurrent.futures import ThreadPoolExecutor
import test_system as base
import test_postgres as pgbase
from app.db import one, records, uid, dumps, dec
from app.service import AppError


class CommerceBehavior:
    def payload(self, **extra):
        return {
            "source": "marketplace-test",
            "external_id": uid("external_"),
            "checkout_id": "checkout-1",
            "owner_id": "owner_main",
            "warehouse_id": "wh_main",
            "customer": "Учебный покупатель",
            "phone": "+70000000000",
            "email": "test@example.invalid",
            "address": "Учебный адрес",
            "amount_minor": 20000,
            "lines": [{"product_id": self.ids["bulk"], "quantity": "2", "unit_price_minor": 10000}],
            **extra,
        }

    def create(self, **extra):
        return self.act("commerce.order", **self.payload(**extra))

    def pay(self, order, **extra):
        return self.act(
            "commerce.payment.confirm",
            id=order,
            provider="test_gateway",
            payment_id="payment-test-1",
            amount_minor=20000,
            currency="RUB",
            verified=True,
            test=True,
            **extra,
        )

    def deny(self, fn, code=None):
        with self.assertRaises(AppError) as result:
            fn()
        if code:
            self.assertEqual(result.exception.code, code)

    def test_hold_reserves_actual_stock_without_starting_pick(self):
        self.receive(quantity="3")
        order = self.create()["id"]
        self.assertEqual(self.doc(order)["status"], "awaiting_payment")
        self.assertEqual(sum(dec(r["quantity"]) for r in self.state()["reservations"]), 2)
        self.assertFalse(self.state()["tasks"])
        self.assertEqual(self.total(), 3)
        self.deny(lambda: self.reserve(order))
        other = self.order("2")
        self.assertEqual(self.reserve(other)["status"], "waiting")

    def test_verified_payment_releases_exactly_one_pick_and_keeps_stock(self):
        self.receive(quantity="3")
        order = self.create()["id"]
        result = self.pay(order)
        self.assertEqual(result["status"], "picking")
        self.assertEqual(self.total(), 3)
        self.assertEqual(len(self.state()["tasks"]), 1)
        self.assertEqual(len(self.state()["reservations"]), 1)
        again = self.pay(order)
        self.assertTrue(again["resumed"])
        self.assertEqual(len(self.state()["tasks"]), 1)

    def test_checkout_amount_and_false_verification_are_rejected(self):
        self.receive()
        order = self.create()["id"]
        self.deny(
            lambda: self.act(
                "commerce.payment.confirm",
                id=order,
                provider="test",
                payment_id="payment-id",
                amount_minor=1,
                currency="RUB",
                verified=True,
            ),
            "PAYMENT_AMOUNT_MISMATCH",
        )
        self.deny(
            lambda: self.act(
                "commerce.payment.confirm",
                id=order,
                provider="test",
                payment_id="payment-id",
                amount_minor=20000,
                currency="RUB",
                verified=False,
            ),
            "PAYMENT_NOT_VERIFIED",
        )
        self.assertEqual(self.doc(order)["status"], "awaiting_payment")

    def test_external_order_retry_is_idempotent_across_distinct_commands(self):
        self.receive()
        payload = self.payload()
        a = self.act("commerce.order", **payload)
        b = self.act("commerce.order", **payload)
        self.assertEqual(a["id"], b["id"])
        self.assertTrue(b["resumed"])
        self.assertEqual(len(self.state()["documents"]), 2)
        self.deny(
            lambda: self.act("commerce.order", **{**payload, "customer": "Другой покупатель"}),
            "EXTERNAL_ORDER_CONFLICT",
        )

    def test_insufficient_hold_rolls_back_external_order_and_all_its_facts(self):
        self.receive(quantity="1")
        before = len(self.state()["documents"])
        self.deny(lambda: self.create(), "INSUFFICIENT_STOCK")
        self.assertEqual(len(self.state()["documents"]), before)
        self.assertEqual(self.state()["reservations"], [])

    def test_two_checkouts_cannot_hold_same_last_units(self):
        self.receive(quantity="3")
        payloads = [self.payload(), self.payload()]

        def hold(payload):
            try:
                return self.act("commerce.order", **payload)["ok"]
            except AppError:
                return False

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(hold, payloads)), 1)
        self.assertEqual(sum(dec(r["quantity"]) for r in self.state()["reservations"]), 2)

    def test_canceled_warehouse_order_cannot_be_released_by_late_payment(self):
        self.receive()
        order = self.create()["id"]
        self.act("order.cancel", id=order)
        self.deny(lambda: self.pay(order), "PAYMENT_ORDER_CLOSED")
        self.assertFalse(self.state()["reservations"])
        self.assertFalse(self.state()["tasks"])

    def test_hold_cannot_be_expired_early_or_without_provider_check(self):
        self.receive()
        order = self.create()["id"]
        self.deny(
            lambda: self.act("commerce.expire", id=order, provider_checked=True),
            "PAYMENT_HOLD_ACTIVE",
        )
        with self.db.connect() as c:
            c.execute(
                "UPDATE commerce_orders SET expires_at='2000-01-01T00:00:00+00:00' WHERE order_id=?",
                (order,),
            )
        self.deny(lambda: self.act("commerce.expire", id=order, provider_checked=False))
        self.act("commerce.expire", id=order, provider_checked=True)
        self.assertEqual(self.doc(order)["status"], "canceled")
        self.assertFalse(self.state()["reservations"])

    def test_channel_principal_and_customer_scope_are_enforced(self):
        self.receive()
        order = self.create()["id"]
        self.deny(
            lambda: self.act(
                "commerce.payment.confirm",
                self.user("integrator"),
                id=order,
                provider="test",
                payment_id="payment-1",
                amount_minor=20000,
                verified=True,
            ),
            "CHANNEL_MISMATCH",
        )
        self.deny(lambda: self.act("commerce.order", self.user("owner"), **self.payload()))
        self.deny(lambda: self.act("commerce.order", self.user("packer"), **self.payload()))

    def test_paid_commerce_order_cannot_be_changed_outside_financial_channel(self):
        self.receive()
        order = self.create()["id"]
        self.pay(order)
        for action in ("order.change.request", "order.lines.replace", "order.supplement"):
            self.deny(
                lambda: self.act(
                    action,
                    id=order,
                    version=self.doc(order)["version"],
                    lines=[{"product_id": self.ids["bulk"], "quantity": "1"}],
                    reason="Обход оплаты",
                ),
                "COMMERCE_AMENDMENT_REQUIRED",
            )

    def test_refund_is_bounded_idempotent_and_does_not_receive_goods(self):
        self.receive()
        order = self.create()["id"]
        self.pay(order)
        before = self.total()
        body = {
            "id": order,
            "provider": "test_gateway",
            "payment_id": "refund-1",
            "amount_minor": 10000,
            "verified": True,
            "reason": "Проверенный возврат части оплаты",
        }
        self.act("commerce.refund.record", **body)
        self.act("commerce.refund.record", **body)
        self.assertEqual(self.total(), before)
        self.deny(
            lambda: self.act(
                "commerce.refund.record",
                **{**body, "payment_id": "refund-2", "amount_minor": 10001},
            )
        )
        self.assertEqual(self.doc(order)["body"]["commerce"]["refunded_minor"], 10000)

    def test_payment_events_cannot_be_rewritten_or_deleted(self):
        self.receive()
        order = self.create()["id"]
        self.pay(order)
        for sql in [
            "UPDATE commerce_payment_events SET amount_minor=1 WHERE order_id=?",
            "DELETE FROM commerce_payment_events WHERE order_id=?",
        ]:
            with self.assertRaises(sqlite3.IntegrityError):
                with self.db.connect() as c:
                    c.execute(sql, (order,))

    def test_offline_channel_releases_order_without_any_payment_fact(self):
        self.receive()
        order = self.create(payment_policy="offline")["id"]
        self.assertEqual(self.doc(order)["status"], "channel_hold")
        result = self.act(
            "commerce.release.offline", id=order, reason="Пользователь отключил онлайн-оплату"
        )
        self.assertFalse(result["paid"])
        self.assertEqual(self.doc(order)["status"], "picking")
        self.assertEqual(self.doc(order)["body"]["commerce"]["payment_status"], "not_connected")
        again = self.act("commerce.release.offline", id=order, reason="Без подключения оплаты")
        self.assertTrue(again["resumed"])
        self.assertEqual(len(self.state()["tasks"]), 1)
        with self.db.connect() as c:
            self.assertIsNone(one(c, "SELECT id FROM commerce_payment_events"))
        self.deny(lambda: self.pay(order), "PAYMENTS_DISABLED")

    def test_payment_policy_is_part_of_external_order_identity(self):
        self.receive()
        payload = self.payload(payment_policy="offline")
        self.act("commerce.order", **payload)
        self.deny(
            lambda: self.act("commerce.order", **{**payload, "payment_policy": "online"}),
            "EXTERNAL_ORDER_CONFLICT",
        )


class CommerceTests(CommerceBehavior, unittest.TestCase):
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
class PostgresCommerceTests(CommerceTests):
    setUp = pgbase.PostgresWarehouseTests.setUp
    tearDown = pgbase.PostgresWarehouseTests.tearDown
