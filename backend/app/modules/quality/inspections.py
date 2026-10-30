"""Actual sample scans, versioned checklists and immutable QC decisions.

An inspection approves a bounded actual quantity. It does not add stock or
change quality itself. Existing intake/return/packing commands consume its
decision atomically with their own warehouse facts.
"""

import json, secrets, hashlib, math, re
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_CEILING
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
    validate_values,
)
from app.modules.workforce.staff import (
    qualifications,
    checked_version,
    guard_location,
    fresh,
)


def validate_policy(body):
    stages = body.get("stages", ["inbound"])
    need(
        isinstance(stages, list)
        and stages
        and len(set(stages)) == len(stages)
        and set(stages) <= {"inbound", "return", "packing"},
        "Выберите этапы контроля",
    )
    sampling = body.get("sampling", {"mode": "all"})
    need(
        isinstance(sampling, dict) and sampling.get("mode") in ("all", "fixed", "percent"),
        "Выберите режим выборки",
    )
    mode = sampling["mode"]
    value = qty(positive(sampling.get("value", 1))) if mode != "all" else "1"
    need(mode != "percent" or dec(value) <= 100, "Процент выборки — до 100")
    checks = body.get("checklist", [])
    need(
        isinstance(checks, list) and 1 <= len(checks) <= 50,
        "В профиле от 1 до 50 проверок",
    )
    seen = set()
    normalized = []
    for check in checks:
        code = check.get("code", "")
        label = str(check.get("label", "")).strip()
        need(
            re.fullmatch(r"[a-z][a-z0-9_]{1,63}", code)
            and code not in seen
            and 2 <= len(label) <= 160,
            "Проверки имеют уникальные коды и названия",
        )
        seen.add(code)
        typ = check.get("type", "boolean")
        need(
            typ in ("boolean", "decimal", "text", "choice"),
            "Тип проверки: да/нет, число, текст или выбор",
        )
        item = {
            "code": code,
            "label": label,
            "type": typ,
            "required": True,
            "photo_required": check.get("photo_required") is True,
        }
        if typ == "boolean":
            item["expected"] = check.get("expected", True) is True
        if typ == "choice":
            options = check.get("options", [])
            need(
                isinstance(options, list)
                and 1 <= len(options) <= 100
                and all(isinstance(x, str) and 1 <= len(x) <= 100 for x in options),
                "Укажите варианты",
            )
            item["options"] = options
            expected = check.get("expected")
            need(expected is None or expected in options, "Ожидаемый вариант отсутствует")
            item["expected"] = expected
        if typ == "decimal":
            for key in ("min", "max"):
                if check.get(key) is not None:
                    item[key] = qty(dec(check[key]))
            if "min" in item and "max" in item:
                need(
                    dec(item["min"]) <= dec(item["max"]),
                    "Некорректный диапазон проверки",
                )
        normalized.append(item)
    required = body.get("qualifications", [])
    need(
        isinstance(required, list)
        and len(required) <= 30
        and all(isinstance(x, str) and re.fullmatch(r"[a-zA-Z0-9_-]{2,80}", x) for x in required),
        "Некорректные допуски контролёра",
    )
    return {
        "stages": stages,
        "sampling": {"mode": mode, "value": value},
        "checklist": normalized,
        "photo_on_failure": body.get("photo_on_failure", True) is True,
        "independent_inspector": body.get("independent_inspector") is True,
        "strict_serial_pool": body.get("strict_serial_pool") is True,
        "qualifications": required,
        "max_age_minutes": max(1, min(43200, int(body.get("max_age_minutes", 1440)))),
    }


def bindings(c, doc, body):
    bound = body.get("_ops", {}).get("quality", {})
    if bound:
        return bound
    if doc["kind"] == "order":
        session = one(
            c,
            "SELECT body FROM scan_sessions WHERE document_id=? AND kind='packing'AND status='open'",
            (doc["id"],),
        )
        if session:
            session_body = json.loads(session["body"])
            if "quality_rules" in session_body:
                return session_body["quality_rules"]
    stage = (
        "inbound"
        if doc["kind"] == "receipt"
        else "return"
        if doc["kind"] == "return"
        else "packing"
    )
    result = {}
    for line in body.get("expected_lines", body.get("lines", [])):
        p = one(c, "SELECT attributes FROM products WHERE id=?", (line["product_id"],))
        category = str(json.loads(p["attributes"]).get("category", "")) if p else ""
        profile = select(
            c,
            "quality",
            doc["owner_id"],
            doc["warehouse_id"],
            category,
            str(body.get("channel", "")),
            stage=stage,
        )
        if profile:
            result[line["product_id"]] = snapshot_ref(profile)
    return result


def bind(s, c, u, doc, body):
    current = bindings(c, doc, body)
    if current:
        body.setdefault("_ops", {})["quality"] = current
    if doc["kind"] == "receipt" and current:
        body.setdefault("inbound", {})["quality_required"] = True
    return current


def source_view(row, amount):
    return {
        **{
            key: row.get(key, "")
            for key in (
                "id",
                "product_id",
                "lot",
                "expiry",
                "serial",
                "mark_raw",
                "quality",
                "state",
                "location_id",
            )
        },
        "quantity": qty(amount),
    }


