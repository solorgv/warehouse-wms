"""Per-place online packing with immutable per-stock composition at commit."""

import json, hashlib, secrets, copy
from app.infrastructure.persistence.sqlite import (
    one,
    records,
    dumps,
    uid,
    now,
    dec,
    qty,
)
from app.shared.errors import need
from app.shared.validation import positive


def allocations(c, doc):
    return records(
        c,
        "SELECT s.*,r.quantity AS reserved_qty,r.id AS reservation_id FROM reservations r JOIN stock s ON s.id=r.stock_id WHERE r.order_id=? ORDER BY s.id",
        (doc["id"],),
    )


def fingerprint(s, c, u, doc):
    rows = allocations(c, doc)
    need(rows, "У заказа нет подобранного состава", 409, "PACK_COMPOSITION_CHANGED")
    value = {
        "owner": doc["owner_id"],
        "warehouse": doc["warehouse_id"],
        "lines": json.loads(doc["body"]).get("lines", []),
        "allocations": [
            {
                k: r[k]
                for k in (
                    "id",
                    "reservation_id",
                    "product_id",
                    "location_id",
                    "reserved_qty",
                    "lot",
                    "expiry",
                    "serial",
                    "mark_raw",
                    "quality",
                    "state",
                    "lpn",
                )
            }
            | {"product_version": s.product(c, u, r["product_id"])["version"]}
            for r in rows
        ],
    }
    return hashlib.sha256(dumps(value).encode()).hexdigest()


def initialize(s, c, u, doc, body):
    need(
        json.loads(doc["body"]).get("model") not in ("cons", "forward"),
        "Для входящих посылок используется отдельный контроль консолидации",
    )
    body.update(
        {
            "mode": "multi",
            "places": [],
            "active_place": None,
            "packing_fingerprint": fingerprint(s, c, u, doc),
        }
    )
    from app.modules.packing.policies import capture

    body["packing_rules"] = capture(c, doc)
    from app.modules.quality.inspections import bindings

    body.setdefault("quality_rules", bindings(c, doc, json.loads(doc["body"])))
    from app.modules.packing.instructions import capture as instruction_capture

    body.setdefault("instruction_rules", instruction_capture(c, doc))
    body.setdefault(
        "instruction_media_before",
        [
            x["id"]
            for x in records(
                c,
                "SELECT id FROM media WHERE entity_type='document'AND entity_id=?",
                (doc["id"],),
            )
        ],
    )


def live(body):
    return [p for p in body["places"] if p["status"] != "removed"]


def place(body, ident):
    row = next((p for p in live(body) if p["id"] == ident), None)
    need(row, "Место не найдено", 404)
    return row


def used(body):
    values = {}
    for p in live(body):
        for scan in p["scans"]:
            for a in scan["allocations"]:
                values[a["stock_id"]] = values.get(a["stock_id"], dec(0)) + dec(a["quantity"])
    return values


def scan(s, c, u, doc, body, data):
    code = str(data.get("barcode", "")).rstrip("\r\n")
    need(code, "Сканируйте товар")
    mult = positive(data.get("quantity", 1))
    rows = allocations(c, doc)
    matches = [(r, s.barcode_match(s.product(c, u, r["product_id"]), r, code)) for r in rows]
    matches = [(r, f) for r, f in matches if f > 0]
    need(matches, "Товар или экземпляр отсутствует в заказе", 409, "WRONG_BARCODE")
    need(
        len({r["product_id"] for r, _ in matches}) == 1,
        "Код неоднозначен: требуется разбор идентификаторов",
        409,
        "AMBIGUOUS_BARCODE",
    )
    product = s.product(c, u, matches[0][0]["product_id"])
    need(
        product["unit"] != "шт" or mult == 1,
        "Штучный товар сканируется по единице либо упаковочным кодом",
    )
    amount = matches[0][1] * mult
    remaining = amount
    consumed = used(body)
    result = []
    for row, factor in matches:
        available = dec(row["reserved_qty"]) - consumed.get(row["id"], dec(0))
        take = min(remaining, available)
        if take > 0:
            result.append(
                {
                    "stock_id": row["id"],
                    "product_id": row["product_id"],
                    "quantity": qty(take),
                }
            )
            remaining -= take
    need(remaining == 0, "Скан превышает оставшийся состав заказа", 409, "SCAN_EXCESS")
    return {
        "id": uid("ps_"),
        "barcode": code,
        "quantity": qty(mult),
        "unit_quantity": qty(amount),
        "product_id": product["id"],
        "allocations": result,
        "at": now(),
    }


