"""Addressed cart picking. A cart stays a physical order buffer until empty.

Separate pocket locations prevent SKU merging between orders. Generic picking
cannot bypass the cart protocol; stock is never moved by a product scan alone.
"""

import json, secrets, hashlib, re
from datetime import date, timedelta
from app.infrastructure.persistence.sqlite import (
    one,
    records,
    uid,
    now,
    dumps,
    dec,
    qty,
)
from app.shared.errors import need
from app.shared.validation import positive

DELEGATE = object()
PICK_PHASES = ("preparing", "picking", "shortage", "ready_handoff")


class PocketPermit:
    def __init__(self, member_id):
        self.member_id = member_id


def rawscan(s, c, u, doc, kind, barcode="", quantity="0", member=None, item=None, details=None):
    ident = uid("cscan_")
    c.execute(
        "INSERT INTO pick_cluster_scans(id,cluster_id,member_id,item_id,kind,barcode,quantity,details,created_by,created)VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            ident,
            doc["id"],
            member,
            item,
            kind,
            barcode,
            qty(quantity),
            dumps(details or {}),
            u["id"],
            now(),
        ),
    )
    return ident


def load(s, c, u, ident, version=None):
    need(isinstance(ident, str), "Укажите кластер")
    doc = s.get(c, "documents", ident, u)
    need(doc["kind"] == "cluster", "Это не кластерный отбор", 404)
    if version is not None:
        from app.modules.returns.receiving import checked_version

        need(
            doc["version"] == checked_version(version),
            "Кластер изменился. Обновите экран.",
            409,
            "VERSION_CONFLICT",
        )
    run = one(c, "SELECT * FROM pick_clusters WHERE document_id=?", (ident,))
    need(run, "Кластер не найден", 404)
    doc["body"] = json.loads(doc["body"])
    return doc, run


def members(c, ident):
    return records(
        c,
        "SELECT m.*,sl.barcode AS slot_barcode,sl.location_id,sl.position AS slot_position,d.number AS order_number,d.status AS order_status FROM pick_cluster_members m JOIN pick_slots sl ON sl.id=m.slot_id JOIN documents d ON d.id=m.order_id WHERE m.cluster_id=? ORDER BY m.position",
        (ident,),
    )


def member(c, ident, cluster_id):
    row = one(
        c,
        "SELECT m.*,sl.barcode AS slot_barcode,sl.location_id FROM pick_cluster_members m JOIN pick_slots sl ON sl.id=m.slot_id WHERE m.id=? AND m.cluster_id=?",
        (ident, cluster_id),
    )
    need(row, "Заказ не входит в эту тележку", 404)
    return row


def custody(s, c, u, doc, run, d, phases=PICK_PHASES):
    need(
        run["active"] and doc["status"] in phases,
        "Операция недоступна на текущем этапе",
        409,
    )
    need(
        run["assignee"] == u["id"] and run["lease"] == d.get("lease"),
        "Тележка у другого сотрудника или сессия устарела",
        403,
        "CLUSTER_CUSTODY",
    )
    need(
        s.permitted(u, "task.pick") and s.permitted(u, "task.execute"),
        "Отбор не разрешён текущими правами",
        403,
    )


def active_order(c, order_id):
    return one(
        c,
        "SELECT m.*,sl.location_id,r.cart_id,r.assignee,r.lease,r.station_id,d.owner_id,d.warehouse_id,d.status AS cluster_status FROM pick_cluster_members m JOIN pick_slots sl ON sl.id=m.slot_id JOIN pick_clusters r ON r.document_id=m.cluster_id JOIN documents d ON d.id=m.cluster_id WHERE m.order_id=? AND m.active=1",
        (order_id,),
    )


