"""Frozen packing SOPs, operator-confirmed print jobs and physical enclosures.

Printing is prepared locally and confirmed by a scan; no printer connection is
claimed. Advertising stock is issued once. Repositioning issued goods needs a
new physical scan and never increases warehouse stock.
"""

import json, hashlib, secrets, re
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
from app.modules.catalog.operating_profiles import (
    read_version,
    select,
    snapshot_ref,
    media_evidence,
)


def capture(c, doc):
    body = json.loads(doc["body"]) if isinstance(doc["body"], str) else doc["body"]
    bound = body.get("_ops", {}).get("instructions", {})
    result = {}
    for line in body.get("lines", []):
        pid = line["product_id"]
        if pid in bound:
            result[pid] = bound[pid]
            continue
        row = one(c, "SELECT attributes FROM products WHERE id=?", (pid,))
        category = str(json.loads(row["attributes"]).get("category", "")) if row else ""
        version = select(
            c,
            "instructions",
            doc["owner_id"],
            doc["warehouse_id"],
            category,
            str(body.get("channel", "")),
            stage="packing",
        )
        if version:
            result[pid] = snapshot_ref(version)
    return result


def context(s, c, u, d, write=False):
    doc = s.get(c, "documents", d.get("document_id"), u)
    need(doc["kind"] == "order", "Нужен заказ")
    session = None
    body = {}
    place = None
    if d.get("session_id"):
        from app.modules.devices.tsd import load

        session = load(s, c, u, d["session_id"], write=write, supervisor=not write)
        need(
            session["document_id"] == doc["id"] and session["kind"] == "packing",
            "Это другая сессия",
        )
        body = session["body"]
        if write:
            need(
                session["status"] == "open"
                and session["version"] == int(d.get("session_version", -1)),
                "Сессия изменена. Обновите рабочее место.",
                409,
                "VERSION_CONFLICT",
            )
        if d.get("place_id"):
            place = next(
                (
                    x
                    for x in body.get("places", [])
                    if x["id"] == d["place_id"] and x["status"] != "removed"
                ),
                None,
            )
            need(place, "Место не найдено", 404)
            if write:
                need(
                    place["status"] == "open" and body.get("active_place") == place["id"],
                    "Сначала сканируйте открытое место",
                    409,
                    "WRONG_PLACE_BARCODE",
                )
    elif write:
        need(
            doc["version"] == int(d.get("document_version", -1)),
            "Заказ изменён",
            409,
            "VERSION_CONFLICT",
        )
        need(
            not one(
                c,
                "SELECT id FROM scan_sessions WHERE document_id=? AND kind='packing'AND status='open'",
                (doc["id"],),
            ),
            "Выполните операцию из активной сессии упаковки",
            409,
            "PACKING_IN_USE",
        )
    if write:
        need(
            doc["status"] in ("picked", "consolidated"),
            "Заказ не находится на упаковке",
            409,
        )
    rules = body["instruction_rules"] if "instruction_rules" in body else capture(c, doc)
    return doc, session, body, place, rules


def requirements(c, doc, rules, place=None):
    all_pids = {x["product_id"] for x in json.loads(doc["body"]).get("lines", [])}
    pids = {x["product_id"] for x in place["scans"]} if place else all_pids
    result = []
    seen = set()
    for pid, reference in rules.items():
        version = read_version(c, reference["version_id"])
        for step in version["snapshot"]["body"]["steps"]:
            if step["scope"] == "product" and pid not in pids:
                continue
            if step["scope"] == "place" and (not place or pid not in pids):
                continue
            scope = (
                "order"
                if step["scope"] == "order"
                else "product:" + pid
                if step["scope"] == "product"
                else "place:" + place["id"] + ":" + str(place["revision"])
            )
            key = (version["id"], step["code"], scope)
            if key in seen:
                continue
            seen.add(key)
            result.append(
                {
                    "profile": snapshot_ref(version),
                    "profile_name": version["snapshot"]["name"],
                    "step": step,
                    "scope_key": scope,
                    "product_id": pid if step["scope"] == "product" else None,
                }
            )
    return result


