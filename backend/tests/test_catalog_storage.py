import base64, copy, io, json, unittest, os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from PIL import Image
import test_system as base
import test_postgres as pgbase
from app.db import one, records, uid, dumps, dec
from app.service import AppError
from app.catalog import order_items, product_data
from app.media import read as read_media, media_list
from app.storage import browse
from app.unknown import get_unknown, list_unknown


class DomainBehavior:
    def image(self, color="blue", size=(160, 100)):
        out = io.BytesIO()
        Image.new("RGB", size, color).save(out, format="PNG")
        return base64.b64encode(out.getvalue()).decode()

    def media(self, entity="product", ident=None, user=None, **extra):
        return self.act(
            "media.upload",
            user,
            entity_type=entity,
            entity_id=ident or self.ids["bulk"],
            name="photo.png",
            data=self.image(),
            **extra,
        )

    def product_row(self, key="bulk"):
        with self.db.connect() as c:
            return product_data(one(c, "SELECT * FROM products WHERE id=?", (self.ids[key],)))

    def profile(self, key="bulk", **fields):
        p = self.product_row(key)
        return self.act("product.profile", id=p["id"], version=p["version"], profile=fields)

    def unknown(self, quantity="2", **extra):
        payload = {
            "owner_id": "owner_main",
            "warehouse_id": "wh_main",
            "incoming_code": uid("TRACK_"),
            "quantity": quantity,
            "description": "Незаявленный товар",
            "location_id": self.loc,
            "location_barcode": "A-01-01",
            **extra,
        }
        return self.act("unknown.receive", self.user("receiver"), **payload)["id"]

    def unknown_row(self, ident):
        with self.db.connect() as c:
            return get_unknown(self.svc, c, self.admin, ident)

    def propose(self, ident, lines=None, user=None):
        row = self.unknown_row(ident)
        return self.act(
            "unknown.propose",
            user or self.user("owner"),
            id=ident,
            version=row["version"],
            lines=lines or [{"product_id": self.ids["bulk"], "quantity": row["quantity"]}],
            reason="Клиент подтвердил товар",
        )

    def convert(self, ident, **extra):
        row = self.unknown_row(ident)
        with self.db.connect() as c:
            location = one(c, "SELECT code FROM locations WHERE id=?", (row["location_id"],))[
                "code"
            ]
        payload = {
            "id": ident,
            "version": row["version"],
            "source_barcode": location,
            "barcode": row["number"],
            "location_id": self.loc,
            "location_barcode": "A-01-01",
            "reason": "Проверено и размещено",
            **extra,
        }
        return self.act("unknown.post", self.user("receiver"), **payload)

    def request_change(self, order, quantity="3", user=None):
        doc = self.doc(order)
        lines = copy.deepcopy(doc["body"]["lines"])
        lines[0]["quantity"] = quantity
        return self.act(
            "order.change.request",
            user or self.user("owner"),
            id=order,
            version=doc["version"],
            lines=lines,
            reason="Изменилось количество",
        )["id"]

    def approve(self, change, **extra):
        with self.db.connect() as c:
            r = one(c, "SELECT * FROM order_changes WHERE id=?", (change,))
        doc = self.doc(r["order_id"])
        return self.act(
            "order.change.approve",
            self.user("chief"),
            id=change,
            version=r["version"],
            order_version=doc["version"],
            reason="Согласовано начальником смены",
            **extra,
        )

    def complete_task(self, ident):
        user = self.user("picker")
        self.act("task.claim", user, id=ident)
        for _ in range(100):
            with self.db.connect() as c:
                task = one(c, "SELECT * FROM tasks WHERE id=?", (ident,))
                body = json.loads(task["body"])
                line = next((l for l in body["lines"] if not l.get("done")), None)
                if not line:
                    return
                stock = one(c, "SELECT * FROM stock WHERE id=?", (line["stock_id"],))
                product = one(c, "SELECT * FROM products WHERE id=?", (line["product_id"],))
                source = one(c, "SELECT code FROM locations WHERE id=?", (stock["location_id"],))[
                    "code"
                ]
                dest = one(c, "SELECT code FROM locations WHERE id=?", (line["destination_id"],))[
                    "code"
                ]
            code = (
                source
                if not line.get("source_verified")
                else stock["serial"] or product["sku"]
                if dec(line.get("confirmed", 0)) < dec(line["quantity"])
                else dest
            )
            self.act(
                "task.scan",
                user,
                id=ident,
                version=task["version"],
                lease=task["lease"],
                barcode=code,
            )
        self.fail("Задание не завершилось")

    def test_product_snapshot_is_server_generated_and_survives_catalog_changes(self):
        self.profile(
            tnved_code="1234567890",
            hs_code="123456",
            origin_country="CN",
            brand="Первый бренд",
            currency="EUR",
            declared_value="10",
        )
        order = self.order()
        initial = self.doc(order)["body"]["lines"][0]
        self.assertEqual(initial["currency"], "RUB")
        self.profile(tnved_code="9876543210", brand="Новый бренд")
        response = order_items(self.svc, self.admin, order)
        item = response["items"][0]
        self.assertEqual(item["snapshot"]["profile"]["tnved_code"], "1234567890")
        self.assertEqual(item["current"]["profile"]["tnved_code"], "9876543210")
        self.assertTrue(item["snapshot"]["captured_at"])
        malicious = self.act(
            "order.create",
            owner_id="owner_main",
            warehouse_id="wh_main",
            lines=[
                {
                    "product_id": self.ids["bulk"],
                    "quantity": "1",
                    "product_snapshot": {"name": "Подмена"},
                }
            ],
        )["id"]
        self.assertNotEqual(
            self.doc(malicious)["body"]["lines"][0]["product_snapshot"]["name"], "Подмена"
        )

    def test_snapshot_command_does_not_mutate_request_and_retries_same_result(self):
        payload = {
            "action": "order.create",
            "command_id": uid(),
            "owner_id": "owner_main",
            "warehouse_id": "wh_main",
            "lines": [{"product_id": self.ids["bulk"], "quantity": "1"}],
        }
        original = copy.deepcopy(payload)
        first = self.svc.act(self.admin, payload)
        self.assertEqual(payload, original)
        self.assertEqual(first, self.svc.act(self.admin, payload))

    def test_profile_validation_version_and_extension_fields(self):
        row = self.product_row()
        self.act("product.save", **{**row, "attributes": {"custom_dimension": "M"}})
        self.profile(
            tnved_code="1234567890",
            hs_code="123456",
            net_weight_g="100",
            gross_weight_g="110",
            origin_country="cn",
        )
        self.assertEqual(self.product_row()["attributes"]["custom_dimension"], "M")
        self.assertEqual(self.product_row()["profile"]["origin_country"], "CN")
        for profile in (
            {"tnved_code": "123"},
            {"hs_code": "abc"},
            {"net_weight_g": "200", "gross_weight_g": "100"},
            {"origin_country": "CHINA"},
        ):
            p = self.product_row()
            with self.assertRaises(AppError):
                self.act("product.profile", id=p["id"], version=p["version"], profile=profile)
        with self.assertRaises(AppError):
            self.act("product.profile", id=row["id"], version=row["version"], profile={})

    def test_profile_and_order_dossier_scope(self):
        with self.assertRaises(AppError):
            self.act(
                "product.profile", self.user("owner"), id=self.ids["foreign"], version=1, profile={}
            )
        order = self.order()
        foreign = self.act(
            "order.create",
            owner_id="foreign",
            warehouse_id="foreign_wh",
            lines=[{"product_id": self.ids["foreign"], "quantity": "1"}],
        )["id"]
        with self.assertRaises(AppError):
            order_items(self.svc, self.user("owner"), foreign)
        self.assertEqual(order_items(self.svc, self.user("owner"), order)["id"], order)

    def test_order_items_pages_and_live_reserved_analytics(self):
        self.receive()
        order = self.act(
            "order.create",
            owner_id="owner_main",
            warehouse_id="wh_main",
            lines=[{"product_id": self.ids["bulk"], "quantity": "1"} for _ in range(3)],
        )["id"]
        self.reserve(order)
        page = order_items(self.svc, self.admin, order, limit=2)
        self.assertEqual(page["total"], 3)
        self.assertEqual(page["next_offset"], 2)
        self.assertTrue(page["items"][0]["locations"])
        last = order_items(self.svc, self.admin, order, offset=2, limit=2)
        self.assertEqual(len(last["items"]), 1)
        with self.assertRaises(AppError):
            order_items(self.svc, self.admin, order, line_id="foreign-line")

    def test_photo_content_validation_thumbnail_and_deduplication(self):
        photo = self.media()
        duplicate = self.media()
        self.assertEqual(photo["id"], duplicate["id"])
        blob, mime, row = read_media(self.svc, self.user("picker"), photo["id"], thumbnail=True)
        self.assertEqual(mime, "image/jpeg")
        self.assertTrue(blob.startswith(b"\xff\xd8"))
        self.assertEqual(row["width"], 160)
        for content in (
            base64.b64encode(b"<html>not an image</html>").decode(),
            base64.b64encode(b"\x89PNG\r\n\x1a\n").decode(),
        ):
            with self.assertRaises(AppError):
                self.act(
                    "media.upload",
                    entity_type="product",
                    entity_id=self.ids["bulk"],
                    data=content,
                    name="fake.png",
                )
        with self.assertRaises(AppError):
            self.act(
                "media.upload",
                entity_type="product",
                entity_id=self.ids["bulk"],
                data=self.image(size=(6000, 4000)),
                name="too-many-pixels.png",
            )

    def test_photo_permissions_and_pdf_visibility(self):
        photo = self.media(user=self.user("receiver"))
        read_media(self.svc, self.user("client_viewer"), photo["id"])
        foreign = self.media(ident=self.ids["foreign"])
        with self.assertRaises(AppError):
            read_media(self.svc, self.user("client_viewer"), foreign["id"])
        with self.assertRaises(AppError):
            self.media(user=self.user("client_viewer"))
        pdf = self.act(
            "media.upload",
            entity_type="product",
            entity_id=self.ids["bulk"],
            category="document",
            name="certificate.pdf",
            data=base64.b64encode(b"%PDF-1.7\nexample").decode(),
        )
        with self.assertRaises(AppError):
            read_media(self.svc, self.user("picker"), pdf["id"])
        with self.db.connect() as c:
            self.assertEqual(
                len(media_list(self.svc, c, self.user("picker"), "product", self.ids["bulk"])), 1
            )

    def test_archived_photo_is_preserved_only_in_bound_order_history(self):
        photo = self.media()
        order = self.order()
        self.act("media.archive", id=photo["id"], reason="Новая версия фото")
        with self.assertRaises(AppError):
            read_media(self.svc, self.admin, photo["id"])
        read_media(self.svc, self.user("owner"), photo["id"], order_id=order)
        other = self.order()
        with self.assertRaises(AppError):
            read_media(self.svc, self.admin, photo["id"], order_id=other)
        result = order_items(self.svc, self.user("owner"), order)
        self.assertEqual(result["items"][0]["snapshot_media"][0]["id"], photo["id"])
        self.assertFalse(result["items"][0]["media"])

    def test_storage_links_follow_real_reservations_and_disappear_after_ship(self):
        self.receive()
        order = self.order()
        self.reserve(order)
        page = browse(self.svc, self.admin, {"warehouse_id": "wh_main", "cell_id": self.loc})
        self.assertEqual(page["orders"][0]["order_id"], order)
        with self.db.connect() as c:
            task = one(c, "SELECT id FROM tasks WHERE document_id=? AND kind='pick'", (order,))[
                "id"
            ]
        self.complete_task(task)
        self.assertFalse(browse(self.svc, self.admin, {"cell_id": self.loc})["orders"])
        self.assertEqual(
            browse(self.svc, self.admin, {"cell_id": self.pack})["orders"][0]["status"], "picked"
        )
        parcel = self.act(
            "order.pack", self.user("packer"), id=order, weight_g="100", scans=["bulk", "bulk"]
        )
        self.act("parcel.verify", id=parcel["id"], barcode=parcel["barcode"])
        self.act("order.ship", id=order)
        self.assertFalse(browse(self.svc, self.admin, {"cell_id": self.pack})["orders"])

    def test_storage_customer_scope_and_blind_counter(self):
        self.receive()
        order = self.order()
        self.reserve(order)
        with self.assertRaises(AppError):
            browse(self.svc, self.user("owner"), {"owner_id": "foreign"})
        customer = browse(self.svc, self.user("owner"), {})
        self.assertTrue(all(s["owner_id"] == "owner_main" for s in customer["stock"]))
        blind = browse(self.svc, self.user("counter"), {})
        self.assertFalse(blind["stock"])
        self.assertFalse(blind["orders"])
        self.assertTrue(all(c["stock_positions"] is None for c in blind["cells"]))

    def test_storage_search_and_consolidation_parcel_link(self):
        self.receive()
        order = self.order()
        self.reserve(order)
        self.assertTrue(browse(self.svc, self.admin, {"search": "bulk"})["orders"])
        self.assertFalse(browse(self.svc, self.admin, {"search": "NO-SUCH-SKU"})["orders"])
        group = self.act(
            "order.create",
            owner_id="owner_main",
            warehouse_id="wh_main",
            model="forward",
            incoming_parcels=["KNOWN-TRACK"],
        )["id"]
        self.act(
            "parcel.arrive",
            id=group,
            barcode="KNOWN-TRACK",
            location_id=self.loc,
            location_barcode="A-01-01",
        )
        self.assertTrue(
            any(
                r["order_id"] == group
                for r in browse(self.svc, self.admin, {"cell_id": self.loc})["orders"]
            )
        )

    def test_new_order_edit_preserves_snapshot_and_audit_before(self):
        order = self.order()
        doc = self.doc(order)
        lines = copy.deepcopy(doc["body"]["lines"])
        lines[0]["quantity"] = "3"
        self.act(
            "order.lines.replace",
            self.user("owner"),
            id=order,
            version=doc["version"],
            lines=lines,
            reason="Добавили единицу",
        )
        updated = self.doc(order)["body"]["lines"][0]
        self.assertEqual(updated["line_id"], lines[0]["line_id"])
        self.assertEqual(updated["product_snapshot"], lines[0]["product_snapshot"])
        with self.db.connect() as c:
            event = one(
                c,
                "SELECT details FROM events WHERE object_id=? AND action='order.lines.replace'",
                (order,),
            )
        self.assertEqual(json.loads(event["details"])["before"][0]["quantity"], "2")

    def test_reserved_order_requires_approval_and_client_cannot_approve(self):
        self.receive()
        order = self.order()
        self.reserve(order)
        doc = self.doc(order)
        with self.assertRaises(AppError):
            self.act(
                "order.lines.replace",
                id=order,
                version=doc["version"],
                lines=doc["body"]["lines"],
                reason="Попытка обхода",
            )
        change = self.request_change(order)
        with self.assertRaises(AppError):
            self.act(
                "order.change.approve",
                self.user("owner"),
                id=change,
                version=1,
                order_version=doc["version"],
                reason="Нельзя",
            )
        result = self.approve(change)
        self.assertEqual(result["status"], "picking")
        self.assertEqual(self.doc(order)["body"]["lines"][0]["quantity"], "3")
        self.assertEqual(
            sum(dec(r["quantity"]) for r in self.state()["reservations"] if r["order_id"] == order),
            3,
        )

    def test_insufficient_replacement_does_not_leave_partial_reservations(self):
        self.receive(quantity="2")
        order = self.order()
        self.reserve(order)
        change = self.request_change(order, "5")
        result = self.approve(change)
        self.assertEqual(result["status"], "waiting")
        self.assertFalse([r for r in self.state()["reservations"] if r["order_id"] == order])
        self.assertEqual(self.total(), 2)

    def test_change_after_pick_requires_physical_reverse_then_reallocates(self):
        self.receive()
        order = self.order()
        self.pick(order)
        change = self.request_change(order, "3")
        result = self.approve(change)
        self.assertEqual(self.doc(order)["status"], "amending")
        self.assertEqual(self.doc(order)["body"]["lines"][0]["quantity"], "2")
        self.assertTrue([r for r in self.state()["reservations"] if r["order_id"] == order])
        self.complete_task(result["task_id"])
        self.assertEqual(self.doc(order)["status"], "picking")
        self.assertEqual(self.doc(order)["body"]["lines"][0]["quantity"], "3")
        self.assertEqual(self.total(), 10)

    def test_half_scanned_pick_blocks_approval_atomically(self):
        self.receive()
        order = self.order()
        task = self.reserve(order)["task_id"]
        picker = self.user("picker")
        self.act("task.claim", picker, id=task)
        for code in ("A-01-01", "bulk"):
            t = next(t for t in self.state()["tasks"] if t["id"] == task)
            self.act(
                "task.scan", picker, id=task, version=t["version"], lease=t["lease"], barcode=code
            )
        change = self.request_change(order)
        with self.assertRaises(AppError) as error:
            self.approve(change)
        self.assertEqual(error.exception.code, "ACTIVE_PICK_SCAN")
        self.assertEqual(self.doc(order)["status"], "picking")

    def test_packed_change_invalidates_old_label_and_can_repack(self):
        self.receive()
        order = self.order()
        self.pick(order)
        old = self.act("order.pack", id=order, weight_g="100", verify_all=True)
        change = self.request_change(order, "3")
        reverse = self.approve(change)["task_id"]
        self.complete_task(reverse)
        task = next(
            t
            for t in self.state()["tasks"]
            if t["document_id"] == order and t["kind"] == "pick" and t["status"] == "queued"
        )
        self.complete_task(task["id"])
        new = self.act("order.pack", id=order, weight_g="150", verify_all=True)
        self.assertNotEqual(old["id"], new["id"])
        with self.assertRaises(AppError):
            self.act("parcel.verify", id=old["id"], barcode=old["barcode"])
        self.act("parcel.verify", id=new["id"], barcode=new["barcode"])
        self.act("order.ship", id=order)
        self.assertEqual(self.doc(order)["status"], "shipped")

    def test_shipped_order_supplement_is_separate_and_original_is_unchanged(self):
        self.receive()
        order = self.order()
        self.ship(order)
        original = copy.deepcopy(self.doc(order))
        supplement = self.act(
            "order.supplement",
            self.user("owner"),
            id=order,
            lines=[{"product_id": self.ids["bulk"], "quantity": "1"}],
            reason="Досылка",
        )["id"]
        self.assertEqual(self.doc(order), original)
        self.assertEqual(self.doc(supplement)["body"]["source_order_id"], order)
        self.assertEqual(self.doc(supplement)["status"], "new")
        self.assertEqual(
            order_items(self.svc, self.user("owner"), order)["related_orders"][0]["id"], supplement
        )
        self.assertEqual(
            order_items(self.svc, self.user("owner"), supplement)["related_orders"][0]["direction"],
            "parent",
        )

    def test_cancel_closes_pending_change(self):
        order = self.order()
        change = self.request_change(order)
        self.act("order.cancel", id=order, reason="Отмена")
        with self.db.connect() as c:
            self.assertEqual(
                one(c, "SELECT status FROM order_changes WHERE id=?", (change,))["status"],
                "rejected",
            )

    def test_unknown_registration_is_not_available_sku_stock(self):
        ident = self.unknown()
        self.assertEqual(self.total(), 0)
        order = self.order()
        self.assertEqual(self.reserve(order)["status"], "waiting")
        row = self.unknown_row(ident)
        with self.assertRaises(AppError):
            self.unknown(incoming_code=row["incoming_code"])

    def test_unknown_proposal_tenant_quantity_and_unit_validation(self):
        ident = self.unknown()
        with self.assertRaises(AppError):
            self.propose(ident, [{"product_id": self.ids["foreign"], "quantity": "2"}])
        with self.assertRaises(AppError):
            self.propose(ident, [{"product_id": self.ids["bulk"], "quantity": "1"}])
        with self.assertRaises(AppError):
            self.propose(ident, [{"product_id": self.ids["weight"], "quantity": "2"}])
        with self.assertRaises(AppError):
            self.propose(ident, user=self.user("client_viewer"))

    def test_unknown_converts_once_and_keeps_original_code(self):
        ident = self.unknown()
        self.propose(ident)
        row = self.unknown_row(ident)
        self.convert(ident)
        self.assertEqual(self.total(), 2)
        self.assertEqual(self.unknown_row(ident)["incoming_code"], row["incoming_code"])
        with self.assertRaises(AppError):
            self.convert(ident)
        self.assertEqual(self.total(), 2)

    def test_unknown_scans_and_bad_last_line_rollback_entire_conversion(self):
        ident = self.unknown()
        self.propose(
            ident,
            [
                {"product_id": self.ids["bulk"], "quantity": "1"},
                {"product_id": self.ids["lot"], "quantity": "1"},
            ],
        )
        with self.assertRaises(AppError):
            self.convert(ident, barcode="WRONG")
        with self.assertRaises(AppError):
            self.convert(ident)
        self.assertEqual(self.total(), 0)
        self.assertEqual(self.unknown_row(ident)["status"], "identified")
        with self.db.connect() as c:
            self.assertEqual(
                one(c, "SELECT count(*)AS n FROM documents WHERE kind='receipt'")["n"], 0
            )

    def test_unknown_link_blocks_final_receipt_then_completes_known_plan(self):
        line = {"product_id": self.ids["bulk"], "quantity": "5", "location_id": self.loc}
        receipt = self.act(
            "receipt.create", owner_id="owner_main", warehouse_id="wh_main", lines=[line]
        )["id"]
        ident = self.unknown(quantity="3", receipt_id=receipt)
        self.act("receipt.post", id=receipt, lines=[{**line, "quantity": "2"}])
        self.assertEqual(self.doc(receipt)["status"], "partial")
        self.propose(ident)
        self.convert(ident)
        self.assertEqual(self.doc(receipt)["status"], "completed")
        self.assertEqual(self.total(), 5)

    def test_unknown_outside_plan_needs_separate_receipt_and_original_unblocks(self):
        line = {"product_id": self.ids["bulk"], "quantity": "2", "location_id": self.loc}
        receipt = self.act(
            "receipt.create", owner_id="owner_main", warehouse_id="wh_main", lines=[line]
        )["id"]
        ident = self.unknown(receipt_id=receipt)
        result = self.act("receipt.post", id=receipt)
        self.assertEqual(result["status"], "partial")
        self.propose(ident)
        with self.assertRaises(AppError):
            self.convert(ident)
        conversion = self.convert(ident, separate_receipt=True)
        self.assertNotEqual(conversion["receipt_id"], receipt)
        self.assertEqual(self.doc(receipt)["status"], "completed")
        self.assertEqual(self.total(), 4)

    def test_unassigned_unknown_is_hidden_until_explicit_owner_assignment(self):
        with self.db.connect() as c:
            receiving = one(c, "SELECT id FROM locations WHERE code='RCV-01'")["id"]
        ident = self.unknown(owner_id="", location_id=receiving, location_barcode="RCV-01")
        photo = self.media(entity="unknown", ident=ident)
        with self.db.connect() as c:
            self.assertFalse(list_unknown(self.svc, c, self.user("owner"))["items"])
        with self.assertRaises(AppError):
            read_media(self.svc, self.user("owner"), photo["id"])
        row = self.unknown_row(ident)
        self.act(
            "unknown.assign",
            self.user("quality"),
            id=ident,
            version=row["version"],
            owner_id="owner_main",
            reason="Владелец установлен",
        )
        read_media(self.svc, self.user("owner"), photo["id"])

    def test_unknown_reverse_is_blocked_by_reservation_and_then_restores_physical_object(self):
        ident = self.unknown()
        self.propose(ident)
        self.convert(ident)
        order = self.order()
        self.reserve(order)
        row = self.unknown_row(ident)
        payload = {
            "id": ident,
            "version": row["version"],
            "source_barcode": "A-01-01",
            "barcode": row["number"],
            "location_id": self.loc,
            "location_barcode": "A-01-01",
            "reason": "Ошибочное соответствие",
        }
        with self.assertRaises(AppError):
            self.act("unknown.reverse", **payload)
        self.assertEqual(self.total(), 2)
        self.act("order.cancel", id=order, reason="Освободить резерв")
        self.act("unknown.reverse", **payload)
        self.assertEqual(self.total(), 0)
        self.assertEqual(self.unknown_row(ident)["status"], "awaiting_identification")

    def test_unknown_occupancy_owner_isolation_and_no_double_capacity_at_conversion(self):
        p = self.product_row()
        self.act("product.save", **{**p, "weight_g": "1000"})
        location = next(l for l in self.state()["locations"] if l["id"] == self.loc)
        self.act("location.save", **{**location, "max_weight": "2"})
        ident = self.unknown(weight_g="2000")
        with self.assertRaises(AppError):
            self.receive(quantity="1")
        self.propose(ident)
        self.convert(ident)
        self.assertEqual(self.total(), 2)

    def test_unknown_identifies_serial_and_marked_profiles_with_full_trace(self):
        ident = self.unknown()
        self.propose(
            ident,
            [
                {"product_id": self.ids["serial"], "quantity": "1", "serials": ["SERIAL-ONE"]},
                {
                    "product_id": self.ids["marked"],
                    "quantity": "1",
                    "serials": [{"serial": "SERIAL-TWO", "mark_raw": "FULL-MARK-CODE"}],
                },
            ],
        )
        self.convert(ident)
        with self.db.connect() as c:
            rows = records(c, "SELECT serial,mark_raw FROM stock")
        self.assertEqual({r["serial"] for r in rows}, {"SERIAL-ONE", "SERIAL-TWO"})
        self.assertEqual(
            next(r["mark_raw"] for r in rows if r["serial"] == "SERIAL-TWO"), "FULL-MARK-CODE"
        )

    def test_concurrent_identification_decisions_have_one_winner(self):
        ident = self.unknown()
        row = self.unknown_row(ident)

        def decide(_):
            try:
                return self.act(
                    "unknown.propose",
                    self.user("owner"),
                    id=ident,
                    version=row["version"],
                    lines=[{"product_id": self.ids["bulk"], "quantity": "2"}],
                    reason="Параллельное решение",
                )
            except AppError as error:
                return error.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(decide, range(2)))
        self.assertEqual(sum(isinstance(result, dict) for result in results), 1)
        self.assertIn("VERSION_CONFLICT", results)
        self.assertEqual(self.total(), 0)

    def test_concurrent_photo_upload_and_conversion_are_idempotent(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            photos = list(pool.map(lambda _: self.media(), range(2)))
        self.assertEqual(photos[0]["id"], photos[1]["id"])
        ident = self.unknown()
        self.propose(ident)
        row = self.unknown_row(ident)
        user = self.user("receiver")
        payload = {
            "action": "unknown.post",
            "command_id": uid(),
            "id": ident,
            "version": row["version"],
            "source_barcode": "A-01-01",
            "barcode": row["number"],
            "location_id": self.loc,
            "location_barcode": "A-01-01",
            "reason": "Повтор сетевого запроса",
        }
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.svc.act(user, payload), range(2)))
        self.assertEqual(results[0], results[1])
        self.assertEqual(self.total(), 2)

    def test_reopened_unknown_reopens_original_receipt_and_zone_has_no_duplicate_physical_record(
        self,
    ):
        line = {"product_id": self.ids["bulk"], "quantity": "2", "location_id": self.loc}
        receipt = self.act(
            "receipt.create", owner_id="owner_main", warehouse_id="wh_main", lines=[line]
        )["id"]
        ident = self.unknown(receipt_id=receipt)
        self.act("receipt.post", id=receipt)
        self.propose(ident)
        self.convert(ident, separate_receipt=True)
        self.assertFalse(browse(self.svc, self.admin, {"cell_id": self.loc})["unknown"])
        row = self.unknown_row(ident)
        self.act(
            "unknown.reverse",
            id=ident,
            version=row["version"],
            source_barcode="A-01-01",
            barcode=row["number"],
            location_id=self.loc,
            location_barcode="A-01-01",
            reason="Исправление соответствия",
        )
        self.assertEqual(self.doc(receipt)["status"], "partial")
        self.assertEqual(
            browse(self.svc, self.admin, {"cell_id": self.loc})["unknown"][0]["id"], ident
        )

    def test_unknown_owner_reassignment_excludes_itself_but_hides_candidates_from_client(self):
        ident = self.unknown(owner_candidates=["owner_main", "foreign"])
        row = self.unknown_row(ident)
        self.act(
            "unknown.assign",
            self.user("quality"),
            id=ident,
            version=row["version"],
            owner_id="foreign",
            reason="Установлен фактический владелец",
        )
        self.assertEqual(self.unknown_row(ident)["owner_id"], "foreign")
        with self.db.connect() as c:
            self.assertFalse(list_unknown(self.svc, c, self.user("owner"))["items"])
        with self.assertRaises(AppError):
            self.unknown(owner_candidates=["owner_main"])
        with self.db.connect() as c:
            receiving = one(c, "SELECT id FROM locations WHERE code='RCV-01'")["id"]
        ident = self.unknown(
            owner_candidates=["owner_main"], location_id=receiving, location_barcode="RCV-01"
        )
        with self.db.connect() as c:
            rows = list_unknown(self.svc, c, self.user("owner"))["items"]
        self.assertNotIn("owner_candidates", next(row for row in rows if row["id"] == ident))

    def test_unicode_search_finds_product_and_unknown_description(self):
        product = self.product_row()
        self.act("product.save", **{**product, "name": "КОСМЕТИЧЕСКИЙ НАБОР"})
        self.receive()
        self.assertTrue(browse(self.svc, self.admin, {"search": "косметический"})["stock"])
        ident = self.unknown(description="НЕОБЪЯВЛЕННАЯ ПОСЫЛКА")
        with self.db.connect() as c:
            self.assertEqual(
                list_unknown(self.svc, c, self.admin, {"search": "необъявленная"})["items"][0][
                    "id"
                ],
                ident,
            )


class CatalogStorageTests(DomainBehavior, unittest.TestCase):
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
class PostgresCatalogStorageTests(DomainBehavior, unittest.TestCase):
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