def product_profile(s, c, u, doc, stock):
    p = s.product(c, u, stock["product_id"])
    snapshot = next(
        (
            x.get("product_snapshot")
            for x in doc["body"].get("lines", [])
            if x["product_id"] == p["id"]
        ),
        None,
    )
    if snapshot:
        from app.modules.returns.receiving import composition

        compatible = (
            p["type"] == snapshot["type"]
            and p["unit"] == snapshot["unit"]
            and p["tracking"] == snapshot["tracking"]
        )
        if p["type"] == "kit":
            compatible = compatible and composition(p["bom"]) == composition(
                snapshot.get("bom", [])
            )
        need(
            compatible,
            "Тип, состав или профиль товара изменились после заказа. Нужна сверка.",
            409,
            "CLUSTER_PROFILE_CHANGED",
        )
    cutoff = (date.today() + timedelta(days=p["min_days"])).isoformat()
    need(
        p["active"]
        and stock["quality"] == "useful"
        and stock["state"] == "stock"
        and (not stock["expiry"] or stock["expiry"] >= cutoff),
        "Товар архивный, негодный или не проходит остаточный срок",
        409,
        "CLUSTER_STOCK_INELIGIBLE",
    )
    p["_return_snapshot"] = snapshot
    return p


def factor(p, stock, barcode):
    if p["tracking"] == "marked":
        return dec(1) if barcode == stock["mark_raw"] and stock["mark_raw"] else dec(0)
    if p["tracking"] == "serial":
        return dec(1) if barcode == stock["serial"] else dec(0)
    from app.modules.returns.receiving import return_factor

    return return_factor(p, barcode)


def take_reservation(c, order, stock, amount):
    left = dec(amount)
    for row in records(
        c,
        "SELECT * FROM reservations WHERE order_id=? AND stock_id=? ORDER BY id",
        (order, stock),
    ):
        take = min(left, dec(row["quantity"]))
        remaining = dec(row["quantity"]) - take
        left -= take
        if remaining:
            c.execute(
                "UPDATE reservations SET quantity=? WHERE id=?",
                (qty(remaining), row["id"]),
            )
        else:
            c.execute("DELETE FROM reservations WHERE id=?", (row["id"],))
        if left == 0:
            break
    need(left == 0, "Резерв изменился: нужна сверка", 409, "CLUSTER_RESERVATION_CHANGED")


def add_reservation(c, order, stock, amount, state="cluster"):
    row = one(c, "SELECT * FROM reservations WHERE order_id=? AND stock_id=?", (order, stock))
    if row:
        c.execute(
            "UPDATE reservations SET quantity=?,stage=? WHERE id=?",
            (qty(dec(row["quantity"]) + dec(amount)), state, row["id"]),
        )
    else:
        c.execute(
            "INSERT INTO reservations VALUES(?,?,?,?,?)",
            (uid("rsv_"), order, stock, qty(amount), state),
        )


def add_items(s, c, u, m, lines):
    order = s.get(c, "documents", m["order_id"], u)
    order["body"] = json.loads(order["body"])
    position = one(
        c,
        "SELECT COALESCE(max(position),0)AS n FROM pick_cluster_items WHERE member_id=?",
        (m["id"],),
    )["n"]
    for line in lines:
        if line.get("done") or line.get("cluster_item_id"):
            continue
        stock = s.get(c, "stock", line["stock_id"], u)
        p = product_profile(s, c, u, order, stock)
        position += 1
        ident = uid("citem_")
        snapshot = p.get("_return_snapshot") or {
            k: p[k]
            for k in (
                "id",
                "sku",
                "name",
                "type",
                "unit",
                "tracking",
                "temperature",
                "weight_g",
            )
        }
        c.execute(
            "INSERT INTO pick_cluster_items(id,member_id,source_stock_id,product_id,original_quantity,target_quantity,source_snapshot,product_snapshot,replacement_id,position)VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                m["id"],
                stock["id"],
                p["id"],
                line["quantity"],
                line["quantity"],
                dumps(stock),
                dumps(snapshot),
                line.get("pick_shortage_replacement", ""),
                position,
            ),
        )
        line.update(cluster_item_id=ident, destination_id=m["location_id"])
    return lines


def pocket_write(c, loc, permit, product):
    row = one(c, "SELECT * FROM locations WHERE id=?", (loc,))
    if not row or row["kind"] != "cart_slot":
        return
    need(
        isinstance(permit, PocketPermit),
        "Карман заполняется только подтверждённым отбором тележки",
        409,
        "CART_LOCATION_PROTECTED",
    )
    m = one(
        c,
        "SELECT m.*,d.owner_id,d.warehouse_id FROM pick_cluster_members m JOIN pick_slots sl ON sl.id=m.slot_id JOIN documents d ON d.id=m.order_id WHERE m.id=? AND sl.location_id=? AND m.active=1",
        (permit.member_id, loc),
    )
    need(
        m and m["owner_id"] == product["owner_id"] and m["warehouse_id"] == row["warehouse_id"],
        "Карман другого заказа или клиента",
        403,
    )


