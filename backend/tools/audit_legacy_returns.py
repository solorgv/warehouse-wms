"""Read-only operator audit of historical returns without a V2 intake case.

This report does not infer a return's remaining goods from a fungible stock row.
It never cancels a document, repairs a balance, adds stock or settles money.
Detailed reports belong outside source/release directories.
"""

from pathlib import Path
from contextlib import contextmanager
from collections import Counter
from decimal import Decimal, InvalidOperation
import argparse, hashlib, json, os, sqlite3, sys


class Reader:
    def __init__(self, connection, kind):
        self.connection = connection
        self.kind = kind

    def rows(self, query, args=()):
        if self.kind == "postgresql":
            query = query.replace("?", "%s")
        return [dict(x) for x in self.connection.execute(query, args)]

    def one(self, query, args=()):
        return next(iter(self.rows(query, args)), None)


@contextmanager
def open_reader(database=None, dsn=None):
    if database:
        path = Path(database).resolve()
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=20)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        reader = Reader(connection, "sqlite")
    else:
        if not dsn:
            raise ValueError(
                "Укажите --database для SQLite или переменную WAREHOUSE_DATABASE_URL для PostgreSQL"
            )
        import psycopg
        from psycopg.rows import dict_row

        connection = psycopg.connect(dsn, row_factory=dict_row)
        connection.execute("SET TRANSACTION READ ONLY")
        reader = Reader(connection, "postgresql")
    try:
        yield reader
    finally:
        connection.rollback()
        connection.close()


