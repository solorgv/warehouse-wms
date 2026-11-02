"""Future inbound capacity held by active planned moves, in current product dimensions."""

import json
from app.infrastructure.persistence.sqlite import records, dec, one


def incoming(c, location, exclude_order=None):
    result = []
    for task in records(
        c,
        "SELECT t.document_id,t.body FROM tasks t JOIN documents d ON d.id=t.document_id WHERE d.kind='transfer' AND d.status='planned' AND t.status NOT IN('completed','canceled')",
    ):
        if task["document_id"] == exclude_order:
            continue
        for line in json.loads(task["body"]).get("lines", []):
            if line.get("destination_id") == location and not line.get("done"):
                result.append(line)
    return result


def held(c, location, exclude_order=None):
    weight, volume = dec(0), dec(0)
    for line in incoming(c, location, exclude_order):
        p = one(
            c,
            "SELECT weight_g,length_mm,width_mm,height_mm FROM products WHERE id=?",
            (line["product_id"],),
        )
        amount = dec(line["quantity"])
        weight += amount * dec(p["weight_g"]) / 1000
        volume += amount * p["length_mm"] * p["width_mm"] * p["height_mm"] / dec(10**9)
    return weight, volume
