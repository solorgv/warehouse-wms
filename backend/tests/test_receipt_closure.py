import json, unittest, os, hashlib, sqlite3
from concurrent.futures import ThreadPoolExecutor
import test_system as base
import test_postgres as pgbase
from app.db import one, records, uid, dec, dumps
from app.service import AppError
from app.receipt_closure import read, snapshot, render
from app.inbound import detail, full_ready


class ClosureBehavior:
    def user(self, name):
        with self.db.connect() as c:
            return self.svc.parse_user(one(c, "SELECT * FROM users WHERE username=?", (name,)))

    def doc(self, ident):
        with self.db.connect() as c:
            r = one(c, "SELECT * FROM documents WHERE id=?", (ident,))
            r["body"] = json.loads(r["body"])
            return r

    def make(self, plan="100", actual="97", qc=False, key="bulk"):
        ident = self.act(
            "receipt.create",
            owner_id="owner_main",
            warehouse_id="wh_main",
            lines=[{"product_id": self.ids[key], "quantity": plan}],
            inbound={"quality_required": qc},
        )["id"]
        if actual:
            self.post(ident, actual, key=key)
        return ident

    def post(self, ident, amount, key="bulk", **extra):
        return self.act(
            "receipt.post",
            self.user("receiver"),
            id=ident,
            lines=[
                {
                    "product_id": self.ids[key],
                    "quantity": amount,
                    "location_id": self.loc,
                    **({"lot": "WEIGHT-LOT"} if key == "weight" else {}),
                    **extra,
                }
            ],
        )

    def request(self, ident, actor=None, **extra):
        return self.act(
            "receipt.close.request",
            actor or self.user("receiver"),
            id=ident,
            version=self.doc(ident)["version"],
            reason="Физически принята вся приехавшая часть",
            physical_confirmed=True,
            **extra,
        )

    def decision(self, ident, act, action="approve", actor=None, **extra):
        row = read(self.svc, self.admin, act)
        return self.act(
            "receipt.close." + action,
            actor or self.user("chief"),
            **{
                "id": ident,
                "version": self.doc(ident)["version"],
                "closure_id": act,
                "closure_version": row["version"],
                "reason": "Согласовано после сверки документов",
                **extra,
            },
        )

    def denied(self, fn, code=None):
        with self.assertRaises(AppError) as result:
            fn()
        if code:
            self.assertEqual(result.exception.code, code)

    def ledger(self):
        with self.db.connect() as c:
            return (
                records(c, "SELECT * FROM stock ORDER BY id"),
                records(c, "SELECT * FROM movements ORDER BY id"),
                records(c, "SELECT * FROM charges ORDER BY id"),
            )

    def test_example_100_94_good_3_bad_3_missing_without_stock_changes(self):
        ident = self.make(actual="94")
        self.post(ident, "3", quality="defective", state="quarantine")
        before = self.ledger()
        act = self.request(ident)["closure_id"]
        row = read(self.svc, self.admin, act)
        line = row["snapshot"]["lines"][0]
        self.assertEqual(
            [line[k] for k in ("planned", "received", "useful", "defective", "shortage")],
            ["100", "97", "94", "3", "3"],
        )
        self.assertEqual(self.doc(ident)["body"]["inbound"]["stage"], "closure_review")
        self.decision(ident, act)
        self.assertEqual(before, self.ledger())
        doc = self.doc(ident)
        self.assertEqual(doc["status"], "completed")
        self.assertEqual(doc["body"]["posted"][self.ids["bulk"]], "97")
        with self.db.connect() as c:
            self.assertTrue(full_ready(c, doc, doc["body"]))

    def test_qc_is_required_and_classified_by_original_receipt(self):
        ident = self.make(qc=True)
        self.denied(lambda: self.request(ident), "QC_PENDING")
        d = detail(self.svc, self.admin, ident)
        item = d["qc_items"][0]
        self.act(
            "receipt.qc",
            self.user("quality"),
            id=ident,
            version=d["version"],
            reason="Контроль принятой части",
            decisions=[{"id": item["id"], "quantity": "94", "quality": "useful", "state": "stock"}],
        )
        self.denied(lambda: self.request(ident), "QC_PENDING")
        d = detail(self.svc, self.admin, ident)
        self.act(
            "receipt.qc",
            self.user("quality"),
            id=ident,
            version=d["version"],
            reason="Повреждены три единицы",
            decisions=[
                {"id": item["id"], "quantity": "3", "quality": "defective", "state": "quarantine"}
            ],
        )
        act = self.request(ident)["closure_id"]
        line = read(self.svc, self.admin, act)["snapshot"]["lines"][0]
        self.assertEqual((line["useful"], line["defective"]), ("94", "3"))
        self.decision(ident, act)

    def test_self_approval_even_admin_is_blocked(self):
        ident = self.make()
        act = self.request(ident, actor=self.admin)["closure_id"]
        self.denied(
            lambda: self.decision(ident, act, actor=self.admin), "INDEPENDENT_APPROVAL_REQUIRED"
        )

    def test_client_owner_can_approve_own_receipt(self):
        ident = self.make()
        act = self.request(ident)["closure_id"]
        self.decision(ident, act, actor=self.user("owner"))
        self.assertEqual(self.doc(ident)["status"], "completed")

    def test_unprivileged_client_and_warehouse_scope_are_enforced(self):
        ident = self.make()
        self.denied(lambda: self.request(ident, actor=self.user("client_operator")))
        act = self.request(ident)["closure_id"]
        self.denied(lambda: self.decision(ident, act, actor=self.user("receiver")))
        with self.db.connect() as c:
            c.execute(
                "UPDATE users SET warehouses=? WHERE username=?", (dumps(["foreign_wh"]), "chief")
            )
        self.denied(lambda: self.decision(ident, act), "FORBIDDEN_CONTEXT")

    def test_foreign_client_cannot_download_or_approve(self):
        ident = self.make()
        act = self.request(ident)["closure_id"]
        with self.db.connect() as c:
            c.execute("UPDATE users SET owners=? WHERE username=?", (dumps(["foreign"]), "owner"))
        self.denied(lambda: read(self.svc, self.user("owner"), act), "FORBIDDEN_CONTEXT")
        self.denied(
            lambda: self.decision(ident, act, actor=self.user("owner")), "FORBIDDEN_CONTEXT"
        )

    def test_reject_restores_receiving_and_allows_final_delivery(self):
        ident = self.make()
        act = self.request(ident)["closure_id"]
        self.decision(ident, act, "reject")
        self.assertEqual(self.doc(ident)["status"], "partial")
        self.post(ident, "3")
        self.assertEqual(self.doc(ident)["status"], "completed")
        self.assertEqual(read(self.svc, self.admin, act)["status"], "rejected")

    def test_only_requester_can_withdraw(self):
        ident = self.make()
        act = self.request(ident)["closure_id"]
        self.denied(lambda: self.decision(ident, act, "withdraw", actor=self.admin))
        self.decision(ident, act, "withdraw", actor=self.user("receiver"))
        self.post(ident, "3")

    def test_pending_blocks_post_qc_hold_tsd_and_unknown(self):
        ident = self.make()
        self.request(ident)
        self.denied(lambda: self.post(ident, "1"))
        self.denied(
            lambda: self.act(
                "receipt.hold", id=ident, version=self.doc(ident)["version"], reason="Пауза"
            ),
            "CLOSURE_PENDING",
        )
        self.denied(
            lambda: self.act("tsd.open", self.user("receiver"), kind="receipt", document_id=ident)
        )
        self.denied(
            lambda: self.act(
                "unknown.receive",
                owner_id="owner_main",
                warehouse_id="wh_main",
                receipt_id=ident,
                quantity="1",
                description="Вложение",
                location_id=self.loc,
                location_barcode="A-01-01",
            )
        )

    def test_unposted_scans_block_closure(self):
        ident = self.make()
        sid = self.act("tsd.open", self.user("receiver"), kind="receipt", document_id=ident)["id"]
        self.act(
            "tsd.receipt.add",
            self.user("receiver"),
            id=sid,
            version=1,
            product_id=self.ids["bulk"],
            barcode="CODE-bulk",
            quantity="1",
            location_id=self.loc,
            location_barcode="A-01-01",
        )
        self.denied(lambda: self.request(ident), "PHYSICAL_SCAN_EXISTS")

    def test_unknown_blocks_and_converted_facts_are_included(self):
        ident = self.make()
        item = self.act(
            "unknown.receive",
            owner_id="owner_main",
            warehouse_id="wh_main",
            receipt_id=ident,
            quantity="1",
            description="Вложение",
            location_id=self.loc,
            location_barcode="A-01-01",
        )["id"]
        self.denied(lambda: self.request(ident), "UNKNOWN_PENDING")
        self.act(
            "unknown.propose",
            self.user("owner"),
            id=item,
            version=1,
            reason="Клиент опознал",
            lines=[{"product_id": self.ids["bulk"], "quantity": "1"}],
        )
        with self.db.connect() as c:
            number = one(c, "SELECT number FROM unknown_items WHERE id=?", (item,))["number"]
        self.act(
            "unknown.post",
            id=item,
            version=2,
            reason="Разместили товар",
            source_barcode="A-01-01",
            barcode=number,
            location_id=self.loc,
            location_barcode="A-01-01",
        )
        act = self.request(ident)["closure_id"]
        self.assertEqual(read(self.svc, self.admin, act)["snapshot"]["lines"][0]["received"], "98")
        self.decision(ident, act)
        self.denied(
            lambda: self.act(
                "unknown.reverse",
                id=item,
                version=3,
                reason="Отмена размещения",
                source_barcode="A-01-01",
                barcode=number,
                location_id=self.loc,
                location_barcode="A-01-01",
            ),
            "CLOSURE_FINAL",
        )

    def test_reversed_unknown_is_not_counted(self):
        ident = self.make()
        item = self.act(
            "unknown.receive",
            owner_id="owner_main",
            warehouse_id="wh_main",
            receipt_id=ident,
            quantity="1",
            description="Вложение",
            location_id=self.loc,
            location_barcode="A-01-01",
        )["id"]
        self.act(
            "unknown.propose",
            self.user("owner"),
            id=item,
            version=1,
            reason="Клиент опознал",
            lines=[{"product_id": self.ids["bulk"], "quantity": "1"}],
        )
        with self.db.connect() as c:
            number = one(c, "SELECT number FROM unknown_items WHERE id=?", (item,))["number"]
        self.act(
            "unknown.post",
            id=item,
            version=2,
            reason="Разместили товар",
            source_barcode="A-01-01",
            barcode=number,
            location_id=self.loc,
            location_barcode="A-01-01",
        )
        self.act(
            "unknown.reverse",
            id=item,
            version=3,
            reason="Обнаружена ошибка",
            source_barcode="A-01-01",
            barcode=number,
            location_id=self.loc,
            location_barcode="A-01-01",
        )
        with self.db.connect() as c:
            doc = one(c, "SELECT * FROM documents WHERE id=?", (ident,))
            self.assertEqual(snapshot(self.svc, c, self.admin, doc)["lines"][0]["received"], "97")

    def test_version_conflict_and_two_approvers_one_winner(self):
        ident = self.make()
        act = self.request(ident)["closure_id"]
        v = self.doc(ident)["version"]
        self.denied(lambda: self.decision(ident, act, version=v - 1), "VERSION_CONFLICT")
        u = self.user("chief")
        a = self.admin

        def decide(user):
            try:
                return self.act(
                    "receipt.close.approve",
                    user,
                    id=ident,
                    version=v,
                    closure_id=act,
                    closure_version=1,
                    reason="Параллельное согласование",
                )["ok"]
            except AppError:
                return False

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(decide, [u, a])), 1)

    def test_request_retry_is_idempotent_and_approval_emits_real_fact(self):
        ident = self.make()
        payload = {
            "action": "receipt.close.request",
            "command_id": uid("cmd_"),
            "id": ident,
            "version": self.doc(ident)["version"],
            "reason": "Сверили физический приход",
            "physical_confirmed": True,
        }
        user = self.user("receiver")
        a = self.svc.act(user, payload)
        b = self.svc.act(user, payload)
        self.assertEqual(a, b)
        self.decision(ident, a["closure_id"])
        state = self.svc.state(self.admin)
        event = next(e for e in state["outbox"] if e["kind"] == "goods_supply_final")
        self.assertTrue(event["body"]["final"])
        self.assertFalse(event["body"]["stock_moved"])
        self.assertEqual(event["body"]["posted"][self.ids["bulk"]], "97")
        self.assertEqual(event["body"]["discrepancies"][0]["shortage"], "3")

    def test_fractional_shortage_keeps_units_and_marks(self):
        ident = self.make(plan="2.5", actual="1.75", key="weight")
        act = self.request(ident)["closure_id"]
        line = read(self.svc, self.admin, act)["snapshot"]["lines"][0]
        self.assertEqual(line["shortage"], "0.75")
        self.assertEqual(line["product"]["unit"], "кг")
        self.decision(ident, act)

    def test_serials_and_full_marks_in_act(self):
        ident = self.make(plan="2", actual=None, key="marked")
        raw = "010460000000000021SERIAL\x1d91DEMO\x1d92NOTLEGAL"
        self.post(ident, "1", key="marked", serials=[{"serial": "SERIAL", "mark_raw": raw}])
        act = self.request(ident)["closure_id"]
        row = read(self.svc, self.admin, act)
        self.assertEqual(row["snapshot"]["physical_facts"][0]["mark_raw"], raw)
        self.decision(ident, act)

    def test_snapshot_checksum_and_catalogue_stability(self):
        ident = self.make()
        act = self.request(ident)["closure_id"]
        row = read(self.svc, self.admin, act)
        self.assertEqual(hashlib.sha256(dumps(row["snapshot"]).encode()).hexdigest(), row["sha256"])
        self.act(
            "product.profile",
            id=self.ids["bulk"],
            version=1,
            profile={"manufacturer": "Новое название", "tnved_code": "9999999999"},
        )
        self.decision(ident, act)
        self.assertEqual(row["sha256"], read(self.svc, self.admin, act)["sha256"])
        self.assertEqual(row["snapshot"], read(self.svc, self.admin, act)["snapshot"])

    def test_snapshot_and_history_immutable_in_database(self):
        ident = self.make()
        act = self.request(ident)["closure_id"]
        with self.assertRaises(Exception):
            with self.db.connect() as c:
                c.execute("UPDATE receipt_closures SET snapshot=? WHERE id=?", ("{}", act))
        with self.assertRaises(Exception):
            with self.db.connect() as c:
                c.execute("DELETE FROM receipt_closures WHERE id=?", (act,))

    def test_requires_actual_work_confirmation_and_shortage(self):
        ident = self.make(actual=None)
        self.denied(lambda: self.request(ident))
        ident = self.make()
        self.denied(
            lambda: self.act(
                "receipt.close.request",
                self.user("receiver"),
                id=ident,
                version=self.doc(ident)["version"],
                reason="Нет подтверждения",
                physical_confirmed=False,
            )
        )

    def test_act_html_escapes_user_content(self):
        ident = self.make()
        act = self.request(ident)["closure_id"]
        row = read(self.svc, self.admin, act)
        row["reason"] = "<script>attack()</script>"
        output = render(row)
        self.assertNotIn("<script>", output)
        self.assertIn("&lt;script&gt;", output)


class ReceiptClosureTests(ClosureBehavior, unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = base.WarehouseTests.setUp
    tearDown = base.WarehouseTests.tearDown
    act = base.WarehouseTests.act


@unittest.skipUnless(
    os.environ.get("WAREHOUSE_TEST_PG_DSN"), "PostgreSQL suite requires an explicit test DSN"
)
class PostgresReceiptClosureTests(ClosureBehavior, unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = pgbase.PostgresWarehouseTests.setUp
    tearDown = pgbase.PostgresWarehouseTests.tearDown
    act = base.WarehouseTests.act
