import json, unittest, os
from datetime import date, timedelta
from concurrent.futures import ThreadPoolExecutor
import test_system as base
import test_postgres as pgbase
from app.db import one, records, uid, dec, dumps
from app.service import AppError
from app.tsd import page


class TsdBehavior:
    def receiving(self, quantity="3", key="bulk", user=None, **extra):
        doc = self.act(
            "receipt.create",
            owner_id="owner_main",
            warehouse_id="wh_main",
            lines=[{"product_id": self.ids[key], "quantity": quantity}],
            **extra,
        )["id"]
        return self.act("tsd.open", user or self.user("receiver"), kind="receipt", document_id=doc)[
            "id"
        ], doc

    def current_session(self, ident, user=None):
        return page(self.svc, user or self.user("receiver"), ident)

    def session_command(self, action, ident, user=None, **extra):
        user = user or self.user("receiver")
        row = self.current_session(ident, user)
        return self.act(action, user, id=ident, version=row["version"], **extra)

    def add_receiving(self, ident, key="bulk", user=None, **extra):
        return self.session_command(
            "tsd.receipt.add",
            ident,
            user,
            **{
                "product_id": self.ids[key],
                "barcode": "CODE-" + key,
                "location_id": self.loc,
                "location_barcode": "A-01-01",
                **extra,
            },
        )

    def denied(self, fn, code=None):
        with self.assertRaises(AppError) as caught:
            fn()
        if code:
            self.assertEqual(caught.exception.code, code)

    def packing(self, quantity="2"):
        self.receive()
        order = self.order(quantity=quantity)
        self.pick(order)
        user = self.user("packer")
        return self.act("tsd.open", user, kind="packing", document_id=order)["id"], order

    def test_open_resumes_same_session(self):
        ident, doc = self.receiving()
        self.assertEqual(
            self.act("tsd.open", self.user("receiver"), kind="receipt", document_id=doc)["id"],
            ident,
        )

    def test_receipt_scans_are_durable_without_stock_movement(self):
        ident, _ = self.receiving()
        self.add_receiving(ident, quantity="2")
        self.assertEqual(self.total(), 0)
        self.assertEqual(self.current_session(ident)["body"]["lines"][0]["quantity"], "2")
        self.assertEqual(page(self.svc, self.user("receiver"))["items"][0]["id"], ident)

    def test_partial_then_final_receipt_and_exchange(self):
        ident, doc = self.receiving()
        self.add_receiving(ident, quantity="2")
        self.session_command("tsd.commit", ident)
        self.assertEqual(self.doc(doc)["status"], "partial")
        self.assertEqual(self.total(), 2)
        next_id = self.act("tsd.open", self.user("receiver"), kind="receipt", document_id=doc)["id"]
        self.add_receiving(next_id, quantity="1")
        self.session_command("tsd.commit", next_id)
        self.assertEqual(self.doc(doc)["status"], "completed")
        self.assertEqual(self.total(), 3)
        event = next(
            r for r in self.state()["outbox"] if r["body"].get("source_session_id") == next_id
        )
        self.assertEqual(event["body"]["lines"][0]["quantity"], "1")
        self.assertTrue(event["body"]["final"])
        self.assertEqual(event["body"]["warehouse_id"], "wh_main")
        self.assertEqual(event["body"]["schema_version"], 1)

    def test_receiving_lot_expiry_box_quality_and_quarantine(self):
        ident, doc = self.receiving(quantity="2", key="lot")
        expiry = (date.today() + timedelta(days=365)).isoformat()
        self.add_receiving(
            ident,
            key="lot",
            quantity="2",
            lot="BATCH-1",
            expiry=expiry,
            lpn="LPN-01",
            quality="defective",
            state="quarantine",
        )
        self.session_command("tsd.commit", ident)
        row = next(s for s in self.state()["stock"] if s["product_id"] == self.ids["lot"])
        self.assertEqual(
            [row[k] for k in ("lot", "expiry", "lpn", "quality", "state", "quantity", "available")],
            ["BATCH-1", expiry, "LPN-01", "defective", "quarantine", "2", "0"],
        )

    def test_mark_full_code_and_series_reach_stock_and_exchange(self):
        mark = "010460000000000021SERIAL-21\x1d91TEST\x1d92SIGNATURE"
        ident, _ = self.receiving(quantity="1", key="marked")
        self.add_receiving(
            ident,
            key="marked",
            quantity="1",
            serial="SERIAL-21",
            mark_raw=mark,
            serial_barcode=mark,
        )
        self.session_command("tsd.commit", ident)
        row = next(s for s in self.state()["stock"] if s["product_id"] == self.ids["marked"])
        self.assertEqual(row["mark_raw"], mark)
        event = next(
            r for r in self.state()["outbox"] if r["body"].get("source_session_id") == ident
        )
        self.assertEqual(event["body"]["lines"][0]["mark_raw"], mark)
        self.assertEqual(event["body"]["lines"][0]["serial"], "SERIAL-21")

    def test_wrong_item_and_wrong_location_not_recorded(self):
        ident, _ = self.receiving()
        self.denied(lambda: self.add_receiving(ident, barcode="WRONG"), "WRONG_BARCODE")
        self.denied(lambda: self.add_receiving(ident, location_barcode="WRONG"), "WRONG_BARCODE")
        self.assertEqual(self.current_session(ident)["body"]["lines"], [])

    def test_missing_serial_scan_and_duplicate_serial_blocked(self):
        ident, _ = self.receiving(quantity="2", key="serial")
        self.denied(
            lambda: self.add_receiving(
                ident, key="serial", quantity="1", serial="S1", serial_barcode="WRONG"
            ),
            "WRONG_BARCODE",
        )
        self.add_receiving(ident, key="serial", quantity="1", serial="S1", serial_barcode="S1")
        self.denied(
            lambda: self.add_receiving(
                ident, key="serial", quantity="1", serial="S1", serial_barcode="S1"
            ),
            "DUPLICATE_SCAN",
        )

    def test_unplanned_product_and_excess_blocked(self):
        ident, _ = self.receiving()
        self.denied(lambda: self.add_receiving(ident, quantity="4"), "RECEIPT_EXCESS")
        self.denied(lambda: self.add_receiving(ident, key="weight", quantity="1", lot="L1"))
        self.assertEqual(self.total(), 0)

    def test_receipt_add_idempotent_after_lost_response(self):
        ident, _ = self.receiving()
        u = self.user("receiver")
        data = {
            "action": "tsd.receipt.add",
            "command_id": uid(),
            "id": ident,
            "version": 1,
            "product_id": self.ids["bulk"],
            "barcode": "CODE-bulk",
            "quantity": "1",
            "location_id": self.loc,
            "location_barcode": "A-01-01",
        }
        a = self.svc.act(u, data)
        self.assertEqual(self.svc.act(u, data), a)
        self.assertEqual(len(self.current_session(ident)["body"]["lines"]), 1)

    def test_concurrent_commit_same_key_only_once(self):
        ident, _ = self.receiving()
        self.add_receiving(ident, quantity="3")
        u = self.user("receiver")
        data = {"action": "tsd.commit", "command_id": uid(), "id": ident, "version": 2}
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.svc.act(u, data), range(2)))
        self.assertEqual(results[0], results[1])
        self.assertEqual(self.total(), 3)

    def test_two_receivers_cannot_exceed_document(self):
        first, doc = self.receiving(quantity="2")
        second = self.act("tsd.open", kind="receipt", document_id=doc)["id"]
        self.add_receiving(first, quantity="2")
        self.add_receiving(second, user=self.admin, quantity="2")

        def finish(args):
            ident, user = args
            try:
                return self.session_command("tsd.commit", ident, user)["ok"]
            except AppError:
                return False

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(finish, [(first, self.user("receiver")), (second, self.admin)]))
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual(self.total(), 2)

    def test_product_changed_after_scan_requires_review(self):
        ident, _ = self.receiving()
        self.add_receiving(ident, quantity="3")
        with self.db.connect() as c:
            p = one(c, "SELECT * FROM products WHERE id=?", (self.ids["bulk"],))
        p.update(
            name="Товар с новым профилем",
            barcodes=json.loads(p["barcodes"]),
            attributes=json.loads(p["attributes"]),
            bom=json.loads(p["bom"]),
        )
        self.act("product.save", **p)
        self.denied(lambda: self.session_command("tsd.commit", ident), "PRODUCT_CHANGED")
        self.assertEqual(self.total(), 0)

    def test_session_cannot_be_written_by_another_user(self):
        ident, _ = self.receiving()
        self.denied(lambda: self.add_receiving(ident, user=self.admin))
        self.assertEqual(self.total(), 0)

    def test_live_permission_revocation_prevents_commit(self):
        ident, _ = self.receiving()
        self.add_receiving(ident, quantity="3")
        u = self.user("receiver")
        self.act(
            "access.user.save",
            user_id=u["id"],
            version=0,
            grants=[],
            denies=["receipt.post"],
            reason="Отозвана приёмка",
        )
        self.denied(lambda: self.act("tsd.commit", u, id=ident, version=2), "TSD_ACCESS_REVOKED")
        self.assertEqual(self.total(), 0)

    def test_cancel_retains_scan_history_without_posting(self):
        ident, _ = self.receiving()
        self.add_receiving(ident, quantity="2")
        self.session_command("tsd.cancel", ident, reason="Отменён ошибочный черновик")
        row = self.current_session(ident)
        self.assertEqual(row["status"], "canceled")
        self.assertEqual(len(row["body"]["lines"]), 1)
        self.assertEqual(self.total(), 0)

    def test_delete_draft_line_is_audited(self):
        ident, _ = self.receiving()
        self.add_receiving(ident, quantity="2")
        line = self.current_session(ident)["body"]["lines"][0]
        self.session_command(
            "tsd.line.remove",
            ident,
            line_id=line["line_id"],
            reason="Товар возвращён поставщику до приёмки",
        )
        self.assertEqual(self.current_session(ident)["body"]["lines"], [])

    def test_pack_incomplete_wrong_and_excess_scans_rejected(self):
        ident, _ = self.packing()
        u = self.user("packer")
        self.denied(
            lambda: self.session_command("tsd.pack.scan", ident, u, barcode="WRONG"),
            "WRONG_BARCODE",
        )
        self.session_command("tsd.pack.scan", ident, u, barcode="CODE-bulk")
        self.denied(lambda: self.session_command("tsd.commit", ident, u, weight_g="200"))
        self.session_command("tsd.pack.scan", ident, u, barcode="CODE-bulk")
        self.denied(
            lambda: self.session_command("tsd.pack.scan", ident, u, barcode="CODE-bulk"),
            "WRONG_BARCODE",
        )
        self.assertEqual(self.current_session(ident, u)["status"], "open")

    def test_tsd_pack_verify_ship_preserves_complete_exchange_snapshot(self):
        ident, order = self.packing()
        u = self.user("packer")
        self.session_command("tsd.pack.scan", ident, u, barcode="CODE-bulk")
        self.session_command("tsd.pack.scan", ident, u, barcode="CODE-bulk")
        result = self.session_command(
            "tsd.commit", ident, u, weight_g="555", material="Короб из гофрокартона"
        )["result"]
        self.act("parcel.verify", u, id=result["id"], barcode=result["barcode"])
        self.act("order.ship", self.user("loader"), id=order, trip="Рейс ТСД")
        payload = next(r["body"] for r in self.state()["outbox"] if r["kind"] == "orders_shipment")
        self.assertEqual(payload["order_id"], order)
        self.assertEqual(payload["parcel"]["weight_g"], "555")
        self.assertEqual(payload["lines"][0]["quantity"], "2")
        self.assertEqual(payload["lines"][0]["product_snapshot"]["sku"], "bulk")
        self.assertEqual(payload["trip"], "Рейс ТСД")
        self.assertEqual(self.total(), 8)

    def test_fractional_goods_receipt_pick_and_pack(self):
        ident, _ = self.receiving(quantity="1.5", key="weight")
        self.add_receiving(ident, key="weight", quantity="1.5", lot="LOT-WEIGHT")
        self.session_command("tsd.commit", ident)
        order = self.order(quantity=".75", key="weight")
        tid = self.reserve(order)["task_id"]
        picker = self.user("picker")
        self.act("task.claim", picker, id=tid)
        for code, quantity in [("A-01-01", "1"), ("CODE-weight", ".75"), ("PACK-01", "1")]:
            task = next(t for t in self.state()["tasks"] if t["id"] == tid)
            self.act(
                "task.scan",
                picker,
                id=tid,
                version=task["version"],
                lease=task["lease"],
                barcode=code,
                quantity=quantity,
            )
        u = self.user("packer")
        session = self.act("tsd.open", u, kind="packing", document_id=order)["id"]
        self.session_command("tsd.pack.scan", session, u, barcode="CODE-weight", quantity=".75")
        self.session_command("tsd.commit", session, u, weight_g="800")
        self.assertEqual(self.doc(order)["status"], "packed")

    def test_piece_quantity_override_cannot_bypass_pack_scan(self):
        ident, _ = self.packing()
        self.denied(
            lambda: self.session_command(
                "tsd.pack.scan", ident, self.user("packer"), barcode="CODE-bulk", quantity="2"
            )
        )
        self.assertEqual(self.current_session(ident, self.user("packer"))["body"]["scans"], [])

    def test_exchange_snapshot_does_not_follow_later_catalog_edits(self):
        ident, _ = self.receiving()
        self.add_receiving(ident, quantity="3")
        self.session_command("tsd.commit", ident)
        with self.db.connect() as c:
            p = one(c, "SELECT * FROM products WHERE id=?", (self.ids["bulk"],))
            c.execute(
                "UPDATE products SET name='Новое имя',version=version+1 WHERE id=?", (p["id"],)
            )
        payload = next(
            r["body"] for r in self.state()["outbox"] if r["body"].get("source_session_id") == ident
        )
        self.assertEqual(payload["lines"][0]["product_snapshot"]["name"], "bulk")

    def test_session_version_prevents_stale_scan(self):
        ident, _ = self.receiving()
        self.add_receiving(ident)
        self.denied(
            lambda: self.act(
                "tsd.receipt.add",
                self.user("receiver"),
                id=ident,
                version=1,
                product_id=self.ids["bulk"],
                barcode="CODE-bulk",
                quantity="1",
                location_id=self.loc,
                location_barcode="A-01-01",
            ),
            "VERSION_CONFLICT",
        )


class TsdTests(TsdBehavior, unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = base.WarehouseTests.setUp
    tearDown = base.WarehouseTests.tearDown
    for _name in (
        "user",
        "act",
        "state",
        "doc",
        "receive",
        "order",
        "reserve",
        "pick",
        "ship",
        "total",
    ):
        locals()[_name] = getattr(base.WarehouseTests, _name)


@unittest.skipUnless(
    os.environ.get("WAREHOUSE_TEST_PG_DSN"), "PostgreSQL suite requires an explicit test DSN"
)
class PostgresTsdTests(TsdBehavior, unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = pgbase.PostgresWarehouseTests.setUp
    tearDown = pgbase.PostgresWarehouseTests.tearDown
    for _name in (
        "user",
        "act",
        "state",
        "doc",
        "receive",
        "order",
        "reserve",
        "pick",
        "ship",
        "total",
    ):
        locals()[_name] = getattr(base.WarehouseTests, _name)


if __name__ == "__main__":
    unittest.main()
