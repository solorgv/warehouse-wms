from app.paths import APP_ROOT, STATIC_ROOT
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
import argparse, json, secrets, hashlib, sqlite3, traceback, time, csv, io, os, sys, webbrowser, socket
from app.infrastructure.persistence.sqlite import Database, records, one, dumps
from app.application.service import Service
from app.shared.errors import AppError, need
from app.interfaces.cli.seed import seed


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, db, static, artifacts=None):
        from app.application.jobs import JobQueue
        from app.application.export_worker import ArtifactStore

        super().__init__(address, Handler)
        self.db = db
        self.service = Service(db)
        self.static = Path(static).resolve()
        self.attempts = {}
        base = (
            db.path.parent
            if db.kind == "sqlite"
            else Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "WarehouseOS"
        )
        self.jobs = JobQueue(db)
        self.artifacts = ArtifactStore(
            artifacts or os.environ.get("WAREHOUSE_JOB_ARTIFACTS") or base / "job-artifacts"
        )
        self.worker_stop = None
        self.worker_thread = None
        self.planning_thread = None

    def start_worker(self):
        import threading
        from app.application.export_worker import ExportWorker

        if self.worker_thread:
            return
        self.worker_stop = threading.Event()
        self.worker_thread = threading.Thread(
            target=ExportWorker(self.db, self.artifacts).run,
            args=(self.worker_stop,),
            daemon=True,
        )
        self.worker_thread.start()
        from app.application.planning_worker import PlanningWorker

        self.planning_thread = threading.Thread(
            target=PlanningWorker(self.db).run, args=(self.worker_stop,), daemon=True
        )
        self.planning_thread.start()

    def server_close(self):
        if self.worker_stop:
            self.worker_stop.set()
        if self.worker_thread:
            self.worker_thread.join(timeout=5)
        if self.planning_thread:
            self.planning_thread.join(timeout=5)
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    server_version = "WarehouseOS/1.0"

    def log_message(self, fmt, *args):
        if sys.stderr is not None and args and "/api/" not in str(args[0]):
            super().log_message(fmt, *args)

    def send(self, status, body=b"", mime="application/json; charset=utf-8", headers=None):
        if isinstance(body, (dict, list)):
            body = dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Cache-Control",
            "no-store" if mime.startswith("application/json") else "no-cache",
        )
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'",
        )
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def session(self):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            return cookie["wos_session"].value if "wos_session" in cookie else ""
        except Exception:
            return ""

    def user(self):
        u = self.server.service.auth(self.session())
        need(u, "Войдите в систему", 401, "UNAUTHORIZED")
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            if "wos_work_device" in cookie:
                u["_work_device_hash"] = hashlib.sha256(
                    cookie["wos_work_device"].value.encode()
                ).hexdigest()
        except Exception:
            pass
        return u

    def read_json(self):
        size = int(self.headers.get("Content-Length", "0"))
        need(0 < size <= 12_000_000, "Недопустимый размер запроса", 413)
        need(
            self.headers.get("Content-Type", "").startswith("application/json"),
            "Нужен JSON",
            415,
        )
        d = json.loads(self.rfile.read(size))
        need(isinstance(d, dict), "Нужен JSON-объект")
        return d

    def guard_origin(self):
        origin = self.headers.get("Origin")
        if origin:
            need(
                urlsplit(origin).netloc == self.headers.get("Host"),
                "Запрос с другого сайта запрещён",
                403,
            )

    def do_GET(self):
        try:
            self.get()
        except AppError as e:
            self.send(e.status, {"error": str(e), "code": e.code})
        except (ValueError, KeyError, TypeError):
            self.send(400, {"error": "Проверьте параметры запроса.", "code": "INVALID_INPUT"})
        except Exception:
            traceback.print_exc()
            self.send(500, {"error": "Внутренняя ошибка. Подробности в журнале сервера."})

    def get(self):
        parsed = urlsplit(self.path)
        path = parsed.path
        if path == "/api/bootstrap":
            with self.server.db.connect() as c:
                setup = not bool(one(c, "SELECT id FROM users LIMIT 1"))
                demo = bool(one(c, "SELECT key FROM settings WHERE key='demo'"))
            from app.modules.identity.roles import ROLE_NAMES

            u = self.server.service.auth(self.session())
            return self.send(
                200,
                {
                    "setup": setup,
                    "demo": demo,
                    "authenticated": bool(u),
                    "csrf": u.get("csrf") if u else None,
                    "demo_roles": [
                        {"username": key, "name": name} for key, name in ROLE_NAMES.items()
                    ]
                    if demo
                    else [],
                },
            )
        if path == "/api/state":
            return self.send(200, self.server.service.state(self.user()))
        if path.startswith("/api/command-status/"):
            actor = self.user()
            ident = path.rsplit("/", 1)[-1]
            with self.server.db.connect() as connection:
                record = one(
                    connection,
                    "SELECT created FROM commands WHERE command_id=? AND user_id=?",
                    (ident, actor["id"]),
                )
            return self.send(
                200,
                {
                    "recorded": bool(record),
                    "created": record["created"] if record else None,
                },
            )
        if path == "/api/workbench":
            from app.modules.workforce.staff import workbench

            return self.send(200, workbench(self.server.service, self.user()))
        if path.startswith("/api/receipt-serials/"):
            from app.modules.quality.inspections import serial_pool

            return self.send(
                200,
                serial_pool(self.server.service, self.user(), path.rsplit("/", 1)[-1]),
            )
        if path == "/api/field-schema":
            from app.modules.catalog.operating_profiles import fields_for_context

            return self.send(
                200,
                fields_for_context(
                    self.server.service,
                    self.user(),
                    {k: v[0] for k, v in parse_qs(parsed.query).items()},
                ),
            )
        if path == "/api/operating-profiles":
            from app.modules.catalog.operating_profiles import browse

            query = parse_qs(parsed.query)
            return self.send(
                200,
                browse(self.server.service, self.user(), query.get("kind", [None])[0]),
            )
        if path.startswith("/api/quality/") and path.endswith("/assignees"):
            from app.modules.quality.inspections import assignees

            return self.send(
                200,
                assignees(self.server.service, self.user(), path.strip("/").split("/")[2]),
            )
        if path.startswith("/api/quality/") and path.endswith("/act/print"):
            from app.modules.quality.inspections import render_act

            return self.send(
                200,
                render_act(self.server.service, self.user(), path.strip("/").split("/")[2]),
                "text/html; charset=utf-8",
            )
        if path.startswith("/api/containers/") and path.endswith("/label/print"):
            from app.modules.containers.containers import label

            return self.send(
                200,
                label(self.server.service, self.user(), path.strip("/").split("/")[2]),
                "text/html; charset=utf-8",
            )
        if path.startswith("/api/unit-inventories/") and path.endswith("/act/print"):
            from app.modules.inventory.unit_inventory import render

            return self.send(
                200,
                render(self.server.service, self.user(), path.split("/")[3]),
                "text/html; charset=utf-8",
            )
        if path.startswith("/api/unit-inventories/") and path.endswith("/resolution"):
            from app.modules.inventory.unit_resolution import page

            return self.send(200, page(self.server.service, self.user(), path.split("/")[3]))
        if path == "/api/unit-inventories" or path.startswith("/api/unit-inventories/"):
            from app.modules.inventory.unit_inventory import page

            return self.send(
                200,
                page(
                    self.server.service,
                    self.user(),
                    path.rsplit("/", 1)[-1] if path != "/api/unit-inventories" else None,
                    reveal=parse_qs(parsed.query).get("review", ["0"])[0] == "1",
                ),
            )
        if path == "/api/containers" or path.startswith("/api/containers/"):
            from app.modules.containers.containers import page

            return self.send(
                200,
                page(
                    self.server.service,
                    self.user(),
                    path.rsplit("/", 1)[-1] if path != "/api/containers" else None,
                ),
            )
        if path.startswith("/api/carrier-handovers/") and path.endswith("/act/print"):
            from app.modules.shipping.carrier_handover import render_act

            return self.send(
                200,
                render_act(self.server.service, self.user(), path.strip("/").split("/")[2]),
                "text/html; charset=utf-8",
            )
        if path == "/api/carrier-handovers" or path.startswith("/api/carrier-handovers/"):
            from app.modules.shipping.carrier_handover import page

            return self.send(
                200,
                page(
                    self.server.service,
                    self.user(),
                    path.rsplit("/", 1)[-1] if path != "/api/carrier-handovers" else None,
                ),
            )
        if path == "/api/instructions":
            from app.modules.packing.instructions import page

            return self.send(
                200,
                page(
                    self.server.service,
                    self.user(),
                    {k: v[0] for k, v in parse_qs(parsed.query).items()},
                ),
            )
        if path.startswith("/api/instructions/print/"):
            from app.modules.packing.instructions import print_form

            return self.send(
                200,
                print_form(self.server.service, self.user(), path.rsplit("/", 1)[-1]),
                "text/html; charset=utf-8",
            )
        if path.startswith("/api/packing-policy/"):
            from app.modules.packing.policies import page

            return self.send(
                200,
                page(
                    self.server.service,
                    self.user(),
                    path.rsplit("/", 1)[-1],
                    parse_qs(parsed.query).get("session_id", [None])[0],
                ),
            )
        if path == "/api/quality" or path.startswith("/api/quality/"):
            from app.modules.quality.inspections import browse

            return self.send(
                200,
                browse(
                    self.server.service,
                    self.user(),
                    path.rsplit("/", 1)[-1] if path != "/api/quality" else None,
                ),
            )
        if path.startswith("/api/product-governance/"):
            from app.modules.catalog.operating_profiles import product_history

            return self.send(
                200,
                product_history(self.server.service, self.user(), path.rsplit("/", 1)[-1]),
            )
        if path == "/api/labor-norms":
            from app.modules.workforce.labor import norm_page

            return self.send(200, norm_page(self.server.service, self.user()))
        if path == "/api/performance":
            from app.modules.workforce.labor import report

            return self.send(
                200,
                report(
                    self.server.service,
                    self.user(),
                    {key: values[0] for key, values in parse_qs(parsed.query).items()},
                ),
            )
        if path == "/api/staff":
            from app.modules.workforce.staff import directory

            query = parse_qs(parsed.query)
            return self.send(
                200,
                directory(
                    self.server.service,
                    self.user(),
                    query.get("since", [None])[0],
                    query.get("until", [None])[0],
                ),
            )
        if path == "/api/receipts":
            from app.modules.inbound.receiving import browse

            return self.send(
                200,
                browse(
                    self.server.service,
                    self.user(),
                    {k: v[0] for k, v in parse_qs(parsed.query).items()},
                ),
            )
        if path.startswith("/api/receipt-closure/"):
            from app.modules.inbound.closure import read, render

            parts = path.strip("/").split("/")
            record = read(self.server.service, self.user(), parts[2])
            if len(parts) == 4 and parts[3] == "act":
                return self.send(200, render(record), "text/html; charset=utf-8")
            if len(parts) == 4 and parts[3] == "snapshot":
                return self.send(
                    200,
                    record,
                    headers={
                        "Content-Disposition": 'attachment; filename="' + record["id"] + '.json"'
                    },
                )
            need(len(parts) == 3, "Неизвестный адрес акта", 404)
            return self.send(200, record)
        if path.startswith("/api/receipt/"):
            from app.modules.inbound.receiving import detail

            return self.send(200, detail(self.server.service, self.user(), path.rsplit("/", 1)[-1]))
        if path.startswith("/api/returns/") and path.endswith("/assignees"):
            from app.modules.returns.receiving import assignees

            return self.send(
                200,
                assignees(self.server.service, self.user(), path.strip("/").split("/")[2]),
            )
        if path.startswith("/api/returns/") and "/act" in path:
            from app.modules.returns.receiving import act

            return self.send(
                200,
                act(
                    self.server.service,
                    self.user(),
                    path.strip("/").split("/")[2],
                    path.endswith("/print"),
                ),
                "text/html; charset=utf-8"
                if path.endswith("/print")
                else "application/json; charset=utf-8",
            )
        if path.startswith("/api/dispositions/") and path.endswith("/act/print"):
            from app.modules.returns.disposition import render_act

            return self.send(
                200,
                render_act(self.server.service, self.user(), path.strip("/").split("/")[2]),
                "text/html; charset=utf-8",
            )
        if path == "/api/dispositions" or path.startswith("/api/dispositions/"):
            from app.modules.returns.disposition import browse

            return self.send(
                200,
                browse(
                    self.server.service,
                    self.user(),
                    path.rsplit("/", 1)[-1] if path != "/api/dispositions" else None,
                ),
            )
        if path == "/api/clusters" or path.startswith("/api/clusters/"):
            from app.modules.picking.cluster import browse

            return self.send(
                200,
                browse(
                    self.server.service,
                    self.user(),
                    path.rsplit("/", 1)[-1] if path != "/api/clusters" else None,
                ),
            )
        if path == "/api/pick-incidents":
            from app.modules.picking.exceptions import browse

            return self.send(200, browse(self.server.service, self.user()))
        if path == "/api/returns" or path.startswith("/api/returns/"):
            from app.modules.returns.receiving import page

            return self.send(
                200,
                page(
                    self.server.service,
                    self.user(),
                    path.rsplit("/", 1)[-1] if path != "/api/returns" else None,
                ),
            )
        if path == "/api/commerce/context":
            from app.modules.commerce.bridge import context

            return self.send(200, context(self.server.service, self.user()))
        if path == "/api/commerce/catalog":
            from app.modules.commerce.bridge import catalog

            return self.send(
                200,
                catalog(
                    self.server.service,
                    self.user(),
                    {k: v[0] for k, v in parse_qs(parsed.query).items()},
                ),
            )
        if path.startswith("/api/commerce/order/"):
            from app.modules.commerce.bridge import status

            return self.send(200, status(self.server.service, self.user(), path.rsplit("/", 1)[-1]))
        if path.startswith("/api/inventory-act/"):
            from app.modules.inventory.inventory import read_act, render_act

            parts = path.strip("/").split("/")
            record = read_act(self.server.service, self.user(), parts[2])
            if len(parts) == 4 and parts[3] == "print":
                return self.send(200, render_act(record), "text/html; charset=utf-8")
            need(len(parts) == 3, "Неизвестный адрес акта", 404)
            return self.send(200, record)
        if path.startswith("/api/inventory/"):
            from app.modules.inventory.inventory import detail

            return self.send(200, detail(self.server.service, self.user(), path.rsplit("/", 1)[-1]))
        if path == "/api/shipping":
            from app.modules.shipping.shipping import browse

            return self.send(
                200,
                browse(
                    self.server.service,
                    self.user(),
                    {k: v[0] for k, v in parse_qs(parsed.query).items()},
                ),
            )
        if path.startswith("/api/shipping/trip/"):
            from app.modules.shipping.shipping import detail

            return self.send(200, detail(self.server.service, self.user(), path.rsplit("/", 1)[-1]))
        if path.startswith(("/api/shipping/manifest/", "/api/shipping/dispatch/")):
            from app.modules.shipping.shipping import artifact, render

            parts = path.strip("/").split("/")
            record = artifact(self.server.service, self.user(), parts[2], parts[3])
            if len(parts) == 5 and parts[4] == "print":
                return self.send(200, render(record), "text/html; charset=utf-8")
            need(len(parts) == 4, "Неизвестный адрес документа", 404)
            return self.send(200, record)
        if path == "/api/counterparties":
            from app.modules.inbound.receiving import parties

            return self.send(
                200,
                parties(
                    self.server.service,
                    self.user(),
                    {k: v[0] for k, v in parse_qs(parsed.query).items()},
                ),
            )
        if path == "/api/access":
            from app.modules.identity.access import directory

            return self.send(200, directory(self.server.service, self.user()))
        if path == "/api/tsd/assignees":
            from app.modules.devices.tsd import assignees

            query = parse_qs(parsed.query)
            return self.send(
                200,
                assignees(
                    self.server.service,
                    self.user(),
                    query.get("session_id", [""])[0],
                    query.get("search", [""])[0],
                ),
            )
        if path == "/api/tsd/sessions" or path.startswith("/api/tsd/session/"):
            from app.modules.devices.tsd import page

            return self.send(
                200,
                page(
                    self.server.service,
                    self.user(),
                    path.rsplit("/", 1)[-1] if path.startswith("/api/tsd/session/") else None,
                ),
            )
        if path == "/api/services/catalog":
            from app.modules.billing.billing import catalog

            return self.send(
                200,
                catalog(
                    self.server.service,
                    self.user(),
                    {k: v[0] for k, v in parse_qs(parsed.query).items()},
                ),
            )
        if path == "/api/billing/statement":
            from app.modules.billing.billing import statement

            return self.send(
                200,
                statement(
                    self.server.service,
                    self.user(),
                    {k: v[0] for k, v in parse_qs(parsed.query).items()},
                ),
            )
        if path == "/api/storage/automatic":
            from app.modules.storage.automatic import page

            return self.send(
                200,
                page(
                    self.server.service,
                    self.user(),
                    {k: v[0] for k, v in parse_qs(parsed.query).items()},
                ),
            )
        if path == "/api/storage/plan-options":
            from app.modules.storage.planning import preview

            return self.send(
                200,
                preview(
                    self.server.service,
                    self.user(),
                    {k: v[0] for k, v in parse_qs(parsed.query).items()},
                ),
            )
        if path == "/api/storage":
            from app.modules.storage.storage import browse

            return self.send(
                200,
                browse(
                    self.server.service,
                    self.user(),
                    {k: v[0] for k, v in parse_qs(parsed.query).items()},
                ),
            )
        if path == "/api/unknown":
            from app.modules.inbound.unknown import list_unknown

            with self.server.db.connect() as c:
                result = list_unknown(
                    self.server.service,
                    c,
                    self.user(),
                    {k: v[0] for k, v in parse_qs(parsed.query).items()},
                )
            return self.send(200, result)
        if path.startswith("/api/unknown/"):
            from app.modules.inbound.unknown import get_unknown
            from app.modules.media.media import media_list
            from app.modules.identity.roles import CLIENT_ROLES

            u = self.user()
            need(
                self.server.service.permitted(u, "unknown.read"),
                "Нет доступа к идентификации",
                403,
            )
            with self.server.db.connect() as c:
                row = get_unknown(self.server.service, c, u, path.rsplit("/", 1)[-1])
                for field in (
                    "observed_barcodes",
                    "owner_candidates",
                    "proposal",
                    "conversion",
                ):
                    row[field] = json.loads(row[field])
                if not self.server.service.permitted(u, "unknown.assign"):
                    row.pop("owner_candidates", None)
                history = records(
                    c,
                    "SELECT * FROM events WHERE object_id=? ORDER BY created DESC,id DESC LIMIT 100",
                    (row["id"],),
                )
                if u["role"] in CLIENT_ROLES:
                    history = [
                        e
                        for e in history
                        if e["owner_id"] == row["owner_id"] and e["action"] != "unknown.assign"
                    ]
                for event in history:
                    event["details"] = json.loads(event["details"])
                result = {
                    "item": row,
                    "history": history,
                    "media": media_list(self.server.service, c, u, "unknown", row["id"]),
                }
            return self.send(200, result)
        if path.startswith("/api/order/") and path.endswith("/shipping"):
            from app.modules.shipping.shipping import order_location

            return self.send(
                200,
                order_location(self.server.service, self.user(), path.split("/")[3]),
            )
        if path.startswith("/api/order/") and path.endswith("/items"):
            from app.modules.catalog.catalog import order_items

            query = parse_qs(parsed.query)
            return self.send(
                200,
                order_items(
                    self.server.service,
                    self.user(),
                    path.split("/")[3],
                    int(query.get("offset", ["0"])[0]),
                    int(query.get("limit", ["50"])[0]),
                    query.get("line_id", [None])[0],
                ),
            )
        if path.startswith("/api/product/"):
            from app.modules.catalog.catalog import product_data
            from app.modules.media.media import media_list

            u = self.user()
            need(
                self.server.service.permitted(u, "products.read"),
                "Нет доступа к товару",
                403,
            )
            with self.server.db.connect() as c:
                product = product_data(
                    self.server.service.get(c, "products", path.rsplit("/", 1)[-1], u)
                )
                result = {
                    "product": product,
                    "media": media_list(self.server.service, c, u, "product", product["id"]),
                }
            return self.send(200, result)
        if path.startswith("/api/document/"):
            from app.shared.document_permissions import DOC_READ

            u = self.user()
            with self.server.db.connect() as c:
                doc = self.server.service.get(c, "documents", path.rsplit("/", 1)[-1], u)
                need(
                    self.server.service.permitted(u, DOC_READ.get(doc["kind"], "task.read")),
                    "Нет доступа к документу",
                    403,
                )
                doc["body"] = json.loads(doc["body"])
                if doc["kind"] == "inventory" and not self.server.service.permitted(
                    u, "inventory.approve"
                ):
                    for line in doc["body"].get("lines", []):
                        line.pop("expected", None)
                if not self.server.service.permitted(u, "customer.read"):
                    for field in ("customer", "phone", "email", "address"):
                        doc["body"].pop(field, None)
            return self.send(200, doc)
        if path == "/api/media":
            from app.modules.media.media import media_list

            query = parse_qs(parsed.query)
            u = self.user()
            with self.server.db.connect() as c:
                result = media_list(
                    self.server.service,
                    c,
                    u,
                    query.get("entity_type", [""])[0],
                    query.get("entity_id", [""])[0],
                )
            return self.send(200, {"items": result})
        if path.startswith("/api/media/"):
            from app.modules.media.media import read
            from urllib.parse import quote

            parts = path.strip("/").split("/")
            blob, mime, meta = read(
                self.server.service,
                self.user(),
                parts[2],
                thumbnail=len(parts) == 4 and parts[3] == "thumbnail",
                order_id=parse_qs(parsed.query).get("order_id", [None])[0],
            )
            disposition = "inline" if mime.startswith("image/") else "attachment"
            return self.send(
                200,
                blob,
                mime,
                {
                    "Content-Disposition": disposition
                    + "; filename*=UTF-8''"
                    + quote(meta["name"]),
                    "Cache-Control": "private, no-store",
                },
            )
        if path == "/api/jobs":
            query = parse_qs(parsed.query)
            u = self.user()
            return self.send(
                200,
                self.server.jobs.list(
                    u,
                    query.get("owner_id", [None])[0],
                    query.get("warehouse_id", [None])[0],
                    int(query.get("limit", ["50"])[0]),
                    query.get("before", [None])[0],
                ),
            )
        if path.startswith("/api/job/") and path.endswith("/artifact"):
            ident = path.split("/")[3]
            file, job, result = self.server.artifacts.download(self.server.db, self.user(), ident)
            # Stream the private result rather than loading the entire export into RAM.
            with file.open("rb") as source:
                self.send_response(200)
                extension = file.suffix
                self.send_header(
                    "Content-Type",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                    if extension == ".xlsx"
                    else "text/csv; charset=utf-8",
                )
                self.send_header("Content-Length", str(result["size"]))
                self.send_header(
                    "Content-Disposition",
                    'attachment; filename="' + result["table"] + extension + '"',
                )
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Cache-Control", "private, no-store")
                self.end_headers()
                try:
                    for chunk in iter(lambda: source.read(65536), b""):
                        self.wfile.write(chunk)
                except (ConnectionResetError, BrokenPipeError):
                    pass
            return
        if path.startswith("/api/attachment/"):
            from app.shared.document_permissions import DOC_READ

            u = self.user()
            need(self.server.service.permitted(u, "files.read"), "Недостаточно прав", 403)
            with self.server.db.connect() as c:
                file = c.execute(
                    "SELECT * FROM attachments WHERE id=?", (path.rsplit("/", 1)[-1],)
                ).fetchone()
                need(file, "Вложение не найдено", 404)
                doc = self.server.service.get(c, "documents", file["document_id"], u)
                need(
                    self.server.service.permitted(u, DOC_READ.get(doc["kind"], "task.read")),
                    "Нет доступа к документу",
                    403,
                )
                from urllib.parse import quote

                return self.send(
                    200,
                    file["data"],
                    "application/octet-stream",
                    {"Content-Disposition": "attachment; filename*=UTF-8''" + quote(file["name"])},
                )
        if path == "/api/health":
            return self.send(200, {"ok": True, "version": "1.0.0"})
        if path == "/api/backup":
            u = self.user()
            need(
                self.server.service.permitted(u, "system.backup")
                and not u["owners"]
                and not u["warehouses"],
                "Нет доступа к полной резервной копии",
                403,
            )
            need(
                self.server.db.kind == "sqlite",
                "Для серверной БД используйте регламент PostgreSQL backup/restore",
                503,
                "SERVER_BACKUP_REQUIRED",
            )
            target = self.server.db.path.parent / ("backup-" + secrets.token_hex(5) + ".sqlite")
            self.server.db.backup(target)
            try:
                self.send(
                    200,
                    target.read_bytes(),
                    "application/vnd.sqlite3",
                    {"Content-Disposition": 'attachment; filename="warehouse-backup.sqlite"'},
                )
            finally:
                target.unlink(missing_ok=True)
            return
        if path == "/api/export":
            u = self.user()
            state = self.server.service.state(u)
            table = parse_qs(parsed.query).get("table", ["stock"])[0]
            need(
                table
                in (
                    "products",
                    "stock",
                    "documents",
                    "tasks",
                    "charges",
                    "events",
                    "movements",
                ),
                "Неизвестный реестр",
            )
            rows = state.get(table, [])
            need(rows, "Нет доступных данных для экспорта")
            out = io.StringIO()
            writer = csv.DictWriter(out, fieldnames=list(rows[0]), delimiter=";")
            writer.writeheader()
            for r in rows:
                cells = {
                    k: (
                        dumps(v) if isinstance(v, (dict, list)) else str(v) if v is not None else ""
                    )
                    for k, v in r.items()
                }
                for k, v in cells.items():
                    if v.startswith(("=", "+", "-", "@", "\t", "\r")):
                        cells[k] = "'" + v
                writer.writerow(cells)
            return self.send(
                200,
                "\ufeff" + out.getvalue(),
                "text/csv; charset=utf-8",
                {"Content-Disposition": f'attachment; filename="{table}.csv"'},
            )
        if path.startswith("/api/"):
            return self.send(404, {"error": "API не найден"})
        import mimetypes

        target = (self.server.static / path.lstrip("/")).resolve()
        need(target.is_relative_to(self.server.static), "Недопустимый путь", 403)
        if not target.is_file():
            target = self.server.static / "index.html"
        if not target.is_file():
            return self.send(
                503,
                "Интерфейс не собран. Выполните npm run build в папке web.",
                "text/plain; charset=utf-8",
            )
        return self.send(
            200,
            target.read_bytes(),
            mimetypes.guess_type(str(target))[0] or "application/octet-stream",
        )

    def do_POST(self):
        try:
            self.guard_origin()
            path = urlsplit(self.path).path
            d = self.read_json()
            svc = self.server.service
            if path == "/api/setup":
                return self.send(200, svc.setup(d))
            if path == "/api/login":
                key = self.client_address[0]
                recent = [t for t in self.server.attempts.get(key, []) if t > time.monotonic() - 60]
                need(
                    len(recent) < 20,
                    "Слишком много попыток входа. Подождите минуту.",
                    429,
                )
                recent.append(time.monotonic())
                self.server.attempts[key] = recent
                token, csrf, u = svc.login(d.get("username", ""), d.get("password", ""))
                self.server.attempts.pop(key, None)
                import ssl

                secure = "; Secure" if isinstance(self.connection, ssl.SSLSocket) else ""
                return self.send(
                    200,
                    {"ok": True, "csrf": csrf},
                    "application/json; charset=utf-8",
                    {
                        "Set-Cookie": f"wos_session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=43200{secure}"
                    },
                )
            u = self.user()
            need(
                secrets.compare_digest(self.headers.get("X-CSRF-Token", ""), u["csrf"]),
                "Обновите страницу: защитный токен устарел",
                403,
                "CSRF_FAILED",
            )
            if path == "/api/workstation/pair":
                from app.modules.workforce.staff import pair

                token, result = pair(svc, u, d.get("code"))
                import ssl

                secure = "; Secure" if isinstance(self.connection, ssl.SSLSocket) else ""
                return self.send(
                    200,
                    result,
                    headers={
                        "Set-Cookie": f"wos_work_device={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000{secure}"
                    },
                )
            if path == "/api/logout":
                with self.server.db.connect() as c:
                    c.execute(
                        "DELETE FROM sessions WHERE token_hash=?",
                        (hashlib.sha256(self.session().encode()).hexdigest(),),
                    )
                return self.send(
                    200,
                    {"ok": True},
                    headers={
                        "Set-Cookie": "wos_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"
                    },
                )
            if path == "/api/command":
                return self.send(200, svc.act(u, d))
            self.send(404, {"error": "API не найден"})
        except AppError as e:
            self.send(e.status, {"error": str(e), "code": e.code})
        except sqlite3.IntegrityError as e:
            self.send(
                409,
                {
                    "error": "Конфликт данных: код уже используется или связан с другими записями.",
                    "code": "DATA_CONFLICT",
                },
            )
        except (ValueError, KeyError, TypeError) as e:
            self.send(
                400,
                {
                    "error": "Проверьте обязательные поля и формат чисел.",
                    "code": "INVALID_INPUT",
                },
            )
        except Exception:
            traceback.print_exc()
            self.send(
                500,
                {
                    "error": "Внутренняя ошибка. Операция отменена; подробности в журнале сервера.",
                    "code": "SERVER_ERROR",
                },
            )


