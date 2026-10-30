import unittest, tempfile, shutil, json, sqlite3, threading, sys, http.client
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.db import Database, one, records, uid, dec, password_hash, dumps, now
from app.service import Service, AppError
from app.roles import ROLES
from app.server import Server


class WarehouseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.TemporaryDirectory()
        cls.template = Path(cls.root.name) / "template.sqlite"
        db = Database(cls.template)
        svc = Service(db)
        svc.setup({"username": "admin", "password": "TestPassword123!"})
        a = svc.login("admin", "TestPassword123!")[2]
        with db.connect() as c:
            for role in ROLES:
                if role != "admin":
                    c.execute(
                        "INSERT INTO users VALUES(?,?,?,?,?,?,?,?,?)",
                        (
                            "u_" + role,
                            role,
                            role,
                            role,
                            password_hash("TestPassword123!"),
                            dumps(["owner_main"])
                            if role.startswith("client") or role == "owner"
                            else "[]",
                            dumps(["wh_main"])
                            if role.startswith("client") or role == "owner"
                            else "[]",
                            1,
                            now(),
                        ),
                    )
            c.execute("INSERT INTO owners VALUES(?,?,?)", ("foreign", "Чужой клиент", "FOREIGN"))
            c.execute(
                "INSERT INTO warehouses VALUES(?,?,?,?)",
                ("foreign_wh", "Чужой склад", "FOREIGN", ""),
            )

        def act(action, **d):
            return svc.act(a, {"action": action, "command_id": uid(), **d})

        cls.ids = {}
        for k, t, unit in [
            ("bulk", "bulk", "шт"),
            ("lot", "lot", "шт"),
            ("serial", "serial", "шт"),
            ("marked", "marked", "шт"),
            ("weight", "lot", "кг"),
        ]:
            cls.ids[k] = act(
                "product.save",
                owner_id="owner_main",
                sku=k,
                name=k,
                tracking=t,
                unit=unit,
                barcodes=["CODE-" + k],
                expiry_required=k == "lot",
                min_days=10 if k == "lot" else 0,
            )["id"]
        cls.ids["foreign"] = act("product.save", owner_id="foreign", sku="foreign", name="Foreign")[
            "id"
        ]

    @classmethod
    def tearDownClass(cls):
        cls.root.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        path = Path(self.temp.name) / "test.sqlite"
        Database(self.template).backup(path)
        self.db = Database(path)
        self.svc = Service(self.db)
        with self.db.connect() as c:
            self.admin = self.svc.parse_user(one(c, "SELECT * FROM users WHERE username='admin'"))
            self.loc = one(c, "SELECT id FROM locations WHERE code='A-01-01'")["id"]
            self.pack = one(c, "SELECT id FROM locations WHERE code='PACK-01'")["id"]

    def tearDown(self):
        self.temp.cleanup()

    def user(self, role):
        with self.db.connect() as c:
            return self.svc.parse_user(one(c, "SELECT * FROM users WHERE role=?", (role,)))

    def act(self, action, u=None, **d):
        return self.svc.act(u or self.admin, {"action": action, "command_id": uid("cmd_"), **d})

    def state(self, u=None):
        return self.svc.state(u or self.admin)

    def doc(self, id):
        return next(d for d in self.state()["documents"] if d["id"] == id)

    def receive(self, key="bulk", quantity="10", **attrs):
        line = {"product_id": self.ids[key], "quantity": quantity, "location_id": self.loc, **attrs}
        d = self.act("receipt.create", owner_id="owner_main", warehouse_id="wh_main", lines=[line])[
            "id"
        ]
        self.act("receipt.post", id=d, lines=[line])
        return d

    def order(self, quantity="2", key="bulk", **other):
        return self.act(
            "order.create",
            owner_id="owner_main",
            warehouse_id="wh_main",
            lines=[{"product_id": self.ids[key], "quantity": quantity}],
            **other,
        )["id"]

    def reserve(self, order):
        return self.act("order.reserve", id=order)

    def pick(self, order):
        result = self.reserve(order)
        tid = result["task_id"]
        u = self.user("picker")
        self.act("task.claim", u, id=tid)
        for _ in range(100):
            st = self.state()
            t = next(t for t in st["tasks"] if t["id"] == tid)
            line = next((l for l in t["body"]["lines"] if not l.get("done")), None)
            if not line:
                return tid
            stock = next(s for s in st["stock"] if s["id"] == line["stock_id"])
            p = next(p for p in st["products"] if p["id"] == line["product_id"])
            locations = {l["id"]: l["code"] for l in st["locations"]}
            code = (
                locations[stock["location_id"]]
                if not line.get("source_verified")
                else (stock["mark_raw"] or stock["serial"] or p["sku"])
                if dec(line["confirmed"]) < dec(line["quantity"])
                else locations[line["destination_id"]]
            )
            self.act("task.scan", u, id=tid, version=t["version"], lease=t["lease"], barcode=code)
        self.fail("Task did not finish")

    def ship(self, order, scans=None):
        self.pick(order)
        p = self.act(
            "order.pack",
            self.user("packer"),
            id=order,
            weight_g="550",
            scans=scans or ["bulk", "bulk"],
        )
        self.act("parcel.verify", self.user("packer"), id=p["id"], barcode=p["barcode"])
        self.act("order.ship", self.user("loader"), id=order)
        return p

    def total(self, key="bulk"):
        return sum(
            (dec(s["quantity"]) for s in self.state()["stock"] if s["product_id"] == self.ids[key]),
            dec(0),
        )

    def test_full_receipt_pick_pack_ship_return(self):
        self.receive()
        order = self.order()
        parcel = self.ship(order)
        self.assertEqual(self.doc(order)["status"], "shipped")
        self.assertEqual(self.total(), 8)
        ret = self.act(
            "return.create",
            owner_id="owner_main",
            warehouse_id="wh_main",
            order_id=order,
            lines=[{"product_id": self.ids["bulk"], "quantity": "1"}],
        )["id"]
        from app.returns import page

        def advance(action, **values):
            return self.act(
                action,
                id=ret,
                version=page(self.svc, self.admin, ret)["document"]["version"],
                **values,
            )

        advance(
            "return.arrive",
            barcode=page(self.svc, self.admin, ret)["case"]["return_barcode"],
            physical_received=True,
            packaging_state="intact",
        )
        advance("return.open")
        advance("return.scan", barcode="bulk", quantity="1")
        advance("return.submit", physical_complete=True)
        advance(
            "return.post",
            quality_decisions={x["id"]: "useful" for x in page(self.svc, self.admin, ret)["scans"]},
        )
        self.assertEqual(self.total(), 9)
        self.assertTrue(self.state()["outbox"])

    def test_idempotency(self):
        payload = {
            "action": "order.create",
            "command_id": "same-command-123",
            "owner_id": "owner_main",
            "warehouse_id": "wh_main",
            "lines": [{"product_id": self.ids["bulk"], "quantity": "1"}],
        }
        a = self.svc.act(self.admin, payload)
        b = self.svc.act(self.admin, payload)
        self.assertEqual(a, b)
        self.assertEqual(len(self.state()["documents"]), 1)
        with self.assertRaises(AppError):
            self.svc.act(self.admin, {**payload, "reference": "changed"})

    def test_insufficient_stock_no_partial_reservation(self):
        self.receive(quantity="1")
        order = self.order(quantity="2")
        self.assertEqual(self.reserve(order)["status"], "waiting")
        self.assertEqual(self.state()["reservations"], [])
        self.assertEqual(self.total(), 1)

    def test_two_orders_cannot_overreserve(self):
        self.receive(quantity="3")
        a = self.order()
        b = self.order()
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(self.reserve, [a, b]))
        self.assertEqual(sorted(r["status"] for r in results), ["picking", "waiting"])
        self.assertEqual(sum(dec(r["quantity"]) for r in self.state()["reservations"]), 2)

    def test_client_scope(self):
        u = self.user("owner")
        self.assertEqual([p["owner_id"] for p in self.state(u)["products"]], ["owner_main"] * 5)
        with self.assertRaises(AppError):
            self.act(
                "product.save", u, id=self.ids["foreign"], owner_id="foreign", sku="bad", name="bad"
            )

    def test_client_cannot_grant_internal_role(self):
        with self.assertRaises(AppError):
            self.act(
                "user.save",
                self.user("owner"),
                username="attack",
                name="Bad",
                password="TestPassword123!",
                role="admin",
                owners=["owner_main"],
                warehouses=["wh_main"],
            )

    def test_client_cannot_expand_context(self):
        with self.assertRaises(AppError):
            self.act(
                "user.save",
                self.user("owner"),
                username="attack",
                name="Bad",
                password="TestPassword123!",
                role="owner",
                owners=["foreign"],
                warehouses=["wh_main"],
            )

    def test_role_denials(self):
        for role in ROLES:
            if role != "admin":
                with self.subTest(role=role), self.assertRaises(AppError):
                    self.act("owner.create", self.user(role), name="X", code="X")

    def test_read_only_role_cannot_move(self):
        self.receive()
        s = self.state()["stock"][0]
        for role in ["client_viewer", "auditor", "picker", "finance"]:
            with self.subTest(role=role), self.assertRaises(AppError):
                self.act(
                    "stock.move", self.user(role), id=s["id"], quantity="1", location_id=self.pack
                )

    def test_expired_session_and_revoked_permission(self):
        token, _, u = self.svc.login("picker", "TestPassword123!")
        self.assertIsNotNone(self.svc.auth(token))
        with self.db.connect() as c:
            c.execute("UPDATE users SET active=0 WHERE id=?", (u["id"],))
        self.assertIsNone(self.svc.auth(token))
        with self.assertRaises(AppError):
            self.act("task.claim", u, id="not-real")

    def test_wrong_scan_rolls_back(self):
        self.receive()
        o = self.order()
        tid = self.reserve(o)["task_id"]
        u = self.user("picker")
        self.act("task.claim", u, id=tid)
        t = self.state()["tasks"][0]
        before = self.total()
        events = len(self.state()["events"])
        with self.assertRaises(AppError):
            self.act(
                "task.scan", u, id=tid, lease=t["lease"], version=t["version"], barcode="WRONG"
            )
        self.assertEqual(self.total(), before)
        self.assertEqual(len(self.state()["events"]), events)

    def test_stale_task_version(self):
        self.receive()
        tid = self.reserve(self.order())["task_id"]
        u = self.user("picker")
        self.act("task.claim", u, id=tid)
        t = self.state()["tasks"][0]
        d = {"id": tid, "lease": t["lease"], "version": t["version"], "barcode": "A-01-01"}
        self.act("task.scan", u, **d)
        with self.assertRaises(AppError):
            self.act("task.scan", u, **d)

    def test_task_exclusive_claim(self):
        self.receive()
        tid = self.reserve(self.order())["task_id"]
        self.act("task.claim", self.user("picker"), id=tid)
        with self.assertRaises(AppError):
            self.act("task.claim", self.admin, id=tid)

    def test_receiver_cannot_pick(self):
        self.receive()
        tid = self.reserve(self.order())["task_id"]
        with self.assertRaises(AppError):
            self.act("task.claim", self.user("receiver"), id=tid)

    def test_cancel_before_pick_frees_reservation(self):
        self.receive()
        o = self.order()
        self.reserve(o)
        self.act("order.cancel", id=o)
        self.assertEqual(self.state()["reservations"], [])
        self.assertEqual(self.doc(o)["status"], "canceled")

    def test_cancel_after_pick_requires_physical_reverse(self):
        self.receive()
        o = self.order()
        self.pick(o)
        self.act("order.cancel", id=o)
        self.assertEqual(self.doc(o)["status"], "cancel_requested")
        self.assertTrue(self.state()["reservations"])
        self.assertEqual(self.total(), 10)

    def test_label_required_for_shipping(self):
        self.receive()
        o = self.order()
        self.pick(o)
        self.act("order.pack", id=o, verify_all=True, weight_g=300)
        with self.assertRaises(AppError):
            self.act("order.ship", id=o)

    def test_packer_cannot_skip_scan_verification(self):
        self.receive()
        o = self.order()
        self.pick(o)
        with self.assertRaises(AppError):
            self.act("order.pack", self.user("packer"), id=o, verify_all=True, weight_g=300)

    def test_fefo_and_minimum_remaining_life(self):
        self.receive(
            "lot", "4", lot="later", expiry=(date.today() + timedelta(days=80)).isoformat()
        )
        self.receive(
            "lot", "3", lot="early", expiry=(date.today() + timedelta(days=20)).isoformat()
        )
        self.receive("lot", "8", lot="bad", expiry=(date.today() + timedelta(days=2)).isoformat())
        o = self.order("2", "lot")
        self.reserve(o)
        r = self.state()["reservations"][0]
        s = next(s for s in self.state()["stock"] if s["id"] == r["stock_id"])
        self.assertEqual(s["lot"], "early")
        self.assertEqual(
            next(s for s in self.state()["stock"] if s["lot"] == "bad")["available"], "0"
        )

    def test_lot_required(self):
        with self.assertRaises(AppError):
            self.receive("weight", "2")

    def test_weight_fraction_supported(self):
        self.receive("weight", "2.375", lot="W")
        self.assertEqual(self.total("weight"), dec("2.375"))

    def test_fractional_pieces_rejected(self):
        with self.assertRaises(AppError):
            self.receive("bulk", "1.5")

    def test_unique_serial(self):
        self.receive("serial", "1", serials=["SN1"])
        with self.assertRaises(AppError):
            self.receive("serial", "1", serials=["SN1"])
        self.assertEqual(self.total("serial"), 1)

    def test_mark_full_code_required(self):
        with self.assertRaises(AppError):
            self.receive("marked", "1", serials=["SN1"])
        self.receive(
            "marked",
            "1",
            serials=[{"serial": "SN1", "mark_raw": "010123456789012321SN1\x1d91TEST"}],
        )
        self.assertEqual(self.total("marked"), 1)

    def test_reserved_stock_cannot_be_moved(self):
        self.receive("bulk", "2")
        self.reserve(self.order())
        s = self.state()["stock"][0]
        with self.assertRaises(AppError):
            self.act("stock.move", id=s["id"], quantity=1, location_id=self.pack)

    def test_quarantine_not_reserved(self):
        self.receive()
        s = self.state()["stock"][0]
        self.act(
            "stock.quality",
            id=s["id"],
            quantity=10,
            quality="defective",
            state="quarantine",
            reason="Осмотр",
        )
        self.assertEqual(self.reserve(self.order())["status"], "waiting")

    def test_whole_box_long_storage_and_restore(self):
        self.receive("bulk", "10", lpn="BOX1")
        s = self.state()["stock"][0]
        self.act("stock.long", id=s["id"], quantity="1", location_id=self.loc)
        active = [s for s in self.state()["stock"] if dec(s["quantity"]) > 0]
        self.assertEqual(active[0]["state"], "long_storage")
        self.assertEqual(active[0]["quantity"], "10")
        self.act("stock.restore", id=active[0]["id"], location_id=self.loc)
        self.assertEqual(self.total(), 10)

    def test_location_capacity_atomic_rollback(self):
        p = self.state()["products"][0]
        self.act("product.save", **{**p, "weight_g": "1000"})
        self.act(
            "location.save", id=self.loc, warehouse_id="wh_main", code="A-01-01", max_weight="1"
        )
        with self.assertRaises(AppError):
            self.receive("bulk", "2")
        self.assertEqual(self.total(), 0)

    def test_inventory_separation_of_duties(self):
        self.receive()
        ident = self.act(
            "inventory.create", owner_id="owner_main", warehouse_id="wh_main", location_id=self.loc
        )["id"]
        line = self.doc(ident)["body"]["lines"][0]
        self.act("inventory.count", id=ident, counts={line["stock_id"]: "9"})
        with self.assertRaises(AppError):
            self.act("inventory.approve", id=ident)
        self.act("inventory.approve", self.user("chief"), id=ident)
        self.assertEqual(self.doc(ident)["status"], "completed")
        self.assertEqual(
            sum(dec(s["quantity"]) for s in self.state()["stock"] if s["state"] == "stock"), 9
        )

    def test_blind_count_hides_expected(self):
        self.receive()
        ident = self.act(
            "inventory.create", owner_id="owner_main", warehouse_id="wh_main", location_id=self.loc
        )["id"]
        d = next(d for d in self.state(self.user("counter"))["documents"] if d["id"] == ident)
        self.assertNotIn("expected", d["body"]["lines"][0])
        self.assertEqual(self.state(self.user("counter"))["stock"], [])

    def test_count_snapshot_conflict(self):
        self.receive()
        ident = self.act(
            "inventory.create", owner_id="owner_main", warehouse_id="wh_main", location_id=self.loc
        )["id"]
        line = self.doc(ident)["body"]["lines"][0]
        self.act("inventory.count", self.user("counter"), id=ident, counts={line["stock_id"]: "9"})
        self.receive(quantity="1")
        with self.assertRaises(AppError):
            self.act("inventory.approve", id=ident)

    def test_duplicate_lines_reserve_once(self):
        self.receive()
        o = self.act(
            "order.create",
            owner_id="owner_main",
            warehouse_id="wh_main",
            lines=[
                {"product_id": self.ids["bulk"], "quantity": "1"},
                {"product_id": self.ids["bulk"], "quantity": "1"},
            ],
        )["id"]
        self.pick(o)
        self.assertEqual(self.doc(o)["status"], "picked")
        self.assertEqual(sum(dec(r["quantity"]) for r in self.state()["reservations"]), 2)

    def test_fbo_freeze(self):
        self.receive()
        o = self.order(model="FBO")
        self.pick(o)
        r = self.act("order.pack", id=o, verify_all=True, weight_g=500, boxes=2)
        self.assertEqual(r["status"], "waiting_fbo")
        with self.assertRaises(AppError):
            self.act("order.ship", id=o)
        with self.assertRaises(AppError):
            self.act("fbo.complete", id=o, codes=["SAME", "SAME"])
        self.act("fbo.complete", id=o, codes=["FBO1", "FBO2"])
        self.assertEqual(self.doc(o)["status"], "packed")

    def test_bill_event_once(self):
        self.act("tariff.save", service="receipt", name="Приёмка", rate="4")
        self.receive(quantity="3")
        self.assertEqual(self.state()["charges"][0]["amount"], "12.00")

    def test_audit_immutable(self):
        self.receive()
        with self.db.connect() as c:
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute("DELETE FROM events")
        with self.db.connect() as c:
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute("UPDATE movements SET quantity='0'")

    def test_claim_permission_cannot_close_service(self):
        d = self.act(
            "document.create",
            kind="service",
            owner_id="owner_main",
            warehouse_id="wh_main",
            title="Service",
        )["id"]
        with self.assertRaises(AppError):
            self.act("claim.resolve", self.user("owner"), id=d)

    def test_all_roles_state_has_no_secrets(self):
        for role in ROLES:
            with self.subTest(role=role):
                s = self.state(self.user(role))
                self.assertNotIn("password", s["user"])
                self.assertNotIn("csrf", s["user"])
                self.assertTrue(all("password" not in u for u in s["users"]))

    def test_http_csrf_login_export_and_backup(self):
        server = Server(
            ("127.0.0.1", 0), self.db, Path(__file__).resolve().parents[2] / "build/web"
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port)
        try:
            conn.request(
                "POST",
                "/api/login",
                dumps({"username": "admin", "password": "TestPassword123!"}),
                {"Content-Type": "application/json"},
            )
            r = conn.getresponse()
            cookie = r.getheader("Set-Cookie").split(";")[0]
            csrf = json.loads(r.read())["csrf"]
            self.assertEqual(r.status, 200)
            conn.request(
                "POST",
                "/api/command",
                dumps(
                    {"action": "owner.create", "command_id": "http-test", "name": "x", "code": "x"}
                ),
                {"Content-Type": "application/json", "Cookie": cookie},
            )
            r = conn.getresponse()
            r.read()
            self.assertEqual(r.status, 403)
            conn.request(
                "POST",
                "/api/command",
                dumps(
                    {"action": "owner.create", "command_id": "http-test", "name": "x", "code": "x"}
                ),
                {"Content-Type": "application/json", "Cookie": cookie, "X-CSRF-Token": csrf},
            )
            r = conn.getresponse()
            r.read()
            self.assertEqual(r.status, 200)
            conn.request("GET", "/api/backup", headers={"Cookie": cookie})
            r = conn.getresponse()
            self.assertTrue(r.read().startswith(b"SQLite format 3"))
            self.assertEqual(r.status, 200)
        finally:
            conn.close()
            server.shutdown()
            server.server_close()
            thread.join()

    def test_csv_import_atomic(self):
        result = self.act(
            "product.import.preview",
            owner_id="owner_main",
            text="sku;name;tracking;unit;barcodes\nCSV1;Импорт;bulk;шт;100|101",
        )
        self.assertEqual(result["valid"], 1)
        self.assertFalse(any(p["sku"] == "CSV1" for p in self.state()["products"]))
        self.act(
            "product.import",
            owner_id="owner_main",
            text="sku;name;tracking;unit;barcodes\nCSV1;Импорт;bulk;шт;100|101",
        )
        self.assertTrue(any(p["sku"] == "CSV1" for p in self.state()["products"]))
        with self.assertRaises(AppError):
            self.act(
                "product.import",
                owner_id="owner_main",
                text="sku;name;tracking\nCSV2;Правильный;bulk\nCSV3;Ошибка;UNKNOWN",
            )
        self.assertFalse(any(p["sku"] == "CSV2" for p in self.state()["products"]))

    def test_attachment_scope(self):
        import base64

        d = self.order()
        r = self.act(
            "file.attach",
            document_id=d,
            name="test.txt",
            mime="text/plain",
            data=base64.b64encode(b"test").decode(),
        )
        self.assertEqual(self.state()["attachments"][0]["id"], r["id"])
        with self.assertRaises(AppError):
            self.act(
                "file.attach",
                self.user("client_viewer"),
                document_id=d,
                name="bad.txt",
                data="dGVzdA==",
            )

    def test_replenishment_task_holds_stock(self):
        self.receive()
        s = self.state()["stock"][0]
        r = self.act(
            "stock.task", id=s["id"], quantity="3", location_id=self.pack, reason="Пополнение"
        )
        self.assertEqual(len(self.state()["reservations"]), 1)
        t = next(t for t in self.state()["tasks"] if t["id"] == r["task_id"])
        self.assertEqual(t["kind"], "move")
        self.assertEqual(self.total(), 10)

    def test_batch_release(self):
        self.receive()
        a = self.order()
        b = self.order()
        r = self.act("order.release_batch", ids=[a, b])
        self.assertEqual(len(r["results"]), 2)
        self.assertTrue(all(x["status"] == "picking" for x in r["results"]))

    def test_kit_assembly_and_disassembly(self):
        self.receive()
        kit = self.act(
            "product.save",
            owner_id="owner_main",
            sku="KIT",
            name="Комплект",
            type="kit",
            bom=[{"product_id": self.ids["bulk"], "quantity": "2"}],
        )["id"]
        self.act(
            "kit.assemble",
            product_id=kit,
            warehouse_id="wh_main",
            location_id=self.loc,
            quantity="2",
        )
        self.assertEqual(self.total(), 6)
        s = next(s for s in self.state()["stock"] if s["product_id"] == kit)
        self.act("kit.disassemble", id=s["id"], quantity="1", location_id=self.loc)
        self.assertEqual(self.total(), 8)

    def test_cycle_in_kit_bom_rejected(self):
        a = self.act("product.save", owner_id="owner_main", sku="KA", name="A", type="kit")["id"]
        b = self.act(
            "product.save",
            owner_id="owner_main",
            sku="KB",
            name="B",
            type="kit",
            bom=[{"product_id": a, "quantity": "1"}],
        )["id"]
        with self.assertRaises(AppError):
            self.act(
                "product.save",
                id=a,
                owner_id="owner_main",
                sku="KA",
                name="A",
                type="kit",
                bom=[{"product_id": b, "quantity": "1"}],
            )

    def forward_order(self, codes=None, owner="owner_main"):
        return self.act(
            "order.create",
            owner_id=owner,
            warehouse_id="wh_main",
            model="forward",
            incoming_parcels=codes or ["IN-A", "IN-B"],
        )["id"]

    def arrive(self, order, code, **kw):
        return self.act(
            "parcel.arrive",
            self.user("receiver"),
            id=order,
            barcode=code,
            location_id=self.loc,
            location_barcode="A-01-01",
            **kw,
        )

    def parcel_task(self, order, kind="parcel_pick"):
        return next(
            t for t in self.state()["tasks"] if t["document_id"] == order and t["kind"] == kind
        )

    def complete_parcel_task(self, order, kind="parcel_pick"):
        t = self.parcel_task(order, kind)
        user = self.user("picker")
        self.act("task.claim", user, id=t["id"])
        for _ in range(100):
            st = self.state()
            t = next(x for x in st["tasks"] if x["id"] == t["id"])
            line = next((x for x in t["body"]["lines"] if not x.get("done")), None)
            if not line:
                return
            parcel = next(x for x in st["incoming_parcels"] if x["id"] == line["parcel_id"])
            locations = {l["id"]: l["code"] for l in st["locations"]}
            code = (
                locations[parcel["location_id"]]
                if not line.get("source_verified")
                else parcel["barcode"]
                if line["confirmed"] == "0"
                else locations[line["destination_id"]]
            )
            self.act(
                "task.scan", user, id=t["id"], lease=t["lease"], version=t["version"], barcode=code
            )
        self.fail("Parcel task did not finish")

    def test_video_first_parcel_waits_with_address(self):
        order = self.forward_order()
        r = self.arrive(order, "IN-A")
        self.assertEqual(r["status"], "waiting_arrival")
        row = next(r for r in self.state()["incoming_parcels"] if r["barcode"] == "IN-A")
        self.assertEqual(row["location_id"], self.loc)
        self.assertEqual(self.state()["parcels"], [])

    def test_video_last_arrival_does_not_pack(self):
        order = self.forward_order()
        self.arrive(order, "IN-A")
        self.arrive(order, "IN-B")
        self.assertEqual(self.doc(order)["status"], "consolidation_ready")
        self.assertEqual(self.parcel_task(order)["status"], "queued")
        self.assertEqual(self.state()["parcels"], [])
        with self.assertRaises(AppError):
            self.act("order.pack", id=order, verify_all=True, weight_g=1000)

    def test_video_arrival_requires_physical_address_scan(self):
        order = self.forward_order()
        with self.assertRaises(AppError):
            self.act(
                "parcel.arrive",
                id=order,
                barcode="IN-A",
                location_id=self.loc,
                location_barcode="WRONG",
            )
        self.assertTrue(all(r["status"] == "expected" for r in self.state()["incoming_parcels"]))

    def test_video_duplicate_arrival_rejected(self):
        order = self.forward_order()
        self.arrive(order, "IN-A")
        with self.assertRaises(AppError):
            self.arrive(order, "IN-A")
        self.assertEqual(
            len([r for r in self.state()["incoming_parcels"] if r["status"] == "stored"]), 1
        )

    def test_video_incoming_code_cannot_bind_two_active_orders(self):
        self.forward_order()
        with self.assertRaises(AppError):
            self.forward_order(["IN-A", "IN-C"])
        self.assertEqual(len(self.state()["documents"]), 1)

    def test_video_consolidation_full_cycle(self):
        order = self.forward_order()
        self.arrive(order, "IN-A")
        self.arrive(order, "IN-B")
        self.complete_parcel_task(order)
        self.assertEqual(self.doc(order)["status"], "consolidated")
        parcel = self.act(
            "order.pack", self.user("packer"), id=order, weight_g="1230", scans=["IN-A", "IN-B"]
        )
        self.act("parcel.verify", self.user("packer"), id=parcel["id"], barcode=parcel["barcode"])
        self.act("order.ship", self.user("loader"), id=order)
        self.assertEqual(self.doc(order)["status"], "shipped")
        self.assertTrue(all(r["status"] == "shipped" for r in self.state()["incoming_parcels"]))
        self.assertEqual(self.state()["stock"], [])

    def test_video_consolidation_scans_exact_composition(self):
        order = self.forward_order()
        self.arrive(order, "IN-A")
        self.arrive(order, "IN-B")
        self.complete_parcel_task(order)
        with self.assertRaises(AppError):
            self.act(
                "order.pack", self.user("packer"), id=order, weight_g=1000, scans=["IN-A", "IN-A"]
            )
        self.assertEqual(self.state()["parcels"], [])

    def test_video_cancel_requires_reverse_of_physical_parcels(self):
        order = self.forward_order()
        self.arrive(order, "IN-A")
        self.act("order.cancel", id=order, reason="Отмена")
        self.assertEqual(self.doc(order)["status"], "cancel_requested")
        self.complete_parcel_task(order, "parcel_reverse")
        self.assertEqual(self.doc(order)["status"], "canceled")
        row = next(r for r in self.state()["incoming_parcels"] if r["barcode"] == "IN-A")
        self.assertEqual(row["status"], "released")
        self.assertEqual(
            next(l for l in self.state()["locations"] if l["id"] == row["location_id"])["kind"],
            "returns",
        )

    def test_video_reverse_allows_reassignment_after_cancel(self):
        order = self.forward_order()
        self.arrive(order, "IN-A")
        self.act("order.cancel", id=order, reason="Отмена")
        self.complete_parcel_task(order, "parcel_reverse")
        new = self.forward_order()
        self.assertNotEqual(order, new)
        self.assertTrue(all(r["order_id"] == new for r in self.state()["incoming_parcels"]))

    def test_video_cell_owner_separation(self):
        self.receive()
        line = {"product_id": self.ids["foreign"], "quantity": "1", "location_id": self.loc}
        doc = self.act("receipt.create", owner_id="foreign", warehouse_id="wh_main", lines=[line])[
            "id"
        ]
        with self.assertRaises(AppError):
            self.act("receipt.post", id=doc, lines=[line])
        self.assertEqual(self.total(), 10)

    def test_video_shared_receiving_buffer_keeps_owners_separate(self):
        self.receive()
        line = {"product_id": self.ids["foreign"], "quantity": "1", "location_id": self.pack}
        doc = self.act("receipt.create", owner_id="foreign", warehouse_id="wh_main", lines=[line])[
            "id"
        ]
        self.act("receipt.post", id=doc, lines=[line])
        self.assertEqual(len({r["owner_id"] for r in self.state()["stock"]}), 2)

    def test_video_incoming_scope(self):
        order = self.forward_order(owner="foreign")
        self.assertTrue(self.state()["incoming_parcels"])
        self.assertEqual(self.state(self.user("owner"))["incoming_parcels"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