def read_run(c, ident):
    row = one(c, "SELECT * FROM instruction_runs WHERE id=?", (ident,))
    need(row, "Выполнение не найдено", 404)
    need(
        hashlib.sha256(row["snapshot"].encode()).hexdigest() == row["sha256"],
        "Сведения о выполнении изменены",
        409,
    )
    return {**row, "snapshot": json.loads(row["snapshot"])}


def placement(c, ident):
    row = one(c, "SELECT * FROM instruction_placements WHERE id=?", (ident,))
    need(row, "Подтверждение вложения не найдено", 404)
    need(
        hashlib.sha256(row["snapshot"].encode()).hexdigest() == row["sha256"],
        "Подтверждение вложения изменено",
        409,
    )
    return {**row, "snapshot": json.loads(row["snapshot"])}


def matching_run(c, doc, requirement):
    row = one(
        c,
        "SELECT id FROM instruction_runs WHERE document_id=? AND profile_version_id=? AND code=? AND scope_key=?",
        (
            doc["id"],
            requirement["profile"]["version_id"],
            requirement["step"]["code"],
            requirement["scope_key"],
        ),
    )
    return read_run(c, row["id"]) if row else None


def add_placement(s, c, u, doc, session, body, place, run, requirement, d):
    need(
        session and place and place["scans"],
        "Рекламное вложение нужно привязать к точному месту в многоместной сессии",
        409,
        "INSTRUCTION_EXACT_PLACE_REQUIRED",
    )
    snapshot = run["snapshot"]
    issued = snapshot["issued"]
    need(
        str(d.get("barcode", "")).rstrip("\r\n") == issued["barcode"]
        and d.get("physical_confirmed") is True,
        "Повторно сканируйте вложение и подтвердите фактическую укладку",
        409,
        "INSTRUCTION_PHYSICAL_REQUIRED",
    )
    if requirement["step"]["scope"] == "product":
        need(
            any(x["product_id"] == requirement["product_id"] for x in place["scans"]),
            "В коробке нет требуемой товарной позиции",
            409,
        )
    for other in body.get("places", []):
        if other["status"] == "removed":
            continue
        for pointer in other.get("instruction_placements", []):
            if pointer["run_id"] == run["id"]:
                need(
                    other["id"] == place["id"]
                    and pointer["revision"] != other["revision"]
                    and not other.get("inherited_closed"),
                    "Это вложение уже находится в другой действующей коробке",
                    409,
                    "INSTRUCTION_ENCLOSURE_IN_USE",
                )
    why = str(d.get("reason", "")).strip()
    need(3 <= len(why) <= 2000, "Укажите основание укладки")
    event = s.event(
        c,
        u,
        "instruction.place",
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {
            "run_id": run["id"],
            "place_id": place["id"],
            "reason": why,
            "stock_changed": False,
        },
    )
    data = {
        "document_id": doc["id"],
        "run_id": run["id"],
        "session_id": session["id"],
        "place_id": place["id"],
        "revision": place["revision"],
        "scope_key": requirement["scope_key"],
        "profile_version_id": requirement["profile"]["version_id"],
        "code": requirement["step"]["code"],
        "issued": issued,
        "physical_confirmed": True,
        "reason": why,
    }
    serialized = dumps(data)
    ident = uid("inplace_")
    digest = hashlib.sha256(serialized.encode()).hexdigest()
    c.execute(
        "INSERT INTO instruction_placements VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            ident,
            run["id"],
            doc["id"],
            session["id"],
            place["id"],
            place["revision"],
            serialized,
            digest,
            event,
            now(),
        ),
    )
    place.setdefault("instruction_placements", []).append(
        {"id": ident, "run_id": run["id"], "revision": place["revision"]}
    )
    return ident


