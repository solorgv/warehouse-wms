"""Effective access policies, delegation boundaries and custody on revocation.

Read and write resolution use the caller's current database transaction. Templates
replace the role's permissions; personal denies always win over grants.
"""

import json
from app.infrastructure.persistence.sqlite import one, records, now, uid, dumps
from app.modules.identity.roles import (
    ROLES,
    ROLE_NAMES,
    PERMISSIONS,
    CLIENT_ROLES,
    CLIENT_CEILING,
    PICK_KINDS,
    MOVE_KINDS,
)

LABELS = {
    "party.read": "Просматривать импортёров и поставщиков",
    "party.write": "Изменять импортёров и поставщиков",
    "receipt.manage": "Управлять прибытием, разгрузкой и остановкой поставки",
    "receipt.cancel": "Отменять поставку до физического поступления",
    "task.move": "Выполнять задания перемещения и размещения",
    "tsd.use": "Работать со сканируемыми сессиями ТСД",
    "tsd.supervise": "Просматривать и отменять сессии ТСД сотрудников",
    "dashboard.read": "Просматривать обзор",
    "products.read": "Просматривать товары",
    "products.write": "Изменять товары",
    "stock.read": "Просматривать остатки",
    "receipt.read": "Просматривать поставки",
    "receipt.write": "Создавать поставки",
    "receipt.post": "Проводить приёмку",
    "order.read": "Просматривать заказы",
    "order.write": "Создавать и изменять заказы",
    "order.reserve": "Резервировать и выпускать заказы",
    "order.cancel": "Отменять заказы",
    "task.read": "Просматривать задания",
    "task.execute": "Выполнять задания",
    "task.assign": "Назначать задания и подтверждать передачу",
    "task.pick": "Отбирать и обратно размещать товары",
    "task.bulk_confirm": "Подтверждать несколько единиц одним вводом",
    "pack.write": "Упаковывать и проверять ярлыки",
    "pack.override": "Подтверждать состав без отдельных сканов",
    "shipment.read": "Просматривать отгрузки",
    "shipment.write": "Передавать перевозчику",
    "parcel.receive": "Принимать готовые входящие посылки",
    "return.read": "Просматривать возвраты",
    "return.write": "Проводить возвраты",
    "inventory.read": "Просматривать инвентаризации",
    "inventory.count": "Выполнять слепой пересчёт",
    "inventory.approve": "Видеть учётное количество и утверждать пересчёт",
    "location.read": "Просматривать зоны и ячейки",
    "location.write": "Изменять ячейки",
    "move.write": "Перемещать товары",
    "quality.write": "Изменять качество и фонд",
    "kit.write": "Собирать и разбирать комплекты",
    "service.write": "Выполнять дополнительные услуги",
    "billing.read": "Просматривать начисления",
    "billing.write": "Изменять тарифы и начисления",
    "billing.close": "Закрывать расчётный период",
    "report.read": "Формировать выгрузки",
    "integration.read": "Просматривать обмен",
    "integration.write": "Настраивать обмен",
    "user.read": "Просматривать сотрудников",
    "user.write": "Создавать и изменять учётные записи",
    "access.read": "Просматривать настройки доступа",
    "access.manage": "Изменять шаблоны и персональные права",
    "organization.write": "Создавать организации и склады",
    "system.backup": "Скачивать полную резервную копию",
    "settings.read": "Просматривать настройки",
    "settings.write": "Изменять настройки",
    "audit.read": "Просматривать журнал событий",
    "claim.read": "Просматривать претензии",
    "claim.write": "Обрабатывать претензии",
    "files.read": "Читать вложения документов",
    "files.write": "Добавлять вложения",
    "media.read": "Просматривать фото и документы товаров",
    "media.write": "Добавлять фото и документы товаров",
    "media.moderate": "Архивировать чужие фотографии",
    "customer.read": "Видеть персональные данные получателя",
    "job.manage": "Управлять выгрузками других сотрудников",
    "unknown.read": "Просматривать неопознанные поступления",
    "unknown.receive": "Принимать и перемещать неопознанный товар",
    "unknown.identify": "Предлагать идентификацию товара",
    "unknown.post": "Проводить и сторнировать идентификацию",
    "unknown.assign": "Назначать владельца неопознанного товара",
    "unknown.unassigned": "Видеть неопознанный товар без владельца",
}
LABELS.update(
    {
        "receipt.close.request": "Запрашивать завершение приёмки с недостачей",
        "receipt.close.approve": "Согласовывать завершение приёмки с недостачей",
    }
)
LABELS["pack.reopen"] = "Вскрывать и переупаковывать закрытый заказ"
LABELS.update(
    {
        "trip.manage": "Планировать рейсы и создавать паллеты",
        "pallet.pack": "Собирать и проверять состав паллет",
        "pallet.reopen": "Вскрывать закрытую паллету",
        "pallet.load": "Подтверждать погрузку и разгрузку паллет",
        "trip.dispatch": "Фиксировать фактическую передачу всего рейса",
    }
)
LABELS["tsd.supervise"] = "Просматривать, передавать и отменять сессии ТСД сотрудников"
LABELS["inventory.manage"] = (
    "Планировать и отменять инвентаризацию, назначать повторный раунд и передачу области"
)
LABELS.update(
    {
        "commerce.write": "Принимать заказы торгового канала и проверенные платёжные факты",
        "commerce.manage": "Управлять заказами разных торговых подключений",
    }
)
LABELS["commerce.offline"] = "Выпускать заказы канала при отключённой онлайн-оплате"
LABELS.update(
    {
        "return.disposition.request": "Предлагать решение по товарам возврата",
        "return.disposition.approve": "Согласовывать распоряжение от имени клиента",
        "return.disposition.execute": "Исполнять распоряжения по возвратам",
        "return.disposition.authorize": "Разрешать уничтожение после согласия клиента",
    }
)
LABELS["return.disposition.reconcile"] = (
    "Независимо подтверждать сверку незавершённой обработки возврата"
)
LABELS.update(
    {
        "cluster.read": "Просматривать тележки и кластеры",
        "cluster.manage": "Регистрировать тележки и карманы",
        "cluster.plan": "Выпускать кластеры и назначать получателей",
        "cluster.execute": "Отбирать товары по карманам тележки",
        "cluster.receive": "Подтверждать получение кармана на упаковку",
        "cluster.empty": "Подтверждать пустоту карманов и закрывать тележку",
    }
)
LABELS.update(
    {
        "work.read": "Открывать своё рабочее место и очередь",
        "staff.read": "Видеть сотрудников, смены и показатели",
        "staff.manage": "Назначать отделы, зоны и допуски сотрудника",
        "staff.clock": "Начинать смену, перерывы и завершать работу",
        "staff.shift.plan": "Планировать смены сотрудников",
        "workstation.manage": "Настраивать рабочие места и отзывать устройства",
        "quality.read": "Просматривать проверки качества",
        "quality.manage": "Публиковать профили контроля качества",
        "quality.inspect": "Сканировать образцы и оформлять протокол контроля",
        "catalog.measure": "Фиксировать версионные измерения товара",
        "ops.read": "Читать опубликованные правила и инструкции",
        "ops.manage": "Публиковать типизированные поля и обязательные инструкции",
        "packing.profile.read": "Читать профили упаковки",
        "packing.profile.manage": "Публиковать профили упаковки и материалов",
        "container.manage": "Регистрировать и обслуживать многооборотную тару",
        "container.handle": "Сканировать и передавать грузовые единицы",
        "shipping.handover": "Фиксировать приём или отказ перевозчика по местам",
    }
)
ROOT_PERMISSIONS = frozenset(PERMISSIONS)