def main():
    parser = argparse.ArgumentParser(description="СкладOS · локальная WMS")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--cert")
    parser.add_argument("--key")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--data")
    args = parser.parse_args()
    args.port = args.port or (8768 if args.demo else 8769)
    root = APP_ROOT
    base = (
        Path(args.data)
        if args.data
        else Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "WarehouseOS"
    )
    base.mkdir(parents=True, exist_ok=True)
    db = Database(
        os.environ.get("WAREHOUSE_DATABASE_URL")
        or base / ("demo.sqlite" if args.demo else "warehouse.sqlite")
    )
    if args.demo:
        seed(db)
    try:
        server = Server((args.host, args.port), db, STATIC_ROOT)
    except OSError:
        print("Порт занят. Откройте http://127.0.0.1:" + str(args.port) + " или выберите --port.")
        return

    if args.cert or args.key:
        import ssl

        if not (args.cert and args.key):
            parser.error("--cert и --key указываются вместе")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(args.cert, args.key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    url = f"{'https' if args.cert else 'http'}://127.0.0.1:{args.port}"
    print("СкладOS:", url, "\nБаза данных:", db.path, "\nCtrl+C для остановки")
    if args.host == "0.0.0.0":
        print(
            "ТСД в локальной сети:",
            f"http://{socket.gethostbyname(socket.gethostname())}:{args.port}/tsd",
        )
    if not args.no_browser:
        webbrowser.open(url)
    if db.kind == "sqlite":
        server.start_worker()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
