import json, os, sqlite3, unittest
from concurrent.futures import ThreadPoolExecutor
import test_system as base
import test_postgres as pgbase
from app.db import one, records, dumps, uid, dec
from app.service import AppError
from app.inventory import detail, read_act


class InventoryBehavior:
    def plan(self, locations=None, **data):
        return self.act(
            "inventory.plan",
            owner_id="owner_main",
            warehouse_id="wh_main",
            location_ids=locations or [self.loc],
            reason="Учебная инвентаризация",
            **data,
        )["id"]

    def command(self, ident, action, actor=None, **values):
        return self.act(action, actor, id=ident, version=self.doc(ident)["version"], **values)

    def claim(self, ident, actor=None):
        return self.command(ident, "inventory.round.claim", actor or self.user("counter"))

    def select(self, ident, code="A-01-01", actor=None):
        return self.command(
            ident, "inventory.location.select", actor or self.user("counter"), barcode=code
        )

    def scan(self, ident, quantity="1", key="bulk", actor=None, **attrs):
        return self.command(
            ident,
            "inventory.scan",
            actor or self.user("counter"),
            product_id=self.ids[key],
            barcode="CODE-" + key,
            quantity=quantity,
            **attrs,
        )

    def finish(self, ident, actor=None):
        return self.command(
            ident,
            "inventory.location.finish",
            actor or self.user("counter"),
            physical_complete=True,
        )

    def submit(self, ident, actor=None):
        return self.command(ident, "inventory.round.submit", actor or self.user("counter"))

    def approve(self, ident, actor=None):
        return self.command(
            ident, "inventory.approve", actor, reason="Независимое решение по проверке"
        )

    def count(self, ident, quantity=None, actor=None, key="bulk", **attrs):
        self.claim(ident, actor)
        self.select(ident, actor=actor)
        if quantity is not None:
            self.scan(ident, quantity, key, actor=actor, **attrs)
        self.finish(ident, actor)
        return self.submit(ident, actor)

    def deny(self, fn, code=None):
        with self.assertRaises(AppError) as result:
            fn()
        if code:
            self.assertEqual(result.exception.code, code)

    def empty(self, code="EMPTY-01", zone="Инвентаризация"):
        return self.act(
            "location.save", warehouse_id="wh_main", code=code, zone=zone, kind="storage"
        )["id"]

    def test_empty_addresses_are_scanned_and_confirmed_without_creating_stock(self):
        empty = self.empty()
        ident = self.plan([self.loc, empty])
        self.claim(ident)
        self.select(ident)
        self.finish(ident)
        self.deny(lambda: self.submit(ident), "INVENTORY_INCOMPLETE")
        self.select(ident, "EMPTY-01")
        self.finish(ident)
        self.submit(ident)
        self.approve(ident)
        self.assertEqual(self.total(), 0)
        record = read_act(self.svc, self.admin, self.doc(ident)["body"]["act_id"])
        self.assertEqual(record["snapshot"]["comparison"], [])
        self.assertEqual(len(record["snapshot"]["scopes"]), 2)

    def test_matching_blind_count_does_not_change_stock_or_charges(self):
        self.receive(quantity="3")
        ident = self.plan()
        counter = self.user("counter")
        self.count(ident, "3")
        blind = detail(self.svc, counter, ident)
        self.assertTrue(blind["blind"])
        self.assertIsNone(blind["comparison"])
        self.assertEqual(blind["previous_rounds"], [])
        self.assertEqual(self.total(), 3)
        self.approve(ident)
        self.assertEqual(self.total(), 3)
        self.assertEqual(self.doc(ident)["status"], "completed")
        self.assertFalse(
            any(
                x["action"] == "inventory.scan" and "quantity" in x["details"]
                for x in self.state()["events"]
            )
        )

    def test_expected_and_previous_results_never_enter_public_document_body(self):
        self.receive(quantity="11")
        ident = self.plan()
        doc = next(x for x in self.state(self.user("counter"))["documents"] if x["id"] == ident)
        self.assertNotIn("expected", dumps(doc["body"]))
        self.assertEqual(doc["body"]["lines"], [])
        self.assertFalse(detail(self.svc, self.user("counter"), ident)["scans"])

    def test_threshold_requires_independent_second_round_and_separate_approval(self):
        self.receive(quantity="3")
        ident = self.plan()
        self.count(ident, "2")
        self.deny(lambda: self.approve(ident), "INDEPENDENT_RECOUNT_REQUIRED")
        self.command(ident, "inventory.recount", reason="Повторная независимая проверка")
        self.deny(lambda: self.claim(ident), "RECOUNT_NOT_INDEPENDENT")
        chief = self.user("chief")
        self.claim(ident, chief)
        blind = detail(self.svc, chief, ident)
        self.assertTrue(blind["blind"])
        self.assertIsNone(blind["comparison"])
        self.assertEqual(blind["previous_rounds"], [])
        self.select(ident, actor=chief)
        self.scan(ident, "3", actor=chief)
        self.finish(ident, chief)
        self.submit(ident, chief)
        self.deny(lambda: self.approve(ident, chief), "SEPARATION_OF_DUTIES")
        self.approve(ident)
        self.assertEqual(self.total(), 3)

    def test_user_who_read_first_result_cannot_be_independent_counter(self):
        self.receive(quantity="2")
        ident = self.plan()
        self.count(ident, "1")
        chief = self.user("chief")
        detail(self.svc, chief, ident)
        self.command(ident, "inventory.recount", reason="Нужна независимость")
        self.deny(lambda: self.claim(ident, chief), "RECOUNT_RESULT_DISCLOSED")

    def test_manager_view_of_pending_recount_is_recorded_as_disclosure(self):
        self.receive(quantity="2")
        ident = self.plan()
        self.count(ident, "1")
        self.command(ident, "inventory.recount", reason="Повторный раунд")
        chief = self.user("chief")
        detail(self.svc, chief, ident)
        self.deny(lambda: self.claim(ident, chief), "RECOUNT_RESULT_DISCLOSED")

    def test_blocking_mode_prevents_receipt_moves_reserve_and_releases_on_cancel(self):
        self.receive(quantity="3")
        ident = self.plan()
        self.deny(lambda: self.receive(quantity="1"), "INVENTORY_LOCKED")
        stock = next(s for s in self.state()["stock"] if s["product_id"] == self.ids["bulk"])
        self.assertEqual(stock["available"], "0")
        self.deny(
            lambda: self.act("stock.move", id=stock["id"], quantity="1", location_id=self.pack),
            "INVENTORY_LOCKED",
        )
        self.deny(
            lambda: self.act("stock.task", id=stock["id"], quantity="1", location_id=self.pack),
            "INVENTORY_LOCKED",
        )
        order = self.order("1")
        self.assertEqual(self.reserve(order)["status"], "waiting")
        self.command(ident, "inventory.cancel", reason="Возобновляем работу")
        self.receive(quantity="1")
        self.assertEqual(self.reserve(order)["status"], "picking")

    def test_control_mode_detects_zero_net_movement_by_stock_version(self):
        self.receive(quantity="3")
        ident = self.plan(mode="control")
        self.claim(ident)
        self.select(ident)
        self.scan(ident, "3")
        self.finish(ident)
        stock = next(
            s
            for s in self.state()["stock"]
            if s["product_id"] == self.ids["bulk"] and dec(s["quantity"]) > 0
        )
        self.act("stock.move", id=stock["id"], quantity="1", location_id=self.pack)
        other = next(
            s
            for s in self.state()["stock"]
            if s["product_id"] == self.ids["bulk"] and s["location_id"] == self.pack
        )
        self.act("stock.move", id=other["id"], quantity="1", location_id=self.loc)
        self.deny(lambda: self.submit(ident), "INVENTORY_SNAPSHOT_CHANGED")
        self.assertEqual(self.total(), 3)

    def test_control_mode_detects_a_new_stock_row_in_previously_empty_scope(self):
        ident = self.plan(mode="control")
        self.claim(ident)
        self.select(ident)
        self.finish(ident)
        self.receive(quantity="1")
        self.deny(lambda: self.submit(ident), "INVENTORY_SNAPSHOT_CHANGED")

    def test_missing_goods_remain_owned_in_virtual_quarantine(self):
        self.receive(quantity="3")
        ident = self.plan(recount_threshold="10")
        self.count(ident, "2")
        self.approve(ident)
        self.assertEqual(self.total(), 3)
        virtual = next(
            s
            for s in self.state()["stock"]
            if s["product_id"] == self.ids["bulk"] and s["state"] == "quarantine"
        )
        self.assertEqual(virtual["quantity"], "1")
        self.deny(
            lambda: self.act("stock.move", id=virtual["id"], quantity="1", location_id=self.loc),
            "INVENTORY_MISSING_RECONCILIATION",
        )
        self.assertEqual(
            sum(
                dec(s["quantity"])
                for s in self.state()["stock"]
                if s["product_id"] == self.ids["bulk"] and s["state"] == "stock"
            ),
            2,
        )

    def test_found_missing_goods_recover_existing_ownership_without_new_receipt(self):
        self.receive(quantity="3")
        first = self.plan(recount_threshold="10")
        self.count(first, "2")
        self.approve(first)
        second = self.plan(recount_threshold="10")
        self.count(second, "3")
        self.approve(second)
        self.assertEqual(self.total(), 3)
        with self.db.connect() as c:
            self.assertEqual(one(c, "SELECT remaining FROM inventory_missing")["remaining"], "0")
        act = read_act(self.svc, self.admin, self.doc(second)["body"]["act_id"])
        self.assertTrue(any(a["kind"] == "recovered_missing" for a in act["snapshot"]["actions"]))
        self.assertFalse(
            any(a["kind"] == "surplus_to_quarantine" for a in act["snapshot"]["actions"])
        )

    def test_goods_found_in_another_counted_address_are_moved_not_duplicated(self):
        self.receive(quantity="3")
        other = self.empty()
        ident = self.plan([self.loc, other], recount_threshold="10")
        self.claim(ident)
        self.select(ident)
        self.finish(ident)
        self.select(ident, "EMPTY-01")
        self.scan(ident, "3")
        self.finish(ident)
        self.submit(ident)
        self.approve(ident)
        self.assertEqual(self.total(), 3)
        actual = next(
            s
            for s in self.state()["stock"]
            if s["product_id"] == self.ids["bulk"] and s["location_id"] == other
        )
        self.assertEqual(actual["quantity"], "3")

    def test_surplus_is_quarantined_and_cannot_become_immediately_sellable(self):
        ident = self.plan(recount_threshold="10")
        self.count(ident, "2")
        self.approve(ident)
        stock = next(s for s in self.state()["stock"] if s["product_id"] == self.ids["bulk"])
        self.assertEqual(stock["state"], "quarantine")
        self.assertEqual(stock["available"], "0")

    def test_shortage_cannot_take_reserved_goods_and_approval_rolls_back(self):
        self.receive(quantity="3")
        order = self.order("3")
        self.reserve(order)
        ident = self.plan(mode="control", recount_threshold="10")
        self.count(ident, "2")
        self.deny(lambda: self.approve(ident), "INSUFFICIENT_STOCK")
        self.assertEqual(self.doc(ident)["status"], "review")
        self.assertEqual(self.total(), 3)
        with self.db.connect() as c:
            self.assertFalse(one(c, "SELECT id FROM inventory_acts WHERE inventory_id=?", (ident,)))

    def test_blocking_inventory_rejects_existing_reservations(self):
        self.receive()
        self.reserve(self.order())
        self.deny(lambda: self.plan(), "INVENTORY_RESERVATIONS")

    def test_handover_preserves_scans_fences_old_counter_and_needs_confirmation(self):
        self.receive(quantity="2")
        ident = self.plan()
        counter = self.user("counter")
        chief = self.user("chief")
        self.claim(ident)
        self.select(ident)
        self.scan(ident)
        self.deny(
            lambda: self.command(
                ident,
                "inventory.round.handover",
                user_id=chief["id"],
                reason="Передача",
                physical_confirmed=False,
            )
        )
        self.command(
            ident,
            "inventory.round.handover",
            user_id=chief["id"],
            reason="Передача области смене",
            physical_confirmed=True,
        )
        self.deny(lambda: self.scan(ident), "INVENTORY_CUSTODY")
        self.assertEqual(len(detail(self.svc, chief, ident)["scans"]), 1)
        self.scan(ident, actor=chief)
        self.finish(ident, chief)
        self.submit(ident, chief)
        self.approve(ident)
        self.assertEqual(self.total(), 2)

    def test_stale_and_duplicate_scan_commands_do_not_double_count(self):
        ident = self.plan(recount_threshold="10")
        self.claim(ident)
        self.select(ident)
        counter = self.user("counter")
        v = self.doc(ident)["version"]
        payload = {
            "action": "inventory.scan",
            "command_id": uid("cmd_"),
            "id": ident,
            "version": v,
            "product_id": self.ids["bulk"],
            "barcode": "CODE-bulk",
            "quantity": "2",
        }
        a = self.svc.act(counter, payload)
        self.assertEqual(a, self.svc.act(counter, payload))
        self.deny(
            lambda: self.act(
                "inventory.scan",
                counter,
                **{k: v for k, v in payload.items() if k not in ("action", "command_id")},
            ),
            "VERSION_CONFLICT",
        )
        self.assertEqual(len(detail(self.svc, counter, ident)["scans"]), 1)

    def test_serial_full_mark_and_duplicate_across_addresses(self):
        raw = "010460000000000021INV-1\x1d91DEMO\x1d92FULL"
        self.receive(key="marked", quantity="1", serials=[{"serial": "INV-1", "mark_raw": raw}])
        other = self.empty()
        ident = self.plan([self.loc, other])
        self.claim(ident)
        self.select(ident)
        self.scan(ident, key="marked", serial="INV-1", mark_raw=raw, serial_barcode=raw)
        self.finish(ident)
        self.select(ident, "EMPTY-01")
        self.deny(
            lambda: self.scan(
                ident, key="marked", serial="INV-1", mark_raw=raw, serial_barcode=raw
            ),
            "DUPLICATE_SCAN",
        )
        self.finish(ident)
        self.submit(ident)
        self.approve(ident)
        record = read_act(self.svc, self.admin, self.doc(ident)["body"]["act_id"])
        self.assertEqual(record["snapshot"]["rounds"][0]["scans"][0]["analytics"]["mark_raw"], raw)

    def test_fractional_lot_counts_and_wrong_piece_fraction_are_checked(self):
        ident = self.plan(recount_threshold="10")
        self.claim(ident)
        self.select(ident)
        self.deny(lambda: self.scan(ident, "0.25"))
        self.scan(ident, "0.25", key="weight", lot="WEIGHT")
        self.scan(ident, "0.5", key="weight", lot="WEIGHT")
        self.finish(ident)
        self.submit(ident)
        self.approve(ident)
        self.assertEqual(self.total("weight"), dec("0.75"))

    def test_scan_requires_address_and_valid_goods_barcode(self):
        ident = self.plan()
        self.claim(ident)
        self.deny(lambda: self.scan(ident))
        self.deny(lambda: self.select(ident, "FOREIGN"), "WRONG_BARCODE")
        self.select(ident)
        self.deny(
            lambda: self.command(
                ident,
                "inventory.scan",
                self.user("counter"),
                product_id=self.ids["bulk"],
                barcode="A-01-01",
                quantity="1",
            ),
            "WRONG_BARCODE",
        )

    def test_void_keeps_original_evidence_and_reopen_requires_address_scan(self):
        ident = self.plan()
        self.claim(ident)
        self.select(ident)
        self.scan(ident)
        scan = detail(self.svc, self.user("counter"), ident)["scans"][0]
        self.finish(ident)
        self.deny(
            lambda: self.command(
                ident,
                "inventory.scan.void",
                self.user("counter"),
                scan_id=scan["id"],
                reason="Ошибка",
            )
        )
        self.command(
            ident,
            "inventory.location.reopen",
            self.user("counter"),
            location_id=self.loc,
            barcode="A-01-01",
            reason="Исправление количества",
        )
        self.command(
            ident,
            "inventory.scan.void",
            self.user("counter"),
            scan_id=scan["id"],
            reason="Чужой товар был записан ошибочно",
        )
        self.finish(ident)
        self.submit(ident)
        self.approve(ident)
        record = read_act(self.svc, self.admin, self.doc(ident)["body"]["act_id"])
        self.assertEqual(record["snapshot"]["rounds"][0]["scans"][0]["quantity"], "1")
        self.assertTrue(record["snapshot"]["rounds"][0]["scans"][0]["voided"])
        self.assertEqual(self.total(), 0)

    def test_plan_scope_and_read_act_permissions(self):
        ident = self.plan()
        self.count(ident)
        self.approve(ident)
        self.deny(
            lambda: read_act(self.svc, self.user("counter"), self.doc(ident)["body"]["act_id"])
        )
        user = self.user("counter")
        with self.db.connect() as c:
            c.execute(
                "UPDATE users SET warehouses=? WHERE id=?", (dumps(["foreign_wh"]), user["id"])
            )
        self.deny(lambda: detail(self.svc, user, ident), "FORBIDDEN_CONTEXT")
        self.deny(
            lambda: self.act(
                "inventory.plan",
                self.user("counter"),
                owner_id="owner_main",
                warehouse_id="wh_main",
                location_ids=[self.loc],
                reason="Нет права",
            )
        )

    def test_legacy_count_cannot_close_an_advanced_round(self):
        ident = self.plan()
        self.deny(
            lambda: self.act("inventory.count", self.user("counter"), id=ident, counts={}),
            "INVENTORY_ROUND_REQUIRED",
        )
        self.assertEqual(self.doc(ident)["status"], "counting")

    def test_inventory_scopes_scans_and_final_act_are_immutable(self):
        ident = self.plan(recount_threshold="10")
        self.count(ident, "1")
        self.approve(ident)
        with self.db.connect() as c:
            scan = one(c, "SELECT id FROM inventory_scans")["id"]
            act = one(c, "SELECT id FROM inventory_acts")["id"]
        for sql, args in [
            ("UPDATE inventory_scopes SET snapshot=? WHERE inventory_id=?", ("{}", ident)),
            ("DELETE FROM inventory_scopes WHERE inventory_id=?", (ident,)),
            ("UPDATE inventory_scans SET quantity=? WHERE id=?", ("10", scan)),
            ("DELETE FROM inventory_scans WHERE id=?", (scan,)),
            ("UPDATE inventory_acts SET snapshot=? WHERE id=?", ("{}", act)),
            ("DELETE FROM inventory_acts WHERE id=?", (act,)),
        ]:
            with self.assertRaises(sqlite3.IntegrityError):
                with self.db.connect() as c:
                    c.execute(sql, args)

    def test_concurrent_claim_has_one_counter(self):
        ident = self.plan()
        v = self.doc(ident)["version"]
        users = [self.user("counter"), self.user("chief")]

        def claim(user):
            try:
                self.act("inventory.round.claim", user, id=ident, version=v)
                return True
            except AppError:
                return False

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(claim, users)), 1)

    def test_canceled_inventory_retains_scans_and_releases_empty_scope(self):
        ident = self.plan()
        self.claim(ident)
        self.select(ident)
        self.scan(ident)
        self.command(ident, "inventory.cancel", reason="Отменяем с сохранением свидетельств")
        self.assertEqual(len(detail(self.svc, self.user("counter"), ident)["scans"]), 1)
        self.assertEqual(self.total(), 0)
        self.receive(quantity="1")

    def test_product_revision_change_blocks_submission(self):
        ident = self.plan()
        self.claim(ident)
        self.select(ident)
        self.scan(ident)
        self.finish(ident)
        self.act(
            "product.profile", id=self.ids["bulk"], version=1, profile={"manufacturer": "Изменён"}
        )
        self.deny(lambda: self.submit(ident), "INVENTORY_PRODUCT_CHANGED")

    def test_unknown_arrival_cannot_bypass_empty_address_lock(self):
        ident = self.plan()
        self.deny(
            lambda: self.act(
                "unknown.receive",
                owner_id="owner_main",
                warehouse_id="wh_main",
                location_id=self.loc,
                location_barcode="A-01-01",
                quantity="1",
                description="Неизвестный товар",
            ),
            "INVENTORY_LOCKED",
        )

    def test_fake_json_inventory_token_does_not_bypass_receipt_lock(self):
        ident = self.plan()
        line = {
            "product_id": self.ids["serial"],
            "quantity": "1",
            "location_id": self.loc,
            "serials": [{"serial": "FAKE-INV", "inventory_id": ident}],
        }
        receipt = self.act(
            "receipt.create", owner_id="owner_main", warehouse_id="wh_main", lines=[line]
        )["id"]
        self.deny(lambda: self.act("receipt.post", id=receipt, lines=[line]), "INVENTORY_LOCKED")

    def test_selective_control_count_ignores_unselected_sku_but_rejects_its_scan(self):
        self.receive(quantity="2")
        self.receive(key="weight", quantity="0.5", lot="L")
        ident = self.plan(mode="control", product_ids=[self.ids["bulk"]])
        self.claim(ident)
        self.select(ident)
        self.deny(
            lambda: self.scan(ident, "0.5", key="weight", lot="L"), "INVENTORY_OUTSIDE_SELECTION"
        )
        self.scan(ident, "2")
        self.receive(key="weight", quantity="0.5", lot="L")
        self.finish(ident)
        self.submit(ident)
        self.approve(ident)
        self.assertEqual(self.total(), 2)
        self.assertEqual(self.total("weight"), 1)

    def test_lot_filter_only_counts_the_selected_batch(self):
        self.receive(key="weight", quantity="0.5", lot="L1")
        self.receive(key="weight", quantity="0.75", lot="L2")
        ident = self.plan(product_ids=[self.ids["weight"]], lot_filter="L1")
        self.claim(ident)
        self.select(ident)
        self.deny(
            lambda: self.scan(ident, "0.75", key="weight", lot="L2"), "INVENTORY_OUTSIDE_SELECTION"
        )
        self.scan(ident, "0.5", key="weight", lot="L1")
        self.finish(ident)
        self.submit(ident)
        self.approve(ident)
        record = read_act(self.svc, self.admin, self.doc(ident)["body"]["act_id"])
        self.assertEqual(len(record["snapshot"]["comparison"]), 1)
        self.assertEqual(record["snapshot"]["comparison"][0]["analytics"]["lot"], "L1")

    def test_round_photo_is_hidden_from_independent_counter_and_fixed_in_act(self):
        import io, base64
        from PIL import Image
        from app.media import read

        out = io.BytesIO()
        Image.new("RGB", (12, 12), "green").save(out, "PNG")
        self.receive(quantity="2")
        ident = self.plan()
        counter = self.user("counter")
        chief = self.user("chief")
        self.claim(ident)
        self.select(ident)
        self.scan(ident, "1")
        photo = self.command(
            ident,
            "inventory.photo",
            counter,
            name="Пересчёт.png",
            data=base64.b64encode(out.getvalue()).decode(),
        )
        first = detail(self.svc, counter, ident)["photos"][0]
        self.assertEqual(first["name"], "Пересчёт.png")
        self.finish(ident)
        self.submit(ident)
        self.command(ident, "inventory.recount", reason="Независимая проверка")
        self.claim(ident, chief)
        self.assertEqual(detail(self.svc, chief, ident)["photos"], [])
        self.deny(lambda: read(self.svc, chief, first["id"]), "BLIND_ROUND_PROTECTED")
        self.select(ident, actor=chief)
        self.scan(ident, "2", actor=chief)
        self.finish(ident, chief)
        self.submit(ident, chief)
        self.approve(ident)
        act = read_act(self.svc, self.admin, self.doc(ident)["body"]["act_id"])
        self.assertEqual(act["snapshot"]["rounds"][0]["photos"][0]["id"], first["id"])
        blob, _, _ = read(self.svc, self.admin, first["id"])
        self.assertEqual(blob, out.getvalue())
        self.deny(
            lambda: self.act(
                "media.upload",
                entity_type="document",
                entity_id=ident,
                name="Общий результат.png",
                data=base64.b64encode(out.getvalue()).decode(),
            ),
            "INVENTORY_ROUND_REQUIRED",
        )


class InventoryTests(InventoryBehavior, unittest.TestCase):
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
class PostgresInventoryTests(InventoryTests):
    setUp = pgbase.PostgresWarehouseTests.setUp
    tearDown = pgbase.PostgresWarehouseTests.tearDown