def command(s, c, u, a, d):
    doc, session, body, place, rules = context(s, c, u, d, write=True)
    candidates = requirements(c, doc, rules, place)
    requirement = next(
        (
            x
            for x in candidates
            if x["profile"]["version_id"] == d.get("profile_version_id")
            and x["step"]["code"] == d.get("code")
            and x["scope_key"] == d.get("scope_key")
        ),
        None,
    )
    need(
        requirement,
        "Шаг отсутствует в зафиксированной версии инструкций",
        409,
        "INSTRUCTION_NOT_ASSIGNED",
    )
    step = requirement["step"]
    version = requirement["profile"]["version_id"]
    scope = requirement["scope_key"]
    old = matching_run(c, doc, requirement)
    if a == "instruction.print.prepare":
        need(step["kind"] == "print", "Это не печатная операция")
        need(not old, "Печать уже подтверждена", 409)
        product = s.product(c, u, requirement["product_id"]) if requirement["product_id"] else None
        dbody = json.loads(doc["body"])
        recipient = dbody.get("recipient", dbody.get("customer", {}))
        recipient = recipient.get("name", "") if isinstance(recipient, dict) else str(recipient)
        variables = {
            "order_number": doc["number"],
            "recipient": recipient,
            "sku": product["sku"] if product else "",
            "product_name": product["name"] if product else "",
        }
        template = step["template"]
        need(
            all(key in variables for key in re.findall(r"\{([^{}]+)\}", template)),
            "В шаблоне есть неизвестные переменные",
        )
        text = re.sub(r"\{([^{}]+)\}", lambda m: variables[m.group(1)], template)
        ident = uid("print_")
        barcode = "WOP-" + secrets.token_hex(10).upper()
        snapshot = {
            "document_id": doc["id"],
            "order_number": doc["number"],
            "profile": requirement["profile"],
            "step": step,
            "scope_key": scope,
            "text": text,
            "barcode": barcode,
            "print_driver_connected": False,
        }
        serialized = dumps(snapshot)
        digest = hashlib.sha256(serialized.encode()).hexdigest()
        c.execute(
            "INSERT INTO instruction_print_jobs(id,document_id,profile_version_id,code,scope_key,barcode,snapshot,sha256,created_by,created)VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                doc["id"],
                version,
                step["code"],
                scope,
                barcode,
                serialized,
                digest,
                u["id"],
                now(),
            ),
        )
        s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {"job_id": ident, "sha256": digest, "physical_print_confirmed": False},
        )
        if session:
            c.execute(
                "UPDATE scan_sessions SET version=version+1,updated=? WHERE id=?",
                (now(), session["id"]),
            )
        return {
            "id": ident,
            "barcode": barcode,
            "url": "/api/instructions/print/" + ident,
        }
    if a == "instruction.unplace":
        need(
            step["kind"] == "advertising" and session and place,
            "Изъятие выполняется из открытой коробки",
            409,
        )
        run = read_run(c, d.get("run_id"))
        need(
            run["document_id"] == doc["id"]
            and run["profile_version_id"] == version
            and run["code"] == step["code"],
            "Чужое вложение",
            403,
        )
        pointer = next(
            (
                x
                for x in place.get("instruction_placements", [])
                if x["run_id"] == run["id"] and x["revision"] == place["revision"]
            ),
            None,
        )
        need(pointer, "В этой коробке нет действующего вложения", 409)
        why = str(d.get("reason", "")).strip()
        need(
            d.get("physical_confirmed") is True
            and str(d.get("barcode", "")).rstrip("\r\n") == run["snapshot"]["issued"]["barcode"]
            and len(why) >= 3,
            "Сканируйте изъятое вложение и подтвердите физическое исправление",
            409,
        )
        event = s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {
                "run_id": run["id"],
                "place_id": place["id"],
                "reason": why,
                "stock_changed": False,
            },
        )
        snapshot = {
            "movement": "removed_from_open_place",
            "previous_placement_id": pointer["id"],
            "run_id": run["id"],
            "document_id": doc["id"],
            "scope_key": scope,
            "profile_version_id": version,
            "code": step["code"],
            "place_id": place["id"],
            "revision": place["revision"],
            "reason": why,
            "physical_confirmed": True,
        }
        serialized = dumps(snapshot)
        ident = uid("inplace_")
        c.execute(
            "INSERT INTO instruction_placements VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                run["id"],
                doc["id"],
                session["id"],
                place["id"],
                place["revision"],
                serialized,
                hashlib.sha256(serialized.encode()).hexdigest(),
                event,
                now(),
            ),
        )
        place.setdefault("previous_instruction_placements", []).append(
            {**pointer, "removal_id": ident}
        )
        place["instruction_placements"].remove(pointer)
    elif a == "instruction.place":
        need(
            step["kind"] == "advertising",
            "Перенос доступен для фактически выданного вложения",
        )
        run = read_run(c, d.get("run_id"))
        need(
            run["document_id"] == doc["id"]
            and run["profile_version_id"] == version
            and run["code"] == step["code"],
            "Вложение выпущено для другого задания",
            403,
        )
        need(
            run["snapshot"]["issued"]["quantity"] == step["quantity"],
            "Количество вложения не совпадает с инструкцией",
            409,
        )
        ident = add_placement(s, c, u, doc, session, body, place, run, requirement, d)
    else:
        need(a == "instruction.complete", "Неизвестная операция инструкции")
        need(
            not old,
            "Эта операция уже подтверждена",
            409,
            "INSTRUCTION_ALREADY_COMPLETED",
        )
        why = str(d.get("reason", "")).strip()
        need(
            3 <= len(why) <= 2000 and d.get("physical_confirmed") is True,
            "Подтвердите выполнение и укажите основание",
        )
        evidence = media_evidence(s, c, u, "document", doc["id"], d.get("photo_ids", []))
        need(
            not step["photo_required"] or evidence,
            "Добавьте фото результата операции",
            409,
            "INSTRUCTION_PHOTO_REQUIRED",
        )
        job = None
        issued = None
        if step["photo_required"]:
            need(
                session
                and all(
                    x["id"] not in body.get("instruction_media_before", [])
                    and x["created"] >= session["created"]
                    for x in evidence
                ),
                "Нужно новое фото результата после начала упаковочной сессии",
                409,
                "INSTRUCTION_PHOTO_REQUIRED",
            )
        if step["kind"] == "print":
            job = one(c, "SELECT * FROM instruction_print_jobs WHERE id=?", (d.get("job_id"),))
            need(
                job
                and job["document_id"] == doc["id"]
                and job["profile_version_id"] == version
                and job["code"] == step["code"]
                and job["scope_key"] == scope
                and not job["confirmed_run_id"],
                "Печатная форма не относится к этому шагу или уже использована",
                409,
            )
            need(
                hashlib.sha256(job["snapshot"].encode()).hexdigest() == job["sha256"],
                "Печатная форма изменена",
                409,
            )
            need(
                str(d.get("barcode", "")).rstrip("\r\n") == job["barcode"],
                "Сканируйте код с физически напечатанного документа",
                409,
                "INSTRUCTION_PRINT_SCAN",
            )
        if step["kind"] == "advertising":
            need(
                session and place,
                "Вложение требует точного места",
                409,
                "INSTRUCTION_EXACT_PLACE_REQUIRED",
            )
            stock = s.get(c, "stock", d.get("stock_id"), u)
            product = s.product(c, u, step["product_id"])
            loc = s.get(c, "locations", stock["location_id"], u)
            need(
                product["owner_id"] == doc["owner_id"]
                and stock["warehouse_id"] == doc["warehouse_id"]
                and stock["product_id"] == product["id"]
                and stock["quality"] == "useful"
                and stock["state"] == "stock"
                and not loc["blocked"]
                and loc["kind"] != "virtual",
                "Вложение недоступно в этом заказе",
                409,
            )
            need(
                product["tracking"] in ("bulk", "lot") and product["unit"] == "шт",
                "Для рекламного вложения нужен количественный или партийный штучный SKU",
            )
            need(
                s.barcode_match(product, stock, str(d.get("barcode", "")).rstrip("\r\n")) == 1
                and d.get("location_barcode") == loc["code"],
                "Сканируйте базовую единицу вложения и адрес",
                409,
                "INSTRUCTION_AD_SCAN",
            )
            from app.modules.packing.policies import material_eligible

            material_eligible(product, stock)
            need(
                dec(step["quantity"]) == dec(step["quantity"]).to_integral(),
                "Штучное вложение учитывается целыми единицами",
            )
            issued = {
                "stock_id": stock["id"],
                "product_id": product["id"],
                "sku": product["sku"],
                "name": product["name"],
                "quantity": step["quantity"],
                "barcode": str(d["barcode"]).rstrip("\r\n"),
                "lot": stock["lot"],
                "expiry": stock["expiry"],
                "weight_g": product["weight_g"],
                "length_mm": product["length_mm"],
                "width_mm": product["width_mm"],
                "height_mm": product["height_mm"],
                "unit": product["unit"],
                "product_version": product["version"],
            }
        event = s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {
                "profile": requirement["profile"],
                "code": step["code"],
                "scope_key": scope,
                "reason": why,
                "print_job_id": job["id"] if job else None,
            },
        )
        ident = uid("irun_")
        snapshot = {
            "profile": requirement["profile"],
            "step": step,
            "scope_key": scope,
            "product_id": requirement["product_id"],
            "physical_confirmed": True,
            "evidence": evidence,
            "reason": why,
            "issued": issued,
            "print_job": {"id": job["id"], "sha256": job["sha256"]} if job else None,
            "performed_by": u["id"],
            "performed_at": now(),
            "automatically_reversed_on_cancel": False,
        }
        if issued:
            s.stock_remove(
                c,
                u,
                issued["stock_id"],
                issued["quantity"],
                event,
                "Выдача рекламного вложения заказа",
            )
        serialized = dumps(snapshot)
        digest = hashlib.sha256(serialized.encode()).hexdigest()
        c.execute(
            "INSERT INTO instruction_runs VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                doc["id"],
                version,
                step["code"],
                scope,
                serialized,
                digest,
                event,
                u["id"],
                now(),
            ),
        )
        if job:
            c.execute(
                "UPDATE instruction_print_jobs SET confirmed_run_id=? WHERE id=?",
                (ident, job["id"]),
            )
        if issued:
            add_placement(s, c, u, doc, session, body, place, read_run(c, ident), requirement, d)
    if session:
        c.execute(
            "UPDATE scan_sessions SET body=?,version=version+1,updated=? WHERE id=?",
            (dumps(body), now(), session["id"]),
        )
    return {
        "id": ident,
        "document_id": doc["id"],
        "stock_issued": bool(step["kind"] == "advertising" and a == "instruction.complete"),
    }