def equipment_code(c, code):
    return bool(
        one(c, "SELECT id FROM pick_carts WHERE barcode=?", (code,))
        or one(c, "SELECT id FROM pick_slots WHERE barcode=?", (code,))
    )


def capacity(c, cart, p, amount):
    rows = records(
        c,
        "SELECT st.quantity,p.weight_g,p.length_mm,p.width_mm,p.height_mm FROM stock st JOIN pick_slots sl ON sl.location_id=st.location_id JOIN products p ON p.id=st.product_id WHERE sl.cart_id=?",
        (cart["id"],),
    )
    rows.append({**p, "quantity": qty(amount)})
    weight = volume = dec(0)
    for row in rows:
        if dec(row["quantity"]) <= 0:
            continue
        if dec(cart["max_weight"]) > 0:
            need(
                dec(row["weight_g"]) > 0,
                "Для ограничения массы задайте массу всех товаров",
                409,
                "CART_DIMENSIONS_REQUIRED",
            )
        if dec(cart["max_volume"]) > 0:
            need(
                all(row[k] > 0 for k in ("length_mm", "width_mm", "height_mm")),
                "Для ограничения объёма задайте габариты всех товаров",
                409,
                "CART_DIMENSIONS_REQUIRED",
            )
        weight += dec(row["quantity"]) * dec(row["weight_g"]) / 1000
        volume += (
            dec(row["quantity"])
            * row["length_mm"]
            * row["width_mm"]
            * row["height_mm"]
            / dec(10**9)
        )
    need(
        dec(cart["max_weight"]) <= 0 or weight <= dec(cart["max_weight"]),
        "Превышена грузоподъёмность тележки",
        409,
        "CART_CAPACITY_EXCEEDED",
    )
    need(
        dec(cart["max_volume"]) <= 0 or volume <= dec(cart["max_volume"]),
        "Превышен объём тележки",
        409,
        "CART_CAPACITY_EXCEEDED",
    )


def register(s, c, u, d):
    wh = d.get("warehouse_id")
    s.scope(u, None, wh)
    need(one(c, "SELECT id FROM warehouses WHERE id=?", (wh,)), "Выберите склад")
    code = d.get("barcode")
    slots = d.get("slots")
    temperature = d.get("temperature", "ambient")
    need(
        isinstance(code, str)
        and 3 <= len(code) <= 120
        and isinstance(slots, list)
        and 1 <= len(slots) <= 100
        and temperature in ("ambient", "cold", "frozen"),
        "Нужен код тележки и от 1 до 100 карманов",
    )
    allcodes = [code] + [x.get("barcode") if isinstance(x, dict) else x for x in slots]
    need(
        all(
            isinstance(x, str) and 3 <= len(x) <= 120 and re.fullmatch(r"[A-Za-z0-9._:/+\-]+", x)
            for x in allcodes
        )
        and len(set(allcodes)) == len(allcodes),
        "Коды тележки и карманов должны быть разными",
    )
    for value in allcodes:
        need(
            not equipment_code(c, value)
            and not one(c, "SELECT id FROM locations WHERE code=?", (value,)),
            "Код уже занят оборудованием или адресом",
            409,
        )
        for p in records(
            c,
            "SELECT sku,barcodes FROM products WHERE sku=? OR barcodes LIKE ?",
            (value, "%" + value + "%"),
        ):
            need(
                value != p["sku"] and value not in [x["code"] for x in json.loads(p["barcodes"])],
                "Код оборудования совпадает с кодом товара",
                409,
                "CART_BARCODE_CONFLICT",
            )
    maximum = {key: qty(dec(d.get(key, "0"))) for key in ("max_weight", "max_volume")}
    need(
        all(dec(x) >= 0 for x in maximum.values()),
        "Вместимость не может быть отрицательной",
    )
    ident = uid("cart_")
    c.execute(
        "INSERT INTO pick_carts VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            ident,
            wh,
            code,
            str(d.get("name") or code)[:200],
            temperature,
            maximum["max_weight"],
            maximum["max_volume"],
            1,
            u["id"],
            now(),
        ),
    )
    for position, value in enumerate(slots, 1):
        value = value if isinstance(value, dict) else {"barcode": value}
        loc = uid("loc_")
        weight = qty(dec(value.get("max_weight", "0")))
        volume = qty(dec(value.get("max_volume", "0")))
        need(
            dec(weight) >= 0 and dec(volume) >= 0,
            "Вместимость кармана не может быть отрицательной",
        )
        c.execute(
            "INSERT INTO locations(id,warehouse_id,code,zone,kind,temperature,max_weight,max_volume)VALUES(?,?,?,?,?,?,?,?)",
            (
                loc,
                wh,
                value["barcode"],
                "Тележка " + code,
                "cart_slot",
                temperature,
                weight,
                volume,
            ),
        )
        c.execute(
            "INSERT INTO pick_slots VALUES(?,?,?,?,?)",
            (uid("slot_"), ident, position, value["barcode"], loc),
        )
    s.event(
        c,
        u,
        "cluster.cart.register",
        ident,
        "",
        wh,
        {
            "barcode": code,
            "slots": allcodes[1:],
            "physical_labels_must_be_verified": True,
        },
    )
    return {"id": ident}


