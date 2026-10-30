import json, os, unittest, hashlib
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
import test_system as base
import test_postgres as pgbase
from app.db import one, dumps, uid
from app.service import AppError
from app.staff import workbench, directory, pair, metrics


class StaffBehavior:
    def deny(self, fn, code=None):
        with self.assertRaises(AppError) as result:
            fn()
        if code:
            self.assertEqual(result.exception.code, code)

    def profile(self, role, **extra):
        who = self.user(role)
        current = directory(self.svc, self.admin)
        person = next(x for x in current["people"] if x["id"] == who["id"])
        return self.act(
            "staff.profile.save",
            user_id=who["id"],
            version=person["profile"]["version"],
            departments=person["profile"]["departments"],
            reason="Настраиваем разрешённый участок работы",
            **extra,
        )

    def station(self, **extra):
        return self.act(
            "work.station.save",
            location_id=self.pack,
            code="ST-" + uid()[:12],
            name="Проверяемое рабочее место",
            departments=["packing"],
            **extra,
        )["id"]

    def clock(self, u, action, **extra):
        own = directory(self.svc, u)
        current = own["work"]["clock"]
        return self.act(
            "work.clock." + action,
            u,
            **({"version": current["version"]} if current else {}),
            **extra,
        )

    def plan(self, role="packer", **extra):
        point = datetime.now(timezone.utc)
        return self.act(
            "staff.shift.plan",
            warehouse_id="wh_main",
            name="Учебная смена",
            department="packing",
            members=[self.user(role)["id"]],
            start_at=(point - timedelta(minutes=2)).isoformat(),
            end_at=(point + timedelta(hours=8)).isoformat(),
            **extra,
        )["id"]

    def test_role_starts_in_its_department_without_unrelated_menu(self):
        expected = {
            "receiver": "inbound",
            "quality": "quality",
            "packer": "packing",
            "loader": "shipping",
            "picker": "picking",
            "counter": "inventory",
        }
        for role, dept in expected.items():
            data = self.state(self.user(role))
            self.assertEqual(data["work"]["departments"], [dept])
            self.assertEqual(data["work"]["home"], "work")
            self.assertNotIn("billing", data["work"]["pages"])
            self.assertFalse(data["users"])

    def test_employee_cannot_assign_themselves_departments_or_access_other_metrics(self):
        packer = self.user("packer")
        self.deny(
            lambda: self.act(
                "staff.profile.save",
                packer,
                user_id=packer["id"],
                version=0,
                departments=["administration"],
                reason="Попытка расширить отдел",
            )
        )
        result = directory(self.svc, packer)
        self.assertEqual([x["id"] for x in result["people"]], [packer["id"]])
        self.assertEqual(result["devices"], [])

    def test_admin_cannot_lock_out_last_full_administrator(self):
        self.deny(
            lambda: self.act(
                "staff.profile.save",
                user_id=self.admin["id"],
                version=0,
                departments=["packing"],
                reason="Попытка ограничить последнего администратора",
            ),
            "LAST_ACCESS_ADMIN",
        )

    def test_department_change_reduces_actual_command_rights_not_only_navigation(self):
        packer = self.user("packer")
        self.act(
            "staff.profile.save",
            user_id=packer["id"],
            version=0,
            departments=["inventory"],
            reason="Смена участка сотрудника",
        )
        self.deny(lambda: self.act("order.pack", packer, id="any-order"))
        self.assertNotIn("pack.write", self.state(packer)["permissions"])

    def test_strict_shift_fences_operations_and_pause_blocks_mutation(self):
        self.receive(quantity="1")
        order = self.order(quantity="1")
        self.pick(order)
        packer = self.user("packer")
        self.profile("packer", require_shift=True)
        self.deny(
            lambda: self.act("order.pack", packer, id=order, scans=["bulk"], weight_g="500"),
            "WORK_SHIFT_REQUIRED",
        )
        shift = self.plan()
        self.clock(packer, "start", warehouse_id="wh_main", shift_id=shift)
        self.clock(packer, "pause", reason="Фактический перерыв сотрудника")
        self.deny(
            lambda: self.act("order.pack", packer, id=order, scans=["bulk"], weight_g="500"),
            "WORK_SHIFT_REQUIRED",
        )
        self.clock(packer, "resume")
        self.act("order.pack", packer, id=order, scans=["bulk"], weight_g="500")

    def test_pair_code_is_one_use_and_device_cookie_hash_not_body_is_trusted(self):
        self.receive(quantity="1")
        order = self.order(quantity="1")
        self.pick(order)
        packer = self.user("packer")
        self.profile("packer", require_device=True)
        station = self.station()
        challenge = self.act("work.station.pairing", id=station)
        self.deny(
            lambda: self.act(
                "order.pack", packer, id=order, scans=["bulk"], weight_g="500", device_id=station
            ),
            "WORK_DEVICE_REQUIRED",
        )
        token, result = pair(self.svc, packer, challenge["code"])
        self.deny(lambda: pair(self.svc, packer, challenge["code"]), "WORK_PAIR_EXPIRED")
        actor = {**packer, "_work_device_hash": hashlib.sha256(token.encode()).hexdigest()}
        self.act("order.pack", actor, id=order, scans=["bulk"], weight_g="500")
        self.assertTrue(result["device_id"])

    def test_revoke_device_fences_next_operation_but_exact_completed_retry_is_readable(self):
        packer = self.user("packer")
        self.profile("packer", require_device=True)
        station = self.station()
        code = self.act("work.station.pairing", id=station)["code"]
        token, device = pair(self.svc, packer, code)
        actor = {**packer, "_work_device_hash": hashlib.sha256(token.encode()).hexdigest()}
        self.receive(quantity="2")
        a = self.order(quantity="1")
        b = self.order(quantity="1")
        self.pick(a)
        self.pick(b)
        command = {
            "action": "order.pack",
            "command_id": uid(),
            "id": a,
            "scans": ["bulk"],
            "weight_g": "500",
        }
        first = self.svc.act(actor, command)
        self.act(
            "work.device.revoke",
            id=device["device_id"],
            reason="Устройство физически передано в обслуживание",
        )
        self.assertEqual(self.svc.act(actor, command), first)
        self.deny(
            lambda: self.act("order.pack", actor, id=b, scans=["bulk"], weight_g="500"),
            "WORK_DEVICE_REQUIRED",
        )

    def test_station_qualification_is_checked_and_expired_qualification_cannot_pair(self):
        station = self.station(qualifications=["safe_pack"])
        packer = self.user("packer")
        self.profile("packer", qualifications={"safe_pack": "2020-01-01"})
        code = self.act("work.station.pairing", id=station)["code"]
        self.deny(lambda: pair(self.svc, packer, code), "WORK_QUALIFICATION_REQUIRED")
        self.profile("packer", qualifications={"safe_pack": "2099-12-31"})
        token, _ = pair(self.svc, packer, code)
        self.assertTrue(token)

    def test_zone_scope_filters_actual_stock_and_fences_movement_destination(self):
        self.receive(quantity="1")
        worker = self.user("receiver")
        self.profile("receiver", zones=[{"warehouse_id": "wh_main", "zone": "Приёмка"}])
        self.assertEqual(self.state(worker)["stock"], [])
        self.deny(
            lambda: self.act(
                "stock.move",
                worker,
                id=self.state()["stock"][0]["id"],
                quantity="1",
                location_id=self.pack,
                reason="Попытка работать в чужой зоне",
            )
        )

    def test_clock_end_refuses_unfinished_physical_session(self):
        self.receive(quantity="1")
        order = self.order(quantity="1")
        self.pick(order)
        packer = self.user("packer")
        self.clock(packer, "start", warehouse_id="wh_main")
        self.act("tsd.open", packer, kind="packing", document_id=order)
        self.deny(lambda: self.clock(packer, "end"), "WORK_CUSTODY_OPEN")

    def test_clock_intervals_are_immutable_and_pause_is_excluded_from_active_time(self):
        packer = self.user("packer")
        with patch("app.staff.now", return_value="2026-10-27T01:00:00+00:00"):
            self.clock(packer, "start", warehouse_id="wh_main")
        with patch("app.staff.now", return_value="2026-10-27T02:00:00+00:00"):
            self.clock(packer, "pause", reason="Учебный фактический перерыв")
        with patch("app.staff.now", return_value="2026-10-27T02:30:00+00:00"):
            self.clock(packer, "resume")
        with patch("app.staff.now", return_value="2026-10-27T03:00:00+00:00"):
            self.clock(packer, "end")
        with self.db.connect() as c:
            result = metrics(
                c, packer["id"], "2026-10-27T00:00:00+00:00", "2026-10-28T00:00:00+00:00"
            )
        self.assertEqual(result["seconds"]["working"], 5400)
        self.assertEqual(result["seconds"]["pause"], 1800)
        with self.assertRaises(Exception):
            with self.db.connect() as c:
                c.execute("DELETE FROM work_intervals WHERE user_id=?", (packer["id"],))

    def test_overlapping_shift_and_other_employee_clock_are_rejected(self):
        self.plan()
        self.deny(lambda: self.plan(), "SHIFT_OVERLAP")
        self.deny(
            lambda: self.act(
                "staff.shift.plan",
                self.user("packer"),
                warehouse_id="wh_main",
                name="Самоназначение",
                department="packing",
                members=[self.user("packer")["id"]],
                start_at="2026-10-27T00:00:00+00:00",
                end_at="2026-10-27T08:00:00+00:00",
            )
        )

    def test_unassigned_worker_cannot_start_someone_elses_planned_shift(self):
        shift = self.plan()
        self.deny(
            lambda: self.clock(
                self.user("quality"), "start", warehouse_id="wh_main", shift_id=shift
            )
        )

    def test_workbench_hides_other_workers_assigned_tasks(self):
        self.receive(quantity="2")
        order = self.order(quantity="1")
        task = self.reserve(order)["task_id"]
        picker = self.user("picker")
        self.act("task.claim", picker, id=task)
        other = self.act(
            "user.save",
            username="other_picker",
            name="Другой комплектовщик",
            role="picker",
            password="TestPassword123!",
        )["id"]
        with self.db.connect() as c:
            second = self.svc.parse_user(one(c, "SELECT * FROM users WHERE id=?", (other,)))
        self.assertNotIn(task, [x["id"] for x in workbench(self.svc, second)["items"]])
        self.assertIn(task, [x["id"] for x in workbench(self.svc, picker)["items"]])


class StaffTests(StaffBehavior, unittest.TestCase):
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
    doc = base.WarehouseTests.doc


@unittest.skipUnless(
    os.environ.get("WAREHOUSE_TEST_PG_DSN"), "PostgreSQL requires explicit isolated test DSN"
)
class PostgresStaffTests(StaffBehavior, unittest.TestCase):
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
    doc = base.WarehouseTests.doc