def target(s, c, u, doc, stage, product_id, target_id):
    product = s.product(c, u, product_id)
    body = json.loads(doc["body"]) if isinstance(doc["body"], str) else doc["body"]
    source_actor = None
    base_reviewed = "0"
    if stage == "inbound":
        item = one(
            c,
            "SELECT * FROM receipt_qc_items WHERE id=? AND document_id=?",
            (target_id, doc["id"]),
        )
        need(
            item and item["status"] in ("pending", "partial"),
            "Строка контроля уже завершена",
            409,
            "QC_TARGET_CHANGED",
        )
        stock = s.get(c, "stock", item["stock_id"], u)
        need(
            stock["product_id"] == product_id and stock["state"] == "quarantine",
            "Фактический остаток контроля изменён",
            409,
            "QC_TARGET_CHANGED",
        )
        amount = dec(item["quantity"]) - dec(item["reviewed"])
        sources = [source_view(stock, amount)]
        base_reviewed = item["reviewed"]
        event = one(
            c,
            "SELECT e.user_id FROM movements m JOIN events e ON e.id=m.event_id WHERE m.id=?",
            (item["movement_id"],),
        )
        source_actor = event["user_id"] if event else None
    elif stage == "return":
        need(
            doc["kind"] == "return" and doc["status"] == "review",
            "Возврат ещё не передан товароведу",
            409,
        )
        sources = []
        for row in records(
            c,
            "SELECT * FROM return_scans WHERE return_id=? AND product_id=? AND voided=0 ORDER BY created,id",
            (doc["id"], product_id),
        ):
            sources.append(source_view(row, row["quantity"]))
        amount = sum((dec(x["quantity"]) for x in sources), dec(0))
        row = one(c, "SELECT received_by FROM return_cases WHERE return_id=?", (doc["id"],))
        source_actor = row["received_by"] if row else None
        need(target_id == product_id, "Неверный товар возврата")
    else:
        need(
            doc["kind"] == "order" and doc["status"] in ("picked", "consolidated"),
            "Заказ ещё не готов к контролю упаковки",
            409,
        )
        need(target_id == product_id, "Неверный товар заказа")
        sources = [
            source_view(row, row["reserved_qty"])
            for row in records(
                c,
                "SELECT st.*,r.quantity AS reserved_qty FROM reservations r JOIN stock st ON st.id=r.stock_id WHERE r.order_id=? AND st.product_id=? ORDER BY st.id",
                (doc["id"], product_id),
            )
        ]
        closed = {}
        session = one(
            c,
            "SELECT body FROM scan_sessions WHERE document_id=? AND kind='packing'AND status='open'",
            (doc["id"],),
        )
        if session:
            for place in json.loads(session["body"]).get("places", []):
                if place["status"] == "closed":
                    for scan in place["scans"]:
                        for entry in scan["allocations"]:
                            closed[entry["stock_id"]] = closed.get(entry["stock_id"], dec(0)) + dec(
                                entry["quantity"]
                            )
        sources = [
            {
                **row,
                "quantity": qty(dec(row["quantity"]) - closed.get(row["id"], dec(0))),
            }
            for row in sources
            if dec(row["quantity"]) > closed.get(row["id"], dec(0))
        ]
        amount = sum((dec(x["quantity"]) for x in sources), dec(0))
        worker = one(
            c,
            "SELECT user_id FROM scan_sessions WHERE document_id=? AND kind='packing'AND status='open'",
            (doc["id"],),
        ) or one(
            c,
            "SELECT assignee AS user_id FROM tasks WHERE document_id=? AND kind='pick'AND status='completed'ORDER BY updated DESC LIMIT 1",
            (doc["id"],),
        )
        source_actor = worker["user_id"] if worker else None
    need(
        amount > 0 and sources,
        "Фактических товаров для проверки нет",
        409,
        "QC_NO_ACTUAL_GOODS",
    )
    for source in sources:
        if source.get("location_id"):
            guard_location(c, u, source["location_id"])
    identity = {
        "document_id": doc["id"],
        "stage": stage,
        "product_id": product_id,
        "target_id": target_id,
        "generation": body.get("packing_generation", 0) if stage == "packing" else 0,
        "sources": [{k: v for k, v in x.items() if k != "quantity"} for x in sources],
    }
    return {
        "identity": identity,
        "identity_sha256": hashlib.sha256(dumps(identity).encode()).hexdigest(),
        "sources": sources,
        "quantity": qty(amount),
        "base_reviewed": base_reviewed,
        "source_actor": source_actor,
        "product": {k: product[k] for k in ("id", "sku", "name", "unit", "tracking", "version")},
        "source_doc_version": doc["version"],
    }


def load(s, c, u, ident, d=None, write=False):
    case = one(c, "SELECT * FROM quality_cases WHERE id=?", (ident,))
    need(case, "Проверка не найдена", 404)
    s.scope(u, case["owner_id"], case["warehouse_id"])
    case["snapshot"] = json.loads(case["snapshot"])
    for source in case["snapshot"]["sources"]:
        guard_location(c, u, source.get("location_id"))
    if d is not None:
        need(
            case["version"] == checked_version(d.get("version", 0)),
            "Проверка изменена. Обновите карточку.",
            409,
            "VERSION_CONFLICT",
        )
    if write:
        need(case["status"] == "in_progress", "Протокол уже завершён", 409)
        need(
            case["assigned_to"] == u["id"]
            and case["lease"] == d.get("lease")
            and case["lease_until"] > now(),
            "Проверку нужно взять или физически передать контролёру",
            403,
            "QC_CUSTODY",
        )
        need(
            qualifications(u, case["snapshot"]["policy"]["qualifications"]),
            "Допуск контролёра истёк",
            403,
            "WORK_QUALIFICATION_REQUIRED",
        )
    return case


