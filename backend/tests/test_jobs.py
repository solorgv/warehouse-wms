"""Failure, fencing, concurrency and authorization checks for background exports."""

import csv, http.client, io, json, threading, time, unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import test_system as base
import test_postgres as pgbase
from app.db import Database, one, records, uid, dumps
from app.jobs import JobQueue
from app.worker import ExportWorker, ArtifactStore
from app.service import AppError, Service
from app.server import Server


class JobBehavior:
    def prepare(self):
        self.clock_value = time.time() + 2
        self.queue = JobQueue(self.db, clock=lambda: self.clock_value)
        self.store = ArtifactStore(Path(self.temp.name) / "artifacts")

    def request(self, user=None, **payload):
        return self.act(
            "job.export",
            user,
            owner_id="owner_main",
            warehouse_id="wh_main",
            table=payload.pop("table", "products"),
            request_key=payload.pop("request_key", uid()),
            **payload,
        )["id"]

    def job(self, ident):
        with self.db.connect() as c:
            return one(c, "SELECT * FROM jobs WHERE id=?", (ident,))

    def worker(self, **kwargs):
        return ExportWorker(self.db, self.store, queue=self.queue, **kwargs)

    def test_job_request_is_idempotent_and_rejects_key_reuse(self):
        self.prepare()
        key = uid()
        first = self.request(request_key=key)
        self.assertEqual(first, self.request(request_key=key))
        with self.assertRaises(AppError) as error:
            self.request(request_key=key, table="stock")
        self.assertEqual(error.exception.code, "IDEMPOTENCY_CONFLICT")
        with self.db.connect() as c:
            self.assertEqual(one(c, "SELECT count(*)AS n FROM jobs")["n"], 1)

    def test_job_enqueue_and_audit_rollback_together(self):
        self.prepare()
        from app.jobs import request_export

        with self.assertRaises(RuntimeError):
            with self.db.connect() as c:
                c.execute("BEGIN IMMEDIATE")
                request_export(
                    self.svc,
                    c,
                    self.admin,
                    {
                        "table": "stock",
                        "owner_id": "owner_main",
                        "warehouse_id": "wh_main",
                        "request_key": uid(),
                    },
                )
                raise RuntimeError("rollback")
        with self.db.connect() as c:
            self.assertEqual(one(c, "SELECT count(*)AS n FROM jobs")["n"], 0)
            self.assertEqual(
                one(c, "SELECT count(*)AS n FROM events WHERE action='job.created'")["n"], 0
            )

    def test_job_permissions_context_and_document_kind(self):
        self.prepare()
        for data in (
            {"owner_id": "foreign", "warehouse_id": "wh_main"},
            {"owner_id": "owner_main", "warehouse_id": "foreign_wh"},
        ):
            with self.assertRaises(AppError):
                self.act(
                    "job.export",
                    self.user("client_viewer"),
                    **data,
                    table="products",
                    request_key=uid(),
                )
        with self.assertRaises(AppError):
            self.request(self.user("receiver"))
        with self.assertRaises(AppError):
            self.request(self.user("client_viewer"), table="events")
        with self.assertRaises(AppError):
            self.request(table="documents")
        self.assertTrue(
            self.request(self.user("client_viewer"), table="documents", document_kind="order")
        )

    def test_concurrent_claims_have_one_owner_and_no_duplicates(self):
        self.prepare()
        ids = {self.request() for _ in range(6)}
        with ThreadPoolExecutor(max_workers=8) as pool:
            claims = list(pool.map(lambda i: self.queue.claim("worker-" + str(i)), range(8)))
        actual = [j for j in claims if j]
        self.assertEqual({j["id"] for j in actual}, ids)
        self.assertEqual(len(actual), 6)
        self.assertTrue(all(j["attempts"] == 1 and j["lease_token"] == 1 for j in actual))

    def test_concurrent_request_keys_create_one_job(self):
        self.prepare()
        key = uid()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.request(request_key=key), range(2)))
        self.assertEqual(results[0], results[1])

    def test_expired_worker_cannot_complete_or_heartbeat(self):
        self.prepare()
        ident = self.request()
        old = self.queue.claim("old", lease_seconds=5)
        self.clock_value += 6
        new = self.queue.claim("new", lease_seconds=5)
        self.assertEqual(old["id"], new["id"])
        self.assertEqual(new["lease_token"], old["lease_token"] + 1)
        for operation in (
            lambda: self.queue.complete(old, {"rows": 0}),
            lambda: self.queue.heartbeat(old),
        ):
            with self.assertRaises(AppError) as error:
                operation()
            self.assertEqual(error.exception.code, "JOB_LEASE_LOST")
        self.queue.complete(new, {"rows": 0})
        self.assertEqual(self.job(ident)["status"], "succeeded")

    def test_heartbeat_extends_lease_but_cannot_resurrect_it(self):
        self.prepare()
        self.request()
        job = self.queue.claim("worker", lease_seconds=5)
        self.clock_value += 4
        self.queue.heartbeat(job, 200, lease_seconds=5)
        self.clock_value += 2
        self.assertIsNone(self.queue.claim("other"))
        self.queue.heartbeat(job, 100, lease_seconds=5)
        self.assertEqual(self.job(job["id"])["progress"], 200)
        self.clock_value += 6
        with self.assertRaises(AppError):
            self.queue.heartbeat(job)

    def test_crash_recovery_has_bounded_attempts_and_audit(self):
        self.prepare()
        ident = self.request()
        for _ in range(5):
            self.assertIsNotNone(self.queue.claim("worker", lease_seconds=5))
            self.clock_value += 6
        self.assertIsNone(self.queue.claim("worker"))
        job = self.job(ident)
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["error_code"], "LEASE_EXHAUSTED")
        with self.db.connect() as c:
            self.assertEqual(
                one(
                    c,
                    "SELECT count(*)AS n FROM events WHERE object_id=? AND action='job.recovered'",
                    (ident,),
                )["n"],
                4,
            )

    def test_retry_delay_permanent_failure_and_manual_reason(self):
        self.prepare()
        ident = self.request()
        job = self.queue.claim("worker")
        self.queue.fail(job, "TEMPORARY")
        self.assertEqual(self.job(ident)["status"], "retry_wait")
        self.assertIsNone(self.queue.claim("worker"))
        self.clock_value += 20
        job = self.queue.claim("worker")
        self.queue.fail(job, "PERMANENT", retryable=False)
        self.assertEqual(self.job(ident)["status"], "failed")
        with self.assertRaises(AppError):
            self.act("job.retry", id=ident)
        self.act("job.retry", id=ident, reason="Исправлена причина")
        self.assertEqual(self.job(ident)["status"], "queued")
        self.assertEqual(self.job(ident)["max_attempts"], 7)

    def test_cancel_fences_a_running_worker(self):
        self.prepare()
        ident = self.request()
        job = self.queue.claim("worker")
        self.act("job.cancel", id=ident, reason="Не требуется")
        with self.assertRaises(AppError):
            self.queue.complete(job, {"rows": 1})
        self.assertEqual(self.job(ident)["status"], "canceled")
        self.assertIsNone(self.queue.claim("other"))

    def test_worker_exports_scoped_csv_and_blocks_formulas(self):
        self.prepare()
        self.act("product.save", owner_id="owner_main", sku="formula", name='=HYPERLINK("x")')
        user = self.user("client_viewer")
        ident = self.request(user)
        self.assertTrue(self.worker().run_once())
        file, job, result = self.store.download(self.db, user, ident)
        rows = list(
            csv.DictReader(io.StringIO(file.read_text(encoding="utf-8-sig")), delimiter=";")
        )
        self.assertEqual(result["rows"], 6)
        self.assertTrue(all(r["owner_id"] == "owner_main" for r in rows))
        self.assertEqual(next(r for r in rows if r["sku"] == "formula")["name"][0], "'")
        self.assertNotIn(self.ids["foreign"], [r["id"] for r in rows])
        self.assertEqual(job["status"], "succeeded")
        with self.assertRaises(AppError):
            self.store.download(self.db, self.user("owner"), ident)

    def test_worker_hides_inventory_expected_quantity(self):
        self.prepare()
        self.receive()
        self.act(
            "inventory.create", owner_id="owner_main", warehouse_id="wh_main", location_id=self.loc
        )
        user = self.user("manager")
        ident = self.request(user, table="documents", document_kind="inventory")
        self.worker().run_once()
        file, _, _ = self.store.download(self.db, user, ident)
        rows = list(
            csv.DictReader(io.StringIO(file.read_text(encoding="utf-8-sig")), delimiter=";")
        )
        self.assertTrue(rows)
        self.assertTrue(
            all("expected" not in line for line in json.loads(rows[0]["body"])["lines"])
        )

    def test_revoked_creator_is_not_executed(self):
        self.prepare()
        user = self.user("client_viewer")
        ident = self.request(user)
        with self.db.connect() as c:
            c.execute("UPDATE users SET active=0 WHERE id=?", (user["id"],))
        self.worker().run_once()
        job = self.job(ident)
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["error_code"], "EXPORT_ACCESS_REVOKED")
        self.assertFalse(list(self.store.root.glob("*.csv")))

    def test_download_checks_current_scope_even_with_stale_user(self):
        self.prepare()
        user = self.user("client_viewer")
        ident = self.request(user)
        self.worker().run_once()
        self.store.download(self.db, user, ident)
        with self.db.connect() as c:
            c.execute("UPDATE users SET owners=? WHERE id=?", (dumps(["foreign"]), user["id"]))
        with self.assertRaises(AppError) as error:
            self.store.download(self.db, user, ident)
        self.assertEqual(error.exception.code, "FORBIDDEN_CONTEXT")

    def test_download_checks_revoked_role_and_integrity(self):
        self.prepare()
        user = self.user("client_viewer")
        ident = self.request(user)
        self.worker().run_once()
        file, _, _ = self.store.download(self.db, user, ident)
        file.write_bytes(b"corrupted")
        with self.assertRaises(AppError) as error:
            self.store.download(self.db, user, ident)
        self.assertEqual(error.exception.code, "ARTIFACT_CORRUPT")
        with self.db.connect() as c:
            c.execute("UPDATE users SET role='picker' WHERE id=?", (user["id"],))
        with self.assertRaises(AppError) as error:
            self.store.download(self.db, user, ident)
        self.assertEqual(error.exception.code, "EXPORT_ACCESS_REVOKED")

    def test_limits_fail_without_publishing_partial_file(self):
        self.prepare()
        ident = self.request()
        self.worker(max_rows=1).run_once()
        self.assertEqual(self.job(ident)["error_code"], "EXPORT_ROW_LIMIT")
        self.assertFalse(list(self.store.root.rglob("*.csv")))
        self.assertFalse(list((self.store.root / ".staging").iterdir()))
        second = self.request()
        self.worker(max_bytes=20).run_once()
        self.assertEqual(self.job(second)["error_code"], "EXPORT_SIZE_LIMIT")
        self.assertFalse(list(self.store.root.glob("*.csv")))

    def test_job_list_is_scoped_paginated_and_has_no_private_paths(self):
        self.prepare()
        user = self.user("client_viewer")
        mine = {self.request(user) for _ in range(3)}
        self.request(self.user("owner"))
        first = self.queue.list(user, limit=2)
        self.assertEqual(len(first["items"]), 2)
        self.assertTrue(first["next"])
        second = self.queue.list(user, limit=2, before=first["next"])
        self.assertEqual({r["id"] for r in first["items"] + second["items"]}, mine)
        self.assertTrue(
            all(
                not {
                    "payload",
                    "result",
                    "lease_owner",
                    "lease_token",
                    "lease_until",
                    "request_hash",
                }
                & set(row)
                for row in first["items"]
            )
        )
        with self.assertRaises(AppError):
            self.queue.list(user, owner="foreign")

    def test_http_background_export_and_download(self):
        self.prepare()
        server = Server(
            ("127.0.0.1", 0),
            self.db,
            Path(__file__).resolve().parents[2] / "build/web",
            self.store.root,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port)
        try:
            conn.request(
                "POST",
                "/api/login",
                dumps({"username": "client_viewer", "password": "TestPassword123!"}),
                {"Content-Type": "application/json"},
            )
            response = conn.getresponse()
            cookie = response.getheader("Set-Cookie").split(";")[0]
            csrf = json.loads(response.read())["csrf"]
            conn.request(
                "POST",
                "/api/command",
                dumps(
                    {
                        "action": "job.export",
                        "command_id": uid(),
                        "request_key": uid(),
                        "owner_id": "owner_main",
                        "warehouse_id": "wh_main",
                        "table": "products",
                    }
                ),
                {"Content-Type": "application/json", "Cookie": cookie, "X-CSRF-Token": csrf},
            )
            response = conn.getresponse()
            ident = json.loads(response.read())["id"]
            self.assertEqual(response.status, 200)
            self.worker().run_once()
            conn.request("GET", "/api/jobs", headers={"Cookie": cookie})
            response = conn.getresponse()
            body = json.loads(response.read())
            self.assertTrue(body["items"][0]["downloadable"])
            conn.request("GET", "/api/job/" + ident + "/artifact", headers={"Cookie": cookie})
            response = conn.getresponse()
            content = response.read()
            self.assertEqual(response.status, 200)
            self.assertTrue(content.startswith(b"\xef\xbb\xbf"))
            self.assertIn("no-store", response.getheader("Cache-Control"))
            conn.request("GET", "/api/jobs?limit=broken", headers={"Cookie": cookie})
            response = conn.getresponse()
            response.read()
            self.assertEqual(response.status, 400)
            conn.request("GET", "/api/job/" + ident + "/artifact")
            response = conn.getresponse()
            response.read()
            self.assertEqual(response.status, 401)
        finally:
            conn.close()
            server.shutdown()
            server.server_close()
            thread.join()

    def test_database_backup_retains_pending_jobs_for_recovery(self):
        self.prepare()
        if self.db.kind != "sqlite":
            self.skipTest("SQLite portable backup; PostgreSQL uses a separate backup procedure")
        ident = self.request()
        old = self.queue.claim("interrupted", lease_seconds=5)
        backup = Path(self.temp.name) / "restored.sqlite"
        self.db.backup(backup)
        restored = Database(backup)
        self.clock_value += 6
        queue = JobQueue(restored, clock=lambda: self.clock_value)
        store = ArtifactStore(Path(self.temp.name) / "restored-files")
        self.assertTrue(ExportWorker(restored, store, queue=queue).run_once())
        with restored.connect() as c:
            job = one(c, "SELECT * FROM jobs WHERE id=?", (ident,))
        self.assertEqual(job["status"], "succeeded")
        self.assertEqual(job["attempts"], 2)
        self.assertEqual(self.job(ident)["status"], "running")


class JobsTests(JobBehavior, unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = base.WarehouseTests.setUp
    tearDown = base.WarehouseTests.tearDown
    user = base.WarehouseTests.user
    act = base.WarehouseTests.act
    receive = base.WarehouseTests.receive


@unittest.skipUnless(
    __import__("os").environ.get("WAREHOUSE_TEST_PG_DSN"),
    "PostgreSQL suite requires an explicit test DSN",
)
class PostgresJobsTests(JobBehavior, unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = pgbase.PostgresWarehouseTests.setUp
    tearDown = pgbase.PostgresWarehouseTests.tearDown
    user = base.WarehouseTests.user
    act = base.WarehouseTests.act
    receive = base.WarehouseTests.receive


if __name__ == "__main__":
    unittest.main()