LABELS["labor.norm.manage"] = "Публиковать версии нормативов трудоёмкости"
LABELS["return.request"] = "Регистрировать возвратную посылку"


def effective(c, user):
    if not user:
        return None
    u = dict(user)
    for key in ("owners", "warehouses"):
        if isinstance(u[key], str):
            u[key] = json.loads(u[key])
    policy = one(c, "SELECT * FROM user_access WHERE user_id=?", (u["id"],))
    rights = set(ROLES.get(u["role"], set()))
    template = None
    if policy:
        if policy["template_id"]:
            template = one(c, "SELECT * FROM access_templates WHERE id=?", (policy["template_id"],))
            valid = (
                template
                and template["active"]
                and (template["audience"] == "client") == (u["role"] in CLIENT_ROLES)
            )
            if valid and template["audience"] == "client":
                valid = bool(u["owners"]) and set(u["owners"]) <= {template["owner_id"]}
            rights = set(json.loads(template["permissions"])) if valid else set()
        rights.update(json.loads(policy["grants"]))
        rights.difference_update(json.loads(policy["denies"]))
    # Client identity never inherits internal capabilities, even through bad legacy data.
    if u["role"] in CLIENT_ROLES:
        rights.intersection_update(CLIENT_CEILING)
        if not u["owners"] or not u["warehouses"]:
            rights.clear()
    from app.modules.workforce.staff import apply_profile

    rights = apply_profile(c, u, rights, has_policy=bool(policy))
    from app.modules.inventory.unit_inventory import restrict_counting_reads

    rights = restrict_counting_reads(c, u, rights)
    u["permissions"] = sorted(rights & PERMISSIONS)
    u["access_version"] = policy["version"] if policy else 0
    u["access_template_id"] = template["id"] if template else None
    return u


