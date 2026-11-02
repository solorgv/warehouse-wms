"""Restartable export worker. Run independently of the HTTP process on PostgreSQL."""

from __future__ import annotations
import argparse, csv, hashlib, json, logging, os, re, secrets, threading, time
from pathlib import Path
from app.infrastructure.persistence.sqlite import Database, one, dumps, now
from app.application.jobs import JobQueue, EXPORTS, fresh_user, authorize_export
from app.application.service import Service
from app.shared.errors import AppError, need

log = logging.getLogger("warehouse.worker")


class LimitedOutput:
    def __init__(self, output, limit):
        self.output = output
        self.limit = limit
        self.size = 3

    def write(self, text):
        self.size += len(text.encode("utf-8"))
        need(
            self.size <= self.limit,
            "Выгрузка превышает лимит файла: уточните отбор",
            413,
            "EXPORT_SIZE_LIMIT",
        )
        return self.output.write(text)


class ArtifactStore:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".staging").mkdir(exist_ok=True)

    def path(self, name):
        need(
            isinstance(name, str) and re.fullmatch(r"job_[0-9a-f]{32}-[0-9]+\.(csv|xlsx)", name),
            "Некорректный файл результата",
            500,
            "INVALID_ARTIFACT",
        )
        path = (self.root / name).resolve()
        need(path.is_relative_to(self.root), "Недопустимый путь", 403)
        return path

    def stage(self, name):
        self.path(name)
        return self.root / ".staging" / (name + "." + secrets.token_hex(8) + ".tmp")

    @staticmethod
    def digest(path):
        sha = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                sha.update(chunk)
        return sha.hexdigest()

    def download(self, db, user, ident):
        svc = Service(db)
        with db.connect() as c:
            current = fresh_user(svc, c, user["id"])
            job = one(c, "SELECT * FROM jobs WHERE id=?", (ident,))
            need(job, "Задание не найдено", 404)
            JobQueue.authorize_job(svc, current, job, download=True)
            need(job["status"] == "succeeded", "Результат ещё не готов", 409)
            result = json.loads(job["result"])
            required = result.get("required_permissions")
            if required is None:
                # Older document artifacts did not record their field-level authorization.
                payload = json.loads(job["payload"])
                required = ["customer.read"] if payload.get("table") == "documents" else []
                if payload.get("document_kind") == "inventory":
                    required.append("inventory.approve")
            need(
                all(svc.permitted(current, p) for p in required),
                "Доступ к полям выгрузки отозван; сформируйте новую выгрузку",
                403,
                "EXPORT_ACCESS_REVOKED",
            )
        path = self.path(result.get("file"))
        need(path.is_file(), "Файл результата недоступен", 410, "ARTIFACT_MISSING")
        need(
            path.stat().st_size == result.get("size") and self.digest(path) == result.get("sha256"),
            "Контрольная сумма результата не совпала",
            409,
            "ARTIFACT_CORRUPT",
        )
        return path, job, result


