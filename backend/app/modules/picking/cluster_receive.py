import json, secrets, hashlib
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
from app.modules.picking.cluster import (
    load,
    members,
    member,
    custody,
    rawscan,
    product_profile,
    factor,
    DELEGATE,
)


def allocations(c, m):
    rows = records(
        c,
        "SELECT st.*,r.quantity AS reserved_qty FROM reservations r JOIN stock st ON st.id=r.stock_id WHERE r.order_id=? ORDER BY st.product_id,st.lot,st.expiry,st.serial,st.id",
        (m["order_id"],),
    )
    need(
        rows and all(x["location_id"] == m["location_id"] for x in rows),
        "Не весь резерв находится в назначенном кармане",
        409,
        "CLUSTER_RESERVATION_CHANGED",
    )
    return rows


def scans(c, m):
    return records(
        c,
        "SELECT * FROM pick_cluster_scans WHERE member_id=? AND kind='receive_item'AND voided=0 ORDER BY created,id",
        (m["id"],),
    )


def received(c, m):
    result = {}
    for scan in scans(c, m):
        sid = json.loads(scan["details"])["stock_id"]
        result[sid] = result.get(sid, dec(0)) + dec(scan["quantity"])
    return result


def receiver(s, c, u, doc, m, d):
    need(
        m["stage"] == "receiving"
        and m["offered_to"] == u["id"]
        and m["receipt_lease"] == d.get("receipt_lease"),
        "Получение у другого сотрудника или сессия устарела",
        403,
        "CLUSTER_RECEIVE_CUSTODY",
    )
    need(
        s.permitted(u, "pack.write") and s.permitted(u, "tsd.use"),
        "Нет права получения на упаковку",
        403,
    )


def act(s, c, u, doc, m, kind, snapshot):
    value = dumps(snapshot)
    ident = uid("cact_")
    c.execute(
        "INSERT INTO pick_cluster_acts VALUES(?,?,?,?,?,?,?,?)",
        (
            ident,
            doc["id"],
            m["id"] if m else None,
            kind,
            value,
            hashlib.sha256(value.encode()).hexdigest(),
            u["id"],
            now(),
        ),
    )
    return ident