def contains_scope(actor, target):
    return all(
        not actor[key] or bool(target[key]) and set(target[key]) <= set(actor[key])
        for key in ("owners", "warehouses")
    )


def target_visible(actor, target):
    if not contains_scope(actor, target):
        return False
    return (
        actor["role"] not in CLIENT_ROLES
        or target["role"] in CLIENT_ROLES
        and bool(target["owners"])
    )


def target(c, s, actor, ident):
    from app.shared.errors import need

    row = one(c, "SELECT * FROM users WHERE id=?", (ident,))
    need(row, "Учётная запись не найдена", 404)
    result = effective(c, row)
    need(
        target_visible(actor, result),
        "Учётная запись вне вашей области доступа",
        403,
        "FORBIDDEN_CONTEXT",
    )
    need(
        set(result["permissions"]) <= set(actor["permissions"]),
        "Нельзя менять права сотрудника с более широкими разрешениями",
        403,
        "DELEGATION_DENIED",
    )
    return result


def template_visible(actor, t):
    if actor["role"] in CLIENT_ROLES:
        return t["audience"] == "client" and t["owner_id"] in actor["owners"]
    return not t["owner_id"] or not actor["owners"] or t["owner_id"] in actor["owners"]


def validate_rights(value):
    from app.shared.errors import need

    need(
        isinstance(value, list)
        and len(value) <= len(PERMISSIONS)
        and all(isinstance(p, str) and p in PERMISSIONS for p in value),
        "Список содержит неизвестное разрешение",
    )
    return set(value)


def guard_admin(c):
    from app.shared.errors import need

    admins = [
        effective(c, r) for r in records(c, "SELECT * FROM users WHERE role='admin'AND active=1")
    ]
    need(
        any(
            not a["owners"] and not a["warehouses"] and ROOT_PERMISSIONS <= set(a["permissions"])
            for a in admins
        ),
        "Должен остаться активный администратор с полной областью и всеми разрешениями; создайте резервного администратора перед ограничением последнего",
        409,
        "LAST_ACCESS_ADMIN",
    )


def can_execute(s, u, t):
    from app.modules.workforce.staff import task_allowed

    return bool(
        u
        and u["active"]
        and s.permitted(u, "task.execute")
        and (t["kind"] not in PICK_KINDS or s.permitted(u, "task.pick"))
        and (t["kind"] not in MOVE_KINDS or s.permitted(u, "task.move"))
        and s.visible(u, t)
        and task_allowed(s, u, t)
    )


def hold_revoked_tasks(s, c, actor, user_ids, reason):
    """Preserve scans and physical custody; a supervisor must explicitly hand over."""
    held = []
    for ident in set(user_ids):
        executor = effective(c, one(c, "SELECT * FROM users WHERE id=?", (ident,)))
        for task in records(
            c,
            "SELECT * FROM tasks WHERE assignee=? AND status IN('assigned','in_progress')",
            (ident,),
        ):
            if can_execute(s, executor, task):
                continue
            body = json.loads(task["body"])
            body["access_hold"] = {
                "previous_assignee": ident,
                "reason": reason,
                "at": now(),
            }
            c.execute(
                "UPDATE tasks SET status='held',lease='',body=?,updated=?,version=version+1 WHERE id=?",
                (dumps(body), now(), task["id"]),
            )
            s.event(
                c,
                actor,
                "task.access_hold",
                task["id"],
                task["owner_id"],
                task["warehouse_id"],
                {"previous_assignee": ident, "reason": reason},
            )
            held.append(task["id"])
    return held