def create(s, c, u, d):
    cart = one(c, "SELECT * FROM pick_carts WHERE id=? AND active=1", (d.get("cart_id"),))
    need(cart, "Тележка не найдена", 404)
    s.scope(u, None, cart["warehouse_id"])
    need(
        not one(
            c,
            "SELECT document_id FROM pick_clusters WHERE cart_id=? AND active=1",
            (cart["id"],),
        ),
        "Тележка занята",
        409,
        "CART_BUSY",
    )
    slots = records(c, "SELECT * FROM pick_slots WHERE cart_id=? ORDER BY position", (cart["id"],))
    ids = d.get("order_ids")
    mode = d.get("mode", "by_location")
    zone = str(d.get("zone", "")).strip()
    need(
        isinstance(ids, list)
        and 1 <= len(ids) <= len(slots)
        and all(isinstance(x, str) for x in ids)
        and len(set(ids)) == len(ids),
        "Заказов должно быть не больше карманов",
    )
    need(mode in ("by_location", "by_order"), "Выберите режим маршрута")
    orders = [s.get(c, "documents", x, u) for x in ids]
    owner = orders[0]["owner_id"]
    s.scope(u, owner, cart["warehouse_id"])
    need(
        all(
            x["kind"] == "order"
            and x["owner_id"] == owner
            and x["warehouse_id"] == cart["warehouse_id"]
            for x in orders
        ),
        "В одном кластере — один клиент и один склад",
        409,
        "CLUSTER_CONTEXT",
    )
    for slot in slots:
        need(
            not any(
                dec(x["quantity"]) > 0
                for x in records(
                    c,
                    "SELECT quantity FROM stock WHERE location_id=?",
                    (slot["location_id"],),
                )
            ),
            "В кармане есть учтённый товар",
            409,
            "CART_NOT_EMPTY",
        )
    doc = s.newdoc(
        c,
        u,
        "cluster",
        {
            "owner_id": owner,
            "warehouse_id": cart["warehouse_id"],
            "cart_id": cart["id"],
            "mode": mode,
            "zone": zone,
            "verified_slots": [],
            "source_location_id": None,
            "source_code": "",
            "reason": str(d.get("reason", "Кластерный отбор"))[:1000],
        },
        "queued",
    )
    c.execute(
        "INSERT INTO pick_clusters(document_id,cart_id)VALUES(?,?)",
        (doc["id"], cart["id"]),
    )
    for position, order in enumerate(orders):
        need(
            not active_order(c, order["id"]),
            "Заказ уже закреплён за другой тележкой",
            409,
            "CLUSTER_ORDER_ALREADY_BOUND",
        )
        ob = json.loads(order["body"])
        need(
            ob.get("model") not in ("cons", "forward"),
            "Готовые входящие посылки обрабатываются отдельным процессом",
            409,
        )
        if order["status"] in ("new", "waiting"):
            result = s.reserve(c, u, order["id"])
            need(
                result["status"] == "picking",
                "Не хватает товара хотя бы для одного заказа: кластер не выпущен",
                409,
                "CLUSTER_INSUFFICIENT_STOCK",
            )
            task = s.get(c, "tasks", result["task_id"], u)
        else:
            need(order["status"] == "picking", "Заказ уже находится на другом этапе", 409)
            tasks = records(
                c,
                "SELECT * FROM tasks WHERE document_id=? AND kind='pick'AND status='queued'",
                (order["id"],),
            )
            need(len(tasks) == 1, "Нужен единственный неначатый отбор", 409)
            task = tasks[0]
        tb = json.loads(task["body"])
        need(
            not task["assignee"]
            and not any(
                x.get("done") or dec(x.get("confirmed", 0)) > 0 or x.get("source_verified")
                for x in tb["lines"]
            ),
            "Отбор уже начат",
            409,
            "CLUSTER_TASK_STARTED",
        )
        ident = uid("cm_")
        slot = slots[position]
        c.execute(
            "INSERT INTO pick_cluster_members(id,cluster_id,order_id,task_id,slot_id,position)VALUES(?,?,?,?,?,?)",
            (ident, doc["id"], order["id"], task["id"], slot["id"], position + 1),
        )
        m = member(c, ident, doc["id"])
        tb["lines"] = add_items(s, c, u, m, tb["lines"])
        tb["cluster_id"] = doc["id"]
        for item in records(c, "SELECT * FROM pick_cluster_items WHERE member_id=?", (ident,)):
            source = json.loads(item["source_snapshot"])
            p = s.product(c, u, item["product_id"])
            loc = s.get(c, "locations", source["location_id"], u)
            need(
                not zone or loc["zone"] == zone,
                "Источник находится вне выбранной зоны",
                409,
                "CLUSTER_ZONE_MISMATCH",
            )
            need(
                p["temperature"] == cart["temperature"],
                "Не совпадает температурный профиль тележки",
                409,
                "CLUSTER_TEMPERATURE",
            )
            need(
                json.loads(p["attributes"]).get("cluster_allowed") is not False,
                "Профиль товара запрещает кластерный отбор",
                409,
            )
        c.execute(
            "UPDATE tasks SET body=?,version=version+1 WHERE id=?",
            (dumps(tb), task["id"]),
        )
        order = s.get(c, "documents", order["id"], u)
        ob = json.loads(order["body"])
        ob["cluster"] = {
            "id": doc["id"],
            "slot_barcode": slot["barcode"],
            "cart_barcode": cart["barcode"],
            "stage": "reserved",
        }
        s.save_doc(c, order, ob)
    s.event(
        c,
        u,
        "cluster.create",
        doc["id"],
        owner,
        cart["warehouse_id"],
        {"cart_id": cart["id"], "orders": ids, "mode": mode},
    )
    return {"id": doc["id"]}


