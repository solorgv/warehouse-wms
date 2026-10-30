import json, unittest, os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import test_system as base
import test_postgres as pgbase
from app.db import one, records, uid, dumps
from app.service import AppError
from app.roles import ROLES, PERMISSIONS
from app.access import directory, LABELS
from app.worker import ArtifactStore, ExportWorker


class AccessBehavior:
    def acl(self, role="picker", actor=None, **extra):
        u = self.user(role)
        with self.db.connect() as c:
            old = one(c, "SELECT version FROM user_access WHERE user_id=?", (u["id"],))
        return self.act(
            "access.user.save",
            actor,
            **{
                "user_id": u["id"],
                "version": old["version"] if old else 0,
                "grants": [],
                "denies": [],
                "reason": "Проверка настройки доступа",
                **extra,
            },
        )

    def make_template(self, permissions=None, actor=None, **extra):
        return self.act(
            "access.template.save",
            actor,
            **{
                "name": "Участок приёмки",
                "audience": "internal",
                "permissions": permissions
                if permissions is not None
                else sorted(ROLES["receiver"]),
                "reason": "Шаблон для участка",
                **extra,
            },
        )

    def user_payload(self, role):
        return {
            k: v
            for k, v in self.user(role).items()
            if k in ("id", "username", "name", "role", "owners", "warehouses", "active")
        }

    def denied(self, fn, code=None):
        with self.assertRaises(AppError) as caught:
            fn()
        if code:
            self.assertEqual(caught.exception.code, code)

    def backup_admin(self):
        return self.act(
            "user.save",
            username="emergency_admin",
            name="Резервный администратор",
            password="EmergencyPassword123!",
            role="admin",
            owners=[],
            warehouses=[],
        )

    def test_builtin_permissions_and_labels_preserved(self):
        self.assertEqual(set(LABELS), PERMISSIONS)
        for role in ROLES:
            self.assertEqual(set(self.user(role)["permissions"]), ROLES[role])

    def test_template_replaces_role_not_role_identity(self):
        tid = self.make_template()["id"]
        self.acl(template_id=tid)
        u = self.user("picker")
        self.assertEqual(u["role"], "picker")
        self.assertIn("receipt.post", u["permissions"])
        self.assertNotIn("task.pick", u["permissions"])

    def test_personal_deny_has_priority_over_grant(self):
        self.acl(grants=["pack.write"], denies=["pack.write", "task.pick"])
        u = self.user("picker")
        self.assertNotIn("pack.write", u["permissions"])
        self.assertNotIn("task.pick", u["permissions"])

    def test_live_session_template_change_and_stale_command(self):
        tid = self.make_template(permissions=sorted(ROLES["picker"]))["id"]
        self.acl(template_id=tid)
        token, _, old = self.svc.login("picker", "TestPassword123!")
        self.act(
            "access.template.save",
            id=tid,
            version=1,
            name="Приёмка вместо отбора",
            audience="internal",
            permissions=sorted(ROLES["receiver"]),
            reason="Смена участка",
        )
        fresh = self.svc.auth(token)
        self.assertIn("receipt.post", fresh["permissions"])
        self.assertNotIn("task.pick", fresh["permissions"])
        self.receive()
        tid = self.reserve(self.order())["task_id"]
        self.denied(lambda: self.act("task.claim", old, id=tid))
        self.assertNotIn("task.pick", self.state(old)["permissions"])

    def test_new_grant_works_with_stale_user(self):
        u = self.user("receiver")
        self.acl("receiver", grants=["products.write"])
        result = self.act(
            "product.save", u, owner_id="owner_main", sku="NEW-PERM", name="Право получено"
        )
        self.assertTrue(result["id"])

    def test_unknown_permission_rejected_atomically(self):
        self.denied(lambda: self.make_template(permissions=["warehouse.godmode"]))
        with self.db.connect() as c:
            self.assertFalse(records(c, "SELECT * FROM access_templates"))

    def test_policy_version_and_idempotency(self):
        user = self.user("picker")
        payload = {
            "action": "access.user.save",
            "command_id": uid(),
            "user_id": user["id"],
            "version": 0,
            "grants": [],
            "denies": ["task.pick"],
            "reason": "Отзыв отбора",
        }
        first = self.svc.act(self.admin, payload)
        self.assertEqual(first, self.svc.act(self.admin, payload))
        self.denied(
            lambda: self.act(
                "access.user.save",
                user_id=user["id"],
                version=0,
                grants=[],
                denies=[],
                reason="Старая версия",
            ),
            "VERSION_CONFLICT",
        )

    def test_template_version_conflict(self):
        tid = self.make_template()["id"]
        payload = {
            "id": tid,
            "version": 1,
            "name": "Другая смена",
            "audience": "internal",
            "permissions": sorted(ROLES["receiver"]),
            "reason": "Уточнение смены",
        }
        self.act("access.template.save", **payload)
        self.denied(lambda: self.act("access.template.save", **payload), "VERSION_CONFLICT")

    def test_assigned_template_cannot_be_disabled(self):
        tid = self.make_template()["id"]
        self.acl(template_id=tid)
        self.denied(
            lambda: self.act(
                "access.template.save",
                id=tid,
                version=1,
                name="Приёмка",
                audience="internal",
                permissions=sorted(ROLES["receiver"]),
                active=False,
                reason="Отключить шаблон",
            ),
            "TEMPLATE_IN_USE",
        )

    def test_inactive_template_cannot_be_assigned(self):
        tid = self.make_template(active=False)["id"]
        self.denied(lambda: self.acl(template_id=tid))

    def test_last_admin_cannot_lose_management(self):
        for permission in ("access.manage", "pack.override"):
            self.denied(lambda: self.acl("admin", denies=[permission]), "LAST_ACCESS_ADMIN")
            self.assertIn(permission, self.user("admin")["permissions"])

    def test_last_admin_cannot_be_scoped_away(self):
        payload = self.user_payload("admin")
        payload["owners"] = ["owner_main"]
        self.denied(lambda: self.act("user.save", **payload), "LAST_ACCESS_ADMIN")

    def test_concurrent_admin_reductions_leave_manager(self):
        self.act(
            "user.save",
            username="second_admin",
            name="Второй администратор",
            password="SecondPassword123!",
            role="admin",
            owners=[],
            warehouses=[],
        )
        with self.db.connect() as c:
            admins = [
                self.svc.parse_user(row)
                for row in records(c, "SELECT * FROM users WHERE role='admin'")
            ]

        def reduce(index):
            try:
                return self.act(
                    "access.user.save",
                    admins[index],
                    user_id=admins[index]["id"],
                    version=0,
                    grants=[],
                    denies=["access.manage"],
                    reason="Сложить полномочия",
                )["ok"]
            except AppError:
                return False

        with ThreadPoolExecutor(2) as pool:
            result = list(pool.map(reduce, range(2)))
        self.assertEqual(sorted(result), [False, True])

    def test_client_cannot_create_internal_template(self):
        self.denied(lambda: self.make_template(actor=self.user("owner")))

    def test_client_template_cannot_contain_warehouse_permissions(self):
        self.denied(
            lambda: self.make_template(
                actor=self.user("owner"),
                audience="client",
                owner_id="owner_main",
                permissions=["receipt.post"],
            )
        )

    def test_client_cannot_grant_internal_permission(self):
        self.denied(
            lambda: self.acl("client_viewer", actor=self.user("owner"), grants=["task.execute"])
        )

    def test_client_can_delegate_own_client_template(self):
        owner = self.user("owner")
        tid = self.make_template(
            actor=owner,
            audience="client",
            owner_id="owner_main",
            permissions=["products.read", "order.read"],
        )["id"]
        self.acl("client_viewer", actor=owner, template_id=tid)
        self.assertEqual(self.user("client_viewer")["permissions"], ["order.read", "products.read"])

    def test_cross_owner_template_and_user_hidden(self):
        tid = self.make_template(
            audience="client", owner_id="foreign", permissions=["products.read"]
        )["id"]
        self.act(
            "user.save",
            username="foreignclient",
            name="Чужой сотрудник",
            role="client_viewer",
            owners=["foreign"],
            warehouses=["foreign_wh"],
            password="ForeignPassword123!",
        )
        view = directory(self.svc, self.user("owner"))
        self.assertFalse(any(t["id"] == tid for t in view["templates"]))
        self.assertFalse(any(u["username"] == "foreignclient" for u in view["users"]))
        self.denied(lambda: self.acl("client_viewer", actor=self.user("owner"), template_id=tid))

    def test_template_audience_must_match_user(self):
        tid = self.make_template()["id"]
        self.denied(lambda: self.acl("client_viewer", template_id=tid))

    def test_limited_manager_cannot_grant_absent_right(self):
        self.acl("manager", grants=["access.manage", "access.read"])
        self.denied(
            lambda: self.acl(
                "client_viewer", actor=self.user("manager"), grants=["shipment.write"]
            ),
            "DELEGATION_DENIED",
        )

    def test_user_manager_cannot_reset_more_privileged_password(self):
        self.acl("manager", grants=["user.write"])
        payload = self.user_payload("admin")
        payload["password"] = "TakeoverPassword123!"
        self.denied(
            lambda: self.act("user.save", self.user("manager"), **payload), "DELEGATION_DENIED"
        )

    def test_scoped_manager_cannot_touch_unscoped_user(self):
        payload = self.user_payload("manager")
        payload.update(owners=["owner_main"], warehouses=["wh_main"])
        self.act("user.save", **payload)
        self.acl("manager", grants=["access.read", "access.manage"])
        self.denied(lambda: self.acl("picker", actor=self.user("manager")), "FORBIDDEN_CONTEXT")

    def test_scoped_user_cannot_widen_own_scope(self):
        payload = self.user_payload("manager")
        payload.update(owners=["owner_main"], warehouses=["wh_main"])
        self.act("user.save", **payload)
        self.acl("manager", grants=["user.write"])
        payload.update(owners=[], warehouses=[])
        self.denied(lambda: self.act("user.save", self.user("manager"), **payload))

    def test_client_owner_cannot_invent_admin_via_user_save(self):
        self.denied(
            lambda: self.act(
                "user.save",
                self.user("owner"),
                username="evil",
                name="Admin",
                role="admin",
                owners=["owner_main"],
                warehouses=["wh_main"],
                password="TakeoverPassword123!",
            )
        )

    def test_custom_permission_allows_receiver_to_pick(self):
        self.receive()
        tid = self.reserve(self.order())["task_id"]
        self.acl("receiver", grants=["task.pick"])
        self.act("task.claim", self.user("receiver"), id=tid)

    def test_revoked_pick_holds_task_and_preserves_scans(self):
        self.receive()
        tid = self.reserve(self.order())["task_id"]
        u = self.user("picker")
        self.act("task.claim", u, id=tid)
        t = self.state()["tasks"][0]
        self.act("task.scan", u, id=tid, lease=t["lease"], version=t["version"], barcode="A-01-01")
        t = self.state()["tasks"][0]
        self.act(
            "task.scan", u, id=tid, lease=t["lease"], version=t["version"], barcode="CODE-bulk"
        )
        before = self.state()["tasks"][0]
        result = self.acl(denies=["task.pick"])
        after = self.state()["tasks"][0]
        self.assertEqual(result["held_tasks"], [tid])
        self.assertEqual(after["status"], "held")
        self.assertEqual(after["lease"], "")
        self.assertEqual(after["body"]["lines"][0]["confirmed"], "1")
        self.assertEqual(self.total(), 10)
        self.denied(
            lambda: self.act(
                "task.scan",
                u,
                id=tid,
                lease=before["lease"],
                version=before["version"],
                barcode="CODE-bulk",
            )
        )
        self.acl()
        self.denied(lambda: self.act("task.claim", u, id=tid), "TASK_HANDOVER_REQUIRED")
        self.denied(
            lambda: self.act("task.assign", id=tid, user_id=u["id"]), "TASK_HANDOVER_REQUIRED"
        )
        result = self.act(
            "task.assign", id=tid, user_id=u["id"], reason="Фактически передан товар и ТСД"
        )
        self.assertNotEqual(result["lease"], before["lease"])
        self.assertNotIn("access_hold", self.state()["tasks"][0]["body"])

    def test_scope_revocation_holds_task(self):
        self.receive()
        tid = self.reserve(self.order())["task_id"]
        u = self.user("picker")
        self.act("task.claim", u, id=tid)
        payload = self.user_payload("picker")
        payload.update(owners=["foreign"], warehouses=["foreign_wh"])
        self.act("user.save", **payload)
        self.assertEqual(self.state()["tasks"][0]["status"], "held")

    def test_handover_requires_eligible_executor(self):
        self.receive()
        tid = self.reserve(self.order())["task_id"]
        self.act("task.claim", self.user("picker"), id=tid)
        self.acl(denies=["task.pick"])
        self.denied(
            lambda: self.act(
                "task.assign",
                id=tid,
                user_id=self.user("receiver")["id"],
                reason="Передать приёмщику",
            )
        )

    def test_pack_override_revocation_requires_scans(self):
        self.receive()
        order = self.order()
        self.pick(order)
        old = self.user("chief")
        self.acl("chief", denies=["pack.override"])
        self.denied(lambda: self.act("order.pack", old, id=order, verify_all=True, weight_g="200"))
        self.act("order.pack", old, id=order, scans=["CODE-bulk", "CODE-bulk"], weight_g="200")

    def test_customer_read_deny_masks_structured_state(self):
        self.backup_admin()
        order = self.order(customer="PRIVATE", phone="SECRET", address="HIDDEN")
        self.acl("admin", denies=["customer.read"])
        doc = next(d for d in self.state(self.admin)["documents"] if d["id"] == order)
        self.assertNotIn("phone", doc["body"])
        self.assertNotIn("customer", doc["body"])

    def test_artifact_denied_after_field_permission_revoked(self):
        self.backup_admin()
        self.order(customer="PRIVATE", phone="SECRET")
        job = self.act(
            "job.export",
            owner_id="owner_main",
            warehouse_id="wh_main",
            table="documents",
            document_kind="order",
            request_key=uid(),
        )["id"]
        artifacts = ArtifactStore(Path(self.temp.name) / "artifacts")
        worker = ExportWorker(self.db, artifacts)
        self.assertTrue(worker.run_once())
        path, _, _ = artifacts.download(self.db, self.admin, job)
        self.assertIn("PRIVATE", path.read_text(encoding="utf-8-sig"))
        self.acl("admin", denies=["customer.read"])
        self.denied(lambda: artifacts.download(self.db, self.admin, job), "EXPORT_ACCESS_REVOKED")

    def test_access_read_does_not_authorize_write(self):
        self.acl("auditor", grants=["access.read"])
        self.assertTrue(directory(self.svc, self.user("auditor"))["users"])
        self.denied(lambda: self.acl(actor=self.user("auditor")))

    def test_policy_changes_are_audited_without_password(self):
        self.acl(denies=["task.pick"])
        event = next(e for e in self.state()["events"] if e["action"] == "access.user.save")
        self.assertEqual(event["details"]["reason"], "Проверка настройки доступа")
        self.assertIn("effective", event["details"])
        self.assertNotIn("password", dumps(event["details"]))

    def test_template_edit_cannot_affect_users_outside_warehouse(self):
        tid = self.make_template(
            audience="client", owner_id="owner_main", permissions=["order.read"]
        )["id"]
        payload = self.user_payload("client_viewer")
        payload["warehouses"] = ["foreign_wh"]
        self.act("user.save", **payload)
        self.acl("client_viewer", template_id=tid)
        self.denied(
            lambda: self.act(
                "access.template.save",
                self.user("owner"),
                id=tid,
                version=1,
                name="Клиент",
                audience="client",
                owner_id="owner_main",
                permissions=["products.read"],
                reason="Изменить общий шаблон",
            ),
            "TEMPLATE_SCOPE",
        )

    def test_scoped_settings_editor_cannot_change_global_profile(self):
        payload = self.user_payload("technologist")
        payload.update(owners=["owner_main"], warehouses=["wh_main"])
        self.act("user.save", **payload)
        self.denied(
            lambda: self.act(
                "settings.save",
                self.user("technologist"),
                key="workflow",
                value={"allow_mixed_owners": True},
            ),
            "FORBIDDEN_CONTEXT",
        )

    def test_exchange_is_filtered_by_origin_warehouse(self):
        self.receive()
        payload = self.user_payload("integrator")
        payload.update(owners=["owner_main"], warehouses=["foreign_wh"])
        self.act("user.save", **payload)
        self.assertEqual(self.state(self.user("integrator"))["outbox"], [])
        exchange = self.state()["outbox"][0]
        self.denied(
            lambda: self.act(
                "outbox.lock", self.user("integrator"), id=exchange["id"], consumer="test"
            ),
            "FORBIDDEN_CONTEXT",
        )

    def test_customer_deny_also_masks_shipment_exchange(self):
        self.backup_admin()
        self.receive()
        order = self.order(customer="PRIVATE", phone="SECRET", address="HIDDEN")
        self.ship(order)
        self.acl("admin", denies=["customer.read"])
        body = next(r["body"] for r in self.state()["outbox"] if r["kind"] == "orders_shipment")
        self.assertNotIn("phone", body["order"])
        self.assertNotIn("customer", body["order"])

    def test_counter_cannot_execute_move_via_generic_task_permission(self):
        self.receive()
        stock = self.state()["stock"][0]
        tid = self.act(
            "stock.task", id=stock["id"], quantity="1", location_id=self.pack, reason="Пополнение"
        )["task_id"]
        self.denied(lambda: self.act("task.claim", self.user("counter"), id=tid))

    def test_move_capability_can_be_delegated_without_direct_stock_write(self):
        self.receive()
        stock = self.state()["stock"][0]
        tid = self.act(
            "stock.task", id=stock["id"], quantity="1", location_id=self.pack, reason="Пополнение"
        )["task_id"]
        self.acl("counter", grants=["task.move"])
        self.act("task.claim", self.user("counter"), id=tid)
        self.assertNotIn("move.write", self.user("counter")["permissions"])

    def test_chief_can_select_executors_without_user_administration(self):
        self.receive()
        tid = self.reserve(self.order())["task_id"]
        chief = self.user("chief")
        state = self.state(chief)
        self.assertEqual(state["users"], [])
        self.assertTrue(any(u["id"] == self.user("picker")["id"] for u in state["assignees"]))
        self.act("task.assign", chief, id=tid, user_id=self.user("picker")["id"])


class AccessTests(AccessBehavior, unittest.TestCase):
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
class PostgresAccessTests(AccessBehavior, unittest.TestCase):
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
