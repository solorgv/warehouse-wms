"""Receiver-owned start: real arrival, narrow authority, durable replay and work fences."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import copy
import hashlib
import json
import os
import unittest

import test_postgres as pgbase
import test_system as base
from app.db import one, records, uid, dumps
from app.service import AppError
from app.staff import workbench, pair
from app.tsd import page


class ReceiptStartBehavior:
    def supply(self, *, arrive=True, warehouse="wh_main", **config):
        ident = self.act(
            "receipt.create",
            owner_id="owner_main",
            warehouse_id=warehouse,
            lines=[{"product_id": self.ids["bulk"], "quantity": "2"}],
            inbound={"require_arrival": True, **config},
        )["id"]
        if arrive:
            self.advance(ident, "arrived")
        return ident

    def advance(self, ident, stage):
        return self.act(
            "receipt.stage",
            id=ident,
            version=self.doc(ident)["version"],
            stage=stage,
            reason="Оператор подтверждает реальный этап поставки",
        )

    def receiver_profile(self, **extra):
        who = self.user("receiver")
        with self.db.connect() as c:
            old = one(c, "SELECT version FROM staff_profiles WHERE user_id=?", (who["id"],))
        self.act(
            "staff.profile.save",
            user_id=who["id"],
            version=old["version"] if old else 0,
            departments=["inbound"],
            reason="Сотрудник работает только на участке приёмки",
            **extra,
        )
        return who

    def start_command(self, ident, **extra):
        return {
            "action": "receipt.start",
            "command_id": uid(),
            "id": ident,
            "version": self.doc(ident)["version"],
            "reason": "Фактически начинаю приёмку прибывшего груза",
            "physical_confirmed": True,
            **extra,
        }

    def start(self, ident, user=None, **extra):
        return self.svc.act(user or self.user("receiver"), self.start_command(ident, **extra))

    def denied(self, fn, code=None):
        with self.assertRaises(AppError) as caught:
            fn()
        if code:
            self.assertEqual(caught.exception.code, code)

    def test_profiled_receiver_starts_arrived_supply_without_changing_plan_or_stock(self):
        who = self.receiver_profile()
        self.assertNotIn("receipt.manage", self.state(who)["permissions"])
        ident = self.supply()
        before = self.doc(ident)
        result = self.start(ident, who, stage="completed", lines=[])
        after = self.doc(ident)
        self.assertEqual(result["stage"], "receiving")
        self.assertEqual(after["body"]["lines"], before["body"]["lines"])
        self.assertEqual(
            after["body"]["inbound"]["arrival_at"], before["body"]["inbound"]["arrival_at"]
        )
        self.assertEqual(after["body"]["inbound"]["receiving_started_by"], who["id"])
        self.assertEqual(after["version"], before["version"] + 1)
        self.assertEqual(self.total(), 0)
        self.assertFalse(after["body"].get("posted"))
        with self.db.connect() as c:
            events = records(
                c, "SELECT * FROM events WHERE action='receipt.start'AND object_id=?", (ident,)
            )
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["user_id"], who["id"])
            self.assertEqual(
                one(c, "SELECT stage FROM receipt_profiles WHERE document_id=?", (ident,))["stage"],
                "receiving",
            )

    def test_unloading_supply_can_be_started(self):
        ident = self.supply()
        self.advance(ident, "unloading")
        self.assertEqual(self.start(ident)["stage"], "receiving")

    def test_planned_scheduled_held_canceled_and_completed_supplies_cannot_be_started(self):
        planned = self.supply(arrive=False)
        scheduled = self.supply(arrive=False, expected_at="2026-10-28T12:00:00+00:00")
        self.advance(scheduled, "scheduled")
        held = self.supply()
        self.act(
            "receipt.hold", id=held, version=self.doc(held)["version"], reason="Груз повреждён"
        )
        canceled = self.supply(arrive=False)
        self.act(
            "receipt.cancel",
            id=canceled,
            version=self.doc(canceled)["version"],
            reason="Поставщик отменил отгрузку",
        )
        completed = self.receive(quantity="2")
        for ident in (planned, scheduled, held, canceled, completed):
            with self.subTest(ident=ident):
                before = self.doc(ident)
                self.denied(lambda: self.start(ident), "RECEIPT_START_BLOCKED")
                self.assertEqual(self.doc(ident), before)

    def test_physical_confirmation_must_be_explicit_boolean(self):
        ident = self.supply()
        for value in (False, None, 1, "true"):
            self.denied(
                lambda: self.start(ident, physical_confirmed=value),
                "PHYSICAL_CONFIRMATION_REQUIRED",
            )
        self.assertEqual(self.doc(ident)["body"]["inbound"]["stage"], "arrived")

    def test_exact_lost_response_replay_preserves_single_start_event_and_version(self):
        ident = self.supply()
        command = self.start_command(ident)
        first = self.svc.act(self.user("receiver"), command)
        version = self.doc(ident)["version"]
        self.assertEqual(self.svc.act(self.user("receiver"), copy.deepcopy(command)), first)
        self.assertEqual(self.doc(ident)["version"], version)
        with self.db.connect() as c:
            self.assertEqual(
                len(
                    records(
                        c,
                        "SELECT id FROM events WHERE action='receipt.start'AND object_id=?",
                        (ident,),
                    )
                ),
                1,
            )
        self.denied(lambda: self.start(ident), "RECEIPT_START_BLOCKED")

    def test_stale_version_and_concurrent_start_cannot_overwrite_another_operator(self):
        ident = self.supply()
        stale = self.start_command(ident)
        self.advance(ident, "unloading")
        self.denied(lambda: self.svc.act(self.user("receiver"), stale), "VERSION_CONFLICT")
        commands = [self.start_command(ident), self.start_command(ident)]

        def execute(command):
            try:
                return self.svc.act(self.user("receiver"), command)["stage"]
            except AppError as error:
                return error.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(execute, commands))
        self.assertCountEqual(results, ["receiving", "VERSION_CONFLICT"])

    def test_clients_and_other_departments_cannot_start_warehouse_work(self):
        ident = self.supply()
        for role in ("owner", "client_operator", "client_viewer", "picker", "quality", "packer"):
            with self.subTest(role=role):
                self.denied(lambda: self.start(ident, self.user(role)))

    def test_receiver_keeps_narrow_authority_and_live_revocation_fences_start(self):
        who = self.receiver_profile()
        ident = self.supply()
        for action, extra in (
            ("receipt.plan", {}),
            ("receipt.hold", {}),
            ("receipt.stage", {"stage": "completed"}),
            ("receipt.cancel", {}),
        ):
            self.denied(
                lambda: self.act(
                    action,
                    who,
                    id=ident,
                    version=self.doc(ident)["version"],
                    reason="Попытка изменить план вне своей роли",
                    **extra,
                )
            )
        self.act(
            "access.user.save",
            user_id=who["id"],
            version=0,
            grants=[],
            denies=["receipt.post"],
            reason="Отозван допуск к приёмке",
        )
        self.denied(lambda: self.start(ident, who))
        self.assertEqual(self.doc(ident)["body"]["inbound"]["stage"], "arrived")

    def test_owner_and_warehouse_scope_are_checked_from_current_user(self):
        who = self.receiver_profile()
        ident = self.supply(warehouse="foreign_wh")
        with self.db.connect() as c:
            c.execute("UPDATE users SET warehouses=? WHERE id=?", (dumps(["wh_main"]), who["id"]))
        self.denied(lambda: self.start(ident, who))
        self.assertEqual(self.doc(ident)["body"]["inbound"]["stage"], "arrived")

    def test_required_shift_and_device_are_enforced_before_start(self):
        ident = self.supply()
        who = self.receiver_profile(require_shift=True)
        self.denied(lambda: self.start(ident, who), "WORK_SHIFT_REQUIRED")
        who = self.receiver_profile(require_shift=False, require_device=True)
        self.denied(lambda: self.start(ident, who), "WORK_DEVICE_REQUIRED")
        station = self.act(
            "work.station.save",
            location_id=self.loc,
            code="RCV-START",
            name="Пост приёмки",
            departments=["inbound"],
        )["id"]
        challenge = self.act("work.station.pairing", id=station)
        token, device = pair(self.svc, who, challenge["code"])
        actor = {**who, "_work_device_hash": hashlib.sha256(token.encode()).hexdigest()}
        command = self.start_command(ident)
        result = self.svc.act(actor, command)
        self.act("work.device.revoke", id=device["device_id"], reason="Пост отозван руководителем")
        self.assertEqual(self.svc.act(actor, command), result)
        other = self.supply()
        self.denied(lambda: self.start(other, actor), "WORK_DEVICE_REQUIRED")

    def test_shift_on_another_warehouse_cannot_start_supply(self):
        who = self.receiver_profile(require_shift=True)
        point = datetime.now(timezone.utc)
        shift = self.act(
            "staff.shift.plan",
            warehouse_id="wh_main",
            name="Приёмка первой смены",
            department="inbound",
            members=[who["id"]],
            start_at=(point - timedelta(minutes=1)).isoformat(),
            end_at=(point + timedelta(hours=2)).isoformat(),
        )["id"]
        self.act("work.clock.start", who, warehouse_id="wh_main", shift_id=shift)
        ident = self.supply(warehouse="foreign_wh")
        self.denied(lambda: self.start(ident, who), "WORK_SHIFT_WAREHOUSE")

    def test_workbench_offers_only_actionable_supplies_with_real_next_step(self):
        who = self.receiver_profile()
        planned = self.supply(arrive=False)
        arrived = self.supply()
        held = self.supply()
        self.act(
            "receipt.hold", id=held, version=self.doc(held)["version"], reason="Приёмка остановлена"
        )
        items = {
            row["id"]: row for row in workbench(self.svc, who)["items"] if row["kind"] == "receipt"
        }
        self.assertNotIn(planned, items)
        self.assertNotIn(held, items)
        self.assertIn("Начать приёмку", items[arrived]["label"])
        self.start(arrived, who)
        items = {
            row["id"]: row for row in workbench(self.svc, who)["items"] if row["kind"] == "receipt"
        }
        self.assertEqual(items[arrived]["label"], "Продолжить приёмку на ТСД")

    def test_started_supply_continues_through_scanned_tsd_and_emits_actual_receipt(self):
        who = self.receiver_profile()
        ident = self.supply()
        self.start(ident, who)
        session = self.act("tsd.open", who, kind="receipt", document_id=ident)["id"]
        row = page(self.svc, who, session)
        self.act(
            "tsd.receipt.add",
            who,
            id=session,
            version=row["version"],
            product_id=self.ids["bulk"],
            barcode="CODE-bulk",
            quantity="2",
            location_id=self.loc,
            location_barcode="A-01-01",
        )
        self.assertEqual(self.total(), 0)
        row = page(self.svc, who, session)
        self.act("tsd.commit", who, id=session, version=row["version"])
        self.assertEqual(self.total(), 2)
        self.assertEqual(self.doc(ident)["status"], "completed")
        actual = next(
            row for row in self.state()["outbox"] if row["body"].get("source_session_id") == session
        )
        self.assertEqual(actual["body"]["document_id"], ident)
        self.assertEqual(actual["body"]["lines"][0]["quantity"], "2")


class ReceiptStartTests(ReceiptStartBehavior, unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = base.WarehouseTests.setUp
    tearDown = base.WarehouseTests.tearDown
    for _name in ("act", "state", "doc", "user", "receive", "total"):
        locals()[_name] = getattr(base.WarehouseTests, _name)


@unittest.skipUnless(
    os.environ.get("WAREHOUSE_TEST_PG_DSN"), "PostgreSQL requires isolated test DSN"
)
class PostgresReceiptStartTests(ReceiptStartBehavior, unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = pgbase.PostgresWarehouseTests.setUp
    tearDown = pgbase.PostgresWarehouseTests.tearDown
    for _name in ("act", "state", "doc", "user", "receive", "total"):
        locals()[_name] = getattr(base.WarehouseTests, _name)


if __name__ == "__main__":
    unittest.main()