def guard_place(c, doc, rules, place):
    proof = []
    additional = []
    used = set()
    for requirement in requirements(c, doc, rules, place):
        step = requirement["step"]
        run = matching_run(c, doc, requirement)
        if step["kind"] == "advertising":
            found = []
            for pointer in place.get("instruction_placements", []):
                if pointer["revision"] != place["revision"]:
                    continue
                row = placement(c, pointer["id"])
                facts = row["snapshot"]
                if (
                    facts["profile_version_id"] == requirement["profile"]["version_id"]
                    and facts["code"] == step["code"]
                    and facts["scope_key"] == requirement["scope_key"]
                ):
                    found.append(row)
            need(len(found) <= 1, "Вложение повторено в коробке", 409)
            if found:
                record = found[0]
                run = read_run(c, record["run_id"])
                need(
                    run["document_id"] == doc["id"] and run["id"] not in used,
                    "Вложение относится к другому заказу или повторено",
                    409,
                )
                used.add(run["id"])
                additional.append(run["snapshot"]["issued"])
                proof.append(
                    {
                        "run_id": run["id"],
                        "sha256": run["sha256"],
                        "placement_id": record["id"],
                        "placement_sha256": record["sha256"],
                        "scope_key": requirement["scope_key"],
                    }
                )
            else:
                elsewhere = False
                if step["scope"] != "place":
                    session = one(
                        c,
                        "SELECT body FROM scan_sessions WHERE document_id=? AND kind='packing'AND status='open'",
                        (doc["id"],),
                    )
                    for other in json.loads(session["body"]).get("places", []) if session else []:
                        if other["status"] == "removed" or place and other["id"] == place["id"]:
                            continue
                        for pointer in other.get("instruction_placements", []):
                            if pointer["revision"] != other["revision"] and not other.get(
                                "inherited_closed"
                            ):
                                continue
                            allocated = placement(c, pointer["id"])
                            facts = allocated["snapshot"]
                            if (
                                facts["scope_key"] == requirement["scope_key"]
                                and facts["profile_version_id"]
                                == requirement["profile"]["version_id"]
                                and facts["code"] == step["code"]
                            ):
                                shared = read_run(c, allocated["run_id"])
                                proof.append(
                                    {
                                        "run_id": shared["id"],
                                        "sha256": shared["sha256"],
                                        "scope_key": requirement["scope_key"],
                                        "elsewhere": True,
                                    }
                                )
                                elsewhere = True
                need(
                    elsewhere or not step["required"],
                    "Выполните обязательное вложение: " + step["name"],
                    409,
                    "INSTRUCTION_REQUIRED",
                )
        elif run:
            proof.append(
                {
                    "run_id": run["id"],
                    "sha256": run["sha256"],
                    "scope_key": requirement["scope_key"],
                }
            )
        else:
            need(
                not step["required"],
                "Выполните обязательный шаг: " + step["name"],
                409,
                "INSTRUCTION_REQUIRED",
            )
    return proof, additional


