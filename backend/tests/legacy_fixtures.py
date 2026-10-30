"""Historical database fixtures, deliberately outside the runtime command API.

These reproduce old persisted rows to test upgrades. They are not a current
operator route, and do not use the newly fenced return.create/return.post API.
"""

import json


def declaration(test, order, lines, **extra):
    with test.db.connect() as c:
        doc = test.svc.newdoc(
            c,
            test.admin,
            "return",
            {
                "owner_id": "owner_main",
                "warehouse_id": "wh_main",
                "order_id": order,
                "lines": lines,
                **extra,
            },
            "arrived",
        )
        test.svc.event(
            c, test.admin, "return.create", doc["id"], doc["owner_id"], doc["warehouse_id"]
        )
    return doc["id"]


def posted(test, ident):
    with test.db.connect() as c:
        doc = test.svc.get(c, "documents", ident, test.admin)
        body = json.loads(doc["body"])
        eid = test.svc.event(
            c, test.admin, "return.post", ident, doc["owner_id"], doc["warehouse_id"]
        )
        for line in body["lines"]:
            product = test.svc.product(c, test.admin, line["product_id"])
            test.svc.stock_add(
                c,
                test.admin,
                product,
                doc["warehouse_id"],
                test.svc.default_location(c, doc["warehouse_id"], "returns"),
                line["quantity"],
                eid,
                "Исторический приход возврата",
                quality="useful",
                state="stock",
            )
        test.svc.save_doc(c, doc, body, "completed")
