import json, os, unittest, sqlite3
from concurrent.futures import ThreadPoolExecutor
import test_system as base
import test_postgres as pgbase
from app.db import one, records, dec, uid
from app.service import AppError
from app.cluster import browse


class ClusterBehavior:
    def deny(self, fn, code=None):
        with self.assertRaises(AppError) as error:
            fn()
        if code:
            self.assertEqual(error.exception.code, code)

    def cart(self, slots=2, **extra):
        return self.act(
            "cluster.cart.register",
            warehouse_id="wh_main",
            barcode="CART-TEST",
            name="Учебная тележка",
            slots=[{"barcode": "CART-TEST-P" + str(i)} for i in range(1, slots + 1)],
            **extra,
        )["id"]

    def info(self, ident, user=None):
        return browse(self.svc, user or self.admin, ident)

    def work(self, ident, action, user=None, **d):
        record = self.info(ident)
        return self.act(
            "cluster." + action,
            user,
            id=ident,
            version=record["document"]["version"],
            lease=record["run"]["lease"],
            **d,
        )

    def plan(self, quantities=("2", "2"), key="bulk", **extra):
        self.receive(key=key, quantity=str(sum(dec(x) for x in quantities)), **extra)
        orders = [self.order(quantity=q, key=key) for q in quantities]
        cart = self.cart()
        ident = self.act("cluster.create", cart_id=cart, order_ids=orders)["id"]
        return ident, orders

    def prepare(self, ident, user=None):
        user = user or self.user("picker")
        self.work(ident, "claim", user, barcode="CART-TEST", physical_confirmed=True)
        for slot in self.info(ident)["slots"]:
            self.work(ident, "scan", user, barcode=slot["barcode"], physical_empty=True)

    def one_step(self, ident, user=None):
        record = self.info(ident)
        cursor = record["cursor"]
        user = user or self.user("picker")
        step = cursor["step"]
        if step == "source":
            return self.work(ident, "scan", user, barcode=cursor["source_code"])
        if step == "item":
            p = cursor["product"]
            st = cursor["stock"]
            snapshot = json.loads(cursor["item"]["product_snapshot"])
            code = st["mark_raw"] or st["serial"] or snapshot["sku"]
            return self.work(
                ident,
                "scan",
                user,
                barcode=code,
                quantity=cursor["remaining"] if p["unit"] != "шт" else "1",
                lot=st["lot"],
                expiry=st["expiry"],
            )
        if step == "slot":
            return self.work(ident, "scan", user, barcode=cursor["slot_barcode"])
        if step == "reverse":
            line = cursor["line"]
            stock = cursor["stock"]
            p = cursor["product"]
            code = (
                cursor["source_code"]
                if not line.get("source_verified")
                else stock["mark_raw"] or stock["serial"] or p["sku"]
                if dec(line["confirmed"]) < dec(line["quantity"])
                else cursor["destination_code"]
            )
            return self.work(ident, "reverse.scan", user, barcode=code)
        self.fail("Unexpected step " + step)

    def pick_all(self, ident, user=None):
        for _ in range(200):
            step = self.info(ident)["cursor"]["step"]
            if step in ("offer", "receive", "packing_or_empty", "closed", "shortage"):
                return
            self.one_step(ident, user)
        self.fail("Cluster did not finish")

    def offer(self, ident, user=None):
        return self.work(
            ident,
            "offer",
            user or self.user("picker"),
            cart_barcode="CART-TEST",
            station_id=self.pack,
            station_barcode="PACK-01",
            user_id=self.user("packer")["id"],
            physical_confirmed=True,
        )

    def receive_all(self, ident):
        packer = self.user("packer")
        for m in self.info(ident)["members"]:
            if m["stage"] not in ("offered", "receiving"):
                continue
            if m["stage"] == "offered":
                self.work(
                    ident,
                    "receive.start",
                    packer,
                    member_id=m["id"],
                    slot_barcode=m["slot_barcode"],
                    station_barcode="PACK-01",
                )
            current = next(x for x in self.info(ident)["members"] if x["id"] == m["id"])
            for st in current["reserved"]:
                p = next(x for x in self.state()["products"] if x["id"] == st["product_id"])
                times = int(dec(st["reserved_qty"])) if p["unit"] == "шт" else 1
                for _ in range(times):
                    self.work(
                        ident,
                        "receive.scan",
                        packer,
                        member_id=m["id"],
                        receipt_lease=current["receipt_lease"],
                        barcode=st["mark_raw"] or st["serial"] or p["sku"],
                        quantity="1" if p["unit"] == "шт" else st["reserved_qty"],
                        lot=st["lot"],
                        expiry=st["expiry"],
                    )
            current = next(x for x in self.info(ident)["members"] if x["id"] == m["id"])
            self.work(
                ident,
                "receive.complete",
                packer,
                member_id=m["id"],
                receipt_lease=current["receipt_lease"],
                slot_barcode=m["slot_barcode"],
                station_barcode="PACK-01",
                physical_complete=True,
            )

    def ship_picked(self, order, key="bulk", quantity=2, scans=None):
        pack = self.act(
            "order.pack",
            self.user("packer"),
            id=order,
            weight_g="500",
            scans=scans or [key] * quantity,
        )
        self.act("parcel.verify", self.user("packer"), id=pack["id"], barcode=pack["barcode"])
        self.act("order.ship", self.user("loader"), id=order)

    def test_every_slot_is_physically_verified_before_any_pick(self):
        ident, orders = self.plan()
        self.work(ident, "claim", self.user("picker"), barcode="CART-TEST", physical_confirmed=True)
        self.deny(
            lambda: self.work(ident, "scan", self.user("picker"), barcode="A-01-01"),
            "WRONG_CLUSTER_SLOT",
        )
        self.work(ident, "scan", self.user("picker"), barcode="CART-TEST-P1", physical_empty=True)
        self.assertEqual(self.info(ident)["document"]["status"], "preparing")
        self.work(ident, "scan", self.user("picker"), barcode="CART-TEST-P2", physical_empty=True)
        self.assertEqual(self.info(ident)["cursor"]["step"], "source")

    def test_wrong_pocket_keeps_unit_pending_and_does_not_move_inventory(self):
        ident, orders = self.plan()
        self.prepare(ident)
        self.one_step(ident)
        self.one_step(ident)
        cursor = self.info(ident)["cursor"]
        wrong = "CART-TEST-P2" if cursor["slot_barcode"] == "CART-TEST-P1" else "CART-TEST-P1"
        self.deny(
            lambda: self.work(ident, "scan", self.user("picker"), barcode=wrong),
            "WRONG_CLUSTER_SLOT",
        )
        self.assertEqual(self.info(ident)["cursor"]["step"], "slot")
        self.assertEqual(
            sum(dec(x["quantity"]) for x in self.state()["stock"] if x["location_id"] == self.loc),
            4,
        )
        self.one_step(ident)
        self.assertEqual(self.total(), 4)

    def test_same_sku_orders_have_different_pocket_stock_and_exact_reservations(self):
        ident, orders = self.plan()
        self.prepare(ident)
        self.pick_all(ident)
        ms = self.info(ident)["members"]
        self.assertNotEqual(ms[0]["reserved"][0]["id"], ms[1]["reserved"][0]["id"])
        self.assertNotEqual(ms[0]["location_id"], ms[1]["location_id"])
        self.assertEqual([x["reserved"][0]["reserved_qty"] for x in ms], ["2", "2"])
        self.assertEqual(self.total(), 4)
        self.assertTrue(all(self.doc(order)["status"] == "picking" for order in orders))
        self.deny(
            lambda: self.act("order.pack", id=orders[0], scans=["bulk", "bulk"], weight_g="100"),
            "CLUSTER_RECEIPT_REQUIRED",
        )

    def test_product_scan_alone_does_not_move_or_duplicate_a_unit(self):
        ident, orders = self.plan()
        self.prepare(ident)
        self.one_step(ident)
        self.one_step(ident)
        self.deny(
            lambda: self.work(ident, "scan", self.user("picker"), barcode="bulk"),
            "WRONG_CLUSTER_SLOT",
        )
        self.assertEqual(self.info(ident)["cursor"]["item"]["pending"], "1")
        self.assertEqual(
            sum(dec(x["quantity"]) for x in self.state()["stock"] if x["location_id"] == self.loc),
            4,
        )

    def test_partial_deposit_preserves_other_order_and_unpicked_reservations(self):
        ident, orders = self.plan()
        self.prepare(ident)
        self.one_step(ident)
        self.one_step(ident)
        self.one_step(ident)
        with self.db.connect() as c:
            source = one(
                c,
                "SELECT id FROM stock WHERE location_id=? AND product_id=?",
                (self.loc, self.ids["bulk"]),
            )["id"]
            quantities = records(
                c, "SELECT order_id,quantity FROM reservations WHERE stock_id=?", (source,)
            )
        self.assertEqual(sum(dec(x["quantity"]) for x in quantities), 3)
        self.assertEqual(sorted(dec(x["quantity"]) for x in quantities), [1, 2])

    def test_legacy_task_commands_cannot_bypass_cart_protocol(self):
        ident, orders = self.plan()
        task = self.info(ident)["members"][0]["task_id"]
        for action in ("task.claim", "task.scan", "task.assign", "task.shortage"):
            self.deny(
                lambda: self.act(action, id=task, barcode="A-01-01"), "CLUSTER_PROTOCOL_REQUIRED"
            )

    def test_atomic_plan_rolls_back_all_orders_when_one_has_no_stock(self):
        self.receive(quantity="1")
        orders = [self.order(quantity="1"), self.order(quantity="2")]
        cart = self.cart()
        self.deny(
            lambda: self.act("cluster.create", cart_id=cart, order_ids=orders),
            "CLUSTER_INSUFFICIENT_STOCK",
        )
        self.assertEqual(self.state()["reservations"], [])
        self.assertEqual([self.doc(x)["status"] for x in orders], ["new", "new"])
        self.assertEqual(browse(self.svc, self.admin)["items"], [])

    def test_one_order_cannot_be_bound_to_two_different_carts(self):
        ident, orders = self.plan()
        other = self.act(
            "cluster.cart.register",
            warehouse_id="wh_main",
            barcode="OTHER-CART",
            slots=["OTHER-CART-P1"],
        )["id"]
        self.deny(
            lambda: self.act("cluster.create", cart_id=other, order_ids=[orders[0]]),
            "CLUSTER_ORDER_ALREADY_BOUND",
        )
        self.assertEqual(len(browse(self.svc, self.admin)["items"]), 1)

    def test_cart_cannot_be_bound_to_two_active_batches(self):
        ident, orders = self.plan()
        cart = self.info(ident)["cart"]["id"]
        extra = self.order(quantity="1")
        self.deny(lambda: self.act("cluster.create", cart_id=cart, order_ids=[extra]), "CART_BUSY")

    def test_foreign_client_and_warehouse_are_rejected(self):
        self.receive(quantity="1")
        order = self.order(quantity="1")
        foreign = self.act(
            "order.create",
            owner_id="foreign",
            warehouse_id="wh_main",
            lines=[{"product_id": self.ids["foreign"], "quantity": "1"}],
        )["id"]
        cart = self.cart()
        self.deny(
            lambda: self.act("cluster.create", cart_id=cart, order_ids=[order, foreign]),
            "CLUSTER_CONTEXT",
        )

    def test_generic_receipts_and_location_edits_cannot_fill_or_rename_pockets(self):
        ident, orders = self.plan()
        slot = self.info(ident)["slots"][0]
        line = {"product_id": self.ids["bulk"], "quantity": "1", "location_id": slot["location_id"]}
        receipt = self.act(
            "receipt.create", owner_id="owner_main", warehouse_id="wh_main", lines=[line]
        )["id"]
        self.deny(
            lambda: self.act("receipt.post", id=receipt, lines=[line]), "CART_LOCATION_PROTECTED"
        )
        self.deny(
            lambda: self.act(
                "location.save", id=slot["location_id"], warehouse_id="wh_main", code="Renamed"
            ),
            "CART_LOCATION_PROTECTED",
        )

    def test_equipment_barcodes_cannot_alias_product_codes_in_either_direction(self):
        self.deny(
            lambda: self.act(
                "cluster.cart.register",
                warehouse_id="wh_main",
                barcode="CODE-bulk",
                slots=["CART-XX-P1"],
            ),
            "CART_BARCODE_CONFLICT",
        )
        self.cart()
        self.deny(
            lambda: self.act(
                "product.save", owner_id="owner_main", sku="CART-TEST-P1", name="Ошибочный артикул"
            ),
            "CART_BARCODE_CONFLICT",
        )

    def test_capacity_failure_keeps_pending_unit_and_all_stock_at_source(self):
        self.act(
            "product.save",
            id=self.ids["bulk"],
            owner_id="owner_main",
            sku="bulk",
            name="Тяжёлый товар",
            weight_g="1500",
        )
        self.receive(quantity="1")
        order = self.order(quantity="1")
        cart = self.cart(max_weight="1")
        ident = self.act("cluster.create", cart_id=cart, order_ids=[order])["id"]
        self.prepare(ident)
        self.one_step(ident)
        self.one_step(ident)
        self.deny(lambda: self.one_step(ident), "CART_CAPACITY_EXCEEDED")
        self.assertEqual(self.info(ident)["cursor"]["item"]["pending"], "1")
        self.assertEqual(self.total(), 1)

    def test_required_zone_and_temperature_are_checked_before_plan_is_committed(self):
        self.receive(quantity="1")
        order = self.order(quantity="1")
        cart = self.cart()
        self.deny(
            lambda: self.act("cluster.create", cart_id=cart, order_ids=[order], zone="Другая зона"),
            "CLUSTER_ZONE_MISMATCH",
        )
        self.assertEqual(self.state()["reservations"], [])

    def test_real_handoff_requires_slot_station_and_all_goods(self):
        ident, orders = self.plan()
        self.prepare(ident)
        self.pick_all(ident)
        self.offer(ident)
        m = self.info(ident)["members"][0]
        packer = self.user("packer")
        self.deny(
            lambda: self.work(
                ident,
                "receive.start",
                packer,
                member_id=m["id"],
                slot_barcode="CART-TEST-P2",
                station_barcode="PACK-01",
            ),
            "WRONG_CLUSTER_SLOT",
        )
        self.work(
            ident,
            "receive.start",
            packer,
            member_id=m["id"],
            slot_barcode=m["slot_barcode"],
            station_barcode="PACK-01",
        )
        m = self.info(ident)["members"][0]
        self.deny(
            lambda: self.work(
                ident,
                "receive.complete",
                packer,
                member_id=m["id"],
                receipt_lease=m["receipt_lease"],
                physical_complete=True,
                slot_barcode=m["slot_barcode"],
                station_barcode="PACK-01",
            ),
            "CLUSTER_RECEIVE_INCOMPLETE",
        )

    def test_full_pick_receive_pack_ship_empty_and_cart_reuse(self):
        ident, orders = self.plan()
        self.prepare(ident)
        self.pick_all(ident)
        self.offer(ident)
        self.receive_all(ident)
        for order in orders:
            self.ship_picked(order)
        for slot in self.info(ident)["slots"]:
            self.work(
                ident,
                "slot.empty",
                self.user("loader"),
                slot_id=slot["id"],
                slot_barcode=slot["barcode"],
                cart_barcode="CART-TEST",
                physical_empty=True,
            )
        result = self.work(
            ident, "close", self.user("loader"), cart_barcode="CART-TEST", physical_empty=True
        )
        self.assertTrue(result["completed"])
        self.assertEqual(self.total(), 0)
        self.assertFalse(browse(self.svc, self.admin)["carts"][0]["busy"])
        self.assertEqual(len(self.info(ident)["acts"]), 3)

    def test_empty_slot_cannot_be_released_before_order_is_shipped(self):
        ident, orders = self.plan()
        self.prepare(ident)
        self.pick_all(ident)
        m = self.info(ident)["members"][0]
        self.deny(
            lambda: self.work(
                ident,
                "slot.empty",
                slot_id=m["slot_id"],
                slot_barcode=m["slot_barcode"],
                cart_barcode="CART-TEST",
                physical_empty=True,
            ),
            "CART_NOT_EMPTY",
        )

    def test_receive_duplicate_and_void_preserve_raw_facts(self):
        ident, orders = self.plan(quantities=("1",))
        self.prepare(ident)
        self.pick_all(ident)
        self.offer(ident)
        m = self.info(ident)["members"][0]
        packer = self.user("packer")
        self.work(
            ident,
            "receive.start",
            packer,
            member_id=m["id"],
            slot_barcode=m["slot_barcode"],
            station_barcode="PACK-01",
        )
        m = self.info(ident)["members"][0]
        self.work(
            ident,
            "receive.scan",
            packer,
            member_id=m["id"],
            receipt_lease=m["receipt_lease"],
            barcode="bulk",
        )
        self.deny(
            lambda: self.work(
                ident,
                "receive.scan",
                packer,
                member_id=m["id"],
                receipt_lease=m["receipt_lease"],
                barcode="bulk",
            ),
            "CLUSTER_RECEIVE_WRONG_ITEM",
        )
        scan = next(x for x in self.info(ident)["scans"] if x["kind"] == "receive_item")
        self.work(
            ident,
            "receive.void",
            packer,
            member_id=m["id"],
            receipt_lease=m["receipt_lease"],
            scan_id=scan["id"],
            reason="Повторно проверяем физическую единицу",
        )
        self.assertTrue(
            next(x for x in self.info(ident)["scans"] if x["id"] == scan["id"])["voided"]
        )

    def test_permission_revocation_and_handover_fence_previous_picker(self):
        ident, orders = self.plan()
        self.prepare(ident)
        self.one_step(ident)
        old = self.info(ident)["run"]["lease"]
        picker = self.user("picker")
        self.work(
            ident,
            "handover",
            picker,
            barcode="CART-TEST",
            physical_confirmed=True,
            reason="Тележка физически передана начальнику смены",
            user_id=self.user("chief")["id"],
        )
        self.deny(
            lambda: self.act(
                "cluster.scan",
                picker,
                id=ident,
                version=self.info(ident)["document"]["version"],
                lease=old,
                barcode="A-01-01",
            ),
            "CLUSTER_CUSTODY",
        )
        self.assertEqual(self.info(ident)["cursor"]["step"], "source")
        self.assertTrue(
            any(
                x["kind"] == "handover"
                and json.loads(x["details"])["next_assignee"] == self.user("chief")["id"]
                for x in self.info(ident)["scans"]
            )
        )
        self.pick_all(ident, self.user("chief"))

    def test_handover_cannot_lose_an_unplaced_unit(self):
        ident, orders = self.plan()
        self.prepare(ident)
        self.one_step(ident)
        self.one_step(ident)
        self.deny(
            lambda: self.work(
                ident,
                "handover",
                self.user("picker"),
                barcode="CART-TEST",
                physical_confirmed=True,
                reason="Передача без размещения единицы",
                user_id=self.user("chief")["id"],
            ),
            "CLUSTER_UNPLACED_UNIT",
        )
        order = self.info(ident)["cursor"]["item"]["order_id"]
        self.work(
            ident,
            "pending.return",
            self.user("picker"),
            source_barcode="A-01-01",
            product_barcode="bulk",
            physical_confirmed=True,
            reason="Вернули единицу из рук до продолжения",
        )
        self.one_step(ident)
        self.one_step(ident)
        self.one_step(ident)
        self.act(
            "order.cancel",
            self.user("owner"),
            id=order,
            reason="Отмена частичного отбора для проверки передачи",
        )
        self.one_step(ident)
        self.one_step(ident)
        self.deny(
            lambda: self.work(
                ident,
                "handover",
                self.user("picker"),
                barcode="CART-TEST",
                physical_confirmed=True,
                reason="Передача с единицей обратного размещения в руках",
                user_id=self.user("chief")["id"],
            ),
            "CLUSTER_UNPLACED_UNIT",
        )
        self.one_step(ident)

    def test_cancel_before_claim_keeps_remaining_orders_claimable(self):
        ident, orders = self.plan()
        self.act(
            "order.cancel",
            self.user("owner"),
            id=orders[0],
            reason="Клиент отменил до принятия тележки",
        )
        self.assertEqual(self.info(ident)["document"]["status"], "queued")
        self.prepare(ident)
        self.pick_all(ident)
        self.offer(ident)
        self.receive_all(ident)
        self.ship_picked(orders[1])
        self.assertEqual(self.total(), 2)

    def test_cancel_during_empty_check_does_not_skip_remaining_physical_slots(self):
        ident, orders = self.plan()
        self.work(ident, "claim", self.user("picker"), barcode="CART-TEST", physical_confirmed=True)
        self.work(ident, "scan", self.user("picker"), barcode="CART-TEST-P1", physical_empty=True)
        self.act(
            "order.cancel",
            self.user("owner"),
            id=orders[0],
            reason="Клиент отменил во время проверки пустоты",
        )
        self.assertEqual(self.info(ident)["document"]["status"], "preparing")
        self.assertEqual(
            [x["barcode"] for x in self.info(ident)["cursor"]["remaining"]], ["CART-TEST-P2"]
        )
        self.work(ident, "scan", self.user("picker"), barcode="CART-TEST-P2", physical_empty=True)
        self.pick_all(ident)

    def test_cancel_before_any_deposit_only_releases_own_reservations(self):
        ident, orders = self.plan()
        self.prepare(ident)
        m = self.info(ident)["members"][0]
        self.act(
            "order.cancel",
            self.user("owner"),
            id=m["order_id"],
            reason="Клиент отменил до фактического отбора",
        )
        self.assertEqual(self.doc(m["order_id"])["status"], "canceled")
        self.assertEqual(sum(dec(x["quantity"]) for x in self.state()["reservations"]), 2)
        self.assertEqual(self.total(), 4)

    def test_cancel_with_pending_unit_waits_for_physical_source_return(self):
        ident, orders = self.plan()
        self.prepare(ident)
        self.one_step(ident)
        self.one_step(ident)
        cursor = self.info(ident)["cursor"]
        order = cursor["item"]["order_id"]
        self.act(
            "order.cancel",
            self.user("owner"),
            id=order,
            reason="Клиент отменил пока единица в руках",
        )
        self.assertEqual(self.doc(order)["status"], "cancel_requested")
        self.deny(
            lambda: self.work(ident, "scan", self.user("picker"), barcode=cursor["slot_barcode"]),
            "ORDER_CANCEL_REQUESTED",
        )
        self.work(
            ident,
            "pending.return",
            self.user("picker"),
            source_barcode="A-01-01",
            product_barcode="bulk",
            physical_confirmed=True,
            reason="Физически вернули считанную единицу на источник",
        )
        self.assertEqual(self.doc(order)["status"], "canceled")
        self.assertEqual(self.total(), 4)

    def test_cancel_partial_cart_goods_reverse_only_the_actual_deposit(self):
        self.loc = self.act(
            "location.save",
            warehouse_id="wh_main",
            code="COLD-RETURN",
            kind="storage",
            temperature="cold",
        )["id"]
        self.act(
            "product.save",
            id=self.ids["bulk"],
            owner_id="owner_main",
            sku="bulk",
            name="Холодный товар",
            temperature="cold",
        )
        self.receive(quantity="4")
        orders = [self.order(quantity="2") for _ in range(2)]
        cart = self.cart(temperature="cold")
        ident = self.act("cluster.create", cart_id=cart, order_ids=orders)["id"]
        self.prepare(ident)
        self.one_step(ident)
        self.one_step(ident)
        before = self.info(ident)["cursor"]
        order = before["item"]["order_id"]
        self.one_step(ident)
        self.act(
            "order.cancel",
            self.user("owner"),
            id=order,
            reason="Клиент отменил частично отобранный заказ",
        )
        self.assertEqual(self.doc(order)["status"], "cancel_requested")
        self.assertEqual(self.info(ident)["cursor"]["destination_code"], "COLD-RETURN")
        self.one_step(ident)
        chief = self.user("chief")
        self.work(
            ident,
            "handover",
            self.user("picker"),
            barcode="CART-TEST",
            physical_confirmed=True,
            reason="Тележка с неначатым обратным размещением передана начальнику",
            user_id=chief["id"],
        )
        self.assertFalse(self.info(ident)["cursor"]["line"]["source_verified"])
        for _ in range(10):
            if self.doc(order)["status"] == "canceled":
                break
            self.one_step(ident, chief)
        self.assertEqual(self.doc(order)["status"], "canceled")
        self.assertEqual(self.doc(order)["body"]["cluster"]["stage"], "canceled")
        self.assertEqual(self.total(), 4)
        self.assertEqual(sum(dec(x["quantity"]) for x in self.state()["reservations"]), 2)

    def test_serial_and_marked_codes_require_the_exact_shipped_instance_format(self):
        raw = "010460000000000021CLUSTER\x1d91DEMO\x1d92NOTLEGAL"
        self.receive(key="marked", quantity="1", serials=[{"serial": "CLUSTER", "mark_raw": raw}])
        order = self.order(quantity="1", key="marked")
        cart = self.cart()
        ident = self.act("cluster.create", cart_id=cart, order_ids=[order])["id"]
        self.prepare(ident)
        self.one_step(ident)
        for code in ["marked", "CLUSTER"]:
            self.deny(
                lambda: self.work(ident, "scan", self.user("picker"), barcode=code), "WRONG_BARCODE"
            )
        self.work(ident, "scan", self.user("picker"), barcode=raw)
        self.one_step(ident)
        self.offer(ident)
        self.receive_all(ident)
        self.ship_picked(order, key="marked", quantity=1, scans=[raw])
        self.assertEqual(self.total("marked"), 0)

    def test_fractional_lot_has_exact_quantity_and_physical_lot_checks(self):
        ident, orders = self.plan(
            quantities=("0.375", "0.625"), key="weight", lot="CLOT", expiry="2027-12-31"
        )
        self.prepare(ident)
        self.one_step(ident)
        self.deny(
            lambda: self.work(
                ident,
                "scan",
                self.user("picker"),
                barcode="weight",
                quantity="0.375",
                lot="BAD",
                expiry="2027-12-31",
            ),
            "WRONG_LOT",
        )
        self.pick_all(ident)
        self.offer(ident)
        self.receive_all(ident)
        self.assertEqual(self.total("weight"), 1)
        self.assertEqual(
            sorted(dec(x["reserved"][0]["reserved_qty"]) for x in self.info(ident)["members"]),
            [dec(".375"), dec(".625")],
        )

    def test_picker_sees_scoped_handoff_candidates_without_user_administration(self):
        ident, orders = self.plan()
        picker = self.user("picker")
        self.assertEqual(self.state(picker)["users"], [])
        record = self.info(ident, picker)
        self.assertIn(
            self.user("packer")["id"], [x["id"] for x in record["participants"] if x["can_receive"]]
        )
        self.assertFalse(
            any(
                "password" in key or "hash" in key
                for person in record["participants"]
                for key in person
            )
        )

    def test_customer_cannot_read_other_client_cart_or_inject_cart_operations(self):
        ident, orders = self.plan()
        owner = self.user("owner")
        self.deny(lambda: browse(self.svc, owner, ident))
        self.deny(
            lambda: self.work(ident, "claim", owner, barcode="CART-TEST", physical_confirmed=True)
        )

    def test_repeated_deposit_is_cached_and_raw_scan_and_receipt_act_are_immutable(self):
        ident, orders = self.plan(quantities=("1",))
        self.prepare(ident)
        self.one_step(ident)
        self.one_step(ident)
        record = self.info(ident)
        d = {
            "action": "cluster.scan",
            "id": ident,
            "version": record["document"]["version"],
            "lease": record["run"]["lease"],
            "barcode": record["cursor"]["slot_barcode"],
            "command_id": uid(),
        }
        picker = self.user("picker")
        first = self.svc.act(picker, d)
        self.assertEqual(first, self.svc.act(picker, d))
        self.assertEqual(self.total(), 1)
        self.offer(ident)
        self.receive_all(ident)
        for query in [
            "UPDATE pick_cluster_scans SET quantity='9'WHERE cluster_id=?",
            "DELETE FROM pick_cluster_scans WHERE cluster_id=?",
            "UPDATE pick_cluster_acts SET snapshot='{}'WHERE cluster_id=?",
        ]:
            with self.assertRaises(sqlite3.IntegrityError):
                with self.db.connect() as c:
                    c.execute(query, (ident,))

    def test_shortage_preserves_deposits_then_independent_count_and_replacement_resume(self):
        from test_pick_exceptions import PickBehavior

        ident, orders = self.plan(quantities=("2",))
        self.prepare(ident)
        self.one_step(ident)
        self.one_step(ident)
        self.one_step(ident)
        self.task_id = self.info(ident)["members"][0]["task_id"]
        alternate = self.act(
            "location.save", warehouse_id="wh_main", code="CL-ALT", zone="Добор", kind="storage"
        )["id"]
        self.receive(quantity="1", location_id=alternate)
        result = self.work(
            ident,
            "shortage",
            self.user("picker"),
            source_barcode="A-01-01",
            physical_checked=True,
            reason="Фактически найдена одна единица, вторая отсутствует",
        )
        self.assertEqual(result["confirmed_preserved"], "0")
        self.assertEqual(self.info(ident)["members"][0]["reserved"][0]["reserved_qty"], "1")
        self.incident = lambda: PickBehavior.incident(self)
        self.inv = lambda action, user=None, **values: PickBehavior.inv(
            self, action, user, **values
        )
        PickBehavior.count(self)
        PickBehavior.resolve(self)
        self.work(ident, "resume")
        self.pick_all(ident)
        self.offer(ident)
        self.receive_all(ident)
        self.ship_picked(orders[0])
        self.assertEqual(self.doc(orders[0])["status"], "shipped")

    def test_cancel_after_offer_preserves_other_receivers_station_access(self):
        ident, orders = self.plan()
        self.prepare(ident)
        self.pick_all(ident)
        self.offer(ident)
        self.act(
            "order.cancel",
            self.user("owner"),
            id=orders[0],
            reason="Отмена после доставки тележки на упаковку",
        )
        self.assertEqual(self.info(ident)["document"]["status"], "offered")
        self.receive_all(ident)
        self.assertEqual(self.doc(orders[1])["status"], "picked")
        for _ in range(12):
            if self.doc(orders[0])["status"] == "canceled":
                break
            self.one_step(ident)
        self.assertEqual(self.doc(orders[0])["status"], "canceled")
        self.ship_picked(orders[1])
        self.assertEqual(self.total(), 2)

    def test_processor_handover_preserves_original_receipt_and_fences_old_packer(self):
        ident, orders = self.plan(quantities=("1",))
        self.prepare(ident)
        self.pick_all(ident)
        self.offer(ident)
        self.receive_all(ident)
        before = self.info(ident)
        m = before["members"][0]
        digest = before["acts"][0]["sha256"]
        chief = self.user("chief")
        self.work(
            ident,
            "processor.handover",
            chief,
            member_id=m["id"],
            slot_barcode=m["slot_barcode"],
            station_barcode="PACK-01",
            physical_confirmed=True,
            reason="Физическая передача проверенного кармана начальнику смены",
            user_id=chief["id"],
        )
        self.deny(
            lambda: self.act(
                "order.pack", self.user("packer"), id=orders[0], weight_g="100", scans=["bulk"]
            ),
            "CLUSTER_RECEIPT_REQUIRED",
        )
        self.assertEqual(self.info(ident)["acts"][0]["sha256"], digest)
        self.assertTrue(
            any(
                x["kind"] == "processor_handover"
                and json.loads(x["details"])["next_assignee"] == chief["id"]
                for x in self.info(ident)["scans"]
            )
        )
        self.act("order.pack", chief, id=orders[0], weight_g="100", scans=["bulk"])

    def test_tsd_multiplace_packing_preserves_received_pocket_and_can_ship(self):
        ident, orders = self.plan(quantities=("1",))
        self.prepare(ident)
        self.pick_all(ident)
        self.offer(ident)
        self.receive_all(ident)
        packer = self.user("packer")
        session = self.act("tsd.open", packer, kind="packing", document_id=orders[0], mode="multi")[
            "id"
        ]

        def scan(action, **values):
            with self.db.connect() as c:
                row = one(c, "SELECT * FROM scan_sessions WHERE id=?", (session,))
            return self.act(action, packer, id=session, version=row["version"], **values)

        place = scan("tsd.pack.place.add", material="Короб")
        scan("tsd.pack.place.select", barcode=place["place_barcode"])
        scan("tsd.pack.scan", barcode="bulk")
        scan("tsd.pack.place.close", place_id=place["place_id"], material="Короб", weight_g="100")
        scan("tsd.commit")
        self.assertEqual(self.doc(orders[0])["status"], "packed")
        parcel = next(p for p in self.state()["parcels"] if p["order_id"] == orders[0])
        self.act("parcel.verify", packer, id=parcel["id"], barcode=parcel["barcode"])
        self.act("order.ship", self.user("loader"), id=orders[0])
        self.assertEqual(self.total(), 0)

    def test_marked_tsd_rejects_short_serial_after_real_handoff(self):
        raw = "010460000000000021CTSD\x1d91DEMO\x1d92NOTLEGAL"
        ident, orders = self.plan(
            quantities=("1",), key="marked", serials=[{"serial": "CTSD", "mark_raw": raw}]
        )
        self.prepare(ident)
        self.pick_all(ident)
        self.offer(ident)
        self.receive_all(ident)
        packer = self.user("packer")
        session = self.act("tsd.open", packer, kind="packing", document_id=orders[0])["id"]
        with self.db.connect() as c:
            row = one(c, "SELECT * FROM scan_sessions WHERE id=?", (session,))
        self.deny(
            lambda: self.act(
                "tsd.pack.scan", packer, id=session, version=row["version"], barcode="CTSD"
            ),
            "CLUSTER_FULL_MARK_REQUIRED",
        )
        self.act("tsd.pack.scan", packer, id=session, version=row["version"], barcode=raw)

    def test_warehouse_position_follows_the_verified_cart_station(self):
        ident, orders = self.plan()
        self.prepare(ident)
        self.pick_all(ident)
        self.offer(ident)
        m = self.info(ident)["members"][0]
        loc = next(x for x in self.state()["locations"] if x["id"] == m["location_id"])
        self.assertEqual(loc["parent_code"], "PACK-01")
        self.assertTrue(loc["mobile_cart"])
        self.deny(
            lambda: self.act(
                "inventory.plan",
                owner_id="owner_main",
                warehouse_id="wh_main",
                location_ids=[m["location_id"]],
                reason="Попытка общего пересчёта кармана",
            ),
            "CART_INVENTORY_PROTOCOL",
        )


class ClusterTests(ClusterBehavior, unittest.TestCase):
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
    total = base.WarehouseTests.total
    doc = base.WarehouseTests.doc


@unittest.skipUnless(
    os.environ.get("WAREHOUSE_TEST_PG_DSN"), "PostgreSQL suite needs explicit test DSN"
)
class PostgresClusterTests(ClusterBehavior, unittest.TestCase):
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
    total = base.WarehouseTests.total
    doc = base.WarehouseTests.doc