def command(s, c, u, a, d):
    if a == "quality.serial_pool.save":
        doc = s.get(c, "documents", d.get("id"), u)
        need(
            doc["kind"] == "receipt" and doc["status"] in ("expected", "receiving", "partial"),
            "Пул задаётся до завершения поставки",
        )
        need(
            doc["version"] == checked_version(d.get("version", 0)),
            "Поставка изменена",
            409,
            "VERSION_CONFLICT",
        )
        product = s.product(c, u, d.get("product_id"))
        need(
            product["owner_id"] == doc["owner_id"] and product["tracking"] in ("serial", "marked"),
            "Пул нужен для экземплярного товара поставки",
        )
        body = json.loads(doc["body"])
        need(
            any(x["product_id"] == product["id"] for x in body["lines"]),
            "Товара нет в поставке",
        )
        rows = d.get("serials", [])
        need(
            isinstance(rows, list) and 1 <= len(rows) <= 10000,
            "Добавьте до 10 000 экземпляров",
        )
        seen = set()
        for entry in rows:
            need(isinstance(entry, dict), "Нужны серия и полный код")
            serial = str(entry.get("serial", "")).strip()
            raw = str(entry.get("mark_raw", ""))
            need(
                1 <= len(serial) <= 256 and serial not in seen and len(raw) <= 8192,
                "Некорректная или повторная серия",
            )
            need(
                product["tracking"] != "marked" or raw,
                "Для маркированного товара нужен полный код",
            )
            seen.add(serial)
            old = one(
                c,
                "SELECT * FROM receipt_serial_pool WHERE receipt_id=? AND product_id=? AND serial=?",
                (doc["id"], product["id"], serial),
            )
            need(
                not old or old["mark_raw"] == raw,
                "Серия уже задана с другим полным кодом",
                409,
                "SERIAL_POOL_CONFLICT",
            )
            if not old:
                c.execute(
                    "INSERT INTO receipt_serial_pool(id,receipt_id,product_id,serial,mark_raw,created_by,created)VALUES(?,?,?,?,?,?,?)",
                    (
                        uid("pool_"),
                        doc["id"],
                        product["id"],
                        serial,
                        raw,
                        u["id"],
                        now(),
                    ),
                )
        s.save_doc(c, doc, body)
        s.event(
            c,
            u,
            a,
            doc["id"],
            doc["owner_id"],
            doc["warehouse_id"],
            {"product_id": product["id"], "serials_count": len(rows)},
        )
        return {"id": doc["id"], "count": len(rows)}
    if a == "quality.inspection.open":
        doc = s.get(c, "documents", d.get("document_id"), u)
        stage = d.get("stage")
        need(stage in ("inbound", "return", "packing"), "Выберите этап")
        need(
            {"inbound": "receipt", "return": "return", "packing": "order"}[stage] == doc["kind"],
            "Неверный вид документа",
        )
        body = json.loads(doc["body"])
        bound = bind(s, c, u, doc, body)
        pid = d.get("product_id")
        binding = bound.get(pid)
        need(
            binding,
            "Для товара не назначен профиль контроля",
            409,
            "QC_PROFILE_REQUIRED",
        )
        version = read_version(c, binding["version_id"])
        policy = version["snapshot"]["body"]
        need(stage in policy["stages"], "Профиль относится к другому этапу")
        need(
            qualifications(u, policy["qualifications"]),
            "Нет действующего допуска контролёра",
            403,
            "WORK_QUALIFICATION_REQUIRED",
        )
        target_id = d.get("target_id") or pid
        facts = target(s, c, u, doc, stage, pid, target_id)
        if policy["independent_inspector"]:
            need(
                facts["source_actor"] and facts["source_actor"] != u["id"],
                "Проверку должен выполнить другой сотрудник",
                403,
                "QC_INDEPENDENCE",
            )
        previous = one(
            c,
            "SELECT * FROM quality_cases WHERE document_id=? AND product_id=? AND target_id=? AND status IN('in_progress','completed')ORDER BY case_index DESC LIMIT 1",
            (doc["id"], pid, target_id),
        )
        if previous:
            prior = json.loads(previous["snapshot"])
            if (
                prior["identity_sha256"] == facts["identity_sha256"]
                and previous["profile_version_id"] == version["id"]
            ):
                if previous["status"] == "in_progress":
                    need(
                        previous["assigned_to"] == u["id"],
                        "Товар проверяет другой сотрудник",
                        409,
                        "QC_IN_USE",
                    )
                    return {"id": previous["id"], "resumed": True}
                act = one(
                    c,
                    "SELECT snapshot FROM quality_acts WHERE id=?",
                    (previous["act_id"],),
                )
                if json.loads(act["snapshot"])["verdict"] == "fail":
                    need(
                        False,
                        "Нужен оформленный повторный контроль с основанием",
                        409,
                        "QC_RECHECK_REQUIRED",
                    )
                used = sum(
                    (
                        dec(x["quantity"])
                        for x in records(
                            c,
                            "SELECT quantity FROM quality_uses WHERE act_id=?",
                            (previous["act_id"],),
                        )
                    ),
                    dec(0),
                )
                if used < dec(prior["quantity"]) and now() <= (
                    datetime.fromisoformat(json.loads(act["snapshot"])["completed_at"])
                    + timedelta(minutes=prior["policy"]["max_age_minutes"])
                ).isoformat(timespec="seconds"):
                    return {"id": previous["id"], "resumed": True}
        need(
            not previous or previous["status"] != "in_progress",
            "Сначала передайте или оформите прерывание текущего контроля",
            409,
            "QC_IN_USE",
        )
        case_index = one(
            c,
            "SELECT coalesce(max(case_index),0)+1 AS n FROM quality_cases WHERE document_id=? AND product_id=? AND target_id=?",
            (doc["id"], pid, target_id),
        )["n"]
        mode = policy["sampling"]["mode"]
        total = dec(facts["quantity"])
        sample = (
            total
            if mode == "all"
            else min(total, dec(policy["sampling"]["value"]))
            if mode == "fixed"
            else total * dec(policy["sampling"]["value"]) / 100
        )
        if facts["product"]["unit"] == "шт":
            sample = min(total, sample.to_integral_value(rounding=ROUND_CEILING))
        else:
            sample = min(
                total,
                max(
                    Decimal("0.000001"),
                    sample.quantize(Decimal("0.000001"), rounding=ROUND_CEILING),
                ),
            )
        why = str(d.get("reason", "")).strip()
        need(
            mode == "all" or 10 <= len(why) <= 2000,
            "Укажите основание выборочной проверки",
        )
        ident = uid("qc_")
        lease = secrets.token_hex(16)
        snapshot = {
            **facts,
            "media_before": [
                x["id"]
                for x in records(
                    c,
                    "SELECT id FROM media WHERE entity_type='document'AND entity_id=?",
                    (doc["id"],),
                )
            ],
            "policy": policy,
            "policy_ref": snapshot_ref(version),
            "required_sample": qty(sample),
            "sampling_reason": why,
        }
        until = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat(timespec="seconds")
        c.execute(
            "INSERT INTO quality_cases(id,case_index,document_id,owner_id,warehouse_id,stage,product_id,target_id,profile_version_id,status,snapshot,assigned_to,lease,lease_until,created)VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                case_index,
                doc["id"],
                doc["owner_id"],
                doc["warehouse_id"],
                stage,
                pid,
                target_id,
                version["id"],
                "in_progress",
                dumps(snapshot),
                u["id"],
                lease,
                until,
                now(),
            ),
        )
        s.save_doc(c, doc, body)
        s.event(
            c,
            u,
            a,
            ident,
            doc["owner_id"],
            doc["warehouse_id"],
            {
                "document_id": doc["id"],
                "target_id": target_id,
                "required_sample": qty(sample),
                "sampling_reason": why,
                "stock_changed": False,
            },
        )
        return {"id": ident, "lease": lease, "resumed": False}
    case = load(
        s,
        c,
        u,
        d.get("id"),
        d,
        write=a
        not in (
            "quality.inspection.handover",
            "quality.inspection.recheck",
            "quality.inspection.abandon",
            "quality.inspection.renew",
        ),
    )
    snapshot = case["snapshot"]
    doc = s.get(c, "documents", case["document_id"], u)
    if a == "quality.inspection.abandon":
        need(
            case["status"] == "in_progress" and s.permitted(u, "quality.manage"),
            "Прерывание оформляет руководитель контроля",
            403,
        )
        reason = str(d.get("reason", "")).strip()
        need(
            10 <= len(reason) <= 2000 and d.get("physical_goods_secured") is True,
            "Подтвердите сохранность и местонахождение товаров, укажите основание",
        )
        act = {
            "case_id": case["id"],
            "original": snapshot,
            "verdict": "interrupted",
            "reason": reason,
            "physical_goods_secured": True,
            "samples": records(c, "SELECT * FROM quality_samples WHERE case_id=?", (case["id"],)),
            "answers": records(
                c,
                "SELECT * FROM quality_answers WHERE case_id=? ORDER BY answer_index",
                (case["id"],),
            ),
            "closed_by": u["id"],
            "closed_at": now(),
            "stock_changed": False,
        }
        serialized = dumps(act)
        act_id = uid("qact_")
        digest = hashlib.sha256(serialized.encode()).hexdigest()
        c.execute(
            "INSERT INTO quality_acts VALUES(?,?,?,?,?,?)",
            (act_id, case["id"], serialized, digest, u["id"], now()),
        )
        c.execute(
            "UPDATE quality_cases SET status='abandoned',act_id=?,version=version+1 WHERE id=?",
            (act_id, case["id"]),
        )
        s.event(
            c,
            u,
            a,
            case["id"],
            case["owner_id"],
            case["warehouse_id"],
            {"reason": reason, "act_id": act_id, "stock_changed": False},
        )
        return {
            "id": case["id"],
            "act_id": act_id,
            "status": "abandoned",
            "stock_changed": False,
        }
    if a == "quality.inspection.handover":
        need(case["status"] == "in_progress", "Протокол закрыт", 409)
        need(
            case["assigned_to"] == u["id"] or s.permitted(u, "quality.manage"),
            "Чужую проверку передаёт руководитель",
            403,
        )
        need(
            d.get("physical_confirmed") is True and len(str(d.get("reason", "")).strip()) >= 3,
            "Подтвердите физическую передачу и основание",
        )
        person = s.parse_user(
            one(c, "SELECT * FROM users WHERE id=? AND active=1", (d.get("user_id"),))
        )
        need(
            person and s.permitted(person, "quality.inspect"),
            "Получателю недоступен контроль",
            403,
        )
        s.scope(person, case["owner_id"], case["warehouse_id"])
        need(
            qualifications(person, snapshot["policy"]["qualifications"]),
            "У получателя нет допуска",
            403,
        )
        for source in snapshot["sources"]:
            guard_location(c, person, source.get("location_id"))
        if snapshot["policy"]["independent_inspector"]:
            need(
                person["id"] != snapshot["source_actor"],
                "Получатель выполнял исходную операцию",
                403,
                "QC_INDEPENDENCE",
            )
        until = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat(timespec="seconds")
        c.execute(
            "UPDATE quality_cases SET assigned_to=?,lease=?,lease_until=?,version=version+1 WHERE id=?",
            (person["id"], secrets.token_hex(16), until, case["id"]),
        )
        s.event(
            c,
            u,
            a,
            case["id"],
            case["owner_id"],
            case["warehouse_id"],
            {
                "previous_assignee": case["assigned_to"],
                "assignee": person["id"],
                "reason": d["reason"],
            },
        )
        return {"id": case["id"]}
    if a == "quality.inspection.recheck":
        need(
            s.permitted(u, "quality.manage")
            and u["id"] != case["assigned_to"]
            and case["status"] == "completed",
            "Повтор назначает руководитель по закрытой проверке",
            403,
        )
        why = str(d.get("reason", "")).strip()
        need(
            10 <= len(why) <= 2000 and d.get("corrective_action_confirmed") is True,
            "Подтвердите фактическое исправление и его основание",
        )
        need(
            not one(c, "SELECT id FROM quality_uses WHERE act_id=?", (case["act_id"],)),
            "Решение уже применено к остатку; требуется складское распоряжение",
            409,
        )
        evidence = media_evidence(s, c, u, "document", doc["id"], d.get("photo_ids", []))
        need(evidence, "Добавьте новое фото после исправления")
        act = one(c, "SELECT snapshot,created FROM quality_acts WHERE id=?", (case["act_id"],))
        need(
            all(x["created"] >= act["created"] for x in evidence),
            "Нужны материалы после предыдущего решения",
        )
        old = json.loads(act["snapshot"])
        old_hashes = {x["sha256"] for x in old.get("media_at_completion", [])}
        need(
            all(
                x["id"] not in {x["id"] for x in old.get("media_at_completion", [])}
                for x in evidence
            ),
            "Нужны новые материалы после решения",
        )
        need(
            any(x["sha256"] not in old_hashes for x in evidence),
            "Нужны новые материалы исправления",
        )
        c.execute(
            "UPDATE quality_cases SET status='superseded',version=version+1 WHERE id=?",
            (case["id"],),
        )
        s.event(
            c,
            u,
            a,
            case["id"],
            case["owner_id"],
            case["warehouse_id"],
            {
                "reason": why,
                "evidence": evidence,
                "original_act_unchanged": case["act_id"],
            },
        )
        return {"id": case["id"], "open_new_inspection": True}
    current = target(s, c, u, doc, case["stage"], case["product_id"], case["target_id"])
    need(
        current["identity_sha256"] == snapshot["identity_sha256"],
        "Фактический товар или его состояние изменены",
        409,
        "QC_TARGET_CHANGED",
    )
    if a == "quality.inspection.renew":
        need(
            case["status"] == "in_progress"
            and case["assigned_to"] == u["id"]
            and case["lease"] == d.get("lease"),
            "Продлевает текущий исполнитель со своей сессией",
            403,
            "QC_CUSTODY",
        )
        need(
            qualifications(u, snapshot["policy"]["qualifications"]),
            "Допуск контролёра истёк",
            403,
            "WORK_QUALIFICATION_REQUIRED",
        )
        if case["lease_until"] <= now():
            need(
                d.get("physical_confirmed") is True and len(str(d.get("reason", "")).strip()) >= 10,
                "Срок контроля истёк: повторно подтвердите физическую сохранность образцов и основание продолжения",
                409,
                "QC_RECLAIM_CONFIRMATION",
            )
        c.execute(
            "UPDATE quality_cases SET lease_until=?,version=version+1 WHERE id=?",
            (
                (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat(timespec="seconds"),
                case["id"],
            ),
        )
        s.event(
            c,
            u,
            a,
            case["id"],
            case["owner_id"],
            case["warehouse_id"],
            {
                "physical_reclaim": case["lease_until"] <= now(),
                "reason": d.get("reason", ""),
            },
        )
        return {"id": case["id"]}
    if a == "quality.sample.scan":
        source = next((x for x in snapshot["sources"] if x["id"] == d.get("source_id")), None)
        need(source, "Выберите фактическую строку товара")
        product = s.product(c, u, case["product_id"])
        code = str(d.get("barcode", "")).rstrip("\r\n")
        factor = s.barcode_match(product, source, code)
        need(
            factor == 1,
            "Сканируйте базовую единицу или исходный полный код экземпляра",
            409,
            "QC_WRONG_BARCODE",
        )
        amount = positive(d.get("quantity", "1"))
        need(
            product["unit"] != "шт" or amount == 1,
            "Штучный образец сканируется по одному",
        )
        used = sum(
            (
                dec(x["quantity"])
                for x in records(
                    c,
                    "SELECT quantity FROM quality_samples WHERE case_id=? AND source_id=?",
                    (case["id"], source["id"]),
                )
            ),
            dec(0),
        )
        need(
            used + amount <= dec(source["quantity"]),
            "Образцов больше фактического состава",
            409,
            "QC_SAMPLE_EXCESS",
        )
        if product["tracking"] == "lot":
            need(
                d.get("lot") == source["lot"] and str(d.get("expiry", "")) == source["expiry"],
                "Проверьте партию и срок на образце",
                409,
                "QC_SAMPLE_ANALYTICS",
            )
        c.execute(
            "INSERT INTO quality_samples VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                uid("sample_"),
                case["id"],
                source["id"],
                product["id"],
                qty(amount),
                source["serial"],
                code,
                dumps(source),
                u["id"],
                now(),
            ),
        )
    elif a == "quality.inspection.answer":
        check = next(
            (x for x in snapshot["policy"]["checklist"] if x["code"] == d.get("code")),
            None,
        )
        need(check, "Проверки нет в опубликованной версии")
        field = {
            k: v for k, v in check.items() if k in ("code", "label", "type", "required", "options")
        }
        field["type"] = "text" if field["type"] == "text" else field["type"]
        value = validate_values({"fields": [field]}, {field["code"]: d.get("value")})[field["code"]]
        evidence = media_evidence(s, c, u, "document", doc["id"], d.get("photo_ids", []))
        need(
            not check["photo_required"] or evidence,
            "К этой проверке обязательно фото",
            409,
            "QC_PHOTO_REQUIRED",
        )
        need(
            all(
                x["created"] >= case["created"] and x["id"] not in snapshot["media_before"]
                for x in evidence
            ),
            "Фото должно быть добавлено после начала проверки",
            409,
            "QC_PHOTO_REQUIRED",
        )
        c.execute(
            "INSERT INTO quality_answers VALUES(?,?,?,?,?,?,?,?)",
            (
                uid("answer_"),
                case["id"],
                case["version"],
                check["code"],
                dumps(value),
                dumps(evidence),
                u["id"],
                now(),
            ),
        )
    elif a == "quality.inspection.complete":
        samples = records(
            c,
            "SELECT * FROM quality_samples WHERE case_id=? ORDER BY created,id",
            (case["id"],),
        )
        count = sum((dec(x["quantity"]) for x in samples), dec(0))
        need(
            count >= dec(snapshot["required_sample"]),
            "Фактическая выборка не набрана",
            409,
            "QC_SAMPLE_INCOMPLETE",
        )
        answers = {}
        for row in records(
            c,
            "SELECT * FROM quality_answers WHERE case_id=? ORDER BY answer_index",
            (case["id"],),
        ):
            answers[row["code"]] = row
        need(
            set(answers) == {x["code"] for x in snapshot["policy"]["checklist"]},
            "Заполните все обязательные проверки",
            409,
            "QC_CHECKLIST_INCOMPLETE",
        )
        failed = []
        evidence = []
        for check in snapshot["policy"]["checklist"]:
            value = json.loads(answers[check["code"]]["value"])
            evidence.extend(json.loads(answers[check["code"]]["evidence"]))
            bad = (
                check["type"] in ("boolean", "choice")
                and check.get("expected") is not None
                and value != check["expected"]
            )
            if check["type"] == "decimal":
                bad = ("min" in check and dec(value) < dec(check["min"])) or (
                    "max" in check and dec(value) > dec(check["max"])
                )
            if bad:
                failed.append(check["code"])
        verdict = d.get("verdict")
        need(
            verdict in ("pass", "fail") and (not failed or verdict == "fail"),
            "При отрицательной проверке нельзя подтвердить годность",
            409,
            "QC_VERDICT_CONFLICT",
        )
        why = str(d.get("reason", "")).strip()
        need(3 <= len(why) <= 2000, "Укажите вывод контролёра")
        evidence += media_evidence(s, c, u, "document", doc["id"], d.get("photo_ids", []))
        evidence = list({x["id"]: x for x in evidence}.values())
        need(
            not (verdict == "fail" and snapshot["policy"]["photo_on_failure"]) or evidence,
            "При отрицательном решении обязательно фото",
            409,
            "QC_PHOTO_REQUIRED",
        )
        need(
            all(
                x["created"] >= case["created"] and x["id"] not in snapshot["media_before"]
                for x in evidence
            ),
            "Нужны материалы текущей проверки",
            409,
            "QC_PHOTO_REQUIRED",
        )
        media_evidence(s, c, u, "document", doc["id"], [x["id"] for x in evidence])
        act_id = uid("qact_")
        act = {
            **snapshot,
            "case_id": case["id"],
            "media_at_completion": records(
                c,
                "SELECT id,sha256 FROM media WHERE entity_type='document'AND entity_id=?",
                (doc["id"],),
            ),
            "verdict": verdict,
            "failed_checks": failed,
            "samples": samples,
            "answers": list(answers.values()),
            "evidence": evidence,
            "reason": why,
            "inspector": u["id"],
            "inspector_qualifications": u["work_profile"]["qualifications"],
            "completed_at": now(),
            "stock_changed": False,
            "financial_event": None,
        }
        serialized = dumps(act)
        digest = hashlib.sha256(serialized.encode()).hexdigest()
        c.execute(
            "INSERT INTO quality_acts VALUES(?,?,?,?,?,?)",
            (act_id, case["id"], serialized, digest, u["id"], now()),
        )
        c.execute(
            "UPDATE quality_cases SET status='completed',act_id=?,version=version+1 WHERE id=?",
            (act_id, case["id"]),
        )
        s.event(
            c,
            u,
            a,
            case["id"],
            case["owner_id"],
            case["warehouse_id"],
            {
                "act_id": act_id,
                "sha256": digest,
                "verdict": verdict,
                "stock_changed": False,
            },
        )
        return {
            "id": case["id"],
            "act_id": act_id,
            "sha256": digest,
            "verdict": verdict,
            "stock_changed": False,
        }
    else:
        need(False, "Неизвестная операция контроля")
    c.execute("UPDATE quality_cases SET version=version+1 WHERE id=?", (case["id"],))
    s.event(
        c,
        u,
        a,
        case["id"],
        case["owner_id"],
        case["warehouse_id"],
        {
            "document_id": doc["id"],
            "code": d.get("code"),
            "source_id": d.get("source_id"),
            "stock_changed": False,
        },
    )
    return {"id": case["id"]}


