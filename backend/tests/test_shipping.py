import json, os, sqlite3, unittest
from concurrent.futures import ThreadPoolExecutor
import test_system as base
import test_postgres as pgbase
from test_multi_pack import MultiBehavior
from app.db import one, records, dumps, uid
from app.service import AppError
from app.shipping import detail, browse, artifact, render, order_location


class ShippingBehavior:
    pick = MultiBehavior.pick
    deny = MultiBehavior.deny

    def packed(self, n=2):
        self.receive(quantity=str(n))
        order = self.order(quantity=str(n))
        self.pick(order)
        sid = self.act(
            "tsd.open", self.user("packer"), kind="packing", document_id=order, mode="multi"
        )["id"]

        def change(action, **data):
            from app.tsd import page

            row = page(self.svc, self.user("packer"), sid)
            return self.act(action, self.user("packer"), id=sid, version=row["version"], **data)

        for _ in range(n):
            p = change("tsd.pack.place.add")
            change("tsd.pack.place.select", barcode=p["place_barcode"])
            change("tsd.pack.scan", barcode="bulk")
            change("tsd.pack.place.close", place_id=p["place_id"], weight_g="100", material="Короб")
        change("tsd.commit")
        places = [
            p
            for p in self.state()["parcels"]
            if p["order_id"] == order and p["status"] != "invalid"
        ]
        for p in places:
            self.act("parcel.verify", id=p["id"], barcode=p["barcode"])
        return order, places

    def create_trip(self, **extra):
        return self.act(
            "trip.create",
            warehouse_id="wh_main",
            owner_ids=["owner_main"],
            carrier="Перевозчик",
            route="Москва",
            vehicle="A123",
            dock="Ворота 1",
            **extra,
        )["id"]

    def current(self, tid):
        return detail(self.svc, self.admin, tid)

    def trip_cmd(self, tid, action, actor=None, **data):
        return self.act(action, actor, id=tid, version=self.current(tid)["trip"]["version"], **data)

    def pallet_cmd(self, tid, pid, action, actor=None, **data):
        p = next(p for p in self.current(tid)["pallets"] if p["id"] == pid)
        return self.act(
            action, actor, id=pid, version=p["version"], pallet_barcode=p["barcode"], **data
        )

    def create_pallet(self, tid, **data):
        return self.act(
            "pallet.create",
            trip_id=tid,
            trip_version=self.current(tid)["trip"]["version"],
            location_id=self.pack,
            location_barcode="PACK-01",
            **data,
        )["id"]

    def setup_trip(self, n=2, **capacity):
        order, places = self.packed(n)
        tid = self.create_trip()
        self.trip_cmd(tid, "trip.assign", order_id=order)
        pid = self.create_pallet(tid, **capacity)
        return order, places, tid, pid

    def close(self, tid, pid, places):
        for p in places:
            self.pallet_cmd(tid, pid, "pallet.close_scan", barcode=p["barcode"])
        return self.pallet_cmd(tid, pid, "pallet.close")

    def load(self, tid, pid):
        return self.pallet_cmd(
            tid, pid, "pallet.load", loading_code=self.current(tid)["trip"]["body"]["loading_code"]
        )

    def dispatch(self, tid, **extra):
        return self.trip_cmd(
            tid,
            "trip.dispatch",
            loading_code=self.current(tid)["trip"]["body"]["loading_code"],
            reason="Фактическая передача перевозчику",
            **extra,
        )

    def test_complete_trip_deducts_once_and_emits_only_at_dispatch(self):
        order, places, tid, pid = self.setup_trip()
        for p in places:
            self.pallet_cmd(tid, pid, "pallet.add", barcode=p["barcode"])
        self.close(tid, pid, places)
        self.load(tid, pid)
        self.assertEqual(self.total(), 2)
        self.assertFalse(any(x["kind"] == "orders_shipment" for x in self.state()["outbox"]))
        result = self.dispatch(tid)
        self.assertEqual(result["places"], 2)
        self.assertEqual(self.total(), 0)
        self.assertEqual(self.doc(order)["status"], "shipped")
        record = artifact(self.svc, self.admin, "dispatch", result["dispatch_id"])
        self.assertEqual(
            record["snapshot"]["manifests"][0]["snapshot"]["places"][0]["order_id"], order
        )
        out = [x for x in self.state()["outbox"] if x["kind"] == "orders_shipment"]
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["body"]["shipping_trip"]["dispatch_id"], result["dispatch_id"])
        self.assertEqual(
            {r["parcel_id"] for r in out[0]["body"]["shipping_trip"]["places"]},
            {p["id"] for p in places},
        )
        self.deny(lambda: self.dispatch(tid), "TRIP_CLOSED")

    def test_three_place_order_cannot_ship_with_one_place(self):
        order, places, tid, pid = self.setup_trip(3)
        self.pallet_cmd(tid, pid, "pallet.add", barcode=places[0]["barcode"])
        self.close(tid, pid, places[:1])
        self.load(tid, pid)
        self.deny(lambda: self.dispatch(tid), "TRIP_INCOMPLETE")
        self.assertEqual(self.total(), 3)
        self.assertEqual(self.doc(order)["status"], "packed")

    def test_duplicate_member_and_check_scan_never_increase_quantity(self):
        _, places, tid, pid = self.setup_trip(1)
        code = places[0]["barcode"]
        self.pallet_cmd(tid, pid, "pallet.add", barcode=code)
        self.deny(
            lambda: self.pallet_cmd(tid, pid, "pallet.add", barcode=code),
            "PLACE_ALREADY_PALLETIZED",
        )
        self.pallet_cmd(tid, pid, "pallet.close_scan", barcode=code)
        self.deny(
            lambda: self.pallet_cmd(tid, pid, "pallet.close_scan", barcode=code), "DUPLICATE_SCAN"
        )
        self.assertEqual(len(self.current(tid)["pallets"][0]["members"]), 1)

    def test_close_requires_every_physical_member(self):
        _, places, tid, pid = self.setup_trip()
        for p in places:
            self.pallet_cmd(tid, pid, "pallet.add", barcode=p["barcode"])
        self.pallet_cmd(tid, pid, "pallet.close_scan", barcode=places[0]["barcode"])
        self.deny(lambda: self.pallet_cmd(tid, pid, "pallet.close"), "PALLET_INCOMPLETE")

    def test_wrong_trip_pallet_location_and_loading_codes_rejected(self):
        _, places, tid, pid = self.setup_trip(1)
        p = self.current(tid)["pallets"][0]
        self.deny(
            lambda: self.act(
                "pallet.add",
                id=pid,
                version=p["version"],
                pallet_barcode="OTHER",
                barcode=places[0]["barcode"],
            ),
            "WRONG_PALLET_BARCODE",
        )
        self.deny(
            lambda: self.act(
                "pallet.create",
                trip_id=tid,
                trip_version=self.current(tid)["trip"]["version"],
                location_id=self.pack,
                location_barcode="OTHER",
            ),
            "WRONG_BARCODE",
        )
        other = self.create_trip()
        pid2 = self.create_pallet(other)
        self.deny(
            lambda: self.pallet_cmd(other, pid2, "pallet.add", barcode=places[0]["barcode"]),
            "WRONG_TRIP",
        )
        self.pallet_cmd(tid, pid, "pallet.add", barcode=places[0]["barcode"])
        self.close(tid, pid, places)
        self.deny(
            lambda: self.pallet_cmd(tid, pid, "pallet.load", loading_code="OTHER"),
            "WRONG_TRIP_BARCODE",
        )

    def test_capacity_checks_tare_weight_and_place_count(self):
        _, places, tid, pid = self.setup_trip(2, max_weight_g="150", tare_weight_g="20")
        self.pallet_cmd(tid, pid, "pallet.add", barcode=places[0]["barcode"])
        self.deny(
            lambda: self.pallet_cmd(tid, pid, "pallet.add", barcode=places[1]["barcode"]),
            "PALLET_CAPACITY",
        )
        pid2 = self.create_pallet(tid, max_places=1)
        self.pallet_cmd(tid, pid2, "pallet.add", barcode=places[1]["barcode"])
        self.assertEqual(self.total(), 2)

    def test_reopen_invalidates_immutable_manifest_then_requires_new_scan_set(self):
        _, places, tid, pid = self.setup_trip(1)
        self.pallet_cmd(tid, pid, "pallet.add", barcode=places[0]["barcode"])
        self.close(tid, pid, places)
        old = self.current(tid)["pallets"][0]["body"]["manifest_id"]
        before = artifact(self.svc, self.admin, "manifest", old)
        self.pallet_cmd(tid, pid, "pallet.reopen", reason="Контрольная проверка состава")
        self.deny(lambda: self.pallet_cmd(tid, pid, "pallet.close"), "PALLET_INCOMPLETE")
        self.close(tid, pid, places)
        after = artifact(self.svc, self.admin, "manifest", old)
        self.assertEqual(before["snapshot"], after["snapshot"])
        self.assertEqual(after["status"], "invalid")
        self.assertNotEqual(self.current(tid)["pallets"][0]["body"]["manifest_id"], old)

    def test_cancel_repack_and_amend_require_physical_removal_and_unassign(self):
        order, places, tid, pid = self.setup_trip(1)
        self.pallet_cmd(tid, pid, "pallet.add", barcode=places[0]["barcode"])
        self.close(tid, pid, places)
        self.deny(lambda: self.act("order.cancel", id=order), "ORDER_ON_TRIP")
        self.deny(lambda: self.act("order.repack", id=order), "ORDER_ON_TRIP")
        change = self.act(
            "order.change.request",
            id=order,
            version=self.doc(order)["version"],
            lines=[{"product_id": self.ids["bulk"], "quantity": "1"}],
            reason="Новый состав",
        )["id"]
        self.deny(lambda: self.act("order.change.approve", id=change), "ORDER_ON_TRIP")
        self.deny(
            lambda: self.trip_cmd(tid, "trip.unassign", order_id=order, reason="Отмена"),
            "ORDER_ON_PALLET",
        )
        self.pallet_cmd(tid, pid, "pallet.reopen", reason="Извлекаем короб")
        self.pallet_cmd(
            tid, pid, "pallet.remove", barcode=places[0]["barcode"], reason="Физически извлечён"
        )
        self.trip_cmd(tid, "trip.unassign", order_id=order, reason="Короб извлечён")
        self.act("order.cancel", id=order)
        self.assertEqual(self.doc(order)["status"], "cancel_requested")
        self.assertEqual(self.total(), 1)

    def test_loaded_pallet_must_be_unloaded_before_reopen(self):
        _, places, tid, pid = self.setup_trip(1)
        self.pallet_cmd(tid, pid, "pallet.add", barcode=places[0]["barcode"])
        self.close(tid, pid, places)
        self.load(tid, pid)
        self.deny(
            lambda: self.pallet_cmd(tid, pid, "pallet.reopen", reason="Ошибка"), "PALLET_NOT_CLOSED"
        )
        self.pallet_cmd(
            tid,
            pid,
            "pallet.unload",
            loading_code=self.current(tid)["trip"]["body"]["loading_code"],
            reason="Вернули из машины",
        )
        self.pallet_cmd(tid, pid, "pallet.reopen", reason="Проверяем состав")

    def test_direct_ship_cannot_bypass_trip_or_forged_json_field(self):
        order, places, tid, pid = self.setup_trip(1)
        self.deny(lambda: self.act("order.ship", id=order, shipping_trip_id=tid), "ORDER_ON_TRIP")
        self.assertEqual(self.total(), 1)

    def test_two_pallets_cannot_take_the_same_box_concurrently(self):
        _, places, tid, pid = self.setup_trip(1)
        pid2 = self.create_pallet(tid)
        versions = {p["id"]: p for p in self.current(tid)["pallets"]}

        def add(ident):
            try:
                self.act(
                    "pallet.add",
                    id=ident,
                    version=versions[ident]["version"],
                    pallet_barcode=versions[ident]["barcode"],
                    barcode=places[0]["barcode"],
                )
                return True
            except AppError:
                return False

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(add, [pid, pid2])), 1)

    def test_retry_same_dispatch_returns_same_act_no_double_export(self):
        _, places, tid, pid = self.setup_trip(1)
        self.pallet_cmd(tid, pid, "pallet.add", barcode=places[0]["barcode"])
        self.close(tid, pid, places)
        self.load(tid, pid)
        t = self.current(tid)["trip"]
        payload = {
            "action": "trip.dispatch",
            "command_id": uid("cmd_"),
            "id": tid,
            "version": t["version"],
            "loading_code": t["body"]["loading_code"],
            "reason": "Передача груза",
        }
        first = self.svc.act(self.admin, payload)
        self.assertEqual(first, self.svc.act(self.admin, payload))
        self.assertEqual(
            len([e for e in self.state()["outbox"] if e["kind"] == "orders_shipment"]), 1
        )

    def test_client_and_loader_capabilities_and_scope_are_enforced(self):
        _, places, tid, pid = self.setup_trip(1)
        self.deny(
            lambda: self.trip_cmd(
                tid,
                "trip.dispatch",
                actor=self.user("loader"),
                loading_code="x",
                reason="Нет полномочий",
            )
        )
        self.deny(
            lambda: self.pallet_cmd(
                tid, pid, "pallet.reopen", actor=self.user("loader"), reason="Нет права"
            )
        )
        owner = self.user("owner")
        self.assertEqual(detail(self.svc, owner, tid)["trip"]["id"], tid)
        with self.db.connect() as c:
            c.execute(
                "UPDATE users SET owners=? WHERE id=?", (dumps(["foreign_owner"]), owner["id"])
            )
        self.deny(
            lambda: detail(self.svc, self.svc.parse_user(self.user("owner")), tid),
            "FORBIDDEN_CONTEXT",
        )

    def test_mixed_trip_is_hidden_from_user_with_only_one_client(self):
        order, places = self.packed(1)
        other = self.act("owner.create", name="Другой клиент", code="OTHER-SHIP")["id"]
        tid = self.act(
            "trip.create",
            warehouse_id="wh_main",
            owner_ids=["owner_main", other],
            carrier="ТК",
            route="Все",
            vehicle="А1",
            dock="1",
        )["id"]
        owner = self.user("owner")
        self.assertFalse(any(t["id"] == tid for t in browse(self.svc, owner, {})["items"]))
        self.deny(lambda: detail(self.svc, owner, tid), "FORBIDDEN_CONTEXT")
        self.trip_cmd(tid, "trip.assign", order_id=order)
        pid = self.create_pallet(tid)
        self.pallet_cmd(tid, pid, "pallet.add", barcode=places[0]["barcode"])
        location = order_location(self.svc, owner, order)
        self.assertEqual(len(location["places"]), 1)
        self.assertFalse(location["trips"][0]["can_open"])
        self.assertNotIn("owner_ids", location["trips"][0])
        self.assertEqual(location["places"][0]["parcel_id"], places[0]["id"])

    def test_manifest_and_dispatch_snapshots_cannot_be_mutated_or_deleted(self):
        _, places, tid, pid = self.setup_trip(1)
        self.pallet_cmd(tid, pid, "pallet.add", barcode=places[0]["barcode"])
        self.close(tid, pid, places)
        mid = self.current(tid)["pallets"][0]["body"]["manifest_id"]
        self.load(tid, pid)
        did = self.dispatch(tid)["dispatch_id"]
        for table, ident in [("shipping_manifests", mid), ("shipping_dispatches", did)]:
            for sql in [
                "UPDATE " + table + " SET snapshot=? WHERE id=?",
                "DELETE FROM " + table + " WHERE id=?",
            ]:
                with self.assertRaises(sqlite3.IntegrityError):
                    with self.db.connect() as c:
                        c.execute(sql, ("{}", ident) if sql.startswith("UPDATE") else (ident,))

    def test_old_versions_and_empty_pallet_are_rejected(self):
        tid = self.create_trip()
        pid = self.create_pallet(tid)
        self.deny(lambda: self.pallet_cmd(tid, pid, "pallet.close"))
        self.deny(
            lambda: self.act("trip.cancel", id=tid, version=1, reason="Старая версия"),
            "VERSION_CONFLICT",
        )
        self.pallet_cmd(tid, pid, "pallet.cancel", reason="Пустая тара")
        self.trip_cmd(tid, "trip.cancel", reason="Рейс не состоялся")
        self.assertEqual(self.current(tid)["trip"]["status"], "canceled")

    def test_whole_trip_rolls_back_if_one_order_cannot_deduct_stock(self):
        first, a = self.packed(1)
        second, b = self.packed(1)
        tid = self.create_trip()
        for order in (first, second):
            self.trip_cmd(tid, "trip.assign", order_id=order)
        pid = self.create_pallet(tid)
        for place in a + b:
            self.pallet_cmd(tid, pid, "pallet.add", barcode=place["barcode"])
        self.close(tid, pid, a + b)
        self.load(tid, pid)
        with self.db.connect() as c:
            row = one(c, "SELECT stock_id FROM reservations WHERE order_id=?", (second,))
            c.execute("UPDATE stock SET quantity='0' WHERE id=?", (row["stock_id"],))
        self.deny(lambda: self.dispatch(tid))
        self.assertEqual(self.doc(first)["status"], "packed")
        self.assertEqual(self.doc(second)["status"], "packed")
        self.assertFalse(any(e["kind"] == "orders_shipment" for e in self.state()["outbox"]))
        self.assertIsNone(self.current(tid)["dispatch"])

    def test_legacy_single_place_act_contains_actual_serial_and_full_mark(self):
        raw = "010460000000000021LEGACY\x1d91DEMO\x1d92FULL"
        self.receive(key="marked", quantity="1", serials=[{"serial": "LEGACY", "mark_raw": raw}])
        order = self.order(key="marked", quantity="1")
        self.pick(order)
        parcel = self.act(
            "order.pack", id=order, weight_g="100", scans=[{"barcode": raw, "quantity": "1"}]
        )
        self.act("parcel.verify", id=parcel["id"], barcode=parcel["barcode"])
        tid = self.create_trip()
        self.trip_cmd(tid, "trip.assign", order_id=order)
        pid = self.create_pallet(tid)
        self.pallet_cmd(tid, pid, "pallet.add", barcode=parcel["barcode"])
        self.close(tid, pid, [parcel])
        p = self.current(tid)["pallets"][0]
        record = artifact(self.svc, self.admin, "manifest", p["body"]["manifest_id"])
        line = record["snapshot"]["places"][0]["composition"]["contents"][0]
        self.assertEqual(line["mark_raw"], raw)
        self.assertEqual(line["serial"], "LEGACY")
        self.load(tid, pid)
        self.dispatch(tid)
        self.assertEqual(self.total("marked"), 0)

    def test_scoped_audit_cannot_see_other_clients_trip_events(self):
        other = self.act("owner.create", name="Другой клиент", code="AUDIT-SHIP")["id"]
        tid = self.act(
            "trip.create",
            warehouse_id="wh_main",
            owner_ids=["owner_main", other],
            carrier="Секретная ТК",
            route="Все",
            vehicle="А1",
            dock="1",
        )["id"]
        auditor = self.user("auditor")
        with self.db.connect() as c:
            c.execute(
                "UPDATE users SET owners=? WHERE id=?", (dumps(["owner_main"]), auditor["id"])
            )
        state = self.svc.state(auditor)
        self.assertFalse(any(e["object_id"] == tid for e in state["events"]))

    def test_printable_act_escapes_product_data_and_marks_invalid_history(self):
        record = {
            "id": "act",
            "sha256": "abc",
            "status": "invalid",
            "snapshot": {
                "barcode": "PLT-X",
                "trip_number": "TRIP-X",
                "composition_version": 2,
                "tare_weight_g": "0",
                "places": [
                    {
                        "barcode": "BOX-X",
                        "order_number": "ORDER-X",
                        "weight_g": "10",
                        "composition": {
                            "contents": [
                                {
                                    "quantity": "1",
                                    "product_snapshot": {
                                        "sku": "<script>alert(1)</script>",
                                        "name": "Товар",
                                        "unit": "шт",
                                        "profile": {"tnved_code": "9999999999"},
                                    },
                                }
                            ]
                        },
                    }
                ],
            },
        }
        html = render(record)
        self.assertIn("Неактуальная опись", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<script>", html)
        self.assertIn("9999999999", html)


class ShippingTests(ShippingBehavior, unittest.TestCase):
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
class PostgresShippingTests(ShippingTests):
    setUp = pgbase.PostgresWarehouseTests.setUp
    tearDown = pgbase.PostgresWarehouseTests.tearDown
