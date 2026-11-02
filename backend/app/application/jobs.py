"""Durable, fenced background jobs. Only replay-safe CSV exports are executable.

External side effects need a separate adapter contract and reconciliation policy;
they must not be silently added to the replay-safe registry.
"""

from __future__ import annotations
import hashlib, json, random, time
from datetime import datetime, timezone
from app.infrastructure.persistence.sqlite import (
    one,
    records,
    dumps,
    uid,
    RetryTransaction,
)
from app.application.service import Service
from app.shared.errors import need, AppError
from app.shared.document_permissions import DOC_READ

EXPORTS = {
    "stock_summary": (
        "stock.read",
        "id,owner_id,warehouse_id,product_id,sku,name,unit,location,quality,state,quantity,reserved_quantity",
    ),
    "order_summary": (
        "order.read",
        "id,owner_id,warehouse_id,status,order_count,oldest_created,last_updated",
    ),
    "billing_summary": (
        "billing.read",
        "id,owner_id,warehouse_id,service,period,status,operation_count,amount",
    ),
    "products": (
        "products.read",
        "id,owner_id,sku,name,type,unit,barcodes,tracking,expiry_required,min_days,weight_g,length_mm,width_mm,height_mm,temperature,price,active,attributes,bom,version,created",
    ),
    "stock": (
        "stock.read",
        "id,owner_id,warehouse_id,product_id,location_id,lot,expiry,serial,mark_raw,quality,state,lpn,quantity,version",
    ),
    "documents": (
        None,
        "id,number,kind,owner_id,warehouse_id,status,body,created_by,created,updated,version",
    ),
    "tasks": (
        "task.read",
        "id,number,kind,document_id,owner_id,warehouse_id,status,assignee,body,created,updated,version",
    ),
    "charges": (
        "billing.read",
        "id,event_id,owner_id,warehouse_id,service,quantity,rate,amount,period,status",
    ),
    "movements": (
        "stock.read",
        "id,event_id,product_id,owner_id,warehouse_id,from_id,to_id,quantity,reason,created",
    ),
    "events": (
        "audit.read",
        "id,action,object_id,user_id,owner_id,warehouse_id,details,created",
    ),
}


def export_permission(payload):
    table = payload.get("table")
    need(table in EXPORTS, "Неизвестный реестр экспорта")
    if table == "documents":
        need(payload.get("document_kind") in DOC_READ, "Выберите вид документов")
        return DOC_READ[payload["document_kind"]]
    return EXPORTS[table][0]


def fresh_user(service, c, ident):
    user = service.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (ident,)))
    need(user, "Учётная запись отключена", 403, "EXPORT_ACCESS_REVOKED")
    return user


def authorize_export(service, user, owner, warehouse, payload):
    need(
        service.permitted(user, "report.read")
        and service.permitted(user, export_permission(payload)),
        "Нет права на экспорт этого реестра",
        403,
        "EXPORT_ACCESS_REVOKED",
    )
    service.scope(user, owner, warehouse)


def request_export(service, c, user, data):
    owner = data.get("owner_id")
    warehouse = data.get("warehouse_id")
    need(
        isinstance(owner, str) and owner and isinstance(warehouse, str) and warehouse,
        "Выберите владельца и склад для выгрузки",
    )
    need(
        one(c, "SELECT id FROM owners WHERE id=?", (owner,))
        and one(c, "SELECT id FROM warehouses WHERE id=?", (warehouse,)),
        "Контекст не найден",
        404,
    )
    payload = {"table": data.get("table")}
    format = data.get("format", "csv")
    need(format in ("csv", "xlsx"), "Выберите CSV или XLSX")
    if format != "csv":
        payload["format"] = format
    if data.get("period"):
        from app.modules.billing.billing import month

        need(payload["table"] in ("charges", "billing_summary"), "Месяц доступен для начислений")
        payload["period"] = month(data["period"])
    if payload["table"] == "documents":
        payload["document_kind"] = data.get("document_kind")
    authorize_export(service, user, owner, warehouse, payload)
    key = data.get("request_key")
    need(isinstance(key, str) and 8 <= len(key) <= 120, "Нужен ключ запроса выгрузки")
    fingerprint = hashlib.sha256(
        dumps({"owner": owner, "warehouse": warehouse, "payload": payload}).encode()
    ).hexdigest()
    old = one(c, "SELECT * FROM jobs WHERE created_by=? AND request_key=?", (user["id"], key))
    if old:
        need(
            old["request_hash"] == fingerprint,
            "Ключ запроса использован для другой выгрузки",
            409,
            "IDEMPOTENCY_CONFLICT",
        )
        return {"id": old["id"], "status": old["status"]}
    stamp = JobQueue.timestamp(JobQueue(service.db).time(c))
    ident = uid("job_")
    c.execute(
        "INSERT INTO jobs(id,kind,owner_id,warehouse_id,created_by,request_key,request_hash,payload,available_at,created,updated)VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            ident,
            "export_csv",
            owner,
            warehouse,
            user["id"],
            key,
            fingerprint,
            dumps(payload),
            stamp,
            stamp,
            stamp,
        ),
    )
    service.event(
        c,
        user,
        "job.created",
        ident,
        owner,
        warehouse,
        {"kind": "export_csv", "table": payload["table"]},
    )
    return {"id": ident, "status": "queued"}