def command(s, c, u, a, d):
    doc, run = load(s, c, u, d.get("id"), d.get("version", -1))
    body = doc["body"]
    cart = one(c, "SELECT * FROM pick_carts WHERE id=?", (run["cart_id"],))
    reason = str(d.get("reason", "")).strip()
    if a == "cluster.offer":
        custody(s, c, u, doc, run, d, ("ready_handoff",))
        need(
            d.get("cart_barcode") == cart["barcode"] and d.get("physical_confirmed") is True,
            "Сканируйте тележку и подтвердите её физическую доставку",
        )
        loc = s.get(c, "locations", d.get("station_id"), u)
        need(
            loc["warehouse_id"] == doc["warehouse_id"]
            and loc["kind"] == "packing"
            and not loc["blocked"]
            and loc["temperature"] == cart["temperature"],
            "Нужен совместимый адрес упаковки этого склада",
        )
        need(
            d.get("station_barcode") == loc["code"],
            "Сканируйте физический адрес упаковки",
            409,
            "WRONG_DESTINATION",
        )
        from app.modules.inventory.inventory import unlocked

        unlocked(c, doc["owner_id"], loc["id"])
        need(
            not one(
                c,
                "SELECT sc.inventory_id FROM inventory_scopes sc JOIN documents iv ON iv.id=sc.inventory_id WHERE sc.location_id=? AND iv.owner_id=? AND iv.status NOT IN('completed','canceled')",
                (loc["id"], doc["owner_id"]),
            ),
            "На адресе идёт пересчёт: сначала завершите его",
            409,
            "INVENTORY_LOCKED",
        )
        target = s.parse_user(
            one(c, "SELECT * FROM users WHERE id=? AND active=1", (d.get("user_id"),))
        )
        need(
            target
            and s.permitted(target, "cluster.receive")
            and s.permitted(target, "pack.write")
            and s.permitted(target, "tsd.use"),
            "Получатель должен иметь права упаковки и ТСД",
            403,
        )
        s.scope(target, doc["owner_id"], doc["warehouse_id"])
        for m in members(c, doc["id"]):
            if m["stage"] in ("canceled", "released"):
                continue
            need(m["stage"] == "cart_ready", "Не все карманы завершены", 409)
            allocations(c, m)
            c.execute(
                "UPDATE pick_cluster_members SET stage='offered',offered_to=?,receipt_version=receipt_version+1 WHERE id=?",
                (target["id"], m["id"]),
            )
        c.execute(
            "UPDATE pick_clusters SET station_id=? WHERE document_id=?",
            (loc["id"], doc["id"]),
        )
        body["station_code"] = loc["code"]
        rawscan(
            s,
            c,
            u,
            doc,
            "offer",
            cart["barcode"],
            details={
                "station_id": loc["id"],
                "station_barcode": loc["code"],
                "recipient": target["id"],
                "physical_confirmed": True,
            },
        )
        s.save_doc(c, doc, body, "offered")
    elif a.startswith("cluster.receive."):
        need(
            doc["status"] in ("offered", "at_station"),
            "Тележка не передана к упаковке",
            409,
        )
        m = member(c, d.get("member_id"), doc["id"])
        station = s.get(c, "locations", run["station_id"], u)
        if a == "cluster.receive.start":
            need(
                m["stage"] == "offered"
                and m["offered_to"] == u["id"]
                and s.permitted(u, "pack.write")
                and s.permitted(u, "tsd.use"),
                "Вы не назначенный получатель кармана",
                403,
                "CLUSTER_RECEIVE_CUSTODY",
            )
            need(
                d.get("slot_barcode") == m["slot_barcode"]
                and d.get("station_barcode") == station["code"],
                "Сканируйте назначенный карман и адрес упаковки",
                409,
                "WRONG_CLUSTER_SLOT",
            )
            allocations(c, m)
            c.execute(
                "UPDATE pick_cluster_members SET stage='receiving',receipt_lease=?,receipt_version=receipt_version+1 WHERE id=?",
                (secrets.token_hex(20), m["id"]),
            )
            rawscan(
                s,
                c,
                u,
                doc,
                "receive_start",
                m["slot_barcode"],
                member=m["id"],
                details={"station_barcode": station["code"]},
            )
        else:
            receiver(s, c, u, doc, m, d)
            rows = allocations(c, m)
            done = received(c, m)
            order = s.get(c, "documents", m["order_id"], u)
            order["body"] = json.loads(order["body"])
            if a == "cluster.receive.scan":
                code = d.get("barcode")
                need(isinstance(code, str) and 1 <= len(code) <= 8192, "Сканируйте товар")
                code = code.rstrip("\r\n")
                mult = dec(d.get("quantity", "1"))
                need(mult > 0, "Количество должно быть положительным")
                matches = []
                for stock in rows:
                    p = product_profile(s, c, u, order, stock)
                    f = factor(p, stock, code)
                    if f <= 0 or done.get(stock["id"], dec(0)) >= dec(stock["reserved_qty"]):
                        continue
                    if d.get("stock_id") and d["stock_id"] != stock["id"]:
                        continue
                    if p["tracking"] == "lot" and (
                        d.get("lot") != stock["lot"] or d.get("expiry", "") != stock["expiry"]
                    ):
                        continue
                    matches.append((stock, p, f))
                need(
                    len(matches) == 1,
                    "Код, партия или экземпляр не соответствует остающемуся составу этого кармана",
                    409,
                    "CLUSTER_RECEIVE_WRONG_ITEM",
                )
                stock, p, f = matches[0]
                need(
                    p["unit"] != "шт" or mult == 1,
                    "Каждая штука/упаковочная единица сканируется отдельно",
                )
                amount = f * mult
                need(
                    done.get(stock["id"], dec(0)) + amount <= dec(stock["reserved_qty"]),
                    "Скан превышает ожидаемое количество",
                    409,
                    "CLUSTER_RECEIVE_EXCESS",
                )
                rawscan(
                    s,
                    c,
                    u,
                    doc,
                    "receive_item",
                    code,
                    amount,
                    m["id"],
                    details={
                        "stock_id": stock["id"],
                        "source_slot": m["slot_barcode"],
                        "station_id": station["id"],
                    },
                )
            elif a == "cluster.receive.void":
                need(3 <= len(reason) <= 1000, "Укажите основание исправления")
                scan = one(
                    c,
                    "SELECT * FROM pick_cluster_scans WHERE id=? AND member_id=? AND kind='receive_item'AND voided=0",
                    (d.get("scan_id"), m["id"]),
                )
                need(scan, "Скан уже отменён", 409)
                c.execute(
                    "UPDATE pick_cluster_scans SET voided=1,voided_by=?,void_reason=?,voided_at=? WHERE id=?",
                    (u["id"], reason, now(), scan["id"]),
                )
            elif a == "cluster.receive.complete":
                need(
                    d.get("physical_complete") is True
                    and d.get("slot_barcode") == m["slot_barcode"]
                    and d.get("station_barcode") == station["code"],
                    "Подтвердите фактический состав, карман и адрес упаковки",
                )
                need(
                    all(done.get(x["id"], dec(0)) == dec(x["reserved_qty"]) for x in rows),
                    "Не весь фактический состав проверен",
                    409,
                    "CLUSTER_RECEIVE_INCOMPLETE",
                )
                for stock in rows:
                    product_profile(s, c, u, order, stock)
                snapshot = {
                    "cluster_id": doc["id"],
                    "member_id": m["id"],
                    "order_id": order["id"],
                    "order_number": order["number"],
                    "cart_barcode": cart["barcode"],
                    "slot_barcode": m["slot_barcode"],
                    "slot_location_id": m["location_id"],
                    "station_id": station["id"],
                    "station_code": station["code"],
                    "received_by": u["id"],
                    "received_name": u["name"],
                    "received_at": now(),
                    "actual": rows,
                    "scans": records(
                        c,
                        "SELECT * FROM pick_cluster_scans WHERE member_id=? AND kind LIKE ? ORDER BY created,id",
                        (m["id"], "receive_%"),
                    ),
                    "physical_complete": True,
                    "stock_stays_on_cart_buffer": True,
                }
                act_id = act(s, c, u, doc, m, "receipt", snapshot)
                c.execute(
                    "UPDATE pick_cluster_members SET stage='accepted',processor_id=?,received_by=?,received_at=?,receipt_lease='',receipt_version=receipt_version+1 WHERE id=?",
                    (u["id"], u["id"], now(), m["id"]),
                )
                c.execute(
                    "UPDATE reservations SET stage='ready'WHERE order_id=?",
                    (order["id"],),
                )
                ob = order["body"]
                ob["cluster"].update(
                    stage="accepted",
                    station_id=station["id"],
                    station_code=station["code"],
                    processor_id=u["id"],
                    receipt_act_id=act_id,
                )
                s.save_doc(c, order, ob, "picked")
            else:
                need(False, "Неизвестная операция получения")
        if all(x["stage"] in ("accepted", "canceled", "released") for x in members(c, doc["id"])):
            s.save_doc(c, doc, body, "at_station")
        else:
            s.save_doc(c, doc, body)
    elif a == "cluster.processor.handover":
        m = member(c, d.get("member_id"), doc["id"])
        need(
            m["stage"] in ("offered", "receiving", "accepted"),
            "Получение уже закрыто",
            409,
        )
        need(
            s.permitted(u, "tsd.supervise"),
            "Передачу упаковки подтверждает начальник смены",
            403,
        )
        station = s.get(c, "locations", run["station_id"], u)
        need(
            d.get("slot_barcode") == m["slot_barcode"]
            and d.get("station_barcode") == station["code"]
            and d.get("physical_confirmed") is True
            and 3 <= len(reason) <= 1000,
            "Сканируйте карман и адрес, подтвердите передачу с основанием",
        )
        target = s.parse_user(
            one(c, "SELECT * FROM users WHERE id=? AND active=1", (d.get("user_id"),))
        )
        need(
            target
            and s.permitted(target, "cluster.receive")
            and s.permitted(target, "pack.write")
            and s.permitted(target, "tsd.use"),
            "Получатель не имеет действующих прав упаковки",
            403,
        )
        s.scope(target, doc["owner_id"], doc["warehouse_id"])
        if m["stage"] == "accepted":
            for session in records(
                c,
                "SELECT * FROM scan_sessions WHERE document_id=? AND kind='packing'AND status='open'",
                (m["order_id"],),
            ):
                from app.modules.devices.tsd import command as transfer

                transfer(
                    s,
                    c,
                    u,
                    "tsd.handover",
                    {
                        "id": session["id"],
                        "version": session["version"],
                        "user_id": target["id"],
                        "reason": reason,
                        "physical_confirmed": True,
                    },
                )
        rawscan(
            s,
            c,
            u,
            doc,
            "processor_handover",
            m["slot_barcode"],
            member=m["id"],
            details={
                "previous_assignee": m["processor_id"] or m["offered_to"],
                "next_assignee": target["id"],
                "next_name": target["name"],
                "station_id": station["id"],
                "station_barcode": station["code"],
                "reason": reason,
                "physical_confirmed": True,
            },
        )
        c.execute(
            "UPDATE pick_cluster_members SET offered_to=?,processor_id=?,receipt_lease=?,receipt_version=receipt_version+1 WHERE id=?",
            (
                target["id"],
                target["id"] if m["stage"] == "accepted" else None,
                secrets.token_hex(20) if m["stage"] == "receiving" else "",
                m["id"],
            ),
        )
        s.save_doc(c, doc, body)
    elif a == "cluster.slot.empty":
        need(run["active"], "Кластер уже закрыт", 409)
        slot = one(
            c,
            "SELECT * FROM pick_slots WHERE id=? AND cart_id=?",
            (d.get("slot_id"), cart["id"]),
        )
        need(slot, "Карман другой тележки")
        need(
            d.get("cart_barcode") == cart["barcode"]
            and d.get("slot_barcode") == slot["barcode"]
            and d.get("physical_empty") is True,
            "Сканируйте тележку и пустой карман",
        )
        need(
            not any(
                dec(x["quantity"]) > 0
                for x in records(
                    c,
                    "SELECT quantity FROM stock WHERE location_id=?",
                    (slot["location_id"],),
                )
            ),
            "В кармане ещё есть учтённый товар",
            409,
            "CART_NOT_EMPTY",
        )
        m = one(
            c,
            "SELECT * FROM pick_cluster_members WHERE cluster_id=? AND slot_id=?",
            (doc["id"], slot["id"]),
        )
        if m:
            order = s.get(c, "documents", m["order_id"], u)
            need(
                order["status"] in ("shipped", "return_requested", "returned", "canceled")
                and not one(c, "SELECT id FROM reservations WHERE order_id=?", (order["id"],)),
                "Заказ ещё не отгружен и не возвращён после отмены",
                409,
                "CLUSTER_ORDER_NOT_CLOSED",
            )
            c.execute(
                "UPDATE pick_cluster_members SET stage='released',active=0,receipt_version=receipt_version+1 WHERE id=?",
                (m["id"],),
            )
        closed = body.get("closed_slots", [])
        need(slot["id"] not in closed, "Пустота этого кармана уже подтверждена", 409)
        closed.append(slot["id"])
        body["closed_slots"] = closed
        rawscan(
            s,
            c,
            u,
            doc,
            "empty_after",
            slot["barcode"],
            member=m["id"] if m else None,
            details={"physical_empty": True},
        )
        s.save_doc(c, doc, body)
    elif a == "cluster.close":
        need(
            run["active"]
            and d.get("cart_barcode") == cart["barcode"]
            and d.get("physical_empty") is True,
            "Сканируйте фактически пустую тележку",
        )
        slots = records(c, "SELECT * FROM pick_slots WHERE cart_id=?", (cart["id"],))
        need(
            set(body.get("closed_slots", [])) == {x["id"] for x in slots},
            "Подтвердите пустоту каждого кармана после завершения заказов",
            409,
            "CLUSTER_SLOTS_NOT_CLEARED",
        )
        need(
            not any(m["active"] for m in members(c, doc["id"])),
            "Есть незакрытые назначения карманов",
            409,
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
                "В кармане ещё есть товар",
                409,
                "CART_NOT_EMPTY",
            )
        snapshot = {
            "cluster_id": doc["id"],
            "cart": cart,
            "orders": members(c, doc["id"]),
            "closed_slots": body["closed_slots"],
            "source_receipts": records(
                c,
                "SELECT id,member_id,sha256 FROM pick_cluster_acts WHERE cluster_id=? AND kind='receipt'",
                (doc["id"],),
            ),
            "confirmed_empty_by": u["id"],
            "confirmed_empty_name": u["name"],
            "closed_at": now(),
            "physical_empty": True,
        }
        act_id = act(s, c, u, doc, None, "close", snapshot)
        c.execute(
            "UPDATE pick_clusters SET active=0,lease=''WHERE document_id=?",
            (doc["id"],),
        )
        s.save_doc(c, doc, body, "completed")
        s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {"act_id": act_id, "all_slots_physically_empty": True},
        )
        return {"id": doc["id"], "act_id": act_id, "completed": True}
    else:
        need(False, "Неизвестная операция передачи тележки")
    s.event(
        c,
        u,
        a,
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {"reason": reason, "member_id": d.get("member_id")},
    )
    return {"id": doc["id"]}