def parsed(value):
    try:
        return json.loads(value), None
    except (ValueError, TypeError):
        return {}, "invalid_document_json"


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def audit(reader, owner=None, warehouse=None):
    filters = ["d.kind='return'", "NOT EXISTS(SELECT 1 FROM return_cases c WHERE c.return_id=d.id)"]
    params = []
    for key, value in [("owner_id", owner), ("warehouse_id", warehouse)]:
        if value:
            filters.append("d." + key + "=?")
            params.append(value)
    documents = reader.rows(
        "SELECT d.id,d.number,d.owner_id,d.warehouse_id,d.status,d.body,d.created FROM documents d WHERE "
        + " AND ".join(filters)
        + " ORDER BY d.created,d.id",
        tuple(params),
    )
    result = []
    for doc in documents:
        body, error = parsed(doc["body"])
        issues = [error] if error else []
        if not isinstance(body, dict):
            body = {}
            issues.append("invalid_document_shape")
        if body.get("return_v2"):
            issues.append("v2_marker_without_case")
        order_id = body.get("order_id")
        order = (
            reader.one(
                "SELECT id,kind,owner_id,warehouse_id,status FROM documents WHERE id=?", (order_id,)
            )
            if isinstance(order_id, str)
            else None
        )
        if not order:
            issues.append("source_order_missing")
        elif (
            order["kind"] != "order"
            or order["owner_id"] != doc["owner_id"]
            or order["warehouse_id"] != doc["warehouse_id"]
        ):
            issues.append("source_order_context_mismatch")
        events = reader.rows(
            "SELECT id,created,user_id FROM events WHERE object_id=? AND action='return.post'ORDER BY created,id",
            (doc["id"],),
        )
        movements = reader.rows(
            "SELECT m.id,m.event_id,m.product_id,m.quantity,m.to_id,m.created FROM movements m JOIN events e ON e.id=m.event_id WHERE e.object_id=? AND e.action='return.post'AND m.from_id=''AND m.to_id<>''ORDER BY m.created,m.id",
            (doc["id"],),
        )
        stock_rows = []
        if len(events) > 1:
            issues.append("multiple_posting_events")
        if doc["status"] == "completed" and not events:
            issues.append("completed_without_posting_event")
        if doc["status"] != "completed" and events:
            issues.append("posting_exists_for_noncompleted_document")
        for sid in sorted({m["to_id"] for m in movements}):
            stock = reader.one(
                "SELECT id,owner_id,warehouse_id,product_id,location_id,lot,expiry,serial,quality,state,lpn,quantity FROM stock WHERE id=?",
                (sid,),
            )
            inputs = reader.rows(
                "SELECT m.id,m.quantity,m.event_id,e.object_id,e.action FROM movements m JOIN events e ON e.id=m.event_id WHERE m.to_id=? AND m.from_id=''",
                (sid,),
            )
            outgoing = reader.rows(
                "SELECT m.id,m.event_id,m.quantity,e.action FROM movements m JOIN events e ON e.id=m.event_id WHERE m.from_id=? ORDER BY m.created,m.id",
                (sid,),
            )
            mixed = any(x["object_id"] != doc["id"] or x["action"] != "return.post" for x in inputs)
            attributable = None
            if stock and not mixed:
                try:
                    amount = Decimal(stock["quantity"])
                    if amount.is_finite() and amount >= 0:
                        attributable = str(amount)
                    else:
                        issues.append("invalid_current_stock_quantity")
                except (InvalidOperation, ValueError):
                    issues.append("invalid_current_stock_quantity")
            stock_rows.append(
                {
                    "posting_stock_id": sid,
                    "current_row": stock,
                    "additional_or_unproven_inputs": mixed,
                    "outgoing_movements": outgoing,
                    "attributable_quantity_at_original_row_only": attributable,
                    "is_total_return_balance": False,
                    "attribution": "lineage_reconciliation_required"
                    if mixed
                    else "direct_posting_row_only"
                    if stock
                    else "posting_stock_row_missing",
                }
            )
        declared = body.get("lines", [])
        if not isinstance(declared, list):
            declared = []
            issues.append("invalid_declaration_lines")
        declared = [
            {"product_id": x.get("product_id"), "declared_quantity": x.get("quantity")}
            for x in declared
            if isinstance(x, dict)
        ]
        result.append(
            {
                "return_id": doc["id"],
                "number": doc["number"],
                "owner_id": doc["owner_id"],
                "warehouse_id": doc["warehouse_id"],
                "status": doc["status"],
                "created": doc["created"],
                "source_order_id": order_id if isinstance(order_id, str) else None,
                "declaration": declared,
                "document_body_sha256": hashlib.sha256(doc["body"].encode()).hexdigest(),
                "posting_events": events,
                "posting_movements": movements,
                "stock_rows": stock_rows,
                "issues": sorted(set(issues)),
                "expected_return_capacity_held": doc["status"] not in ("completed", "canceled"),
                "physical_presence": "not_proven_by_legacy_declaration"
                if not events
                else "historical_ledger_posting_without_v2_act",
                "automatic_reconciliation_allowed": False,
            }
        )
    summary = {
        "legacy_documents": len(result),
        "by_status": dict(Counter(x["status"] for x in result)),
        "unposted_declarations_holding_return_limit": sum(
            x["expected_return_capacity_held"] for x in result
        ),
        "historical_posted_without_v2_act": sum(bool(x["posting_events"]) for x in result),
        "nonexclusive_posting_stock_rows": sum(
            y["additional_or_unproven_inputs"] for x in result for y in x["stock_rows"]
        ),
        "moved_or_consumed_posting_rows": sum(
            bool(y["outgoing_movements"]) for x in result for y in x["stock_rows"]
        ),
        "documents_with_anomalies": sum(bool(x["issues"]) for x in result),
    }
    return {
        "format": "warehouseos.readonly_legacy_return_audit.v1",
        "backend": reader.kind,
        "scope": {"owner_id": owner, "warehouse_id": warehouse},
        "summary": summary,
        "documents": result,
        "stock_changed": False,
        "documents_changed": False,
        "money_changed": False,
        "limitations": [
            "Текущая строка остатка не равна остатку конкретного возврата.",
            "Исходящие движения не интерпретируются как исчезновение товара: он мог быть перемещён.",
            "Дополнительные поступления в строку могут включать перемещения и смешение. Их происхождение не распределяется автоматически.",
            "Статус старой декларации сам по себе не подтверждает физическое наличие посылки.",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description="Аудит старых возвратов без изменения данных")
    parser.add_argument(
        "--database", help="Путь SQLite; PostgreSQL подключается через WAREHOUSE_DATABASE_URL"
    )
    parser.add_argument("--owner")
    parser.add_argument("--warehouse")
    parser.add_argument("--report", help="Необязательный ПРИВАТНЫЙ JSON вне исходников и outputs")
    args = parser.parse_args()
    with open_reader(args.database, os.environ.get("WAREHOUSE_DATABASE_URL")) as reader:
        report = audit(reader, args.owner, args.warehouse)
    if args.report:
        target = Path(args.report).resolve()
        application = Path(__file__).resolve().parents[1]
        outputs = application.parent
        if target.is_relative_to(application) or target.is_relative_to(outputs):
            raise ValueError(
                "Подробный отчёт содержит складские данные. Сохраните его вне outputs и исходников."
            )
        if target.exists():
            raise ValueError("Файл отчёта уже существует; выберите новое имя")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "backend": report["backend"],
                "summary": report["summary"],
                "stock_changed": False,
                "documents_changed": False,
                "money_changed": False,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Connection strings, credentials and database diagnostics never go to stdout.
        print(
            "Аудит не выполнен. Проверьте доступ только для чтения, схему БД и путь приватного отчёта.",
            file=sys.stderr,
        )
        sys.exit(1)