def busy_locations(c, owner, warehouse):
    result = {}
    for row in records(
        c,
        "SELECT d.id,d.number,d.body,r.station_id FROM pick_clusters r JOIN documents d ON d.id=r.document_id WHERE r.active=1 AND d.owner_id=? AND d.warehouse_id=?",
        (owner, warehouse),
    ):
        for m in members(c, row["id"]):
            if m["active"]:
                result[m["location_id"]] = row["number"]
        if row["station_id"]:
            result[row["station_id"]] = row["number"]
        for item in records(
            c,
            "SELECT i.source_snapshot FROM pick_cluster_items i JOIN pick_cluster_members m ON m.id=i.member_id WHERE m.cluster_id=? AND CAST(i.pending AS NUMERIC)>0",
            (row["id"],),
        ):
            result[json.loads(item["source_snapshot"])["location_id"]] = row["number"]
    return result


def intercept(s, c, u, a, d):
    if d.get("_cluster_delegate") is DELEGATE:
        return None
    if a.startswith("cluster."):
        if a == "cluster.cart.register":
            return register(s, c, u, d)
        if a == "cluster.create":
            return create(s, c, u, d)
        if a.startswith(
            (
                "cluster.receive.",
                "cluster.offer",
                "cluster.slot.",
                "cluster.close",
                "cluster.processor.",
            )
        ):
            from app.modules.picking.cluster_receive import command
        else:
            from app.modules.picking.cluster_pick import command
        return command(s, c, u, a, d)
    if a in ("task.claim", "task.assign", "task.scan", "task.shortage"):
        t = one(c, "SELECT document_id FROM tasks WHERE id=?", (d.get("id"),))
        if t and active_order(c, t["document_id"]):
            s.get(c, "tasks", d["id"], u)
            need(
                False,
                "Заказ закреплён за тележкой: используйте кластерное рабочее место",
                409,
                "CLUSTER_PROTOCOL_REQUIRED",
            )
    docid = (
        d.get("id") if a.startswith("order.") else d.get("document_id") if a == "tsd.open" else None
    )
    if a.startswith("tsd.") and a != "tsd.open":
        session = one(c, "SELECT document_id,kind FROM scan_sessions WHERE id=?", (d.get("id"),))
        if session and session["kind"] == "packing":
            docid = session["document_id"]
    m = active_order(c, docid) if docid else None
    if m:
        doc = s.get(c, "documents", docid, u)
        if a == "order.cancel" and doc["status"] not in (
            "shipped",
            "return_requested",
            "returned",
        ):
            from app.modules.picking.cluster_pick import cancel_order

            return cancel_order(s, c, u, m, d)
        if a in ("order.lines.replace", "order.change.request", "order.supplement"):
            need(
                False,
                "Изменение заказа на тележке требует отдельной отмены и физического возврата",
                409,
                "CLUSTER_ORDER_IN_WORK",
            )
        if a in ("order.pack", "order.repack") or (a.startswith("tsd.") and a != "tsd.cancel"):
            need(
                m["stage"] == "accepted" and m["processor_id"] == u["id"],
                "Сначала подтвердите получение своего кармана на упаковку или оформите передачу",
                403,
                "CLUSTER_RECEIPT_REQUIRED",
            )
            need(
                a != "tsd.handover",
                "Передайте обработку через кластерное рабочее место",
                409,
                "CLUSTER_PROTOCOL_REQUIRED",
            )
            if a in ("order.pack", "order.repack", "tsd.pack.scan", "tsd.commit"):
                for stock in records(
                    c,
                    "SELECT st.* FROM reservations r JOIN stock st ON st.id=r.stock_id WHERE r.order_id=?",
                    (docid,),
                ):
                    p = product_profile(s, c, u, {**doc, "body": json.loads(doc["body"])}, stock)
                    codes = (
                        d.get("scans", [])
                        if a == "order.pack"
                        else [d.get("barcode", "")]
                        if a == "tsd.pack.scan"
                        else []
                    )
                    if p["tracking"] == "marked":
                        need(
                            all(
                                (x.get("barcode") if isinstance(x, dict) else x) != stock["serial"]
                                or stock["serial"] == stock["mark_raw"]
                                for x in codes
                            ),
                            "Нужен полный код маркировки",
                            409,
                            "CLUSTER_FULL_MARK_REQUIRED",
                        )
    if a == "location.save" and d.get("id"):
        need(
            not one(c, "SELECT id FROM pick_slots WHERE location_id=?", (d["id"],)),
            "Адрес кармана изменяется только через управление оборудованием",
            409,
            "CART_LOCATION_PROTECTED",
        )
    if d.get("location_id") and not a.startswith("cluster."):
        loc = one(c, "SELECT kind FROM locations WHERE id=?", (d["location_id"],))
        need(
            not loc or loc["kind"] != "cart_slot",
            "Карман тележки заполняется только кластерным отбором",
            409,
            "CART_LOCATION_PROTECTED",
        )
    return None