def guard_use(
    s,
    c,
    u,
    doc,
    stage,
    pid,
    target_id,
    amount,
    act_id=None,
    quality="useful",
    allocations=None,
):
    body = json.loads(doc["body"]) if isinstance(doc["body"], str) else doc["body"]
    binding = bindings(c, doc, body).get(pid)
    if not binding:
        return None
    query = "SELECT a.*,q.snapshot AS case_snapshot,q.status,q.assigned_to FROM quality_acts a JOIN quality_cases q ON q.id=a.case_id WHERE q.document_id=? AND q.stage=? AND q.product_id=? AND q.target_id=? AND q.profile_version_id=? AND q.status=?"
    params = [doc["id"], stage, pid, target_id, binding["version_id"], "completed"]
    latest = one(
        c,
        "SELECT id,status,act_id FROM quality_cases WHERE document_id=? AND stage=? AND product_id=? AND target_id=? AND profile_version_id=? AND status NOT IN('superseded','abandoned')ORDER BY case_index DESC LIMIT 1",
        tuple(params[:5]),
    )
    need(
        latest and latest["status"] == "completed",
        "Сначала завершите текущую проверку качества",
        409,
        "QC_PROTOCOL_REQUIRED",
    )
    need(
        not act_id or act_id == latest["act_id"],
        "Решение заменено более новой проверкой",
        409,
        "QC_APPROVAL_SUPERSEDED",
    )
    query += " AND a.id=?"
    params.append(latest["act_id"])
    rows = records(c, query, tuple(params))
    need(rows, "Нет акта текущей проверки", 409, "QC_PROTOCOL_REQUIRED")
    record = rows[0]
    need(
        hashlib.sha256(record["snapshot"].encode()).hexdigest() == record["sha256"],
        "Контрольная сумма акта не совпала",
        409,
        "QC_ACT_CHANGED",
    )
    act = json.loads(record["snapshot"])
    case_snapshot = json.loads(record["case_snapshot"])
    need(
        now()
        <= (
            datetime.fromisoformat(act["completed_at"])
            + timedelta(minutes=case_snapshot["policy"]["max_age_minutes"])
        ).isoformat(timespec="seconds"),
        "Срок действия контроля истёк; выполните новую проверку",
        409,
        "QC_APPROVAL_EXPIRED",
    )
    if stage == "packing":
        body = json.loads(doc["body"]) if isinstance(doc["body"], str) else doc["body"]
        need(
            case_snapshot["identity"]["generation"] == body.get("packing_generation", 0),
            "После вскрытия нужна новая проверка открытой части",
            409,
            "QC_TARGET_CHANGED",
        )
        current_sources = {
            row["id"]: source_view(row, row["reserved_qty"])
            for row in records(
                c,
                "SELECT st.*,r.quantity AS reserved_qty FROM reservations r JOIN stock st ON st.id=r.stock_id WHERE r.order_id=? AND st.product_id=?",
                (doc["id"], pid),
            )
        }
        approved = {x["id"]: x for x in case_snapshot["sources"]}
        already = {}
        for use in records(
            c, "SELECT allocations FROM quality_uses WHERE act_id=?", (record["id"],)
        ):
            for sid, q in json.loads(use["allocations"]).items():
                already[sid] = already.get(sid, dec(0)) + dec(q)
        need(bool(allocations), "Не указан фактический состав места", 409)
        for sid, q in allocations.items():
            original = approved.get(sid)
            current = current_sources.get(sid)
            need(
                original
                and current
                and all(
                    original[k] == current[k]
                    for k in (
                        "product_id",
                        "lot",
                        "expiry",
                        "serial",
                        "mark_raw",
                        "quality",
                        "state",
                        "location_id",
                    )
                ),
                "Состав отличается от фактически проверенного",
                409,
                "QC_TARGET_CHANGED",
            )
            need(
                already.get(sid, dec(0)) + dec(q) <= dec(original["quantity"]),
                "Проверенная строка уже использована в других местах",
                409,
                "QC_APPROVAL_EXHAUSTED",
            )
    else:
        current = target(s, c, u, doc, stage, pid, target_id)
        need(
            current["identity_sha256"] == case_snapshot["identity_sha256"],
            "Фактический товар изменился после контроля",
            409,
            "QC_TARGET_CHANGED",
        )
    used = sum(
        (
            dec(x["quantity"])
            for x in records(c, "SELECT quantity FROM quality_uses WHERE act_id=?", (record["id"],))
        ),
        dec(0),
    )
    need(
        used + dec(amount) <= dec(case_snapshot["quantity"]),
        "Количество превышает неиспользованное решение контроля",
        409,
        "QC_APPROVAL_EXHAUSTED",
    )
    need(
        act["verdict"] == "pass" or quality == "defective" and stage != "packing",
        "Отрицательный протокол не разрешает выпуск годного товара",
        409,
        "QC_VERDICT_CONFLICT",
    )
    return record["id"]