def command(service, c, user, action, data):
    if action == "job.export":
        return request_export(service, c, user, data)
    if action not in ("job.cancel", "job.retry"):
        return None
    suffix = " FOR UPDATE" if service.db.kind == "postgresql" else ""
    job = one(c, "SELECT * FROM jobs WHERE id=?" + suffix, (data.get("id"),))
    need(job, "Задание не найдено", 404)
    JobQueue.authorize_job(service, user, job)
    need(
        data.get("reason") and len(str(data["reason"])) <= 1000,
        "Укажите основание действия",
    )
    if action == "job.cancel":
        need(
            job["status"] in ("queued", "running", "retry_wait"),
            "Задание уже завершено",
            409,
        )
        status = "canceled"
        limit = job["max_attempts"]
    else:
        need(job["status"] == "failed", "Повторить можно только задание с ошибкой", 409)
        need(job["attempts"] < 1000, "Превышен предел ручных повторов", 409)
        status = "queued"
        limit = job["attempts"] + 5
    stamp = JobQueue.timestamp(JobQueue(service.db).time(c))
    c.execute(
        "UPDATE jobs SET status=?,max_attempts=?,available_at=?,lease_owner=?,lease_until=?,lease_token=lease_token+1,error_code=?,updated=?,version=version+1 WHERE id=?",
        (status, limit, stamp, "", "", "", stamp, job["id"]),
    )
    service.event(
        c,
        user,
        action,
        job["id"],
        job["owner_id"],
        job["warehouse_id"],
        {"reason": str(data["reason"])},
    )
    return {"id": job["id"], "status": status}