def finish(s, c, u, doc, body, session):
    from app.modules.quality.inspections import verify_place

    need(
        fingerprint(s, c, u, doc) == body["packing_fingerprint"],
        "Состав или карточки изменились: отмените сессию и проверьте заказ заново",
        409,
        "PACK_COMPOSITION_CHANGED",
    )
    places = live(body)
    need(
        places and all(p["status"] == "closed" for p in places),
        "Закройте каждое фактически заполненное место",
        409,
        "PACK_PLACES_OPEN",
    )
    need(
        not one(
            c,
            "SELECT id FROM parcels WHERE order_id=? AND status NOT IN('invalid','shipped')",
            (doc["id"],),
        ),
        "У заказа уже сформированы места",
        409,
    )
    consumed = used(body)
    allocs = allocations(c, doc)
    need(
        set(consumed) == {r["id"] for r in allocs}
        and all(consumed[r["id"]] == dec(r["reserved_qty"]) for r in allocs),
        "Не весь состав распределён по местам",
        409,
        "PACK_INCOMPLETE",
    )
    lookup = {r["id"]: r for r in allocs}
    from app.modules.integration.exchange import actual_stock

    ids = []
    export = []
    for index, p in enumerate(places, 1):
        verify_place(c, doc, p)
        from app.modules.packing.instructions import verify_closed

        verify_closed(c, doc, p, body.get("instruction_rules", {}))
        from app.modules.packing.policies import verify_closed_place, read_consumption

        verify_closed_place(c, doc, p, body.get("packing_rules", {}))
        amounts = {}
        for entry in p["scans"]:
            for allocation in entry["allocations"]:
                amounts[allocation["stock_id"]] = amounts.get(allocation["stock_id"], dec(0)) + dec(
                    allocation["quantity"]
                )
        contents = [
            actual_stock(c, lookup[ident], qty(amount)) for ident, amount in sorted(amounts.items())
        ]
        need(contents, "Пустое место не может быть закрыто")
        ident = uid("box_")
        details = {
            "schema": "multi-place-v1",
            "position": index,
            "material": p["material"],
            "contents": contents,
            "scans": p["scans"],
            "source_session_id": session["id"],
            "draft_place_id": p["id"],
            "closed_at": p["closed_at"],
            "composition_version": p.get("revision", 1),
        }
        details["instruction_proofs"] = p.get("instruction_proofs", [])
        details["instruction_rules"] = body.get("instruction_rules", {})
        details["instruction_placements"] = p.get("instruction_placements", [])
        details["quality_control"] = p.get("quality_control", [])
        details["quality_rules"] = body.get("quality_rules", {})
        if p.get("material_consumption_id"):
            material = read_consumption(c, p["material_consumption_id"])
            details["material_consumption"] = {
                "id": material["id"],
                "sha256": material["sha256"],
                "snapshot": material["snapshot"],
            }
        c.execute(
            "INSERT INTO parcels VALUES(?,?,?,?,?,?,?,?)",
            (
                ident,
                doc["id"],
                p["barcode"],
                p["weight_g"],
                1,
                "printed",
                dumps(details),
                now(),
            ),
        )
        ids.append(ident)
        export.append(
            {
                "id": ident,
                "barcode": p["barcode"],
                "weight_g": p["weight_g"],
                "body": details,
            }
        )
    value = json.loads(doc["body"])
    value["packing_mode"] = "multi"
    value["packing_session_id"] = session["id"]
    value["packed_place_count"] = len(places)
    value["packed_weight_g"] = qty(sum((dec(p["weight_g"]) for p in places), dec(0)))
    status = (
        "waiting_fbo"
        if value.get("model") == "FBO" and value.get("fbo_needed", True)
        else "partially_shipped"
        if value.get("shipped_lines")
        else "packed"
    )
    s.save_doc(c, doc, value, status)
    eid = s.event(
        c,
        u,
        "order.pack",
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {"mode": "multi", "session_id": session["id"], "places": export},
    )
    if body.get("repacking"):
        from app.modules.shipping.carrier_handover import resolve_repacked

        resolve_repacked(s, c, u, doc, body, ids, eid)
    if not body.get("repacking"):
        s.charge(c, eid, doc["owner_id"], doc["warehouse_id"], "pack", len(places))
    s.emit(
        c,
        eid,
        doc["owner_id"],
        "orders_packed",
        {
            "order_id": doc["id"],
            "places": export,
            "source_session_id": session["id"],
            "status": status,
        },
    )
    return {
        "id": ids[0],
        "parcel_ids": ids,
        "barcode": places[0]["barcode"],
        "place_count": len(places),
        "status": status,
    }