def directory(s, user):
    from app.shared.errors import need
    from app.modules.identity.presentation import clean_user

    with s.db.connect() as c:
        actor = effective(c, one(c, "SELECT * FROM users WHERE id=? AND active=1", (user["id"],)))
        need(
            actor and s.permitted(actor, "access.read"),
            "Нет доступа к настройкам прав",
            403,
        )
        users = []
        for row in records(c, "SELECT * FROM users ORDER BY name,id"):
            u = effective(c, row)
            if not target_visible(actor, u):
                continue
            policy = one(c, "SELECT * FROM user_access WHERE user_id=?", (u["id"],))
            users.append(
                {
                    **clean_user(u),
                    "permissions": u["permissions"],
                    "policy": {
                        "template_id": policy["template_id"] if policy else None,
                        "grants": json.loads(policy["grants"]) if policy else [],
                        "denies": json.loads(policy["denies"]) if policy else [],
                        "version": policy["version"] if policy else 0,
                    },
                }
            )
        templates = []
        for t in records(c, "SELECT * FROM access_templates ORDER BY name,id"):
            if template_visible(actor, t):
                templates.append(
                    {
                        **t,
                        "permissions": json.loads(t["permissions"]),
                        "assigned": one(
                            c,
                            "SELECT count(*)AS total FROM user_access WHERE template_id=?",
                            (t["id"],),
                        )["total"],
                    }
                )
        ceiling = set(actor["permissions"]) & (
            CLIENT_CEILING if actor["role"] in CLIENT_ROLES else PERMISSIONS
        )
        return {
            "users": users,
            "templates": templates,
            "roles": [
                {"id": r, "name": ROLE_NAMES[r], "permissions": sorted(p)}
                for r, p in ROLES.items()
                if actor["role"] not in CLIENT_ROLES or r in CLIENT_ROLES
            ],
            "permissions": [
                {"id": p, "label": LABELS[p], "group": p.split(".")[0]}
                for p in sorted(PERMISSIONS)
                if actor["role"] not in CLIENT_ROLES or p in CLIENT_CEILING
            ],
            "grantable": sorted(ceiling),
            "can_manage": s.permitted(actor, "access.manage"),
            "can_internal_template": actor["role"] not in CLIENT_ROLES
            and not actor["owners"]
            and not actor["warehouses"],
        }