class JobQueue:
    def __init__(self, db, clock=None):
        self.db = db
        self.service = Service(db)
        self.clock = clock

    @staticmethod
    def timestamp(value):
        return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="microseconds")

    def time(self, c):
        if self.clock:
            return self.clock()
        if self.db.kind == "postgresql":
            return float(one(c, "SELECT EXTRACT(EPOCH FROM clock_timestamp())AS t")["t"])
        return time.time()

    def transaction(self, fn):
        for attempt in range(8):
            try:
                with self.db.connect() as c:
                    c.execute("BEGIN IMMEDIATE")
                    return fn(c)
            except RetryTransaction:
                if attempt == 7:
                    raise
                time.sleep(min(0.15, 0.002 * 2**attempt) + random.random() * 0.005)

    @staticmethod
    def authorize_job(service, user, job, download=False):
        need(
            job["created_by"] == user["id"] or service.permitted(user, "job.manage"),
            "Задание принадлежит другому сотруднику",
            403,
        )
        need(job["kind"] == "export_csv", "Неизвестный обработчик задания", 400)
        authorize_export(
            service,
            user,
            job["owner_id"],
            job["warehouse_id"],
            json.loads(job["payload"]),
        )

    def event(self, c, job, action, details=None):
        self.service.event(
            c,
            {"id": job["created_by"]},
            action,
            job["id"],
            job["owner_id"],
            job["warehouse_id"],
            details,
        )

    def claim(self, worker, lease_seconds=60):
        need(
            isinstance(worker, str) and 0 < len(worker) <= 120,
            "Неверное имя обработчика",
        )
        need(5 <= lease_seconds <= 600, "Недопустимый срок аренды")

        def run(c):
            t = self.time(c)
            stamp = self.timestamp(t)
            suffix = " FOR UPDATE SKIP LOCKED" if self.db.kind == "postgresql" else ""
            # Bounded recovery avoids an unbounded scan when a worker is restarted.
            for _ in range(20):
                job = one(
                    c,
                    "SELECT * FROM jobs WHERE kind='export_csv' AND ((status IN('queued','retry_wait')AND available_at<=?)OR(status='running'AND lease_until<=?)) ORDER BY available_at,created,id LIMIT 1"
                    + suffix,
                    (stamp, stamp),
                )
                if not job:
                    return None
                if job["attempts"] >= job["max_attempts"]:
                    c.execute(
                        "UPDATE jobs SET status='failed',error_code='LEASE_EXHAUSTED',lease_owner='',lease_until='',updated=?,version=version+1 WHERE id=?",
                        (stamp, job["id"]),
                    )
                    self.event(c, job, "job.exhausted", {"attempts": job["attempts"]})
                    continue
                expired = job["status"] == "running"
                token = job["lease_token"] + 1
                c.execute(
                    "UPDATE jobs SET status='running',attempts=attempts+1,lease_owner=?,lease_token=?,lease_until=?,error_code='',updated=?,version=version+1 WHERE id=?",
                    (
                        worker,
                        token,
                        self.timestamp(t + lease_seconds),
                        stamp,
                        job["id"],
                    ),
                )
                self.event(
                    c,
                    job,
                    "job.recovered" if expired else "job.started",
                    {"worker": worker, "token": token, "attempt": job["attempts"] + 1},
                )
                return one(c, "SELECT * FROM jobs WHERE id=?", (job["id"],))
            return None

        return self.transaction(run)

    def leased(self, c, job):
        suffix = " FOR UPDATE" if self.db.kind == "postgresql" else ""
        row = one(c, "SELECT * FROM jobs WHERE id=?" + suffix, (job["id"],))
        t = self.time(c)
        need(
            row
            and row["status"] == "running"
            and row["lease_token"] == job["lease_token"]
            and row["lease_owner"] == job["lease_owner"]
            and row["lease_until"] > self.timestamp(t),
            "Аренда задания утрачена",
            409,
            "JOB_LEASE_LOST",
        )
        return row, t

    def heartbeat(self, job, progress=0, lease_seconds=60):
        need(
            5 <= lease_seconds <= 600 and isinstance(progress, int) and 0 <= progress <= 10**12,
            "Некорректный прогресс",
        )

        def run(c):
            row, t = self.leased(c, job)
            c.execute(
                "UPDATE jobs SET progress=?,lease_until=?,updated=?,version=version+1 WHERE id=?",
                (
                    max(row["progress"], progress),
                    self.timestamp(t + lease_seconds),
                    self.timestamp(t),
                    row["id"],
                ),
            )

        self.transaction(run)

    def complete(self, job, result):
        need(
            isinstance(result, dict) and len(dumps(result)) <= 16000,
            "Недопустимый результат задания",
        )

        def run(c):
            row, t = self.leased(c, job)
            c.execute(
                "UPDATE jobs SET status='succeeded',result=?,lease_owner='',lease_until='',updated=?,version=version+1 WHERE id=?",
                (dumps(result), self.timestamp(t), row["id"]),
            )
            self.event(
                c,
                row,
                "job.succeeded",
                {"attempt": row["attempts"], "rows": result.get("rows", 0)},
            )

        self.transaction(run)

    def fail(self, job, code, retryable=True):
        need(
            isinstance(code, str) and 0 < len(code) <= 80 and code.replace("_", "").isalnum(),
            "Недопустимый код ошибки",
        )

        def run(c):
            row, t = self.leased(c, job)
            retry = retryable and row["attempts"] < row["max_attempts"]
            status = "retry_wait" if retry else "failed"
            delay = min(300, 2 ** row["attempts"]) + random.random() * 2
            c.execute(
                "UPDATE jobs SET status=?,error_code=?,available_at=?,lease_owner='',lease_until='',updated=?,version=version+1 WHERE id=?",
                (
                    status,
                    code,
                    self.timestamp(t + delay if retry else t),
                    self.timestamp(t),
                    row["id"],
                ),
            )
            self.event(
                c,
                row,
                "job.retry_scheduled" if retry else "job.failed",
                {"code": code, "attempt": row["attempts"]},
            )

        self.transaction(run)

    def list(self, user, owner=None, warehouse=None, limit=50, before=None):
        need(isinstance(limit, int) and 1 <= limit <= 100, "Размер страницы от 1 до 100")
        self.service.scope(user, owner, warehouse)
        conditions = []
        args = []
        if not self.service.permitted(user, "job.manage"):
            conditions.append("created_by=?")
            args.append(user["id"])
        for field, value, allowed in (
            ("owner_id", owner, user["owners"]),
            ("warehouse_id", warehouse, user["warehouses"]),
        ):
            if value:
                conditions.append(field + "=?")
                args.append(value)
            elif allowed:
                conditions.append(field + " IN(" + ",".join("?" for _ in allowed) + ")")
                args.extend(allowed)
        if before:
            need(isinstance(before, str) and len(before) <= 200, "Неверный курсор")
            try:
                stamp, ident = before.split("|", 1)
            except ValueError:
                raise AppError("Неверный курсор")
            conditions.append("(created<? OR(created=? AND id<?))")
            args.extend((stamp, stamp, ident))
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        with self.db.connect() as c:
            data = records(
                c,
                "SELECT * FROM jobs" + where + " ORDER BY created DESC,id DESC LIMIT ?",
                (*args, limit + 1),
            )
        fields = (
            "id",
            "kind",
            "owner_id",
            "warehouse_id",
            "created_by",
            "status",
            "attempts",
            "max_attempts",
            "progress",
            "error_code",
            "created",
            "updated",
        )
        result = []
        for job in data[:limit]:
            row = {k: job[k] for k in fields}
            row["table"] = json.loads(job["payload"]).get("table")
            row["document_kind"] = json.loads(job["payload"]).get("document_kind")
            row["format"] = json.loads(job["payload"]).get("format", "csv")
            row["period"] = json.loads(job["payload"]).get("period", "")
            row["downloadable"] = False
            try:
                self.authorize_job(self.service, user, job)
                row["downloadable"] = job["status"] == "succeeded"
            except AppError:
                pass
            if row["downloadable"]:
                row["download_url"] = "/api/job/" + job["id"] + "/artifact"
                row["rows"] = json.loads(job["result"]).get("rows", 0)
            result.append(row)
        return {
            "items": result,
            "next": data[limit - 1]["created"] + "|" + data[limit - 1]["id"]
            if len(data) > limit
            else None,
        }