def command(s, c, u, action, data, session, doc):
    body = session["body"]
    need(
        session["kind"] == "packing" and body.get("mode") == "multi",
        "Это не многоместная упаковка",
    )
    need(
        fingerprint(s, c, u, doc) == body["packing_fingerprint"],
        "Состав или карточки изменились: проверьте заказ заново",
        409,
        "PACK_COMPOSITION_CHANGED",
    )
    before = None
    if action == "tsd.pack.place.add":
        need(len(live(body)) < 1000, "В заказе не более 1000 мест")
        p = {
            "id": uid("place_"),
            "barcode": "WOS-" + secrets.token_hex(10).upper(),
            "status": "open",
            "scans": [],
            "weight_g": "",
            "material": str(data.get("material", "Короб")).strip()[:200],
            "created_at": now(),
            "revision": 1,
        }
        body["places"].append(p)
        body["active_place"] = None
    elif action == "tsd.pack.place.select":
        p = next((p for p in live(body) if p["barcode"] == data.get("barcode")), None)
        need(p, "Считан код другого места", 409, "WRONG_PLACE_BARCODE")
        need(
            p["status"] == "open",
            "Место закрыто: сначала оформите вскрытие",
            409,
            "PLACE_CLOSED",
        )
        body["active_place"] = p["id"]
    elif action == "tsd.pack.scan":
        p = place(body, body.get("active_place"))
        need(p["status"] == "open", "Место закрыто", 409, "PLACE_CLOSED")
        need(
            sum(len(p["scans"]) for p in live(body)) < 10000,
            "Не более 10 000 сканов в сессии",
        )
        p["scans"].append(scan(s, c, u, doc, body, data))
    elif action == "tsd.pack.place.close":
        p = place(body, data.get("place_id"))
        need(
            p["id"] == body.get("active_place") and p["status"] == "open",
            "Сначала сканируйте открытое место",
            409,
            "WRONG_PLACE_BARCODE",
        )
        need(p["scans"], "В пустом месте нет товара")
        weight = qty(positive(data.get("weight_g")))
        material = str(data.get("material", "")).strip()
        need(0 < len(material) <= 200, "Укажите упаковочный материал")
        from app.modules.packing.policies import consume, entries_for_place
        from app.modules.quality.inspections import close_place
        from app.modules.packing.instructions import guard_place

        instruction_proofs, additional = guard_place(c, doc, body.get("instruction_rules", {}), p)
        quality_proof = close_place(s, c, u, doc, p)
        accounting = consume(
            s,
            c,
            u,
            doc,
            entries_for_place(p),
            body.get("packing_rules", {}),
            weight,
            data,
            session["id"] + ":" + p["id"] + ":" + str(p["revision"]),
            p["id"],
            p["revision"],
            session["id"],
            additional=additional,
        )
        p["instruction_proofs"] = instruction_proofs
        p["quality_control"] = quality_proof
        if accounting:
            p["material_consumption_id"] = accounting["id"]
            material = accounting["snapshot"]["material_name"]
        p.update(
            {
                "status": "closed",
                "weight_g": weight,
                "material": material,
                "closed_at": now(),
            }
        )
        body["active_place"] = None
    elif action in (
        "tsd.pack.place.reopen",
        "tsd.pack.place.remove",
        "tsd.pack.place.scan_remove",
    ):
        reason = str(data.get("reason", "")).strip()
        need(3 <= len(reason) <= 1000, "Укажите основание")
        p = place(body, data.get("place_id"))
        before = copy.deepcopy(p)
        if action.endswith("reopen"):
            need(p["status"] == "closed", "Место ещё открыто")
            if p.get("material_consumption_id"):
                p.setdefault("previous_material_consumptions", []).append(
                    p.pop("material_consumption_id")
                )
            if p.get("quality_control"):
                p.setdefault("previous_quality_controls", []).append(p.pop("quality_control"))
            docbody = json.loads(doc["body"])
            docbody["packing_generation"] = docbody.get("packing_generation", 0) + 1
            s.save_doc(c, doc, docbody)
            doc["body"] = dumps(docbody)
            p.update(
                {
                    "status": "open",
                    "scans": [],
                    "weight_g": "",
                    "closed_at": "",
                    "revision": p["revision"] + 1,
                }
            )
            p.pop("previous_parcel_id", None)
            body["active_place"] = None
        elif action.endswith("scan_remove"):
            need(
                p["status"] == "open" and body.get("active_place") == p["id"],
                "Сначала сканируйте открытое место",
                409,
            )
            entry = next((e for e in p["scans"] if e["id"] == data.get("scan_id")), None)
            need(entry, "Скан не найден", 404)
            p["scans"].remove(entry)
        else:
            need(
                p["status"] == "open"
                and not p["scans"]
                and not any(
                    x["revision"] == p["revision"] for x in p.get("instruction_placements", [])
                ),
                "Удалить можно только пустое открытое место: сначала изымите вложения",
            )
            p["status"] = "removed"
            body["active_place"] = None
    elif action == "tsd.commit":
        result = finish(s, c, u, doc, body, session)
        body["result"] = result
        c.execute(
            "UPDATE scan_sessions SET status='committed',body=?,updated=?,version=version+1 WHERE id=?",
            (dumps(body), now(), session["id"]),
        )
        s.event(
            c,
            u,
            action,
            session["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {
                "kind": "packing",
                "mode": "multi",
                "document_id": doc["id"],
                "result": result,
            },
        )
        return {
            "id": session["id"],
            "status": "committed",
            "document_id": doc["id"],
            "result": result,
        }
    else:
        need(False, "Используйте команды состава выбранного места")
    c.execute(
        "UPDATE scan_sessions SET body=?,updated=?,version=version+1 WHERE id=?",
        (dumps(body), now(), session["id"]),
    )
    s.event(
        c,
        u,
        action,
        session["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {
            "document_id": doc["id"],
            "place_id": p["id"],
            "barcode": data.get("barcode"),
            "reason": data.get("reason"),
            "before": before,
            "after": p,
        },
    )
    return {
        "id": session["id"],
        "version": session["version"] + 1,
        "place_id": p["id"],
        "place_barcode": p["barcode"],
    }