def record_use(c, act_id, doc, target_id, amount, action, event_id, allocations=None, scope_key=""):
    if not act_id:
        return None
    ident = uid("quse_")
    c.execute(
        "INSERT INTO quality_uses VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            ident,
            act_id,
            doc["id"],
            target_id,
            qty(amount),
            action,
            event_id,
            now(),
            dumps({key: qty(value) for key, value in (allocations or {}).items()}),
            scope_key,
        ),
    )
    return ident


def consume_serial_pool(c, doc, product, serial, raw, event_id):
    body = json.loads(doc["body"]) if isinstance(doc["body"], str) else doc["body"]
    binding = bindings(c, doc, body).get(product["id"])
    if not binding:
        return
    profile = read_version(c, binding["version_id"])["snapshot"]["body"]
    if not profile["strict_serial_pool"]:
        return
    row = one(
        c,
        "SELECT * FROM receipt_serial_pool WHERE receipt_id=? AND product_id=? AND serial=?",
        (doc["id"], product["id"], serial),
    )
    need(
        row and not row["used_event_id"],
        "Экземпляр отсутствует в разрешённом пуле поставки или уже принят",
        409,
        "SERIAL_POOL_NOT_EXPECTED",
    )
    need(
        product["tracking"] != "marked" or row["mark_raw"] == raw,
        "Не совпадает полный код маркировки из пула поставки",
        409,
        "SERIAL_POOL_RAW_MISMATCH",
    )
    c.execute(
        "UPDATE receipt_serial_pool SET used_event_id=? WHERE id=?",
        (event_id, row["id"]),
    )