class ExportWorker:
    def __init__(
        self,
        db,
        artifacts,
        worker_id=None,
        queue=None,
        max_rows=1_000_000,
        max_bytes=50_000_000,
    ):
        self.db = db
        self.artifacts = artifacts
        self.queue = queue or JobQueue(db)
        self.svc = Service(db)
        self.id = worker_id or "export-" + secrets.token_hex(12)
        self.max_rows = max_rows
        self.max_bytes = max_bytes

    def export(self, job):
        payload = json.loads(job["payload"])
        table = payload["table"]
        columns = EXPORTS[table][1].split(",")
        format = payload.get("format", "csv")
        need(format in ("csv", "xlsx"), "Неизвестный формат выгрузки")
        name = job["id"] + "-" + str(job["lease_token"]) + "." + format
        stage = self.artifacts.stage(name)
        destination = self.artifacts.path(name)
        converted = None
        generated_at = now()
        try:
            with (
                self.db.connect() as c,
                stage.open("x", encoding="utf-8-sig", newline="") as output,
            ):
                if self.db.kind == "sqlite":
                    c.execute("BEGIN")
                user = fresh_user(self.svc, c, job["created_by"])
                authorize_export(self.svc, user, job["owner_id"], job["warehouse_id"], payload)
                where = "owner_id=?"
                args = [job["owner_id"]]
                if table != "products":
                    where += " AND warehouse_id=?"
                    args.append(job["warehouse_id"])
                if table == "documents":
                    where += " AND kind=?"
                    args.append(payload["document_kind"])
                if table in ("charges", "billing_summary") and payload.get("period"):
                    where += " AND period=?"
                    args.append(payload["period"])
                from app.application.report_definitions import REPORTS, LABELS, sql

                source = "(" + sql(table, self.db.kind) + ") summary" if table in REPORTS else table
                query = (
                    "SELECT "
                    + ",".join(columns)
                    + " FROM "
                    + source
                    + " WHERE "
                    + where
                    + " ORDER BY id"
                )
                # psycopg server cursor bounds client memory, including very large result sets.
                cursor = (
                    c.raw.cursor(name="export_" + secrets.token_hex(8))
                    if self.db.kind == "postgresql"
                    else c.cursor()
                )
                count = 0
                last_beat = time.monotonic()
                writer = csv.DictWriter(
                    LimitedOutput(output, self.max_bytes),
                    fieldnames=[LABELS.get(k, k) for k in columns] if table in REPORTS else columns,
                    delimiter=";",
                )
                writer.writeheader()
                try:
                    cursor.execute(
                        query.replace("?", "%s") if self.db.kind == "postgresql" else query,
                        tuple(args),
                    )
                    while True:
                        batch = cursor.fetchmany(500)
                        if not batch:
                            break
                        for record in batch:
                            row = dict(record)
                            if table == "documents":
                                body = json.loads(row["body"])
                                if row["kind"] == "inventory" and not self.svc.permitted(
                                    user, "inventory.approve"
                                ):
                                    for line in body.get("lines", []):
                                        line.pop("expected", None)
                                if not self.svc.permitted(user, "customer.read"):
                                    for field in (
                                        "customer",
                                        "phone",
                                        "email",
                                        "address",
                                    ):
                                        body.pop(field, None)
                                row["body"] = dumps(body)
                            cells = {k: str(row[k]) if row[k] is not None else "" for k in columns}
                            # Spreadsheet formula injection is blocked even in otherwise valid cells.
                            for key, value in cells.items():
                                if format == "csv" and value.startswith(
                                    ("=", "+", "-", "@", "\t", "\r", "\n")
                                ):
                                    cells[key] = "'" + value
                            writer.writerow(
                                {LABELS.get(k, k): v for k, v in cells.items()}
                                if table in REPORTS
                                else cells
                            )
                            count += 1
                            need(
                                count <= self.max_rows,
                                "Выгрузка превышает лимит строк: уточните отбор",
                                413,
                                "EXPORT_ROW_LIMIT",
                            )
                        output.flush()
                        need(
                            output.tell() <= self.max_bytes,
                            "Выгрузка превышает лимит файла: уточните отбор",
                            413,
                            "EXPORT_SIZE_LIMIT",
                        )
                        if time.monotonic() - last_beat >= 5:
                            self.queue.heartbeat(job, count)
                            last_beat = time.monotonic()
                finally:
                    cursor.close()
                output.flush()
                os.fsync(output.fileno())
            self.queue.heartbeat(job, count)
            if format == "xlsx":
                from app.infrastructure.spreadsheets import write_xlsx

                converted = self.artifacts.stage(name)
                write_xlsx(
                    stage,
                    converted,
                    {
                        "Реестр": table,
                        "Владелец": job["owner_id"],
                        "Склад": job["warehouse_id"],
                        "Период": payload.get("period", "Все"),
                        "Время формирования UTC": generated_at,
                        "Строк данных": count,
                    },
                    self.max_bytes,
                )
                need(
                    converted.stat().st_size <= self.max_bytes,
                    "XLSX превышает лимит файла",
                    413,
                    "EXPORT_SIZE_LIMIT",
                )
                with converted.open("r+b") as finished:
                    os.fsync(finished.fileno())
                stage.unlink()
                stage = converted
            os.replace(stage, destination)
            required = [
                p
                for p in ("customer.read", "inventory.approve")
                if table == "documents"
                and self.svc.permitted(user, p)
                and (p != "inventory.approve" or payload.get("document_kind") == "inventory")
            ]
            return {
                "file": name,
                "rows": count,
                "size": destination.stat().st_size,
                "sha256": self.artifacts.digest(destination),
                "table": table,
                "format": format,
                "generated_at": generated_at,
                "required_permissions": required,
            }
        except BaseException:
            stage.unlink(missing_ok=True)
            if converted:
                converted.unlink(missing_ok=True)
            destination.unlink(missing_ok=True)
            raise

    def run_once(self):
        job = self.queue.claim(self.id)
        if not job:
            return False
        result = None
        try:
            result = self.export(job)
            self.queue.complete(job, result)
        except AppError as error:
            if result:
                self.artifacts.path(result["file"]).unlink(missing_ok=True)
            if error.code != "JOB_LEASE_LOST":
                try:
                    self.queue.fail(job, error.code, retryable=False)
                except AppError as lost:
                    if lost.code != "JOB_LEASE_LOST":
                        raise
        except Exception:
            if result:
                self.artifacts.path(result["file"]).unlink(missing_ok=True)
            # Do not put SQL, customer data, paths or credentials into job errors/logs.
            log.error("job_execution_failed id=%s token=%s", job["id"], job["lease_token"])
            try:
                self.queue.fail(job, "EXPORT_TEMPORARY_FAILURE", retryable=True)
            except AppError as lost:
                if lost.code != "JOB_LEASE_LOST":
                    raise
        return True

    def run(self, stop, poll=2):
        while not stop.is_set():
            try:
                if not self.run_once():
                    stop.wait(poll)
            except Exception:
                log.error("queue_poll_failed worker=%s", self.id)
                stop.wait(poll)


def main():
    parser = argparse.ArgumentParser(description="СкладOS · устойчивые фоновые задания")
    parser.add_argument("--data")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--artifacts")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--poll", type=float, default=2)
    args = parser.parse_args()
    base = (
        Path(args.data)
        if args.data
        else Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "WarehouseOS"
    )
    db = Database(
        os.environ.get("WAREHOUSE_DATABASE_URL")
        or base / ("demo.sqlite" if args.demo else "warehouse.sqlite")
    )
    store = ArtifactStore(
        args.artifacts or os.environ.get("WAREHOUSE_JOB_ARTIFACTS") or base / "job-artifacts"
    )
    worker = ExportWorker(db, store)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        if args.once:
            worker.run_once()
        else:
            worker.run(threading.Event(), poll=max(0.1, args.poll))
    except KeyboardInterrupt:
        pass
    finally:
        if hasattr(db, "close"):
            db.close()


if __name__ == "__main__":
    main()