def guard_single(c, doc, rules):
    need(
        not any(
            step["scope"] == "place" or step["kind"] == "advertising"
            for ref in rules.values()
            for step in read_version(c, ref["version_id"])["snapshot"]["body"]["steps"]
        ),
        "Инструкции требуют точного состава коробки: используйте многоместную упаковку",
        409,
        "INSTRUCTION_EXACT_PLACE_REQUIRED",
    )
    return guard_place(c, doc, rules, None)[0]


def verify_closed(c, doc, place, rules):
    if not rules:
        return
    proofs = place.get("instruction_proofs")
    need(
        proofs is not None,
        "В закрытой коробке нет подтверждения инструкций",
        409,
        "INSTRUCTION_REQUIRED",
    )
    if place.get("inherited_closed"):
        old = one(
            c,
            "SELECT body FROM parcels WHERE id=? AND order_id=?",
            (place["previous_parcel_id"], doc["id"]),
        )
        need(
            old and json.loads(old["body"]).get("instruction_proofs") == proofs,
            "Нет исходных подтверждений закрытой коробки",
            409,
        )
    else:
        current, additional = guard_place(c, doc, rules, place)
        need(
            current == proofs,
            "Состав инструкций изменился после закрытия коробки",
            409,
            "INSTRUCTION_REQUIRED",
        )
    for pointer in proofs:
        need(
            read_run(c, pointer["run_id"])["sha256"] == pointer["sha256"],
            "Подтверждение выполнения изменено",
            409,
        )


