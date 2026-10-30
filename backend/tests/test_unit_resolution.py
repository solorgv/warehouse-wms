import os, json, unittest
import test_system as base
import test_postgres as pgbase
from test_unit_inventory import UnitInventoryBehavior
from app.db import one, records, dec, uid, now
from app.unit_inventory import page
from app.unit_resolution import page as resolution_page


class UnitResolutionBehavior:
    def counter_two(self):
        with self.db.connect() as c:
            row = one(c, "SELECT * FROM users WHERE username='second_count'")
        if not row:
            ident = self.act(
                "user.save",
                username="second_count",
                name="Второй независимый счётчик",
                role="counter",
                password="TestPassword123!",
                owners=[],
                warehouses=[],
                active=True,
            )["id"]
            with self.db.connect() as c:
                row = one(c, "SELECT * FROM users WHERE id=?", (ident,))
        return self.svc.parse_user(row)

    def physical_count(self, case, parcels, user, amounts):
        self.claim_count(case, user)
        self.change_count(case, "unit_inventory.scan", user, kind="unit", barcode="TOTE-TEST")
        for parcel, amount in zip(parcels, amounts):
            self.change_count(
                case,
                "unit_inventory.scan",
                user,
                kind="parcel",
                barcode=parcel["barcode"],
                parent_barcode="TOTE-TEST",
            )
            if parcel["barcode"] not in self.ui(case, user)["opened_barcodes"]:
                self.change_count(
                    case,
                    "unit_inventory.parcel.open",
                    user,
                    barcode=parcel["barcode"],
                    physical_confirmed=True,
                    tamper_confirmed=True,
                    reason="Физический полный пересчёт для разбора",
                )
            for _ in range(amount):
                self.change_count(
                    case,
                    "unit_inventory.scan",
                    user,
                    kind="goods",
                    barcode="bulk",
                    parcel_barcode=parcel["barcode"],
                    product_id=self.ids["bulk"],
                    quantity="1",
                )
        self.change_count(
            case, "unit_inventory.submit", user, physical_confirmed=True, empty_checked=True
        )

    def discrepancy(self, amounts=(1, 0)):
        order, parcels, unit, case = self.prepare()
        first = self.user("counter")
        second = self.counter_two()
        self.physical_count(case, parcels, first, amounts)
        self.change_count(
            case,
            "unit_inventory.recount",
            self.admin,
            user_id=second["id"],
            physical_confirmed=True,
            reason="Независимая повторная полная проверка",
        )
        self.physical_count(case, parcels, second, amounts)
        with self.db.connect() as c:
            target = one(
                c, "SELECT * FROM locations WHERE warehouse_id='wh_main'AND kind='returns'"
            )
        return order, parcels, unit, case, second, target

    def resolve(self, case, action, user=None, **values):
        actor = user or self.admin
        view = resolution_page(self.svc, actor, case)
        doc = page(self.svc, actor, case)["document"]
        row = view["resolution"]
        return self.act(
            "unit_inventory.resolve." + action,
            actor,
            id=case,
            version=doc["version"],
            **(
                {"resolution_version": row["version"], "resolution_lease": row.get("lease", "")}
                if row
                else {}
            ),
            **values,
        )

    def proposal(self, case, target):
        return self.resolve(
            case,
            "prepare",
            location_id=target["id"],
            reason="Два счётчика независимо подтвердили реальное расхождение",
        )

    def unpack(self, case, parcels, user, target, amounts=(1, 0)):
        self.resolve(case, "claim", user, barcode="TOTE-TEST", physical_confirmed=True)
        for parcel, amount in zip(parcels, amounts):
            view = resolution_page(self.svc, user, case)
            place = next(x for x in view["places"] if x["parcel_id"] == parcel["id"])
            if place["status"] == "done":
                continue
            if place["status"] == "pending":
                self.resolve(
                    case, "begin", user, parcel_barcode=parcel["barcode"], physical_confirmed=True
                )
            already = sum(
                int(x["quantity"])
                for x in view["scans"]
                if x["parcel_barcode"] == parcel["barcode"] and not x["void_id"]
            )
            for _ in range(amount - already):
                self.resolve(
                    case,
                    "scan",
                    user,
                    parcel_barcode=parcel["barcode"],
                    product_id=self.ids["bulk"],
                    barcode="bulk",
                    quantity="1",
                )
            self.resolve(
                case,
                "finish",
                user,
                parcel_barcode=parcel["barcode"],
                location_barcode=target["code"],
                empty_checked=True,
            )
        self.resolve(case, "submit", user, physical_confirmed=True)

    def post_resolution(self, case):
        return self.resolve(
            case,
            "post",
            self.user("chief"),
            reason="Независимая проверка фактического разбора и происхождения каждой проводки",
            physical_confirmed=True,
        )

    def test_shortage_keeps_ownership_and_moves_only_actual_goods_to_physical_quarantine(self):
        order, parcels, unit, case, second, target = self.discrepancy()
        self.proposal(case, target)
        self.unpack(case, parcels, second, target)
        result = self.post_resolution(case)
        self.assertTrue(result["stock_changed"])
        state = self.state()
        self.assertEqual(self.total(), 2)
        self.assertEqual(self.doc(order)["status"], "discrepancy_hold")
        self.assertFalse([x for x in state["reservations"] if x["order_id"] == order])
        with self.db.connect() as c:
            physical = one(
                c,
                "SELECT quantity,state FROM stock WHERE product_id=? AND location_id=?",
                (self.ids["bulk"], target["id"]),
            )
            missing = one(c, "SELECT * FROM inventory_missing WHERE inventory_id=?", (case,))
            virtual = one(
                c,
                "SELECT s.quantity,s.state,l.kind FROM stock s JOIN locations l ON l.id=s.location_id WHERE s.id=?",
                (missing["stock_id"],),
            )
        self.assertEqual((physical["quantity"], physical["state"]), ("1", "quarantine"))
        self.assertEqual(
            (virtual["quantity"], virtual["state"], virtual["kind"]), ("1", "quarantine", "virtual")
        )
        self.assertEqual(missing["remaining"], "1")
        self.assertTrue(
            all(x["status"] == "invalid" for x in state["parcels"] if x["order_id"] == order)
        )
        self.assertEqual(self.ui(case)["document"]["status"], "completed")
        from app.unit_inventory import render

        form = render(self.svc, self.admin, case)
        self.assertIn("Складские проводки разбора", form)
        self.assertIn("Не найдено; владение сохранено", form)
        self.assertNotIn("Остаток не изменялся", form)

    def test_surplus_enters_quarantine_without_automatic_sale_or_payment(self):
        order, parcels, unit, case, second, target = self.discrepancy((1, 2))
        self.proposal(case, target)
        self.unpack(case, parcels, second, target, (1, 2))
        self.post_resolution(case)
        self.assertEqual(self.total(), 3)
        stock = [x for x in self.state()["stock"] if dec(x["quantity"]) > 0]
        self.assertTrue(all(x["state"] == "quarantine" and x["available"] == "0" for x in stock))
        act = resolution_page(self.svc, self.admin, case)["act"]["snapshot"]
        self.assertFalse(act["money_changed"])
        self.assertTrue(any(x["kind"] == "surplus_to_quarantine" for x in act["actions"]))

    def test_proposer_and_counter_cannot_approve_their_own_resolution(self):
        order, parcels, unit, case, second, target = self.discrepancy()
        self.proposal(case, target)
        self.unpack(case, parcels, second, target)
        self.deny(
            lambda: self.resolve(
                case, "post", reason="Нельзя утвердить собственный план", physical_confirmed=True
            ),
            "SEPARATION_OF_DUTIES",
        )
        self.deny(
            lambda: self.resolve(
                case,
                "post",
                second,
                reason="Нельзя утвердить собственные сканы",
                physical_confirmed=True,
            )
        )
        self.assertEqual(self.doc(case)["status"], "review")

    def test_one_count_or_different_repeated_result_cannot_create_a_posting_plan(self):
        order, parcels, unit, case = self.prepare()
        self.physical_count(case, parcels, self.user("counter"), (1, 0))
        with self.db.connect() as c:
            target = one(
                c, "SELECT * FROM locations WHERE kind='returns'AND warehouse_id='wh_main'"
            )
        self.deny(lambda: self.proposal(case, target), "UNIT_RESOLUTION_TWO_COUNTS")
        second = self.counter_two()
        self.change_count(
            case,
            "unit_inventory.recount",
            self.admin,
            user_id=second["id"],
            reason="Проверка отличающегося фактического результата",
            physical_confirmed=True,
        )
        self.physical_count(case, parcels, second, (0, 0))
        self.deny(lambda: self.proposal(case, target), "UNIT_RESOLUTION_COUNTS_DIFFER")

    def test_restart_waits_for_real_stock_and_can_fulfil_original_requested_quantity(self):
        order, parcels, unit, case, second, target = self.discrepancy()
        self.proposal(case, target)
        self.unpack(case, parcels, second, target)
        self.post_resolution(case)
        self.assertEqual(
            self.act(
                "order.discrepancy.restart",
                id=order,
                version=self.doc(order)["version"],
                reason="Повторный выпуск после подтверждённого разбора",
            )["status"],
            "waiting",
        )
        stock = next(
            x
            for x in self.state()["stock"]
            if x["product_id"] == self.ids["bulk"] and x["location_id"] == target["id"]
        )
        self.act(
            "stock.quality",
            id=stock["id"],
            quantity="1",
            quality="useful",
            state="stock",
            reason="Отдельная проверка качества реального товара",
        )
        self.receive(quantity="1")
        self.pick(order)
        session = self.act(
            "tsd.open", self.user("packer"), kind="packing", document_id=order, mode="multi"
        )["id"]
        self.assertTrue(self.current(session)["body"]["repacking"])
        place = self.add(session)
        self.item(session)
        self.item(session)
        self.close(session, place)
        self.commit(session)
        new = self.parcels(order)[0]
        self.act("parcel.verify", id=new["id"], barcode=new["barcode"])
        self.act("order.ship", id=order)
        self.assertEqual(self.doc(order)["status"], "shipped")
        self.assertEqual(self.doc(order)["body"]["lines"][0]["quantity"], "2")
        self.assertEqual(self.total(), 1)

    def test_offline_marketplace_cancel_uses_current_held_version_and_never_creates_money_or_reverse_work(
        self,
    ):
        from unittest.mock import patch
        from test_commerce import CommerceBehavior

        def channel_order(**kwargs):
            return self.act(
                "commerce.order", **CommerceBehavior.payload(self, payment_policy="offline")
            )["id"]

        def channel_reserve(order):
            return self.act(
                "commerce.release.offline", id=order, reason="Без онлайн-оплаты, складская проверка"
            )["task_id"]

        # Pick helper expects the regular reserve result shape.
        with (
            patch.object(self, "order", side_effect=channel_order),
            patch.object(
                self, "reserve", side_effect=lambda order: {"task_id": channel_reserve(order)}
            ),
        ):
            order, parcels, unit, case, second, target = self.discrepancy()
        self.proposal(case, target)
        self.unpack(case, parcels, second, target)
        self.post_resolution(case)
        result = self.act(
            "commerce.cancel", id=order, reason="Покупатель отменил после независимой проверки"
        )
        self.assertEqual(result["status"], "canceled")
        self.assertEqual(result["payment_status"], "not_connected")
        self.assertFalse(
            [
                x
                for x in self.state()["tasks"]
                if x["document_id"] == order and x["kind"] == "reverse"
            ]
        )
        self.assertEqual(self.total(), 2)
        with self.db.connect() as c:
            self.assertFalse(records(c, "SELECT * FROM commerce_payment_events"))

    def test_cancel_held_order_does_not_create_an_empty_reverse_job_or_release_quarantine(self):
        order, parcels, unit, case, second, target = self.discrepancy()
        self.proposal(case, target)
        self.unpack(case, parcels, second, target)
        self.post_resolution(case)
        result = self.act(
            "order.cancel",
            id=order,
            version=self.doc(order)["version"],
            reason="Клиент отменил заказ после разбора",
        )
        self.assertEqual(result["status"], "canceled")
        self.assertFalse(
            [
                x
                for x in self.state()["tasks"]
                if x["document_id"] == order and x["kind"] == "reverse"
            ]
        )
        self.assertEqual(self.total(), 2)

    def test_incomplete_unpacked_box_and_wrong_destination_cannot_be_submitted(self):
        order, parcels, unit, case, second, target = self.discrepancy()
        self.proposal(case, target)
        self.resolve(case, "claim", second, barcode="TOTE-TEST", physical_confirmed=True)
        self.resolve(
            case, "begin", second, parcel_barcode=parcels[0]["barcode"], physical_confirmed=True
        )
        self.deny(
            lambda: self.resolve(
                case,
                "finish",
                second,
                parcel_barcode=parcels[0]["barcode"],
                location_barcode=target["code"],
                empty_checked=True,
            ),
            "UNIT_RESOLUTION_INCOMPLETE",
        )
        self.deny(lambda: self.resolve(case, "submit", second, physical_confirmed=True))
        self.deny(
            lambda: self.resolve(
                case,
                "finish",
                second,
                parcel_barcode=parcels[0]["barcode"],
                location_barcode="WRONG",
                empty_checked=True,
            ),
            "WRONG_DESTINATION",
        )
        self.assertEqual(self.total(), 2)

    def test_inventory_and_shipping_cannot_bypass_an_active_resolution(self):
        order, parcels, unit, case, second, target = self.discrepancy()
        self.proposal(case, target)
        self.deny(
            lambda: self.change_count(
                case,
                "unit_inventory.approve",
                self.admin,
                physical_confirmed=True,
                reason="Попытка обойти физический разбор",
            ),
            "UNIT_RESOLUTION_PENDING",
        )
        self.deny(
            lambda: self.change_count(
                case,
                "unit_inventory.recount",
                self.admin,
                user_id=self.user("chief")["id"],
                physical_confirmed=True,
                reason="Нельзя потерять факты незаконченного разбора",
            ),
            "UNIT_RESOLUTION_PENDING",
        )
        self.deny(lambda: self.act("order.ship", id=order), "UNIT_INVENTORY_LOCKED")

    def test_handover_fences_old_resolution_lease_and_retains_scans(self):
        order, parcels, unit, case, second, target = self.discrepancy()
        self.proposal(case, target)
        self.resolve(case, "claim", second, barcode="TOTE-TEST", physical_confirmed=True)
        old = resolution_page(self.svc, second, case)["resolution"]
        other = self.user("counter")
        self.change_count(
            case,
            "unit_inventory.handover",
            second,
            user_id=other["id"],
            reason="Физическая передача незаконченного разбора",
            physical_confirmed=True,
        )
        self.resolve(case, "claim", other, barcode="TOTE-TEST", physical_confirmed=True)
        self.deny(
            lambda: self.act(
                "unit_inventory.resolve.begin",
                second,
                id=case,
                version=self.doc(case)["version"],
                resolution_version=resolution_page(self.svc, self.admin, case)["resolution"][
                    "version"
                ],
                resolution_lease=old["lease"],
                parcel_barcode=parcels[0]["barcode"],
                physical_confirmed=True,
            ),
            "UNIT_RESOLUTION_CUSTODY",
        )

    def test_lost_ack_replay_posts_once_and_facts_cannot_be_deleted(self):
        order, parcels, unit, case, second, target = self.discrepancy()
        self.proposal(case, target)
        self.unpack(case, parcels, second, target)
        reviewer = self.user("chief")
        view = resolution_page(self.svc, reviewer, case)
        command = {
            "action": "unit_inventory.resolve.post",
            "command_id": uid(),
            "id": case,
            "version": self.doc(case)["version"],
            "resolution_version": view["resolution"]["version"],
            "physical_confirmed": True,
            "reason": "Проверка точного повтора подтверждения проведения",
        }
        first = self.svc.act(reviewer, command)
        self.assertEqual(first, self.svc.act(reviewer, command))
        self.assertEqual(self.total(), 2)
        for table in (
            "unit_resolution_scans",
            "unit_resolution_steps",
            "unit_resolution_plans",
            "unit_resolution_acts",
        ):
            with self.assertRaises(Exception):
                with self.db.connect() as c:
                    c.execute("DELETE FROM " + table)

    def test_stale_stock_snapshot_rolls_back_entire_posting_and_can_be_rebased(self):
        order, parcels, unit, case, second, target = self.discrepancy()
        self.proposal(case, target)
        self.unpack(case, parcels, second, target)
        with self.db.connect() as c:
            stock = one(c, "SELECT stock_id FROM reservations WHERE order_id=?", (order,))
            c.execute("UPDATE stock SET version=version+1 WHERE id=?", (stock["stock_id"],))
        self.deny(lambda: self.post_resolution(case), "UNIT_RESOLUTION_SNAPSHOT_CHANGED")
        self.assertEqual(self.doc(order)["status"], "packed")
        self.assertEqual(self.total(), 2)
        self.proposal(case, target)
        self.post_resolution(case)
        self.assertEqual(self.doc(order)["status"], "discrepancy_hold")

    def test_partial_shipment_is_preserved_and_restart_reserves_only_remaining_quantity(self):
        order, parcels = self.packed()
        handover = self.handover([parcels[0]])
        self.scan_carrier(handover, parcels[0])
        self.close_carrier(handover)
        original = next(x for x in self.state()["parcels"] if x["id"] == parcels[0]["id"])
        unit = self.register()
        self.container(unit, "container.attach", parcel_barcode=parcels[1]["barcode"])
        case = self.act(
            "unit_inventory.plan",
            unit_id=unit,
            owner_id="owner_main",
            barcode="TOTE-TEST",
            mode="contents",
            physical_confirmed=True,
            reason="Проверка оставшейся после передачи коробки",
        )["id"]
        self.physical_count(case, [parcels[1]], self.user("counter"), (0,))
        second = self.counter_two()
        self.change_count(
            case,
            "unit_inventory.recount",
            self.admin,
            user_id=second["id"],
            physical_confirmed=True,
            reason="Независимая проверка отсутствующего остатка",
        )
        self.physical_count(case, [parcels[1]], second, (0,))
        with self.db.connect() as c:
            target = one(
                c, "SELECT * FROM locations WHERE kind='returns'AND warehouse_id='wh_main'"
            )
        self.proposal(case, target)
        self.unpack(case, [parcels[1]], second, target, (0,))
        self.post_resolution(case)
        self.receive(quantity="1")
        result = self.act(
            "order.discrepancy.restart",
            id=order,
            version=self.doc(order)["version"],
            reason="Добираем только непереданную часть",
        )
        self.assertEqual(result["status"], "picking")
        self.assertEqual(
            sum(dec(x["quantity"]) for x in self.state()["reservations"] if x["order_id"] == order),
            1,
        )
        self.assertEqual(
            next(x for x in self.state()["parcels"] if x["id"] == parcels[0]["id"]), original
        )
        self.assertEqual(self.doc(order)["body"]["lines"][0]["quantity"], "2")

    def test_missing_ownership_is_recovered_before_creating_new_surplus(self):
        order, parcels, unit, case, second, target = self.discrepancy((1, 2))
        # Model an already approved earlier missing item through the existing ledger.
        receipt = self.receive(quantity="1")
        stock = next(
            x
            for x in self.state()["stock"]
            if x["product_id"] == self.ids["bulk"]
            and x["location_id"] == self.loc
            and dec(x["quantity"]) > 0
        )
        with self.db.connect() as c:
            virtual = self.svc.default_location(c, "wh_main", "virtual")
            event = self.svc.event(
                c, self.admin, "fixture.missing", receipt, "owner_main", "wh_main"
            )
            from app.inventory import InventoryPermit

            moved = self.svc.relocate(
                c,
                self.admin,
                stock["id"],
                "1",
                virtual,
                event,
                "Ранее ненайденное имущество",
                inventory_id=InventoryPermit(case),
                state="quarantine",
            )
            attrs = {
                k: stock[k]
                for k in (
                    "product_id",
                    "lot",
                    "expiry",
                    "serial",
                    "mark_raw",
                    "quality",
                    "state",
                    "lpn",
                )
            }
            c.execute(
                "INSERT INTO inventory_missing(id,inventory_id,owner_id,warehouse_id,stock_id,analytics,quantity,remaining,created)VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    "earlier_missing",
                    case,
                    "owner_main",
                    "wh_main",
                    moved,
                    json.dumps(attrs),
                    "1",
                    "1",
                    now(),
                ),
            )
        self.proposal(case, target)
        self.unpack(case, parcels, second, target, (1, 2))
        self.post_resolution(case)
        self.assertEqual(self.total(), 3)
        with self.db.connect() as c:
            self.assertEqual(
                one(c, "SELECT remaining FROM inventory_missing WHERE id='earlier_missing'")[
                    "remaining"
                ],
                "0",
            )
        self.assertFalse(
            any(
                x["kind"] == "surplus_to_quarantine"
                for x in resolution_page(self.svc, self.admin, case)["act"]["snapshot"]["actions"]
            )
        )

    def test_failure_mid_post_rolls_back_movements_reservations_labels_and_act(self):
        from unittest.mock import patch
        from app.service import AppError

        order, parcels, unit, case, second, target = self.discrepancy()
        self.proposal(case, target)
        self.unpack(case, parcels, second, target)
        before = self.state()
        original = self.svc.stock_add
        calls = []

        def failing(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise AppError(
                    "Имитация отказа записи второго назначения", 409, "TARGET_WRITE_FAILED"
                )
            return original(*args, **kwargs)

        with patch.object(self.svc, "stock_add", side_effect=failing):
            self.deny(lambda: self.post_resolution(case), "TARGET_WRITE_FAILED")
        after = self.state()
        self.assertEqual(after["stock"], before["stock"])
        self.assertEqual(after["reservations"], before["reservations"])
        self.assertEqual(after["parcels"], before["parcels"])
        self.assertEqual(self.doc(case)["status"], "review")
        self.post_resolution(case)
        self.assertEqual(self.total(), 2)

    def test_target_zone_revocation_blocks_direct_claim_and_does_not_leak_book(self):
        order, parcels, unit, case, second, target = self.discrepancy()
        self.proposal(case, target)
        view = resolution_page(self.svc, self.admin, case)
        with self.db.connect() as c:
            source = one(c, "SELECT zone FROM locations WHERE id=?", (self.pack,))
        self.act(
            "staff.profile.save",
            user_id=second["id"],
            version=0,
            departments=["inventory"],
            zones=[{"warehouse_id": "wh_main", "zone": source["zone"]}],
            qualifications={},
            require_shift=False,
            require_device=False,
            reason="Ограничиваем сотрудника только исходным участком",
        )
        self.deny(lambda: resolution_page(self.svc, second, case), "WORK_ZONE_FORBIDDEN")
        self.deny(
            lambda: self.act(
                "unit_inventory.resolve.claim",
                second,
                id=case,
                version=self.doc(case)["version"],
                resolution_version=view["resolution"]["version"],
                barcode="TOTE-TEST",
                physical_confirmed=True,
            ),
            "WORK_ZONE_FORBIDDEN",
        )
        self.assertEqual(
            resolution_page(self.svc, self.admin, case)["resolution"]["status"], "planned"
        )

    def test_whole_order_scope_is_required_before_opening_any_box(self):
        order, parcels = self.packed()
        unit = self.register()
        self.container(unit, "container.attach", parcel_barcode=parcels[0]["barcode"])
        self.deny(
            lambda: self.act(
                "unit_inventory.plan",
                unit_id=unit,
                owner_id="owner_main",
                barcode="TOTE-TEST",
                mode="contents",
                physical_confirmed=True,
                reason="Часть коробок заказа находится вне области",
            ),
            "UNIT_RESOLUTION_WHOLE_ORDER",
        )
        self.assertTrue(
            all(
                x["status"] == "verified" for x in self.state()["parcels"] if x["order_id"] == order
            )
        )

    def test_scan_void_is_kept_and_resolution_work_never_becomes_first_pass_output(self):
        from app.labor import report

        order, parcels, unit, case, second, target = self.discrepancy()
        self.proposal(case, target)
        self.resolve(case, "claim", second, barcode="TOTE-TEST", physical_confirmed=True)
        self.resolve(
            case, "begin", second, parcel_barcode=parcels[0]["barcode"], physical_confirmed=True
        )
        scan = self.resolve(
            case,
            "scan",
            second,
            parcel_barcode=parcels[0]["barcode"],
            product_id=self.ids["bulk"],
            barcode="bulk",
            quantity="1",
        )
        self.resolve(
            case,
            "void",
            second,
            scan_id=scan["resolution_scan_id"],
            physical_confirmed=True,
            reason="Проверен ошибочный повтор фактического скана",
        )
        facts = [
            x
            for x in report(self.svc, self.admin, {})["facts"]
            if x["snapshot"].get("unit_resolution_scan_id") == scan["resolution_scan_id"]
        ]
        self.assertEqual(facts[0]["status"], "corrected")
        self.unpack(case, parcels, second, target)
        self.post_resolution(case)
        facts = [
            x
            for x in report(self.svc, self.admin, {})["facts"]
            if x["snapshot"]["action"].startswith("unit_inventory.resolve.")
        ]
        self.assertTrue(facts)
        self.assertTrue(all(x["rework"] for x in facts))
        self.assertTrue(all(not x["norm_counted"] for x in facts))

    def test_operator_plan_hides_shared_stock_and_photos_are_frozen_by_posting(self):
        import io, base64
        from PIL import Image

        order, parcels, unit, case, second, target = self.discrepancy()
        self.proposal(case, target)
        view = resolution_page(self.svc, second, case)
        self.assertNotIn("stock", view["plan"])
        self.assertTrue(all("contents" not in x for x in view["plan"]["parcels"]))
        self.resolve(case, "claim", second, barcode="TOTE-TEST", physical_confirmed=True)
        buf = io.BytesIO()
        Image.new("RGB", (20, 20), "purple").save(buf, "PNG")
        photo = self.act(
            "media.upload",
            second,
            entity_type="unit_resolution",
            entity_id=view["resolution"]["id"],
            category="photo",
            name="actual-unpacking.png",
            data=base64.b64encode(buf.getvalue()).decode(),
        )["id"]
        self.unpack(case, parcels, second, target)
        self.post_resolution(case)
        self.assertEqual(
            resolution_page(self.svc, self.admin, case)["act"]["snapshot"]["photos"][0]["id"], photo
        )
        self.deny(
            lambda: self.act(
                "media.archive", second, id=photo, reason="Проведённый акт не меняет свидетельства"
            )
        )

    def test_address_and_product_alias_cannot_rewrite_frozen_physical_evidence(self):
        order, parcels, unit, case, second, target = self.discrepancy()
        self.proposal(case, target)
        self.deny(
            lambda: self.act(
                "location.save",
                id=target["id"],
                version=target.get("version", 1),
                warehouse_id="wh_main",
                code="RENAMED",
                zone="Другая зона",
                kind="returns",
            ),
            "INVENTORY_LOCKED",
        )
        self.deny(
            lambda: self.act(
                "product.profile",
                id=self.ids["bulk"],
                version=1,
                profile={"manufacturer": "Изменённая идентичность"},
            ),
            "UNIT_INVENTORY_LOCKED",
        )
        self.deny(
            lambda: self.act(
                "container.parcel.measure",
                id=parcels[0]["id"],
                version=1,
                reason="Измерение не меняет зафиксированную область",
            ),
            "UNIT_INVENTORY_LOCKED",
        )

    def test_whole_box_missing_remains_a_structural_hold_without_invented_goods(self):
        order, parcels, unit, case = self.prepare()
        first = self.user("counter")
        self.physical_count(case, parcels[:1], first, (1,))
        second = self.counter_two()
        self.change_count(
            case,
            "unit_inventory.recount",
            self.admin,
            user_id=second["id"],
            physical_confirmed=True,
            reason="Проверка отсутствующего целиком места",
        )
        self.physical_count(case, parcels[:1], second, (1,))
        with self.db.connect() as c:
            target = one(
                c, "SELECT * FROM locations WHERE warehouse_id='wh_main'AND kind='returns'"
            )
        self.deny(lambda: self.proposal(case, target), "UNIT_RESOLUTION_STRUCTURE")
        self.assertEqual(self.total(), 2)
        self.assertEqual(self.doc(case)["status"], "review")

    def test_serial_marked_lot_expiry_lpn_quality_and_fractional_stock_keep_exact_lineage(self):
        from datetime import date, timedelta

        expiry = (date.today() + timedelta(days=365)).isoformat()
        mark = "010460000000000021RES-MARK\x1d91TEST\x1d92FULL"
        self.receive(key="serial", quantity="1", serials=[{"serial": "RES-SERIAL"}])
        self.receive(key="marked", quantity="1", serials=[{"serial": "RES-MARK", "mark_raw": mark}])
        self.receive(key="lot", quantity="1", lot="RES-LOT", expiry=expiry, lpn="RES-LPN")
        self.receive(key="weight", quantity="0.75", lot="RES-WEIGHT")
        order = self.act(
            "order.create",
            owner_id="owner_main",
            warehouse_id="wh_main",
            lines=[
                {"product_id": self.ids[k], "quantity": q}
                for k, q in [("serial", "1"), ("marked", "1"), ("lot", "1"), ("weight", "0.75")]
            ],
        )["id"]
        self.pick(order)
        session = self.act(
            "tsd.open", self.user("packer"), kind="packing", document_id=order, mode="multi"
        )["id"]
        first = self.add(session)
        self.item(session, barcode="RES-SERIAL")
        self.item(session, barcode="weight", quantity="0.75")
        self.close(session, first)
        second_box = self.add(session)
        self.item(session, barcode=mark)
        self.item(session, barcode="lot")
        self.close(session, second_box)
        self.commit(session)
        parcels = self.parcels(order)
        unit = self.register()
        for parcel in parcels:
            self.act("parcel.verify", id=parcel["id"], barcode=parcel["barcode"])
            self.container(unit, "container.attach", parcel_barcode=parcel["barcode"])
        case = self.act(
            "unit_inventory.plan",
            unit_id=unit,
            owner_id="owner_main",
            barcode="TOTE-TEST",
            mode="contents",
            physical_confirmed=True,
            reason="Разбор разных видов учёта без потери происхождения",
        )["id"]
        second = self.counter_two()
        for index, user in enumerate((self.user("counter"), second)):
            if index:
                self.change_count(
                    case,
                    "unit_inventory.recount",
                    self.admin,
                    user_id=user["id"],
                    physical_confirmed=True,
                    reason="Независимая полная сверка всех аналитик",
                )
            self.claim_count(case, user)
            self.change_count(case, "unit_inventory.scan", user, kind="unit", barcode="TOTE-TEST")
            for parcel in parcels:
                self.change_count(
                    case,
                    "unit_inventory.scan",
                    user,
                    kind="parcel",
                    barcode=parcel["barcode"],
                    parent_barcode="TOTE-TEST",
                )
                if parcel["barcode"] not in self.ui(case, user)["opened_barcodes"]:
                    self.change_count(
                        case,
                        "unit_inventory.parcel.open",
                        user,
                        barcode=parcel["barcode"],
                        physical_confirmed=True,
                        tamper_confirmed=True,
                        reason="Полная физическая проверка состава и аналитик",
                    )
                for line in parcel["body"]["contents"]:
                    key = next(
                        k
                        for k in ("serial", "marked", "lot", "weight")
                        if self.ids[k] == line["product_id"]
                    )
                    if key == "serial":
                        continue
                    attrs = {
                        k: line.get(k, "") for k in ("lot", "expiry", "serial", "mark_raw", "lpn")
                    }
                    self.change_count(
                        case,
                        "unit_inventory.scan",
                        user,
                        kind="goods",
                        parcel_barcode=parcel["barcode"],
                        product_id=line["product_id"],
                        barcode=key,
                        quantity="0.5" if key == "weight" else "1",
                        quality="defective" if key == "lot" else "useful",
                        serial_barcode=attrs["mark_raw"] or attrs["serial"],
                        **attrs,
                    )
            self.change_count(
                case, "unit_inventory.submit", user, physical_confirmed=True, empty_checked=True
            )
        with self.db.connect() as c:
            target = one(
                c, "SELECT * FROM locations WHERE warehouse_id='wh_main'AND kind='returns'"
            )
        self.proposal(case, target)
        self.resolve(case, "claim", second, barcode="TOTE-TEST", physical_confirmed=True)
        view = resolution_page(self.svc, second, case)
        for parcel in parcels:
            self.resolve(
                case, "begin", second, parcel_barcode=parcel["barcode"], physical_confirmed=True
            )
            for item in view["plan"]["manifest"]:
                if item["parcel_barcode"] == parcel["barcode"]:
                    self.resolve(
                        case,
                        "scan",
                        second,
                        parcel_barcode=parcel["barcode"],
                        product_id=item["product_id"],
                        barcode=view["plan"]["products"][item["product_id"]]["sku"],
                        quantity=item["quantity"],
                        serial_barcode=item["analytics"]["mark_raw"] or item["analytics"]["serial"],
                        **item["analytics"],
                    )
            self.resolve(
                case,
                "finish",
                second,
                parcel_barcode=parcel["barcode"],
                location_barcode=target["code"],
                empty_checked=True,
            )
        self.resolve(case, "submit", second, physical_confirmed=True)
        self.post_resolution(case)
        with self.db.connect() as c:
            rows = records(
                c,
                "SELECT s.*,l.kind AS location_kind FROM stock s JOIN locations l ON l.id=s.location_id WHERE s.quantity<>? ",
                ("0",),
            )
            self.assertEqual(
                next(x for x in rows if x["product_id"] == self.ids["marked"])["mark_raw"], mark
            )
            lot = next(x for x in rows if x["product_id"] == self.ids["lot"])
            self.assertEqual(
                (lot["lot"], lot["expiry"], lot["lpn"], lot["quality"]),
                ("RES-LOT", expiry, "RES-LPN", "defective"),
            )
            serial = next(x for x in rows if x["product_id"] == self.ids["serial"])
            self.assertEqual((serial["serial"], serial["location_kind"]), ("RES-SERIAL", "virtual"))
            self.assertEqual(
                sorted(
                    (x["quantity"], x["location_kind"])
                    for x in rows
                    if x["product_id"] == self.ids["weight"]
                ),
                [("0.25", "virtual"), ("0.5", "returns")],
            )


for name in (
    "prepare",
    "ui",
    "change_count",
    "claim_count",
    "register",
    "container",
    "current",
    "change",
    "start",
    "add",
    "item",
    "commit",
    "parcels",
    "deny",
    "pick",
    "close",
    "packed",
    "handover",
    "scan_carrier",
    "operate",
    "close_carrier",
):
    setattr(UnitResolutionBehavior, name, getattr(UnitInventoryBehavior, name))


class UnitResolutionTests(UnitResolutionBehavior, unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = base.WarehouseTests.setUp
    tearDown = base.WarehouseTests.tearDown
    for name in ("act", "state", "user", "receive", "order", "reserve", "ship", "total", "doc"):
        locals()[name] = getattr(base.WarehouseTests, name)


@unittest.skipUnless(
    os.environ.get("WAREHOUSE_TEST_PG_DSN"), "Explicit isolated PostgreSQL DSN required"
)
class PostgresUnitResolutionTests(UnitResolutionBehavior, unittest.TestCase):
    setUpClass = classmethod(pgbase.PostgresWarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(pgbase.PostgresWarehouseTests.tearDownClass.__func__)
    setUp = pgbase.PostgresWarehouseTests.setUp
    tearDown = pgbase.PostgresWarehouseTests.tearDown
    for name in ("act", "state", "user", "receive", "order", "reserve", "ship", "total", "doc"):
        locals()[name] = getattr(base.WarehouseTests, name)
