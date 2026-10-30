"""PostgreSQL storage with bounded connections and whole-transaction retries.

The portable SQLite backend is retained for local functional checks. PostgreSQL
does not use SQLite's global writer lock. Warehouse commands run at SERIALIZABLE.
"""

from pathlib import Path
from contextlib import contextmanager
import re, os, sqlite3
from app.infrastructure.persistence.sqlite import (
    SCHEMA,
    RetryTransaction,
    bind_connection,
)


class Connection:
    def __init__(self, raw):
        self.raw = raw

    def execute(self, query, args=()):
        sql = query.strip()
        if sql.upper() == "BEGIN IMMEDIATE":
            return self.raw.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        if sql.upper().startswith("PRAGMA "):
            return self.raw.execute("SELECT 1")
        sql = sql.replace("?", "%s")
        if re.match(r"INSERT\s+OR\s+IGNORE\s+INTO", sql, re.I):
            sql = (
                re.sub(r"INSERT\s+OR\s+IGNORE\s+INTO", "INSERT INTO", sql, flags=re.I).rstrip(";")
                + " ON CONFLICT DO NOTHING"
            )
        try:
            return self.raw.execute(sql, args)
        except Exception as e:
            import psycopg

            if isinstance(
                e,
                (psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected),
            ):
                raise RetryTransaction("Конкурирующее изменение") from e
            if isinstance(e, psycopg.errors.UniqueViolation) and e.diag.table_name in (
                "unit_resolutions",
                "unit_resolution_plans",
                "handling_unit_specs",
                "parcel_envelopes",
                "unit_inventory_scans",
                "unit_inventory_rounds",
                "stock",
                "commands",
                "jobs",
                "media",
                "scan_sessions",
                "shipping_trip_orders",
                "shipping_members",
                "inventory_locks",
                "inventory_scans",
                "inventory_rounds",
                "commerce_orders",
                "commerce_payment_events",
                "return_cases",
                "return_scans",
                "pick_clusters",
                "pick_cluster_members",
            ):
                raise RetryTransaction("Параллельная вставка агрегата") from e
            if isinstance(e, (psycopg.IntegrityError, psycopg.errors.RaiseException)):
                raise sqlite3.IntegrityError(
                    "Нарушено ограничение данных или неизменяемость журнала"
                ) from e
            raise

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()