def page(s, user, d):
    from app.modules.workforce.staff import fresh

    with s.db.connect() as c:
        u = fresh(s, c, user)
        need(s.permitted(u, "pack.write"), "Нет доступа к инструкциям упаковки", 403)
        doc, session, body, place, rules = context(s, c, u, d)
        items = []
        for req in requirements(c, doc, rules, place):
            run = matching_run(c, doc, req)
            req["run"] = run
            req["current_placements"] = (
                [
                    placement(c, x["id"])
                    for x in place.get("instruction_placements", [])
                    if x["revision"] == place["revision"]
                    and placement(c, x["id"])["snapshot"]["profile_version_id"]
                    == req["profile"]["version_id"]
                    and placement(c, x["id"])["snapshot"]["code"] == req["step"]["code"]
                ]
                if place
                else []
            )
            req["print_jobs"] = records(
                c,
                "SELECT id,barcode,created,confirmed_run_id FROM instruction_print_jobs WHERE document_id=? AND profile_version_id=? AND code=? AND scope_key=? ORDER BY created DESC LIMIT 20",
                (
                    doc["id"],
                    req["profile"]["version_id"],
                    req["step"]["code"],
                    req["scope_key"],
                ),
            )
            req["reusable_runs"] = []
            if req["step"]["kind"] == "advertising":
                req["reusable_runs"] = [
                    read_run(c, x["id"])
                    for x in records(
                        c,
                        "SELECT id FROM instruction_runs WHERE document_id=? AND profile_version_id=? AND code=?",
                        (doc["id"], req["profile"]["version_id"], req["step"]["code"]),
                    )
                ]
            req["placed_elsewhere"] = []
            if req["step"]["kind"] == "advertising":
                for other in body.get("places", []):
                    if other["status"] == "removed" or place and other["id"] == place["id"]:
                        continue
                    for pointer in other.get("instruction_placements", []):
                        if pointer["revision"] != other["revision"] and not other.get(
                            "inherited_closed"
                        ):
                            continue
                        facts = placement(c, pointer["id"])["snapshot"]
                        if (
                            facts["profile_version_id"] == req["profile"]["version_id"]
                            and facts["code"] == req["step"]["code"]
                            and facts["scope_key"] == req["scope_key"]
                        ):
                            req["placed_elsewhere"].append(
                                {
                                    "place_id": other["id"],
                                    "barcode": other["barcode"],
                                    "run_id": pointer["run_id"],
                                }
                            )
            items.append(req)
        stocks = []
        pids = {x["step"].get("product_id") for x in items if x["step"]["kind"] == "advertising"}
        from app.modules.workforce.staff import location_allowed

        for pid in pids:
            for row in records(
                c,
                "SELECT st.*,l.code,l.zone,l.blocked,l.kind FROM stock st JOIN locations l ON l.id=st.location_id WHERE st.product_id=? AND st.warehouse_id=? AND st.quality='useful'AND st.state='stock'",
                (pid, doc["warehouse_id"]),
            ):
                if (
                    s.visible(u, row)
                    and location_allowed(u, row)
                    and not row["blocked"]
                    and row["kind"] != "virtual"
                    and s.free(c, row["id"]) > 0
                ):
                    stocks.append(
                        {key: row[key] for key in ("id", "product_id", "code", "lot", "expiry")}
                        | {"available": qty(s.free(c, row["id"]))}
                    )
        return {
            "document_id": doc["id"],
            "document_version": doc["version"],
            "items": items,
            "stocks": stocks,
            "printer_connected": False,
        }


