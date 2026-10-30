import os
from app.infrastructure.persistence.sqlite import Database


def main():
    dsn = os.environ.get("WAREHOUSE_DATABASE_URL", "")
    if not dsn.startswith(("postgresql://", "postgres://")):
        raise SystemExit("Задайте WAREHOUSE_DATABASE_URL для серверной БД")
    os.environ["WAREHOUSE_AUTO_MIGRATE"] = "1"
    db = Database(dsn)
    db.close()
    print("WarehouseOS schema migration complete")


if __name__ == "__main__":
    main()