def guard_returns(s, c, u, doc, scans, decisions, event_id=None):
    uses = []
    for pid in sorted({row["product_id"] for row in scans}):
        rows = [row for row in scans if row["product_id"] == pid]
        quantity = sum((dec(row["quantity"]) for row in rows), dec(0))
        quality = (
            "defective" if all(decisions[row["id"]] == "defective" for row in rows) else "useful"
        )
        act = guard_use(s, c, u, doc, "return", pid, pid, quantity, quality=quality)
        uses.append((act, pid, quantity))
    if event_id:
        for act, pid, quantity in uses:
            record_use(c, act, doc, pid, quantity, "return.post", event_id)
    return uses


def guard_packing(s, c, u, doc, entries=None):
    if entries is None:
        entries = [
            {"stock_id": row["stock_id"], "quantity": row["quantity"]}
            for row in records(
                c,
                "SELECT stock_id,quantity FROM reservations WHERE order_id=?",
                (doc["id"],),
            )
        ]
    by_product = {}
    for entry in entries:
        stock = one(c, "SELECT product_id FROM stock WHERE id=?", (entry["stock_id"],))
        need(stock, "Остаток не найден", 409)
        group = by_product.setdefault(stock["product_id"], {})
        group[entry["stock_id"]] = group.get(entry["stock_id"], dec(0)) + dec(entry["quantity"])
    uses = []
    for pid, allocations in by_product.items():
        amount = sum(allocations.values(), dec(0))
        act = guard_use(s, c, u, doc, "packing", pid, pid, amount, allocations=allocations)
        if act:
            uses.append((act, pid, amount, allocations))
    return uses


