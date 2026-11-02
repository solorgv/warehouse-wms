"""Bounded planning actions with independent per-document outcomes and exact replay."""

from app.shared.errors import need, AppError


def reserve(s, c, u, d):
    items = d.get("items")
    need(isinstance(items, list) and 1 <= len(items) <= 50, "Выберите от 1 до 50 заказов")
    need(
        all(isinstance(x, dict) and isinstance(x.get("id"), str) for x in items),
        "Неверный состав пакета",
    )
    need(len({x["id"] for x in items}) == len(items), "Один заказ указан несколько раз")
    results = []
    for item in items:
        c.execute("SAVEPOINT bulk_item")
        try:
            doc = s.get(c, "documents", item["id"], u)
            need(
                int(item.get("version", -1)) == doc["version"],
                "Заказ изменился. Обновите список",
                409,
                "VERSION_CONFLICT",
            )
            result = s.reserve(c, u, doc["id"])
            results.append({"id": doc["id"], "number": doc["number"], "ok": True, **result})
        except AppError as error:
            c.execute("ROLLBACK TO bulk_item")
            results.append({"id": item["id"], "ok": False, "error": str(error), "code": error.code})
        finally:
            c.execute("RELEASE bulk_item")
    return {
        "items": results,
        "released": sum(x.get("status") == "picking" for x in results),
        "waiting": sum(x.get("status") == "waiting" for x in results),
        "failed": sum(not x["ok"] for x in results),
    }
