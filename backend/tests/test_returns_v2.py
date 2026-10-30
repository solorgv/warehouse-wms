import json, unittest, sqlite3, os
import test_system as base
import test_postgres as pgbase
from app.db import one, records, uid, dec
from app.service import AppError
from app.returns import page


class ReturnBehavior:
    def create_case(self, order, quantity="1", key="bulk", **extra):
        return self.act(
            "return.register",
            owner_id="owner_main",
            warehouse_id="wh_main",
            order_id=order,
            lines=[{"product_id": self.ids[key], "quantity": quantity}],
            reason="Покупатель возвращает товар",
            **extra,
        )["id"]

    def detail(self, ident):
        return page(self.svc, self.admin, ident)

    def change(self, ident, action, u=None, **values):
        return self.act(
            action, u, id=ident, version=self.detail(ident)["document"]["version"], **values
        )

    def arrival(self, ident, **values):
        return self.change(
            ident,
            "return.arrive",
            barcode=self.detail(ident)["case"]["return_barcode"],
            packaging_state="intact",
            physical_received=True,
            **values,
        )

    def ready(self, quantity="2"):
        self.receive(quantity=quantity)
        order = self.order(quantity=quantity)
        self.ship(order, scans=["bulk"] * int(quantity))
        ident = self.create_case(order, quantity=quantity)
        self.arrival(ident)
        self.change(ident, "return.open")
        return order, ident

    def scan(self, ident, **extra):
        return self.change(
            ident, "return.scan", product_id=self.ids["bulk"], barcode="bulk", quantity="1", **extra
        )

    def submit(self, ident, **extra):
        return self.change(ident, "return.submit", physical_complete=True, **extra)

    def post(self, ident):
        return self.change(
            ident,
            "return.post",
            quality_decisions={
                x["id"]: "useful" for x in self.detail(ident)["scans"] if not x["voided"]
            },
        )

    def deny(self, fn, code=None):
        with self.assertRaises(AppError) as result:
            fn()
        if code:
            self.assertEqual(result.exception.code, code)

    def test_registration_arrival_and_open_do_not_create_stock(self):
        self.receive(quantity="2")
        order = self.order()
        self.ship(order)
        self.assertEqual(self.total(), 0)
        ident = self.create_case(order)
        self.assertEqual(self.detail(ident)["document"]["status"], "expected")
        self.assertEqual(self.total(), 0)
        self.arrival(ident)
        self.change(ident, "return.open")
        self.assertEqual(self.total(), 0)

    def test_only_scanned_items_are_posted_to_quarantine_without_money(self):
        _, ident = self.ready()
        self.scan(ident)
        self.assertEqual(self.total(), 0)
        self.submit(ident, reason="В посылке одна штука вместо двух")
        result = self.post(ident)
        self.assertFalse(result["money_refunded"])
        self.assertEqual(self.total(), 1)
        self.assertEqual(self.detail(ident)["shortages"][0]["quantity"], "1")
        stock = [
            x
            for x in self.state()["stock"]
            if x["product_id"] == self.ids["bulk"] and dec(x["quantity"]) > 0
        ]
        self.assertTrue(all(x["state"] == "quarantine" and dec(x["available"]) == 0 for x in stock))

    def test_raw_scans_are_immutable_and_void_keeps_evidence(self):
        _, ident = self.ready()
        self.scan(ident)
        scan = self.detail(ident)["scans"][0]
        self.change(
            ident, "return.scan.void", scan_id=scan["id"], reason="Ошибочно считали единицу дважды"
        )
        self.assertEqual(self.detail(ident)["scans"][0]["voided"], 1)
        for sql in (
            "DELETE FROM return_scans WHERE id=?",
            "UPDATE return_scans SET quantity='8'WHERE id=?",
        ):
            with self.assertRaises(sqlite3.IntegrityError):
                with self.db.connect() as c:
                    c.execute(sql, (scan["id"],))

    def test_damaged_package_requires_photo_before_opening(self):
        self.receive()
        order = self.order()
        self.ship(order)
        ident = self.create_case(order)
        self.change(
            ident,
            "return.arrive",
            barcode=self.detail(ident)["case"]["return_barcode"],
            physical_received=True,
            packaging_state="damaged",
        )
        self.deny(lambda: self.change(ident, "return.open"), "RETURN_PHOTO_REQUIRED")

    def test_wrong_parcel_wrong_goods_and_excess_are_rejected(self):
        _, ident = self.ready("1")
        self.deny(
            lambda: self.change(
                ident, "return.scan", product_id=self.ids["bulk"], barcode="WRONG", quantity="1"
            ),
            "WRONG_BARCODE",
        )
        self.scan(ident)
        self.deny(lambda: self.scan(ident), "RETURN_EXCESS")

    def test_full_check_requires_shortage_reason_and_quality_decisions(self):
        _, ident = self.ready()
        self.scan(ident)
        self.deny(lambda: self.submit(ident))
        self.submit(ident, reason="Проверено, отсутствует одна штука")
        self.deny(lambda: self.change(ident, "return.post"))
        self.assertEqual(self.total(), 0)

    def test_pending_return_quantity_blocks_another_registration(self):
        _, ident = self.ready()
        order = self.detail(ident)["case"]["source_order"]
        self.deny(lambda: self.create_case(order), "RETURN_LIMIT")

    def test_cancel_before_arrival_releases_expected_return_capacity(self):
        self.receive()
        order = self.order()
        self.ship(order)
        ident = self.create_case(order, quantity="2")
        self.change(ident, "return.cancel", reason="Покупатель отказался отправлять")
        other = self.create_case(order, quantity="2")
        self.assertNotEqual(other, ident)
        self.arrival(other)
        self.deny(
            lambda: self.change(other, "return.cancel", reason="Нельзя потерять прибывшую посылку")
        )

    def test_foreign_client_cannot_read_or_process_return(self):
        _, ident = self.ready()
        self.deny(lambda: self.change(ident, "return.open", self.user("owner")))
        with self.db.connect() as c:
            foreign = self.svc.parse_user(one(c, "SELECT * FROM users WHERE role='owner'"))
        foreign = {**foreign, "owners": ["foreign"]}
        # Read API refreshes the actual user, so mutate its persisted scope explicitly.
        with self.db.connect() as c:
            c.execute("UPDATE users SET owners='[\"foreign\"]'WHERE id=?", (foreign["id"],))
        self.deny(lambda: page(self.svc, foreign, ident), "FORBIDDEN_CONTEXT")

    def test_explicit_handover_fences_previous_physical_custodian(self):
        _, ident = self.ready()
        chief = self.user("chief")
        self.change(
            ident,
            "return.handover",
            user_id=chief["id"],
            physical_confirmed=True,
            reason="Передаём фактическую посылку начальнику",
        )
        self.deny(lambda: self.scan(ident), "RETURN_CUSTODY")
        self.change(
            ident, "return.scan", chief, product_id=self.ids["bulk"], barcode="bulk", quantity="1"
        )

    def test_unknown_order_parcel_is_registered_without_stock(self):
        ident = self.act(
            "return.register",
            owner_id="owner_main",
            warehouse_id="wh_main",
            return_kind="unknown",
            reason="Возврат без понятного номера заказа",
            parcel_barcode="UNKNOWN-RETURN-PARCEL",
            unknown_order_reference="Неизвестный номер",
        )["id"]
        self.arrival(ident)
        self.assertEqual(self.detail(ident)["document"]["status"], "identification")
        self.assertEqual(self.total(), 0)
        self.deny(lambda: self.change(ident, "return.open"))

    def test_quantity_remains_available_for_a_later_return_batch(self):
        order, ident = self.ready()
        self.scan(ident)
        self.submit(ident, reason="Фактически прислали первую единицу")
        self.post(ident)
        second = self.create_case(order)
        self.arrival(second)
        self.change(second, "return.open")
        self.scan(second)
        self.submit(second)
        self.post(second)
        self.assertEqual(self.total(), 2)
        self.deny(lambda: self.create_case(order), "RETURN_LIMIT")

    def test_serial_scan_must_match_the_shipped_unit_and_cannot_repeat(self):
        self.receive(key="serial", quantity="2", serials=["SER-RET-1", "SER-RET-2"])
        order = self.order(quantity="2", key="serial")
        self.ship(order, scans=["SER-RET-1", "SER-RET-2"])
        ident = self.create_case(order, quantity="2", key="serial")
        self.arrival(ident)
        self.change(ident, "return.open")
        self.deny(
            lambda: self.change(
                ident, "return.scan", product_id=self.ids["serial"], barcode="FOREIGN-SERIAL"
            ),
            "RETURN_WRONG_SERIAL",
        )
        self.change(ident, "return.scan", product_id=self.ids["serial"], barcode="SER-RET-1")
        self.deny(
            lambda: self.change(
                ident, "return.scan", product_id=self.ids["serial"], barcode="SER-RET-1"
            ),
            "RETURN_SERIAL_DUPLICATE",
        )

    def test_stale_version_does_not_duplicate_scan(self):
        _, ident = self.ready()
        v = self.detail(ident)["document"]["version"]
        self.scan(ident)
        self.deny(
            lambda: self.act(
                "return.scan",
                id=ident,
                version=v,
                product_id=self.ids["bulk"],
                barcode="bulk",
                quantity="1",
            ),
            "VERSION_CONFLICT",
        )
        self.assertEqual(len(self.detail(ident)["scans"]), 1)

    def test_client_can_register_expected_return_but_cannot_confirm_arrival(self):
        self.receive()
        order = self.order()
        self.ship(order)
        user = self.user("owner")
        ident = self.act(
            "return.register",
            user,
            owner_id="owner_main",
            warehouse_id="wh_main",
            order_id=order,
            lines=[{"product_id": self.ids["bulk"], "quantity": "1"}],
            reason="Клиент зарегистрировал ожидаемую посылку",
        )["id"]
        self.deny(
            lambda: self.change(
                ident,
                "return.arrive",
                user,
                barcode=self.detail(ident)["case"]["return_barcode"],
                packaging_state="intact",
                physical_received=True,
            )
        )
        self.assertEqual(self.detail(ident)["document"]["status"], "expected")

    def test_packaging_photo_is_fixed_before_opening(self):
        from PIL import Image
        import io, base64

        self.receive()
        order = self.order()
        self.ship(order)
        ident = self.create_case(order)
        self.change(
            ident,
            "return.arrive",
            barcode=self.detail(ident)["case"]["return_barcode"],
            packaging_state="damaged",
            physical_received=True,
        )
        buffer = io.BytesIO()
        Image.new("RGB", (5, 5), "green").save(buffer, "PNG")
        photo = self.act(
            "media.upload",
            entity_type="document",
            entity_id=ident,
            category="photo",
            name="package.png",
            data=base64.b64encode(buffer.getvalue()).decode(),
        )["id"]
        self.change(ident, "return.open")
        self.deny(
            lambda: self.act("media.archive", id=photo, reason="Попытка скрыть состояние упаковки"),
            "RETURN_PHOTO_IMMUTABLE",
        )

    def test_final_act_is_immutable_and_contains_actual_shortage(self):
        _, ident = self.ready()
        self.scan(ident)
        self.submit(ident, reason="Второй единицы фактически нет")
        self.post(ident)
        with self.db.connect() as c:
            act = one(c, "SELECT * FROM return_acts WHERE return_id=?", (ident,))
            snapshot = json.loads(act["snapshot"])
            self.assertEqual(snapshot["shortages"][0]["quantity"], "1")
            self.assertFalse(snapshot["money_refunded"])
        for sql in (
            "DELETE FROM return_acts WHERE id=?",
            "UPDATE return_acts SET snapshot='{}'WHERE id=?",
        ):
            with self.assertRaises(sqlite3.IntegrityError):
                with self.db.connect() as c:
                    c.execute(sql, (act["id"],))

    def test_explicit_full_return_emits_full_process_fact(self):
        self.receive(quantity="2")
        order = self.order()
        self.ship(order)
        ident = self.create_case(order, quantity="2", return_kind="full")
        self.arrival(ident)
        self.change(ident, "return.open")
        self.scan(ident)
        self.submit(ident, reason="Полная посылка с недовложением")
        self.post(ident)
        events = [x for x in self.state()["outbox"] if x["body"].get("return_id") == ident]
        self.assertTrue(any(x["kind"] == "orders_full_return" for x in events))
        self.assertFalse(any(x["body"].get("money_refunded") for x in events))

    def test_marked_return_requires_original_full_raw_code(self):
        raw = "010460000000000021RETTEST\x1d91TEST\x1d92NOTLEGAL"
        self.receive(key="marked", quantity="1", serials=[{"serial": "RETTEST", "mark_raw": raw}])
        order = self.order(quantity="1", key="marked")
        self.ship(order, scans=[raw])
        ident = self.create_case(order, key="marked")
        self.arrival(ident)
        self.change(ident, "return.open")
        self.deny(
            lambda: self.change(
                ident, "return.scan", product_id=self.ids["marked"], barcode="RETTEST"
            ),
            "RETURN_WRONG_SERIAL",
        )
        self.change(ident, "return.scan", product_id=self.ids["marked"], barcode=raw)
        self.assertEqual(self.detail(ident)["scans"][0]["mark_raw"], raw)

    def test_barcode_recognition_is_read_only_and_scoped_to_expected_goods(self):
        _, ident = self.ready()
        before = self.detail(ident)["document"]["version"]
        result = self.change(ident, "return.resolve", barcode="CODE-bulk")
        self.assertEqual(result["product"]["id"], self.ids["bulk"])
        self.assertEqual(result["factor"], "1")
        self.assertEqual(self.detail(ident)["document"]["version"], before)
        self.assertEqual(self.detail(ident)["scans"], [])
        self.assertEqual(self.total(), 0)
        self.deny(
            lambda: self.change(ident, "return.resolve", barcode="CODE-serial"),
            "RETURN_BARCODE_NOT_EXPECTED",
        )

    def test_barcode_only_bulk_scan_does_not_need_a_manual_product_selection(self):
        _, ident = self.ready()
        self.change(ident, "return.scan", barcode="CODE-bulk", quantity="1")
        scans = self.detail(ident)["scans"]
        self.assertEqual(len(scans), 1)
        self.assertEqual(scans[0]["product_id"], self.ids["bulk"])
        self.assertEqual(self.total(), 0)

    def test_serial_recognition_only_accepts_the_actually_shipped_serial(self):
        self.receive(key="serial", quantity="1", serials=["RET-AUTO-1"])
        order = self.order(quantity="1", key="serial")
        self.ship(order, scans=["RET-AUTO-1"])
        ident = self.create_case(order, key="serial")
        self.arrival(ident)
        self.change(ident, "return.open")
        self.deny(
            lambda: self.change(ident, "return.resolve", barcode="RET-AUTO-FOREIGN"),
            "RETURN_BARCODE_NOT_EXPECTED",
        )
        self.assertEqual(
            self.change(ident, "return.resolve", barcode="RET-AUTO-1")["product"]["id"],
            self.ids["serial"],
        )
        self.change(ident, "return.scan", barcode="RET-AUTO-1")
        self.assertEqual(self.detail(ident)["scans"][0]["serial"], "RET-AUTO-1")

    def test_marked_recognition_never_substitutes_sku_or_short_serial_for_raw_code(self):
        raw = "010460000000000021RETAUTO\x1d91TEST\x1d92NOTLEGAL"
        self.receive(key="marked", quantity="1", serials=[{"serial": "RETAUTO", "mark_raw": raw}])
        order = self.order(quantity="1", key="marked")
        self.ship(order, scans=[raw])
        ident = self.create_case(order, key="marked")
        self.arrival(ident)
        self.change(ident, "return.open")
        for code in ["marked", "RETAUTO"]:
            self.deny(
                lambda: self.change(ident, "return.resolve", barcode=code),
                "RETURN_BARCODE_NOT_EXPECTED",
            )
        self.change(ident, "return.scan", barcode=raw)
        self.assertEqual(self.detail(ident)["scans"][0]["mark_raw"], raw)

    def test_lot_suggestions_do_not_fabricate_physical_batch_or_expiry(self):
        self.receive(key="weight", quantity="1", lot="LOT-AUTO", expiry="2027-12-31")
        order = self.order(quantity="1", key="weight")
        self.ship(order, scans=["weight"])
        ident = self.create_case(order, key="weight", quantity="0.375")
        self.arrival(ident)
        self.change(ident, "return.open")
        result = self.change(ident, "return.resolve", barcode="CODE-weight")
        self.assertEqual(result["product"]["unit"], "кг")
        self.assertEqual(result["shipped_lots"], [{"lot": "LOT-AUTO", "expiry": "2027-12-31"}])
        self.deny(
            lambda: self.change(ident, "return.scan", barcode="CODE-weight", quantity="0.375")
        )
        self.assertEqual(self.detail(ident)["scans"], [])
        self.change(
            ident,
            "return.scan",
            barcode="CODE-weight",
            quantity="0.375",
            lot="LOT-AUTO",
            expiry="2027-12-31",
        )
        self.assertEqual(self.detail(ident)["scans"][0]["quantity"], "0.375")

    def test_ambiguous_code_requires_explicit_expected_product(self):
        other = self.act(
            "product.save",
            owner_id="owner_main",
            sku="other",
            name="Другой товар",
            barcodes=["OTHER-OLD"],
        )["id"]
        self.receive(quantity="1")
        lines = [{"product_id": other, "quantity": "1", "location_id": self.loc}]
        receipt = self.act(
            "receipt.create", owner_id="owner_main", warehouse_id="wh_main", lines=lines
        )["id"]
        self.act("receipt.post", id=receipt, lines=lines)
        order = self.act(
            "order.create",
            owner_id="owner_main",
            warehouse_id="wh_main",
            lines=[
                {"product_id": self.ids["bulk"], "quantity": "1"},
                {"product_id": other, "quantity": "1"},
            ],
        )["id"]
        self.ship(order, scans=["bulk", "other"])
        self.act(
            "product.save",
            id=other,
            owner_id="owner_main",
            sku="other",
            name="Другой товар",
            barcodes=["bulk"],
        )
        ident = self.act(
            "return.register",
            owner_id="owner_main",
            warehouse_id="wh_main",
            order_id=order,
            reason="Два ожидаемых товара с неоднозначным кодом",
            lines=[
                {"product_id": self.ids["bulk"], "quantity": "1"},
                {"product_id": other, "quantity": "1"},
            ],
        )["id"]
        self.arrival(ident)
        self.change(ident, "return.open")
        self.deny(
            lambda: self.change(ident, "return.resolve", barcode="bulk"), "RETURN_BARCODE_AMBIGUOUS"
        )
        self.deny(
            lambda: self.change(ident, "return.scan", barcode="bulk"), "RETURN_BARCODE_AMBIGUOUS"
        )
        self.assertEqual(self.detail(ident)["scans"], [])
        self.assertEqual(
            self.change(ident, "return.resolve", barcode="bulk", product_id=other)["product"]["id"],
            other,
        )
        self.change(ident, "return.scan", barcode="bulk", product_id=other)

    def test_barcode_recognition_obeys_permission_and_physical_custody(self):
        _, ident = self.ready()
        self.deny(lambda: self.change(ident, "return.resolve", self.user("owner"), barcode="bulk"))
        self.deny(
            lambda: self.change(ident, "return.resolve", self.user("quality"), barcode="bulk"),
            "RETURN_CUSTODY",
        )
        self.assertEqual(self.detail(ident)["scans"], [])

    def test_unopened_return_cannot_be_recognized_as_ready_for_scanning(self):
        self.receive()
        order = self.order()
        self.ship(order)
        ident = self.create_case(order)
        self.arrival(ident)
        self.deny(lambda: self.change(ident, "return.resolve", barcode="bulk"))
        self.assertEqual(self.detail(ident)["document"]["status"], "arrived")
        self.assertEqual(self.detail(ident)["scans"], [])

    def test_original_order_barcode_is_accepted_after_catalogue_alias_changes(self):
        _, ident = self.ready()
        self.act(
            "product.save",
            id=self.ids["bulk"],
            owner_id="owner_main",
            sku="bulk",
            name="Новая карточка того же товара",
            barcodes=["NEW-ALIAS"],
        )
        self.assertEqual(
            self.change(ident, "return.resolve", barcode="CODE-bulk")["product"]["id"],
            self.ids["bulk"],
        )
        self.change(ident, "return.scan", barcode="CODE-bulk")
        self.assertEqual(self.detail(ident)["scans"][0]["barcode"], "CODE-bulk")

    def test_changed_barcode_factor_cannot_silently_change_return_quantity(self):
        _, ident = self.ready()
        self.act(
            "product.save",
            id=self.ids["bulk"],
            owner_id="owner_main",
            sku="bulk",
            name="Изменённая упаковочная единица",
            barcodes=[{"code": "CODE-bulk", "factor": "10"}],
        )
        self.deny(
            lambda: self.change(ident, "return.resolve", barcode="CODE-bulk"),
            "RETURN_BARCODE_FACTOR_CHANGED",
        )
        self.deny(
            lambda: self.change(
                ident, "return.scan", product_id=self.ids["bulk"], barcode="CODE-bulk", quantity="1"
            ),
            "RETURN_BARCODE_FACTOR_CHANGED",
        )
        self.assertEqual(self.detail(ident)["scans"], [])
        self.change(ident, "return.scan", barcode="bulk")
        self.assertEqual(self.detail(ident)["scans"][0]["quantity"], "1")

    def test_changed_product_profile_blocks_intake_until_compatible_again(self):
        order, ident = self.ready("1")

        def profile(unit):
            self.act(
                "product.save",
                id=self.ids["bulk"],
                owner_id="owner_main",
                sku="bulk",
                name="Проверка неизменности единицы заказа",
                unit=unit,
            )

        profile("кг")
        self.deny(
            lambda: self.change(ident, "return.resolve", barcode="bulk"), "RETURN_PROFILE_CHANGED"
        )
        self.deny(lambda: self.scan(ident), "RETURN_PROFILE_CHANGED")
        self.deny(lambda: self.create_case(order), "RETURN_PROFILE_CHANGED")
        profile("шт")
        self.scan(ident)
        self.submit(ident)
        profile("кг")
        self.deny(lambda: self.post(ident), "RETURN_PROFILE_CHANGED")
        self.assertEqual(self.total(), 0)
        profile("шт")
        self.post(ident)
        self.assertEqual(self.total(), 1)

    def empty_photo(self, ident):
        from PIL import Image
        import io, base64

        buffer = io.BytesIO()
        picture = Image.new("RGB", (8, 8), "white")
        picture.putpixel((0, 0), tuple(os.urandom(3)))
        picture.save(buffer, "PNG")
        return self.act(
            "media.upload",
            entity_type="document",
            entity_id=ident,
            category="photo",
            name="empty-content.png",
            caption="Учебное фото содержимого после вскрытия",
            data=base64.b64encode(buffer.getvalue()).decode(),
        )["id"]

    def submit_empty(self, ident, photo=None):
        return self.submit(
            ident,
            empty_parcel_confirmed=True,
            empty_photo_ids=[photo or self.empty_photo(ident)],
            reason="Посылка полностью проверена: внутри нет ни одного ожидаемого товара",
        )

    def approve_empty(self, ident, u=None, **extra):
        return self.change(
            ident,
            "return.post",
            u or self.user("quality"),
            quality_decisions={},
            empty_parcel_approved=True,
            reason="Независимая проверка и материалы подтверждают пустое содержимое",
            **extra,
        )

    def test_empty_parcel_requires_explicit_confirmation_and_evidence(self):
        _, ident = self.ready()
        self.deny(
            lambda: self.submit(ident, reason="Товаров в посылке нет"), "RETURN_EMPTY_CONFIRMATION"
        )
        self.deny(
            lambda: self.submit(
                ident, empty_parcel_confirmed=True, reason="Посылка пуста, проверена полностью"
            ),
            "RETURN_EMPTY_EVIDENCE",
        )
        self.assertEqual(self.detail(ident)["document"]["status"], "receiving")
        self.assertEqual(self.total(), 0)

    def test_empty_evidence_must_be_added_after_opening_not_a_packaging_photo(self):
        self.receive()
        order = self.order()
        self.ship(order)
        ident = self.create_case(order)
        self.arrival(ident)
        before = self.empty_photo(ident)
        self.change(ident, "return.open")
        self.deny(lambda: self.submit_empty(ident, before), "RETURN_EMPTY_EVIDENCE")
        self.submit_empty(ident)
        self.assertEqual(self.detail(ident)["document"]["status"], "review")

    def test_empty_evidence_cannot_come_from_another_parcel(self):
        _, first = self.ready("1")
        _, second = self.ready("1")
        photo = self.empty_photo(second)
        self.deny(lambda: self.submit_empty(first, photo), "RETURN_EMPTY_EVIDENCE")
        self.assertEqual(self.detail(first)["document"]["status"], "receiving")

    def test_archived_photo_does_not_prove_empty_contents(self):
        _, ident = self.ready()
        photo = self.empty_photo(ident)
        self.act("media.archive", id=photo, reason="Учебный материал признан ошибочным до подачи")
        self.deny(lambda: self.submit_empty(ident, photo), "RETURN_EMPTY_EVIDENCE")

    def test_active_scans_cannot_be_submitted_as_an_empty_parcel(self):
        _, ident = self.ready()
        self.scan(ident)
        self.deny(lambda: self.submit_empty(ident), "RETURN_EMPTY_CONFIRMATION")
        self.assertEqual(len(self.detail(ident)["scans"]), 1)

    def test_empty_intake_adds_no_stock_and_never_uses_expected_lines_as_actual(self):
        _, ident = self.ready()
        self.submit_empty(ident)
        result = self.approve_empty(ident)
        detail = self.detail(ident)
        self.assertTrue(result["empty_parcel"])
        self.assertFalse(result["stock_changed"])
        self.assertFalse(result["quarantined"])
        self.assertFalse(result["money_refunded"])
        self.assertEqual(self.total(), 0)
        self.assertEqual(detail["document"]["body"]["lines"], [])
        self.assertFalse(detail["stock_changed"])
        self.assertEqual(detail["shortages"][0]["quantity"], "2")
        with self.db.connect() as c:
            self.assertFalse(
                records(
                    c,
                    "SELECT m.id FROM movements m JOIN events e ON e.id=m.event_id WHERE e.object_id=?",
                    (ident,),
                )
            )

    def test_empty_intake_requires_a_separate_quality_reviewer(self):
        _, ident = self.ready()
        self.submit_empty(ident)
        self.deny(lambda: self.approve_empty(ident, self.admin), "RETURN_EMPTY_SEPARATION")
        self.assertEqual(self.detail(ident)["document"]["status"], "review")
        self.approve_empty(ident)

    def test_empty_quality_review_requires_explicit_approval_and_reason(self):
        _, ident = self.ready()
        self.submit_empty(ident)
        quality = self.user("quality")
        self.deny(
            lambda: self.change(ident, "return.post", quality, quality_decisions={}),
            "RETURN_EMPTY_APPROVAL",
        )
        self.deny(
            lambda: self.change(
                ident,
                "return.post",
                quality,
                quality_decisions={},
                empty_parcel_approved=True,
                reason="нет",
            ),
            "RETURN_EMPTY_APPROVAL",
        )
        self.assertEqual(self.total(), 0)

    def test_empty_evidence_is_protected_during_review_and_after_approval(self):
        _, ident = self.ready()
        photo = self.empty_photo(ident)
        self.submit_empty(ident, photo)
        self.deny(
            lambda: self.act(
                "media.archive", id=photo, reason="Попытка скрыть уже заявленные материалы"
            ),
            "RETURN_PHOTO_IMMUTABLE",
        )
        self.approve_empty(ident)
        self.deny(
            lambda: self.act(
                "media.archive", id=photo, reason="Попытка изменить материал итогового акта"
            ),
            "RETURN_PHOTO_IMMUTABLE",
        )

    def test_voided_scan_stays_in_empty_parcel_act_without_creating_stock(self):
        _, ident = self.ready("1")
        self.scan(ident)
        scan = self.detail(ident)["scans"][0]
        self.change(
            ident,
            "return.scan.void",
            scan_id=scan["id"],
            reason="Первичная ошибочная запись: фактически товара нет",
        )
        self.submit_empty(ident)
        self.approve_empty(ident)
        with self.db.connect() as c:
            snapshot = json.loads(
                one(c, "SELECT snapshot FROM return_acts WHERE return_id=?", (ident,))["snapshot"]
            )
        self.assertEqual(snapshot["scans"][0]["voided"], 1)
        self.assertEqual(self.total(), 0)
        self.assertEqual(snapshot["stock_state"], "no_goods_received")

    def test_original_quantity_can_arrive_in_a_later_batch_after_empty_parcel(self):
        order, ident = self.ready("1")
        self.submit_empty(ident)
        self.approve_empty(ident)
        later = self.create_case(order)
        self.arrival(later)
        self.change(later, "return.open")
        self.scan(later)
        self.submit(later)
        self.post(later)
        self.assertEqual(self.total(), 1)
        self.deny(lambda: self.create_case(order), "RETURN_LIMIT")

    def test_empty_act_preserves_materials_original_labels_and_is_immutable(self):
        from app.returns import act

        _, ident = self.ready()
        photo = self.empty_photo(ident)
        self.submit_empty(ident, photo)
        self.approve_empty(ident)
        with self.db.connect() as c:
            record = one(c, "SELECT * FROM return_acts WHERE return_id=?", (ident,))
            snapshot = json.loads(record["snapshot"])
        self.assertEqual(snapshot["empty_parcel_evidence"][0]["id"], photo)
        self.assertEqual(snapshot["product_labels"][self.ids["bulk"]]["name"], "bulk")
        self.act(
            "product.save",
            id=self.ids["bulk"],
            owner_id="owner_main",
            sku="bulk",
            name="Переименованный после акта товар",
        )
        rendered = act(self.svc, self.admin, ident, True)
        self.assertIn("Посылка фактически пуста", rendered)
        self.assertIn("bulk", rendered)
        self.assertNotIn("Переименованный после акта товар", rendered)
        with self.assertRaises(sqlite3.IntegrityError):
            with self.db.connect() as c:
                c.execute("DELETE FROM return_acts WHERE id=?", (record["id"],))

    def test_unidentified_order_cannot_finish_as_an_empty_known_return(self):
        ident = self.act(
            "return.register",
            owner_id="owner_main",
            warehouse_id="wh_main",
            return_kind="unknown",
            reason="Учебная неопознанная посылка без исходного заказа",
        )["id"]
        self.arrival(ident)
        self.deny(lambda: self.submit_empty(ident))
        self.assertEqual(self.detail(ident)["document"]["status"], "identification")

    def test_another_employee_cannot_submit_the_custodians_empty_confirmation(self):
        _, ident = self.ready()
        photo = self.empty_photo(ident)
        self.deny(
            lambda: self.change(
                ident,
                "return.submit",
                self.user("quality"),
                physical_complete=True,
                empty_parcel_confirmed=True,
                empty_photo_ids=[photo],
                reason="Попытка подать проверку без передачи физической посылки",
            ),
            "RETURN_CUSTODY",
        )


class ReturnTests(ReturnBehavior, unittest.TestCase):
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


@unittest.skipUnless(
    os.environ.get("WAREHOUSE_TEST_PG_DSN"), "PostgreSQL suite requires an explicit test DSN"
)
class PostgresReturnTests(ReturnBehavior, unittest.TestCase):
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