def print_form(s, user, ident):
    from app.modules.workforce.staff import fresh
    from html import escape

    with s.db.connect() as c:
        u = fresh(s, c, user)
        need(s.permitted(u, "pack.write"), "Нет доступа к печати", 403)
        job = one(c, "SELECT * FROM instruction_print_jobs WHERE id=?", (ident,))
        need(job, "Печатная форма не найдена", 404)
        s.get(c, "documents", job["document_id"], u)
        need(
            hashlib.sha256(job["snapshot"].encode()).hexdigest() == job["sha256"],
            "Печатная форма изменена",
            409,
        )
        snapshot = json.loads(job["snapshot"])
        e = lambda x: escape(str(x))
        return (
            '<!doctype html><html lang="ru"><meta charset="utf-8"><title>'
            + e(snapshot["order_number"])
            + '</title><link rel="stylesheet" href="/help/act.css"><main><h1>'
            + e(snapshot["step"]["name"])
            + "</h1><p>"
            + e(snapshot["order_number"])
            + "</p><pre>"
            + e(snapshot["text"])
            + '</pre><svg id="job-barcode" data-barcode="'
            + e(job["barcode"])
            + '"></svg><p>'
            + e(job["barcode"])
            + '</p><small>Подготовлена форма. Фактическая печать подтверждается отдельным сканированием.</small></main><script src="/vendor/JsBarcode.all.min.js"></script><script src="/help/instruction-print.js"></script></html>'
        )