def before_ship(s, c, u, doc):
    m = active_order(c, doc["id"])
    if not m:
        return
    need(
        m["stage"] == "accepted",
        "Нет подтверждённой передачи заказа к упаковке",
        409,
        "CLUSTER_RECEIPT_REQUIRED",
    )
    for stock in records(
        c,
        "SELECT st.* FROM reservations r JOIN stock st ON st.id=r.stock_id WHERE r.order_id=?",
        (doc["id"],),
    ):
        product_profile(s, c, u, {**doc, "body": json.loads(doc["body"])}, stock)


def browse(s, u, ident=None):
    with s.db.connect() as c:
        u = s.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (u["id"],)))
        need(s.permitted(u, "cluster.read"), "Нет доступа к кластерам", 403)
        if ident:
            doc, run = load(s, c, u, ident)
            cart = one(c, "SELECT * FROM pick_carts WHERE id=?", (run["cart_id"],))
            ms = members(c, ident)
            participants = []
            for user_row in records(c, "SELECT * FROM users WHERE active=1"):
                person = s.parse_user(user_row)
                if s.visible(person, doc) and (
                    s.permitted(person, "cluster.execute") or s.permitted(person, "cluster.receive")
                ):
                    participants.append(
                        {
                            "id": person["id"],
                            "name": person["name"],
                            "role": person["role"],
                            "can_pick": all(
                                s.permitted(person, p)
                                for p in (
                                    "cluster.execute",
                                    "task.pick",
                                    "task.execute",
                                )
                            ),
                            "can_receive": all(
                                s.permitted(person, p)
                                for p in ("cluster.receive", "pack.write", "tsd.use")
                            ),
                        }
                    )
            assignee = one(c, "SELECT name FROM users WHERE id=?", (run["assignee"],))
            from app.modules.picking.cluster_pick import cursor

            for m in ms:
                m["items"] = [
                    {
                        **x,
                        "source_snapshot": json.loads(x["source_snapshot"]),
                        "product_snapshot": json.loads(x["product_snapshot"]),
                    }
                    for x in records(
                        c,
                        "SELECT * FROM pick_cluster_items WHERE member_id=? ORDER BY position",
                        (m["id"],),
                    )
                ]
                m["reserved"] = records(
                    c,
                    "SELECT st.*,r.quantity AS reserved_qty FROM reservations r JOIN stock st ON st.id=r.stock_id WHERE r.order_id=?",
                    (m["order_id"],),
                )
            return {
                "document": doc,
                "run": run,
                "cart": cart,
                "participants": participants,
                "assignee_name": assignee["name"] if assignee else "",
                "slots": records(
                    c,
                    "SELECT * FROM pick_slots WHERE cart_id=? ORDER BY position",
                    (cart["id"],),
                ),
                "members": ms,
                "cursor": cursor(s, c, u, doc, run),
                "scans": records(
                    c,
                    "SELECT * FROM pick_cluster_scans WHERE cluster_id=? ORDER BY created,id",
                    (ident,),
                ),
                "acts": records(
                    c,
                    "SELECT * FROM pick_cluster_acts WHERE cluster_id=? ORDER BY created,id",
                    (ident,),
                ),
            }
        jobs = []
        for row in records(
            c,
            "SELECT d.*,r.cart_id,r.assignee,r.station_id FROM documents d JOIN pick_clusters r ON r.document_id=d.id ORDER BY d.created DESC LIMIT 500",
        ):
            if s.visible(u, row):
                row["body"] = json.loads(row["body"])
                jobs.append(row)
        carts = [
            x
            for x in records(c, "SELECT * FROM pick_carts ORDER BY name")
            if not u["warehouses"] or x["warehouse_id"] in u["warehouses"]
        ]
        for cart in carts:
            cart["slots"] = records(
                c,
                "SELECT * FROM pick_slots WHERE cart_id=? ORDER BY position",
                (cart["id"],),
            )
            cart["busy"] = bool(
                one(
                    c,
                    "SELECT document_id FROM pick_clusters WHERE cart_id=? AND active=1",
                    (cart["id"],),
                )
            )
        return {"items": jobs, "carts": carts}


def decorate_locations(s, c, u, locations):
    by_id = {x["id"]: x for x in locations}
    for row in records(
        c,
        "SELECT sl.location_id,d.owner_id,d.warehouse_id,st.id AS parent_id,st.code AS parent_code,st.zone FROM pick_slots sl JOIN pick_clusters r ON r.cart_id=sl.cart_id JOIN documents d ON d.id=r.document_id JOIN locations st ON st.id=r.station_id WHERE r.active=1",
    ):
        if s.visible(u, row) and row["location_id"] in by_id:
            by_id[row["location_id"]].update(
                zone=row["zone"],
                parent_location_id=row["parent_id"],
                parent_code=row["parent_code"],
                mobile_cart=True,
            )