class PostgresDatabase:
    kind = "postgresql"

    def __init__(self, dsn):
        import psycopg
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        self.dsn = str(dsn)
        self.path = None
        self.pg = psycopg
        self.pool = ConnectionPool(
            self.dsn,
            min_size=2,
            max_size=int(os.environ.get("WAREHOUSE_DB_POOL_SIZE", "16")),
            max_waiting=64,
            timeout=10,
            max_idle=120,
            kwargs={
                "autocommit": True,
                "row_factory": dict_row,
                "application_name": "warehouseos",
            },
            open=True,
        )
        try:
            self.pool.wait(timeout=20)
            self.initialize()
        except BaseException:
            self.pool.close()
            raise

    def initialize(self):
        if os.environ.get("WAREHOUSE_AUTO_MIGRATE") != "1":
            with self.pool.connection() as raw:
                version = raw.execute(
                    "SELECT max(version)AS version FROM schema_migrations"
                ).fetchone()["version"]
                if version is None or version < 18:
                    raise RuntimeError("Выполните миграцию схемы серверной БД до версии 18")
            return
        # Schema deployment is serialized, while business commands are not globally locked.
        with self.pool.connection() as raw:
            raw.execute("SELECT pg_advisory_lock(769238104)")
            try:
                statements = []
                for line in SCHEMA.splitlines():
                    if line.startswith(("PRAGMA", "CREATE TRIGGER")):
                        continue
                    statements.append(line)
                schema = re.sub(r"\bBLOB\b", "BYTEA", "\n".join(statements))
                raw.execute(schema)
                raw.execute(
                    """CREATE OR REPLACE FUNCTION warehouse_immutable_audit() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'Immutable warehouse audit'; END; $$"""
                )
                for table in ("events", "movements"):
                    raw.execute(
                        f"""DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='{table}_immutable_guard' AND tgrelid='{table}'::regclass) THEN CREATE TRIGGER {table}_immutable_guard BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION warehouse_immutable_audit(); END IF; END; $$"""
                    )
                from app.infrastructure.persistence.schemas.operations import (
                    SCHEMA_OPERATION_FACTS,
                )

                for table, columns in SCHEMA_OPERATION_FACTS.items():
                    left = ",".join("NEW." + key for key in columns)
                    right = ",".join("OLD." + key for key in columns)
                    marker = {
                        "receipt_serial_pool": "OLD.used_event_id IS NOT NULL AND NEW.used_event_id IS DISTINCT FROM OLD.used_event_id",
                        "work_devices": "OLD.revoked=1 AND NEW.revoked<>1",
                        "instruction_print_jobs": "OLD.confirmed_run_id IS NOT NULL AND NEW.confirmed_run_id IS DISTINCT FROM OLD.confirmed_run_id",
                        "handling_unit_members": "OLD.active=0 AND NEW.active<>0",
                        "carrier_handover_items": "OLD.status<>'expected'AND NEW.status IS DISTINCT FROM OLD.status",
                        "carrier_handovers": "OLD.status='closed'AND (NEW.status IS DISTINCT FROM OLD.status OR NEW.closed IS DISTINCT FROM OLD.closed OR NEW.act_id IS DISTINCT FROM OLD.act_id)",
                    }.get(table, "FALSE")
                    raw.execute(
                        f"CREATE OR REPLACE FUNCTION warehouse_{table}_facts() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Operational history is retained'; END IF; IF ROW({left}) IS DISTINCT FROM ROW({right}) OR ({marker}) THEN RAISE EXCEPTION 'Immutable operational facts'; END IF; RETURN NEW; END; $$"
                    )
                    raw.execute(
                        f"DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='{table}_facts_guard' AND tgrelid='{table}'::regclass) THEN CREATE TRIGGER {table}_facts_guard BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION warehouse_{table}_facts(); END IF; END; $$"
                    )
                raw.execute(
                    """CREATE OR REPLACE FUNCTION warehouse_closure_guard() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Immutable receipt closure history'; END IF; IF ROW(NEW.document_id,NEW.snapshot,NEW.sha256,NEW.requested_by,NEW.requested_at,NEW.reason,NEW.base_status,NEW.base_stage,NEW.document_version) IS DISTINCT FROM ROW(OLD.document_id,OLD.snapshot,OLD.sha256,OLD.requested_by,OLD.requested_at,OLD.reason,OLD.base_status,OLD.base_stage,OLD.document_version) THEN RAISE EXCEPTION 'Immutable receipt closure snapshot'; END IF; RETURN NEW; END; $$"""
                )
                raw.execute(
                    """DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='receipt_closure_immutable_guard' AND tgrelid='receipt_closures'::regclass) THEN CREATE TRIGGER receipt_closure_immutable_guard BEFORE UPDATE OR DELETE ON receipt_closures FOR EACH ROW EXECUTE FUNCTION warehouse_closure_guard(); END IF; END; $$"""
                )
                raw.execute(
                    """CREATE OR REPLACE FUNCTION warehouse_manifest_guard() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Immutable shipping manifest history'; END IF; IF ROW(NEW.pallet_id,NEW.composition_version,NEW.snapshot,NEW.sha256,NEW.created_by,NEW.created) IS DISTINCT FROM ROW(OLD.pallet_id,OLD.composition_version,OLD.snapshot,OLD.sha256,OLD.created_by,OLD.created) THEN RAISE EXCEPTION 'Immutable shipping manifest snapshot'; END IF; RETURN NEW; END; $$"""
                )
                raw.execute(
                    """DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='shipping_manifest_immutable_guard' AND tgrelid='shipping_manifests'::regclass) THEN CREATE TRIGGER shipping_manifest_immutable_guard BEFORE UPDATE OR DELETE ON shipping_manifests FOR EACH ROW EXECUTE FUNCTION warehouse_manifest_guard(); END IF; IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='shipping_dispatch_immutable_guard' AND tgrelid='shipping_dispatches'::regclass) THEN CREATE TRIGGER shipping_dispatch_immutable_guard BEFORE UPDATE OR DELETE ON shipping_dispatches FOR EACH ROW EXECUTE FUNCTION warehouse_immutable_audit(); END IF; END; $$"""
                )
                for table in (
                    "inventory_scopes",
                    "inventory_acts",
                    "commerce_payment_events",
                    "return_qc",
                    "return_shortages",
                    "return_acts",
                    "disposition_decisions",
                    "disposition_authorizations",
                    "disposition_acts",
                    "pick_cluster_acts",
                    "work_intervals",
                    "ops_profile_versions",
                    "product_measurements",
                    "quality_samples",
                    "quality_answers",
                    "quality_acts",
                    "quality_uses",
                    "packing_consumptions",
                    "instruction_runs",
                    "instruction_placements",
                    "handling_unit_acts",
                    "carrier_decisions",
                    "carrier_refusal_resolutions",
                    "carrier_handover_acts",
                ):
                    raw.execute(
                        f"""DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='{table}_immutable_guard' AND tgrelid='{table}'::regclass) THEN CREATE TRIGGER {table}_immutable_guard BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION warehouse_immutable_audit(); END IF; END; $$"""
                    )
                raw.execute(
                    """CREATE OR REPLACE FUNCTION warehouse_inventory_scan_guard() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Immutable inventory scans'; END IF; IF ROW(NEW.round_id,NEW.location_id,NEW.product_id,NEW.stock_key,NEW.serial_key,NEW.quantity,NEW.analytics,NEW.barcode,NEW.serial_barcode,NEW.product_snapshot,NEW.created_by,NEW.created) IS DISTINCT FROM ROW(OLD.round_id,OLD.location_id,OLD.product_id,OLD.stock_key,OLD.serial_key,OLD.quantity,OLD.analytics,OLD.barcode,OLD.serial_barcode,OLD.product_snapshot,OLD.created_by,OLD.created) THEN RAISE EXCEPTION 'Immutable inventory scan evidence'; END IF; RETURN NEW; END; $$"""
                )
                raw.execute(
                    """DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='inventory_scan_immutable_guard' AND tgrelid='inventory_scans'::regclass) THEN CREATE TRIGGER inventory_scan_immutable_guard BEFORE UPDATE OR DELETE ON inventory_scans FOR EACH ROW EXECUTE FUNCTION warehouse_inventory_scan_guard(); END IF; END; $$"""
                )
                raw.execute(
                    """CREATE OR REPLACE FUNCTION warehouse_return_scan_guard() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Immutable return scan'; END IF; IF ROW(NEW.return_id,NEW.source_order,NEW.product_id,NEW.quantity,NEW.lot,NEW.expiry,NEW.serial,NEW.mark_raw,NEW.quality,NEW.barcode,NEW.created_by,NEW.created) IS DISTINCT FROM ROW(OLD.return_id,OLD.source_order,OLD.product_id,OLD.quantity,OLD.lot,OLD.expiry,OLD.serial,OLD.mark_raw,OLD.quality,OLD.barcode,OLD.created_by,OLD.created) THEN RAISE EXCEPTION 'Immutable return scan'; END IF; RETURN NEW; END; $$"""
                )
                raw.execute(
                    """DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='return_scan_immutable_guard' AND tgrelid='return_scans'::regclass) THEN CREATE TRIGGER return_scan_immutable_guard BEFORE UPDATE OR DELETE ON return_scans FOR EACH ROW EXECUTE FUNCTION warehouse_return_scan_guard(); END IF; END; $$"""
                )
                raw.execute(
                    """CREATE OR REPLACE FUNCTION warehouse_pick_incident_guard() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Immutable picking shortage history'; END IF; IF ROW(NEW.task_id,NEW.order_id,NEW.owner_id,NEW.warehouse_id,NEW.product_id,NEW.stock_id,NEW.location_id,NEW.destination_id,NEW.expected,NEW.confirmed,NEW.missing,NEW.inventory_id,NEW.reason,NEW.created_by,NEW.created) IS DISTINCT FROM ROW(OLD.task_id,OLD.order_id,OLD.owner_id,OLD.warehouse_id,OLD.product_id,OLD.stock_id,OLD.location_id,OLD.destination_id,OLD.expected,OLD.confirmed,OLD.missing,OLD.inventory_id,OLD.reason,OLD.created_by,OLD.created) THEN RAISE EXCEPTION 'Immutable picking shortage facts'; END IF; RETURN NEW; END; $$"""
                )
                raw.execute(
                    """DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='pick_incident_immutable_guard' AND tgrelid='pick_incidents'::regclass) THEN CREATE TRIGGER pick_incident_immutable_guard BEFORE UPDATE OR DELETE ON pick_incidents FOR EACH ROW EXECUTE FUNCTION warehouse_pick_incident_guard(); END IF; END; $$"""
                )
                raw.execute(
                    "CREATE SEQUENCE IF NOT EXISTS warehouse_document_number AS BIGINT CACHE 1000"
                )
                raw.execute(
                    """CREATE OR REPLACE FUNCTION warehouse_return_holds_facts_guard() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Immutable return disposition evidence'; END IF; IF ROW(NEW.return_id,NEW.movement_id,NEW.stock_id,NEW.quantity,NEW.analytics,NEW.created) IS DISTINCT FROM ROW(OLD.return_id,OLD.movement_id,OLD.stock_id,OLD.quantity,OLD.analytics,OLD.created) THEN RAISE EXCEPTION 'Immutable return disposition evidence'; END IF; RETURN NEW; END; $$"""
                )
                raw.execute(
                    """DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='return_holds_facts_guard' AND tgrelid='return_holds'::regclass) THEN CREATE TRIGGER return_holds_facts_guard BEFORE UPDATE OR DELETE ON return_holds FOR EACH ROW EXECUTE FUNCTION warehouse_return_holds_facts_guard(); END IF; END; $$"""
                )
                raw.execute(
                    """CREATE OR REPLACE FUNCTION warehouse_disposition_scans_facts_guard() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Immutable return disposition evidence'; END IF; IF ROW(NEW.document_id,NEW.kind,NEW.hold_id,NEW.stock_id,NEW.product_id,NEW.quantity,NEW.barcode,NEW.source_barcode,NEW.analytics,NEW.created_by,NEW.created) IS DISTINCT FROM ROW(OLD.document_id,OLD.kind,OLD.hold_id,OLD.stock_id,OLD.product_id,OLD.quantity,OLD.barcode,OLD.source_barcode,OLD.analytics,OLD.created_by,OLD.created) THEN RAISE EXCEPTION 'Immutable return disposition evidence'; END IF; RETURN NEW; END; $$"""
                )
                raw.execute(
                    """DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='disposition_scans_facts_guard' AND tgrelid='disposition_scans'::regclass) THEN CREATE TRIGGER disposition_scans_facts_guard BEFORE UPDATE OR DELETE ON disposition_scans FOR EACH ROW EXECUTE FUNCTION warehouse_disposition_scans_facts_guard(); END IF; END; $$"""
                )
                raw.execute(
                    """CREATE OR REPLACE FUNCTION warehouse_cluster_scan_guard() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Immutable cluster scan'; END IF; IF ROW(NEW.cluster_id,NEW.member_id,NEW.item_id,NEW.kind,NEW.barcode,NEW.quantity,NEW.details,NEW.created_by,NEW.created) IS DISTINCT FROM ROW(OLD.cluster_id,OLD.member_id,OLD.item_id,OLD.kind,OLD.barcode,OLD.quantity,OLD.details,OLD.created_by,OLD.created) THEN RAISE EXCEPTION 'Immutable cluster scan'; END IF; RETURN NEW; END; $$"""
                )
                raw.execute(
                    """DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='pick_cluster_scan_guard' AND tgrelid='pick_cluster_scans'::regclass) THEN CREATE TRIGGER pick_cluster_scan_guard BEFORE UPDATE OR DELETE ON pick_cluster_scans FOR EACH ROW EXECUTE FUNCTION warehouse_cluster_scan_guard(); END IF; END; $$"""
                )
                raw.execute(
                    "CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY,applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
                )
                raw.execute(
                    "INSERT INTO schema_migrations(version)VALUES(18)ON CONFLICT DO NOTHING"
                )
                from app.modules.inbound.receiving import backfill

                backfill(Connection(raw))
            finally:
                raw.execute("SELECT pg_advisory_unlock(769238104)")

    @contextmanager
    def connect(self):
        try:
            with self.pool.connection() as raw:
                raw.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
                with bind_connection(self, Connection(raw)) as connection:
                    yield connection
                raw.commit()
        except (
            self.pg.errors.SerializationFailure,
            self.pg.errors.DeadlockDetected,
        ) as e:
            raise RetryTransaction("Повтор транзакции из-за конкурирующего изменения") from e
        except self.pg.errors.UniqueViolation as e:
            if e.diag.table_name in (
                "unit_resolutions",
                "unit_resolution_plans",
                "handling_unit_specs",
                "parcel_envelopes",
                "unit_inventory_scans",
                "unit_inventory_rounds",
                "stock",
                "commands",
                "jobs",
                "media",
                "scan_sessions",
                "shipping_trip_orders",
                "shipping_members",
                "inventory_locks",
                "inventory_scans",
                "inventory_rounds",
                "commerce_orders",
                "commerce_payment_events",
                "return_cases",
                "return_scans",
                "pick_clusters",
                "pick_cluster_members",
            ):
                raise RetryTransaction("Параллельная вставка агрегата") from e
            raise sqlite3.IntegrityError("Конфликт уникального ключа") from e
        except (self.pg.IntegrityError, self.pg.errors.RaiseException) as e:
            raise sqlite3.IntegrityError(
                "Нарушено ограничение данных или неизменяемость журнала"
            ) from e

    def backup(self, destination):
        raise RuntimeError(
            "Для PostgreSQL используйте управляемое резервирование и pg_dump из комплекта эксплуатации."
        )

    def close(self):
        self.pool.close()