def close_place(s, c, u, doc, place):
    from app.modules.packing.policies import entries_for_place

    uses = guard_packing(s, c, u, doc, entries_for_place(place))
    result = []
    if not uses:
        return result
    event = s.event(
        c,
        u,
        "packing.place.control",
        doc["id"],
        doc["owner_id"],
        doc["warehouse_id"],
        {
            "place_id": place["id"],
            "revision": place["revision"],
            "quality_acts": [x[0] for x in uses],
        },
    )
    for act, pid, amount, allocations in uses:
        use_id = record_use(
            c,
            act,
            doc,
            pid,
            amount,
            "packing.place.close",
            event,
            allocations,
            place["id"] + ":" + str(place["revision"]),
        )
        result.append(
            {
                "act_id": act,
                "use_id": use_id,
                "product_id": pid,
                "quantity": qty(amount),
            }
        )
    return result


def verify_place(c, doc, place):
    body = json.loads(doc["body"]) if isinstance(doc["body"], str) else doc["body"]
    required = bindings(c, doc, body)
    totals = {}
    for scan in place["scans"]:
        for entry in scan["allocations"]:
            totals[entry["product_id"]] = totals.get(entry["product_id"], dec(0)) + dec(
                entry["quantity"]
            )
    inherited = None
    if place.get("previous_parcel_id") and place.get("inherited_closed"):
        old = one(
            c,
            "SELECT body FROM parcels WHERE id=? AND order_id=?",
            (place["previous_parcel_id"], doc["id"]),
        )
        need(old, "Нет исходного места", 409)
        old_body = json.loads(old["body"])
        inherited = old_body.get("quality_control", [])
        required = old_body.get("quality_rules", {})
    for pid, amount in totals.items():
        if pid not in required:
            continue
        proof = next(
            (x for x in place.get("quality_control", []) if x["product_id"] == pid),
            None,
        )
        need(
            proof and dec(proof["quantity"]) == amount,
            "Нет контроля фактического состава закрытого места",
            409,
            "QC_PROTOCOL_REQUIRED",
        )
        use = one(
            c,
            "SELECT * FROM quality_uses WHERE id=? AND document_id=?",
            (proof["use_id"], doc["id"]),
        )
        need(
            use
            and use["act_id"] == proof["act_id"]
            and use["target_id"] == pid
            and dec(use["quantity"]) == amount,
            "Неверное применение решения контроля",
            409,
        )
        if inherited is not None:
            need(
                proof in inherited,
                "Решение не относится к исходному закрытому месту",
                409,
            )
        else:
            need(
                use["scope_key"] == place["id"] + ":" + str(place["revision"]),
                "Место вскрывалось после контроля",
                409,
                "QC_TARGET_CHANGED",
            )
        act = one(c, "SELECT snapshot,sha256 FROM quality_acts WHERE id=?", (proof["act_id"],))
        need(
            act and hashlib.sha256(act["snapshot"].encode()).hexdigest() == act["sha256"],
            "Акт контроля не прошёл проверку",
            409,
        )