def repack(s, c, u, data):
    doc = s.get(c, "documents", data.get("id"), u)
    need(
        doc["kind"] == "order" and doc["status"] in ("packed", "waiting_fbo", "partially_shipped"),
        "Вскрытие доступно до отгрузки",
        409,
    )
    need(
        int(data.get("version", -1)) == doc["version"],
        "Заказ изменился",
        409,
        "VERSION_CONFLICT",
    )
    reason = str(data.get("reason", "")).strip()
    need(3 <= len(reason) <= 1000, "Укажите основание вскрытия")
    rows = records(
        c,
        "SELECT * FROM parcels WHERE order_id=? AND status NOT IN('invalid','shipped') ORDER BY created,id",
        (doc["id"],),
    )
    target = next((r for r in rows if r["id"] == data.get("parcel_id")), None)
    need(
        target and data.get("barcode") == target["barcode"],
        "Сканируйте ярлык вскрываемого места",
        409,
        "WRONG_PLACE_BARCODE",
    )
    need(
        all(json.loads(r["body"]).get("schema") == "multi-place-v1" for r in rows),
        "У старой агрегированной упаковки нет точного состава по местам",
    )
    body = {
        "lines": [],
        "scans": [],
        "device": "repacking",
        "repacking": True,
        "base_document_version": doc["version"] + 1,
    }
    initialize(s, c, u, doc, body)
    for r in sorted(rows, key=lambda r: json.loads(r["body"])["position"]):
        value = json.loads(r["body"])
        body["instruction_rules"] = value.get("instruction_rules", body["instruction_rules"])
        opened = r["id"] == target["id"] or r["status"] == "counted_open"
        body["places"].append(
            {
                "id": uid("place_"),
                "barcode": "WOS-" + secrets.token_hex(10).upper(),
                "status": "open" if opened else "closed",
                "scans": [] if opened else value["scans"],
                "weight_g": "" if opened else r["weight_g"],
                "material": value["material"],
                "created_at": now(),
                "closed_at": "" if opened else value["closed_at"],
                "revision": value.get("composition_version", 1) + 1,
                "previous_parcel_id": r["id"],
                "inherited_closed": not opened,
                **(
                    {"material_consumption_id": value["material_consumption"]["id"]}
                    if not opened and value.get("material_consumption")
                    else {}
                ),
                "instruction_proofs": None if opened else value.get("instruction_proofs", []),
                "instruction_placements": [] if opened else value.get("instruction_placements", []),
                "quality_control": [] if opened else value.get("quality_control", []),
            }
        )
    ident = uid("scan_")
    c.execute(
        "INSERT INTO scan_sessions(id,kind,document_id,user_id,owner_id,warehouse_id,body,created,updated)VALUES(?,?,?,?,?,?,?,?,?)",
        (
            ident,
            "packing",
            doc["id"],
            u["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            dumps(body),
            now(),
            now(),
        ),
    )
    c.execute(
        "UPDATE scan_sessions SET status='canceled',updated=?,version=version+1 WHERE document_id=? AND kind='packing' AND status='open' AND id<>?",
        (now(), doc["id"], ident),
    )
    c.execute(
        "UPDATE parcels SET status='invalid'WHERE order_id=? AND status<>'shipped'",
        (doc["id"],),
    )
    value = json.loads(doc["body"])
    value.pop("fbo_codes", None)
    value.pop("packing_session_id", None)
    value["packing_generation"] = value.get("packing_generation", 0) + 1
    s.save_doc(c, doc, value, "picked")
    s.event(
        c,
        u,
        "order.repack",
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {
            "target_parcel_id": target["id"],
            "old_parcels": [r["id"] for r in rows],
            "new_session_id": ident,
            "reason": reason,
            "labels_invalidated": True,
        },
    )
    return {"id": doc["id"], "session_id": ident, "status": "picked"}