def command(s, c, u, a, d):
    from app.shared.errors import need

    if not a.startswith("access."):
        return None
    reason = str(d.get("reason", "")).strip()
    need(
        3 <= len(reason) <= 1000,
        "Укажите основание изменения прав (от 3 до 1000 знаков)",
    )
    if a == "access.template.save":
        ident = d.get("id") or uid("acl_")
        old = one(c, "SELECT * FROM access_templates WHERE id=?", (ident,))
        need(not d.get("id") or old, "Шаблон не найден", 404)
        if old:
            need(template_visible(u, old), "Шаблон вне вашей области доступа", 403)
        if old:
            assigned = [
                effective(c, row)
                for row in records(
                    c,
                    "SELECT u.* FROM users u JOIN user_access a ON a.user_id=u.id WHERE a.template_id=?",
                    (ident,),
                )
            ]
            need(
                all(target_visible(u, row) for row in assigned),
                "Шаблон назначен сотрудникам за пределами вашей области; создайте отдельную копию",
                403,
                "TEMPLATE_SCOPE",
            )
        need(
            not old or old["version"] == int(d.get("version", -1)),
            "Шаблон уже изменён",
            409,
            "VERSION_CONFLICT",
        )
        name = str(d.get("name", "")).strip()
        description = str(d.get("description", "")).strip()
        audience = d.get("audience", "internal")
        owner = d.get("owner_id") or None
        need(
            1 <= len(name) <= 120 and len(description) <= 2000,
            "Укажите название до 120 и описание до 2000 знаков",
        )
        need(audience in ("internal", "client"), "Неизвестная область шаблона")
        if old:
            need(
                audience == old["audience"] and owner == old["owner_id"],
                "Область существующего шаблона не меняется; создайте копию",
            )
        rights = validate_rights(d.get("permissions", []))
        active = int(bool(d.get("active", True)))
        if audience == "internal":
            need(
                u["role"] not in CLIENT_ROLES and not u["owners"] and not u["warehouses"],
                "Общесистемный шаблон меняет сотрудник с полной областью доступа",
                403,
            )
            need(not owner, "У внутреннего шаблона нет владельца")
        else:
            need(
                owner and one(c, "SELECT id FROM owners WHERE id=?", (owner,)),
                "Выберите владельца клиентского шаблона",
            )
            s.scope(u, owner)
            need(
                rights <= CLIENT_CEILING,
                "Клиентский шаблон содержит складские или системные права",
                403,
            )
        need(
            rights <= set(u["permissions"]),
            "Нельзя делегировать отсутствующее у вас право",
            403,
            "DELEGATION_DENIED",
        )
        if not active:
            need(
                not one(c, "SELECT user_id FROM user_access WHERE template_id=?", (ident,)),
                "Сначала переведите сотрудников на другой шаблон",
                409,
                "TEMPLATE_IN_USE",
            )
        stamp = now()
        if old:
            c.execute(
                "UPDATE access_templates SET name=?,permissions=?,description=?,active=?,version=version+1,updated=? WHERE id=?",
                (name, dumps(sorted(rights)), description, active, stamp, ident),
            )
        else:
            c.execute(
                "INSERT INTO access_templates VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    ident,
                    name,
                    audience,
                    owner,
                    dumps(sorted(rights)),
                    description,
                    active,
                    1,
                    u["id"],
                    stamp,
                    stamp,
                ),
            )
        guard_admin(c)
        affected = [
            r["user_id"]
            for r in records(c, "SELECT user_id FROM user_access WHERE template_id=?", (ident,))
        ]
        held = hold_revoked_tasks(s, c, u, affected, reason)
        s.event(
            c,
            u,
            a,
            ident,
            owner or "",
            details={
                "reason": reason,
                "before": {k: old[k] for k in ("permissions", "name", "active", "version")}
                if old
                else None,
                "permissions": sorted(rights),
                "affected_users": affected,
                "held_tasks": held,
            },
        )
        return {
            "id": ident,
            "version": old["version"] + 1 if old else 1,
            "held_tasks": held,
        }
    if a == "access.user.save":
        who = target(c, s, u, d.get("user_id"))
        old = one(c, "SELECT * FROM user_access WHERE user_id=?", (who["id"],))
        need(
            int(d.get("version", -1)) == (old["version"] if old else 0),
            "Права сотрудника уже изменены",
            409,
            "VERSION_CONFLICT",
        )
        template_id = d.get("template_id") or None
        grants = validate_rights(d.get("grants", []))
        denies = validate_rights(d.get("denies", []))
        need(
            grants <= set(u["permissions"]),
            "Нельзя выдать отсутствующее у вас право",
            403,
            "DELEGATION_DENIED",
        )
        if who["role"] in CLIENT_ROLES:
            need(grants <= CLIENT_CEILING, "Клиент не получает складские права", 403)
        if template_id:
            t = one(c, "SELECT * FROM access_templates WHERE id=?", (template_id,))
            need(
                t and t["active"] and template_visible(u, t),
                "Выберите доступный активный шаблон",
                403,
            )
            need(
                (t["audience"] == "client") == (who["role"] in CLIENT_ROLES),
                "Шаблон не соответствует типу учётной записи",
            )
            if t["audience"] == "client":
                need(
                    set(who["owners"]) <= {t["owner_id"]},
                    "Шаблон относится к другому владельцу",
                    403,
                )
        c.execute(
            "INSERT INTO user_access VALUES(?,?,?,?,?,?,?)ON CONFLICT(user_id)DO UPDATE SET template_id=excluded.template_id,grants=excluded.grants,denies=excluded.denies,version=user_access.version+1,updated_by=excluded.updated_by,updated=excluded.updated",
            (
                who["id"],
                template_id,
                dumps(sorted(grants)),
                dumps(sorted(denies)),
                1,
                u["id"],
                now(),
            ),
        )
        candidate = effective(c, one(c, "SELECT * FROM users WHERE id=?", (who["id"],)))
        need(
            set(candidate["permissions"]) <= set(who["permissions"]) | set(u["permissions"]),
            "Шаблон расширяет доступ за пределы ваших разрешений",
            403,
            "DELEGATION_DENIED",
        )
        guard_admin(c)
        held = hold_revoked_tasks(s, c, u, [who["id"]], reason)
        s.event(
            c,
            u,
            a,
            who["id"],
            who["owners"][0] if len(who["owners"]) == 1 else "",
            details={
                "reason": reason,
                "before": {
                    "template_id": old["template_id"],
                    "grants": json.loads(old["grants"]),
                    "denies": json.loads(old["denies"]),
                    "version": old["version"],
                }
                if old
                else None,
                "template_id": template_id,
                "grants": sorted(grants),
                "denies": sorted(denies),
                "effective": candidate["permissions"],
                "held_tasks": held,
            },
        )
        return {
            "id": who["id"],
            "version": candidate["access_version"],
            "permissions": candidate["permissions"],
            "held_tasks": held,
        }
    return None


LABELS["container.read"] = "Просматривать иерархию и историю грузовых единиц"

LABELS["receipt.serials.write"] = "Объявлять экземпляры и полные коды ожидаемой поставки"