def browse(s, user, ident=None):
    with s.db.connect() as c:
        u = fresh(s, c, user)
        need(
            s.permitted(u, "quality.read") or s.permitted(u, "quality.inspect"),
            "Нет доступа к контролю качества",
            403,
        )
        if ident:
            case = load(s, c, u, ident)
            case["lease"] = case["lease"] if case["assigned_to"] == u["id"] else ""
            samples = records(
                c,
                "SELECT * FROM quality_samples WHERE case_id=? ORDER BY created,id",
                (ident,),
            )
            answers = records(
                c,
                "SELECT * FROM quality_answers WHERE case_id=? ORDER BY answer_index",
                (ident,),
            )
            act = one(c, "SELECT * FROM quality_acts WHERE case_id=?", (ident,))
            for answer in answers:
                answer["value"] = json.loads(answer["value"])
                answer["evidence"] = json.loads(answer["evidence"])
            if act:
                need(
                    hashlib.sha256(act["snapshot"].encode()).hexdigest() == act["sha256"],
                    "Акт повреждён",
                    409,
                )
                act["snapshot"] = json.loads(act["snapshot"])
            doc = s.get(c, "documents", case["document_id"], u)
            return {
                "case": case,
                "samples": samples,
                "answers": answers,
                "act": act,
                "document": {
                    "id": doc["id"],
                    "number": doc["number"],
                    "status": doc["status"],
                    "version": doc["version"],
                },
            }
        queue = []
        for doc in records(
            c,
            "SELECT * FROM documents WHERE kind IN('receipt','return','order')AND status NOT IN('canceled','shipped')ORDER BY created DESC LIMIT 3000",
        ):
            if not s.visible(u, doc):
                continue
            body = json.loads(doc["body"])
            bound = bindings(c, doc, body)
            stage = (
                "inbound"
                if doc["kind"] == "receipt"
                else "return"
                if doc["kind"] == "return"
                else "packing"
            )
            if stage == "inbound":
                targets = [
                    {
                        "id": x["id"],
                        "product_id": one(
                            c,
                            "SELECT product_id FROM stock WHERE id=?",
                            (x["stock_id"],),
                        )["product_id"],
                        "quantity": qty(dec(x["quantity"]) - dec(x["reviewed"])),
                    }
                    for x in records(
                        c,
                        "SELECT * FROM receipt_qc_items WHERE document_id=? AND status IN('pending','partial')",
                        (doc["id"],),
                    )
                ]
            elif stage == "return" and doc["status"] == "review":
                targets = [
                    {
                        "id": x["product_id"],
                        "product_id": x["product_id"],
                        "quantity": str(x["total"]),
                    }
                    for x in records(
                        c,
                        "SELECT product_id,sum(CAST(quantity AS NUMERIC))AS total FROM return_scans WHERE return_id=? AND voided=0 GROUP BY product_id",
                        (doc["id"],),
                    )
                ]
            elif stage == "packing" and doc["status"] in ("picked", "consolidated"):
                targets = [
                    {
                        "id": x["product_id"],
                        "product_id": x["product_id"],
                        "quantity": str(x["total"]),
                    }
                    for x in records(
                        c,
                        "SELECT st.product_id,sum(CAST(r.quantity AS NUMERIC))AS total FROM reservations r JOIN stock st ON st.id=r.stock_id WHERE r.order_id=? GROUP BY st.product_id",
                        (doc["id"],),
                    )
                ]
            else:
                targets = []
            for item in targets:
                if item["product_id"] not in bound and stage != "inbound":
                    continue
                p = s.product(c, u, item["product_id"])
                current = one(
                    c,
                    "SELECT id,status,assigned_to,act_id FROM quality_cases WHERE document_id=? AND stage=? AND product_id=? AND target_id=? AND status NOT IN('superseded','abandoned')ORDER BY case_index DESC LIMIT 1",
                    (doc["id"], stage, p["id"], item["id"]),
                )
                if (
                    current
                    and current["status"] == "in_progress"
                    and current["assigned_to"] != u["id"]
                    and not s.permitted(u, "quality.manage")
                ):
                    continue
                try:
                    target(s, c, u, doc, stage, p["id"], item["id"])
                except Exception as exc:
                    from app.shared.errors import AppError

                    if isinstance(exc, AppError) and exc.code in (
                        "WORK_ZONE_FORBIDDEN",
                        "QC_NO_ACTUAL_GOODS",
                    ):
                        continue
                    raise
                queue.append(
                    {
                        "document_id": doc["id"],
                        "document_version": doc["version"],
                        "number": doc["number"],
                        "owner_id": doc["owner_id"],
                        "warehouse_id": doc["warehouse_id"],
                        "stage": stage,
                        "target_id": item["id"],
                        "product_id": p["id"],
                        "product_name": p["name"],
                        "sku": p["sku"],
                        "unit": p["unit"],
                        "quantity": item["quantity"],
                        "profile": bound.get(p["id"]),
                        "inspection": current,
                        "legacy_decision": not bool(bound.get(p["id"])),
                    }
                )
        cases = []
        for row in records(
            c,
            "SELECT id,document_id,owner_id,warehouse_id,stage,product_id,target_id,status,assigned_to,created,act_id,version FROM quality_cases ORDER BY created DESC LIMIT 500",
        ):
            if s.visible(u, row):
                cases.append(row)
        return {
            "queue": queue,
            "cases": cases,
            "can_inspect": s.permitted(u, "quality.inspect"),
            "can_manage": s.permitted(u, "quality.manage"),
        }


def assignees(s, user, ident):
    with s.db.connect() as c:
        u = fresh(s, c, user)
        need(
            s.permitted(u, "quality.inspect") or s.permitted(u, "quality.manage"),
            "Нет доступа",
            403,
        )
        case = load(s, c, u, ident)
        need(
            case["assigned_to"] == u["id"] or s.permitted(u, "quality.manage"),
            "Передачу оформляет исполнитель или руководитель",
            403,
        )
        items = []
        for row in records(c, "SELECT * FROM users WHERE active=1 ORDER BY name,id"):
            person = s.parse_user(row)
            if (
                not s.permitted(person, "quality.inspect")
                or not s.visible(person, case)
                or not qualifications(person, case["snapshot"]["policy"]["qualifications"])
            ):
                continue
            if (
                case["snapshot"]["policy"]["independent_inspector"]
                and person["id"] == case["snapshot"]["source_actor"]
            ):
                continue
            if any(
                not location_ok(c, person, x.get("location_id"))
                for x in case["snapshot"]["sources"]
            ):
                continue
            items.append({"id": person["id"], "name": person["name"]})
        return {"items": items}


def location_ok(c, user, ident):
    from app.modules.workforce.staff import location_allowed

    row = one(c, "SELECT warehouse_id,zone FROM locations WHERE id=?", (ident,)) if ident else None
    return not row or location_allowed(user, row)


def render_act(s, user, ident):
    from html import escape

    record = browse(s, user, ident)
    act = record["act"]
    need(act, "Акт ещё не оформлен", 409)
    body = act["snapshot"]
    e = lambda x: escape(str(x))
    labels = {
        "pass": "Годность подтверждена",
        "fail": "Несоответствие",
        "interrupted": "Проверка прервана",
    }
    rows = "".join(
        "<tr><td>"
        + e(x["product_id"])
        + "</td><td>"
        + e(x["quantity"])
        + "</td><td>"
        + e(
            json.loads(x["analytics"]).get("serial") or json.loads(x["analytics"]).get("lot") or "—"
        )
        + "</td></tr>"
        for x in body.get("samples", [])
    )
    return (
        '<!doctype html><html lang="ru"><meta charset="utf-8"><title>Акт контроля качества</title><link rel="stylesheet" href="/help/act.css"><main><h1>Акт контроля качества</h1><p>'
        + e(record["document"]["number"])
        + " · "
        + e(act["id"])
        + "</p><h2>"
        + e(labels.get(body["verdict"], body["verdict"]))
        + "</h2><p>"
        + e(body.get("reason", ""))
        + "</p><p>Исполнитель: "
        + e(act["created_by"])
        + " · "
        + e(act["created"])
        + "</p><table><thead><tr><th>Товар</th><th>Образцы</th><th>Партия / серия</th></tr></thead><tbody>"
        + rows
        + "</tbody></table><p>SHA-256: "
        + e(act["sha256"])
        + "</p><p>Акт фиксирует проверку. Складское решение применяется отдельной операцией.</p></main></html>"
    )


def serial_pool(s, user, ident):
    with s.db.connect() as c:
        u = fresh(s, c, user)
        need(s.permitted(u, "receipt.read"), "Нет доступа к поставкам", 403)
        doc = s.get(c, "documents", ident, u)
        need(doc["kind"] == "receipt", "Нужна поставка")
        rows = records(
            c,
            "SELECT product_id,serial,mark_raw,used_event_id FROM receipt_serial_pool WHERE receipt_id=? ORDER BY product_id,serial LIMIT 1001",
            (ident,),
        )
        counts = records(
            c,
            "SELECT product_id,count(*)AS total,sum(CASE WHEN used_event_id IS NULL THEN 0 ELSE 1 END)AS used FROM receipt_serial_pool WHERE receipt_id=? GROUP BY product_id",
            (ident,),
        )
        return {
            "items": rows[:1000],
            "more": len(rows) > 1000,
            "counts": counts,
            "version": doc["version"],
        }
