"""Department capabilities, scoped stations, real clock intervals and custody.

The device cookie authenticates a browser at an approved workstation. It is not
hardware attestation. All required shift/device/qualification checks run again
inside the business transaction, never from a browser-supplied station ID.
"""

import json, hashlib, secrets, re
from datetime import datetime, timedelta, timezone, date
from app.infrastructure.persistence.sqlite import (
    one,
    records,
    dumps,
    uid,
    now,
    current_connection,
)
from app.shared.errors import need
from app.modules.identity.roles import CLIENT_ROLES

DEPARTMENTS = {
    "administration": ("Управление системой", None),
    "supervision": ("Управление сменой", None),
    "customer": ("Клиентский кабинет", None),
    "operations": (
        "Операционный офис",
        {
            "dashboard",
            "order",
            "receipt.read",
            "receipt.write",
            "receipt.manage",
            "receipt.cancel",
            "receipt.close",
            "shipment.read",
            "return",
            "claim",
            "files",
            "media",
            "products.read",
            "stock.read",
            "location.read",
            "task.read",
            "task.assign",
            "report",
            "unknown.read",
            "tsd.use",
            "cluster.read",
            "cluster.plan",
            "customer.read",
            "party.read",
            "work",
            "staff.clock",
        },
    ),
    "inbound": (
        "Приёмка",
        {
            "dashboard",
            "products.read",
            "stock.read",
            "location.read",
            "receipt.read",
            "receipt.post",
            "receipt.close.request",
            "task.read",
            "task.execute",
            "task.move",
            "files",
            "media",
            "unknown.read",
            "unknown.receive",
            "unknown.post",
            "unknown.unassigned",
            "parcel.receive",
            "order.read",
            "tsd.use",
            "work",
            "staff.clock",
        },
    ),
    "quality": (
        "Контроль качества",
        {
            "dashboard",
            "quality",
            "products.read",
            "catalog.measure",
            "stock.read",
            "location.read",
            "receipt.read",
            "return",
            "order.read",
            "claim",
            "files",
            "media",
            "ops.read",
            "tsd.use",
            "work",
            "staff.clock",
        },
    ),
    "picking": (
        "Комплектация",
        {
            "dashboard",
            "products.read",
            "stock.read",
            "location.read",
            "task.read",
            "task.execute",
            "task.pick",
            "task.move",
            "order.read",
            "cluster.read",
            "cluster.execute",
            "cluster.empty",
            "media.read",
            "tsd.use",
            "work",
            "staff.clock",
        },
    ),
    "packing": (
        "Упаковка",
        {
            "dashboard",
            "products.read",
            "stock.read",
            "location.read",
            "order.read",
            "task.read",
            "task.execute",
            "pack",
            "packing",
            "pallet.pack",
            "shipment.read",
            "cluster.read",
            "cluster.receive",
            "cluster.empty",
            "files.read",
            "media.read",
            "media.write",
            "tsd.use",
            "work",
            "staff.clock",
            "container.handle",
            "container.read",
        },
    ),
    "shipping": (
        "Отгрузка",
        {
            "dashboard",
            "products.read",
            "stock.read",
            "location.read",
            "order.read",
            "task.read",
            "task.execute",
            "shipment",
            "shipping",
            "pallet",
            "trip",
            "cluster.read",
            "cluster.empty",
            "files.read",
            "media.read",
            "customer.read",
            "tsd.use",
            "work",
            "staff.clock",
            "container.handle",
            "container.read",
        },
    ),
    "inventory": (
        "Инвентаризация",
        {
            "media.write",
            "container.read",
            "dashboard",
            "products.read",
            "location.read",
            "inventory",
            "task.read",
            "task.execute",
            "media.read",
            "tsd.use",
            "work",
            "staff.clock",
        },
    ),
    "catalog": (
        "Товары и технология",
        {
            "labor.norm.manage",
            "receipt.read",
            "receipt.serials.write",
            "dashboard",
            "products",
            "catalog",
            "location",
            "stock.read",
            "kit",
            "settings",
            "service",
            "files",
            "media",
            "ops",
            "quality.read",
            "packing.profile",
            "container.manage",
            "container.read",
            "work",
            "staff.clock",
        },
    ),
    "billing": (
        "Расчёты",
        {
            "dashboard",
            "products.read",
            "billing",
            "report",
            "files.read",
            "work",
            "staff.clock",
        },
    ),
    "integrations": (
        "Обмен и интеграции",
        {
            "dashboard",
            "products.read",
            "order.read",
            "receipt.read",
            "integration",
            "settings.read",
            "audit.read",
            "commerce",
            "work",
            "staff.clock",
        },
    ),
    "audit": ("Аудит", None),
}
DEFAULTS = {
    "admin": "administration",
    "chief": "supervision",
    "owner": "customer",
    "client_operator": "customer",
    "client_viewer": "customer",
    "manager": "operations",
    "operator": "operations",
    "receiver": "inbound",
    "quality": "quality",
    "picker": "picking",
    "packer": "packing",
    "loader": "shipping",
    "counter": "inventory",
    "technologist": "catalog",
    "finance": "billing",
    "integrator": "integrations",
    "auditor": "audit",
}
PAGES = {
    "administration": None,
    "supervision": None,
    "audit": None,
    "customer": [
        "dashboard",
        "orders",
        "receipts",
        "returns",
        "products",
        "stock",
        "locations",
        "unknown",
        "claims",
        "billing",
        "reports",
        "users",
        "access",
    ],
    "operations": [
        "work",
        "orders",
        "receipts",
        "returns",
        "tasks",
        "clusters",
        "unknown",
        "claims",
        "reports",
    ],
    "inbound": ["work", "receipts", "unknown", "products"],
    "quality": ["work", "quality", "returns", "disposition", "products"],
    "picking": ["work", "tasks", "clusters", "products"],
    "packing": ["work", "packing", "clusters", "shipping", "products", "containers"],
    "shipping": ["work", "handover", "shipping", "containers", "products"],
    "inventory": ["work", "inventory", "unit-inventory", "tasks", "products"],
    "catalog": [
        "work",
        "receipts",
        "products",
        "quality",
        "policies",
        "containers",
        "locations",
        "kits",
        "settings",
    ],
    "billing": ["work", "billing", "reports"],
    "integrations": ["work", "integrations", "audit", "settings"],
}
PHYSICAL_PREFIXES = (
    "unit_inventory.",
    "task.",
    "tsd.",
    "cluster.",
    "disposition.",
    "inventory.round.",
    "inventory.scan",
    "inventory.location.",
    "quality.inspection.",
    "quality.sample.",
    "instruction.complete",
    "instruction.place",
    "instruction.unplace",
    "instruction.print.prepare",
    "container.",
    "shipment.handover.",
    "shipment.refusal.",
)
PHYSICAL_ACTIONS = {
    "receipt.start",
    "receipt.post",
    "receipt.qc",
    "parcel.arrive",
    "order.pack",
    "parcel.verify",
    "order.ship",
    "trip.dispatch",
    "pallet.add",
    "pallet.close_scan",
    "pallet.close",
    "pallet.load",
    "pallet.unload",
    "stock.move",
    "stock.quality",
    "stock.long",
    "stock.restore",
    "return.arrive",
    "return.open",
    "return.scan",
    "return.scan.void",
    "return.submit",
    "return.post",
    "kit.assemble",
    "kit.disassemble",
    "catalog.measure",
}


def checked_version(value):
    need(
        not isinstance(value, bool) and str(value).isdigit(),
        "Нужна версия записи",
        400,
        "INVALID_VERSION",
    )
    return int(value)


def parsed_time(value):
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        need(t.tzinfo is not None, "Укажите время с часовым поясом")
        return t.astimezone(timezone.utc)
    except (ValueError, TypeError):
        need(False, "Время должно содержать дату и часовой пояс")


def apply_profile(c, user, rights, has_policy=False):
    row = one(c, "SELECT * FROM staff_profiles WHERE user_id=?", (user["id"],))
    deps = json.loads(row["departments"]) if row else [DEFAULTS.get(user["role"], "operations")]
    # Existing explicit ACL templates retain their semantics. Without an assigned
    # work profile the navigation follows real capabilities, not an old job title.
    if (
        has_policy
        and not row
        and user["role"] not in CLIENT_ROLES
        and user["role"] not in ("admin", "chief", "auditor")
    ):
        inferred = []
        for permission, dept in [
            ("receipt.post", "inbound"),
            ("quality.write", "quality"),
            ("quality.inspect", "quality"),
            ("pack.write", "packing"),
            ("shipment.write", "shipping"),
            ("inventory.count", "inventory"),
            ("task.pick", "picking"),
            ("products.write", "catalog"),
            ("billing.write", "billing"),
            ("integration.write", "integrations"),
            ("commerce.write", "integrations"),
            ("order.write", "operations"),
            ("return.write", "quality"),
        ]:
            if permission in rights and dept not in inferred:
                inferred.append(dept)
        if inferred:
            deps = inferred
    ceilings = [DEPARTMENTS[x][1] for x in deps if x in DEPARTMENTS]
    if row and ceilings and all(x is not None for x in ceilings):
        allowed = set().union(*ceilings)
        rights = {
            p
            for p in rights
            if any(p == prefix or p.startswith(prefix + ".") for prefix in allowed)
        }
    user["work_profile"] = {
        "departments": deps,
        "department_names": [DEPARTMENTS[x][0] for x in deps],
        "zones": json.loads(row["zones"]) if row else [],
        "qualifications": json.loads(row["qualifications"]) if row else {},
        "require_shift": bool(row["require_shift"]) if row else False,
        "require_device": bool(row["require_device"]) if row else False,
        "version": row["version"] if row else 0,
    }
    return rights


def location_allowed(user, location):
    zones = user.get("work_profile", {}).get("zones", [])
    return not zones or any(
        x["warehouse_id"] == location["warehouse_id"] and x["zone"] == location["zone"]
        for x in zones
    )


def guard_location(c, user, ident):
    if not ident:
        return
    loc = one(c, "SELECT warehouse_id,zone FROM locations WHERE id=?", (ident,))
    need(
        not loc or location_allowed(user, loc),
        "Адрес находится за пределами рабочих зон сотрудника",
        403,
        "WORK_ZONE_FORBIDDEN",
    )


def qualifications(user, required):
    assigned = user.get("work_profile", {}).get("qualifications", {})
    return all(
        code in assigned and (not assigned[code] or assigned[code] >= date.today().isoformat())
        for code in required
    )


def trusted_station(c, user):
    token = user.get("_work_device_hash")
    if not token:
        return None
    row = one(
        c,
        "SELECT s.*,d.id AS device_id FROM work_devices d JOIN work_stations s ON s.id=d.station_id WHERE d.token_hash=? AND d.revoked=0 AND d.expires>? AND s.active=1",
        (token, now()),
    )
    if not row:
        return None
    if user["warehouses"] and row["warehouse_id"] not in user["warehouses"]:
        return None
    if not set(json.loads(row["departments"])) & set(user["work_profile"]["departments"]):
        return None
    if not qualifications(user, json.loads(row["qualifications"])):
        return None
    loc = one(c, "SELECT warehouse_id,zone FROM locations WHERE id=?", (row["location_id"],))
    return row if location_allowed(user, loc) else None


def action_departments(c, action, data):
    if action == "storage.return_to_source":
        task = one(
            c,
            "SELECT id FROM tasks WHERE document_id=? AND status NOT IN('completed','canceled')",
            (data.get("id"),),
        )
        return action_departments(c, "task.scan", {"id": task["id"] if task else ""})
    if action.startswith("quality."):
        return {"quality"}
    if action == "catalog.measure":
        return {"quality", "catalog"}
    if action.startswith("receipt.") or action.startswith(
        ("unknown.receive", "unknown.post", "parcel.arrive", "parcel.receive")
    ):
        return {"inbound"} if action != "receipt.qc" else {"quality"}
    if action.startswith(("return.", "disposition.")):
        return {"quality", "inbound"}
    if action.startswith(
        ("order.pack", "parcel.verify", "instruction.", "tsd.pack.", "tsd.place.")
    ):
        return {"packing"}
    if action.startswith(("order.ship", "trip.", "pallet.", "shipment.handover.")):
        return {"shipping", "packing"} if action.startswith("pallet.pack") else {"shipping"}
    if action.startswith(("unit_inventory.", "inventory.", "tsd.inventory.")):
        return {"inventory"}
    if action.startswith("cluster."):
        return (
            {"packing"}
            if action.startswith("cluster.receive")
            else {"picking", "packing"}
            if action.startswith("cluster.empty")
            else {"picking"}
        )
    if action.startswith("task."):
        row = one(c, "SELECT kind FROM tasks WHERE id=?", (data.get("id"),))
        if row:
            return (
                {"picking"}
                if row["kind"] in ("pick", "reverse")
                else {"inbound", "picking", "inventory", "packing", "shipping"}
            )
    if action.startswith("tsd."):
        kind = data.get("kind")
        row = one(c, "SELECT kind FROM scan_sessions WHERE id=?", (data.get("id"),))
        if row:
            kind = row["kind"]
        return (
            {"packing"}
            if kind == "packing"
            else {"inbound"}
            if kind == "receipt"
            else {"inventory"}
            if kind == "inventory"
            else set()
        )
    return set()


def guard_action(s, c, user, action, data):
    if (
        action != "storage.return_to_source"
        and action not in PHYSICAL_ACTIONS
        and not action.startswith(PHYSICAL_PREFIXES)
    ):
        return
    user["_work_command"] = True
    profile = user["work_profile"]
    clock = one(c, "SELECT * FROM work_clocks WHERE user_id=? AND ended_at=''", (user["id"],))
    if profile["require_shift"]:
        need(
            clock and clock["state"] == "working",
            "Начните или возобновите рабочую смену",
            409,
            "WORK_SHIFT_REQUIRED",
        )
    station = trusted_station(c, user)
    required_departments = action_departments(c, action, data)
    if station and required_departments:
        need(
            bool(set(json.loads(station["departments"])) & required_departments),
            "На этом посту нельзя выполнять операцию другого отдела",
            403,
            "WORK_STATION_OPERATION",
        )
    if profile["require_device"]:
        need(
            station,
            "Подключите одобренное рабочее место. Устройство могло быть отозвано или допуск истёк.",
            403,
            "WORK_DEVICE_REQUIRED",
        )
    if clock:
        need(
            clock["state"] == "working",
            "Во время перерыва или ожидания физические операции заблокированы",
            409,
            "WORK_CLOCK_PAUSED",
        )
        target_wh = data.get("warehouse_id")
        if target_wh:
            need(
                target_wh == clock["warehouse_id"],
                "Операция относится к другому складу смены",
                403,
                "WORK_SHIFT_WAREHOUSE",
            )
        if clock["shift_id"]:
            shift_department = one(
                c, "SELECT department FROM work_shifts WHERE id=?", (clock["shift_id"],)
            )
            need(
                not required_departments
                or shift_department
                and shift_department["department"] in required_departments,
                "Операция относится к другому отделу назначенной смены",
                403,
                "WORK_SHIFT_DEPARTMENT",
            )
        if profile["require_shift"] and clock["shift_id"]:
            shift = one(
                c,
                "SELECT * FROM work_shifts WHERE id=? AND status='planned'",
                (clock["shift_id"],),
            )
            need(
                shift and shift["start_at"] <= now() < shift["end_at"],
                "Плановая смена закончилась. Нужны продление или передача работы.",
                409,
                "SHIFT_TIME_WINDOW",
            )
    if station and data.get("warehouse_id"):
        need(
            station["warehouse_id"] == data["warehouse_id"],
            "Рабочее место относится к другому складу",
            403,
            "WORK_DEVICE_WAREHOUSE",
        )
    user["_work_warehouse"] = (
        clock["warehouse_id"] if clock else station["warehouse_id"] if station else None
    )
    for key in ("location_id", "source_location_id", "destination_id"):
        guard_location(c, user, data.get(key))
    for line in data.get("lines", []) if isinstance(data.get("lines"), list) else []:
        if isinstance(line, dict):
            guard_location(c, user, line.get("location_id"))


def has_custody(c, user):
    if one(
        c,
        "SELECT i.id FROM unit_inventories i JOIN documents d ON d.id=i.id WHERE i.custodian_id=? AND d.status NOT IN('completed','canceled')",
        (user["id"],),
    ):
        return True
    if one(
        c,
        "SELECT id FROM tasks WHERE assignee=? AND status IN('in_progress','held')",
        (user["id"],),
    ):
        return True
    if one(
        c,
        "SELECT id FROM scan_sessions WHERE user_id=? AND status='open'",
        (user["id"],),
    ):
        return True
    if one(
        c,
        "SELECT r.return_id FROM return_cases r JOIN documents d ON d.id=r.return_id WHERE r.received_by=? AND d.status IN('arrived','receiving','identification')",
        (user["id"],),
    ):
        return True
    if one(
        c,
        "SELECT document_id FROM pick_clusters WHERE assignee=? AND active=1 AND lease<>''",
        (user["id"],),
    ):
        return True
    if one(
        c,
        "SELECT id FROM carrier_handovers WHERE assigned_to=? AND status='open'",
        (user["id"],),
    ):
        return True
    if one(
        c,
        "SELECT id FROM quality_cases WHERE assigned_to=? AND status='in_progress'",
        (user["id"],),
    ):
        return True
    return False


def pair(s, user, code):
    with s.db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        actor = s.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (user["id"],)))
        need(
            actor and s.permitted(actor, "work.read"),
            "Нет доступа к рабочему месту",
            403,
        )
        need(isinstance(code, str) and 16 <= len(code) <= 100, "Введите код подключения")
        challenge = one(
            c,
            "SELECT * FROM work_pairings WHERE code_hash=?",
            (hashlib.sha256(code.encode()).hexdigest(),),
        )
        need(
            challenge and not challenge["used_device_id"] and challenge["expires"] > now(),
            "Код истёк или уже использован",
            409,
            "WORK_PAIR_EXPIRED",
        )
        station = one(
            c,
            "SELECT * FROM work_stations WHERE id=? AND active=1",
            (challenge["station_id"],),
        )
        need(station, "Рабочее место отключено", 403)
        s.scope(actor, warehouse=station["warehouse_id"])
        need(
            set(json.loads(station["departments"])) & set(actor["work_profile"]["departments"]),
            "Рабочее место предназначено для другого отдела",
            403,
            "WORK_DEPARTMENT_FORBIDDEN",
        )
        guard_location(c, actor, station["location_id"])
        need(
            qualifications(actor, json.loads(station["qualifications"])),
            "Нет действующего допуска к рабочему месту",
            403,
            "WORK_QUALIFICATION_REQUIRED",
        )
        token = secrets.token_urlsafe(32)
        ident = uid("device_")
        expiry = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(timespec="seconds")
        c.execute(
            "INSERT INTO work_devices(id,station_id,token_hash,issued_by,created,expires)VALUES(?,?,?,?,?,?)",
            (
                ident,
                station["id"],
                hashlib.sha256(token.encode()).hexdigest(),
                actor["id"],
                now(),
                expiry,
            ),
        )
        c.execute(
            "UPDATE work_pairings SET used_device_id=? WHERE id=?",
            (ident, challenge["id"]),
        )
        s.event(
            c,
            actor,
            "work.device.pair",
            ident,
            warehouse=station["warehouse_id"],
            details={"station_id": station["id"]},
        )
        return token, {
            "ok": True,
            "device_id": ident,
            "station_name": station["name"],
            "expires": expiry,
        }


def ensure_no_overlap(c, members, start, end, exclude=None):
    for row in records(
        c,
        "SELECT id,members FROM work_shifts WHERE status='planned'AND start_at<? AND end_at>?",
        (end, start),
    ):
        if row["id"] != exclude:
            need(
                not set(members) & set(json.loads(row["members"])),
                "У сотрудника пересекающиеся смены",
                409,
                "SHIFT_OVERLAP",
            )


def command(s, c, u, action, d):
    if action == "staff.profile.save":
        target = s.parse_user(one(c, "SELECT * FROM users WHERE id=?", (d.get("user_id"),)))
        need(target, "Сотрудник не найден", 404)
        need(
            target["role"] not in CLIENT_ROLES,
            "Внутренний рабочий профиль не назначается клиентскому кабинету",
            403,
        )
        from app.modules.identity.access import (
            contains_scope,
            guard_admin,
            hold_revoked_tasks,
        )

        need(
            contains_scope(u, target),
            "Сотрудник находится вне вашей области",
            403,
            "FORBIDDEN_CONTEXT",
        )
        old = one(c, "SELECT * FROM staff_profiles WHERE user_id=?", (target["id"],))
        need(
            checked_version(d.get("version", 0)) == (old["version"] if old else 0),
            "Профиль сотрудника изменился",
            409,
            "VERSION_CONFLICT",
        )
        deps = d.get("departments", [])
        need(
            isinstance(deps, list)
            and 1 <= len(deps) <= 8
            and len(set(deps)) == len(deps)
            and all(x in DEPARTMENTS and x != "customer" for x in deps),
            "Выберите рабочие отделы",
        )
        zones = d.get("zones", [])
        need(isinstance(zones, list) and len(zones) <= 200, "Слишком много зон")
        for zone in zones:
            need(
                isinstance(zone, dict)
                and set(zone) == {"warehouse_id", "zone"}
                and isinstance(zone["zone"], str),
                "Некорректная зона",
            )
            s.scope(u, warehouse=zone["warehouse_id"])
            need(
                one(
                    c,
                    "SELECT id FROM locations WHERE warehouse_id=? AND zone=?",
                    (zone["warehouse_id"], zone["zone"]),
                ),
                "Зона не найдена",
            )
            need(
                not target["warehouses"] or zone["warehouse_id"] in target["warehouses"],
                "Зона за пределами складов сотрудника",
            )
        quals = d.get("qualifications", {})
        need(isinstance(quals, dict) and len(quals) <= 100, "Некорректные допуски")
        for key, until in quals.items():
            need(
                re.fullmatch(r"[a-zA-Z0-9_-]{2,80}", key) and isinstance(until, str),
                "Код допуска: 2–80 латинских букв/цифр",
            )
            date.fromisoformat(until) if until else None
        why = str(d.get("reason", "")).strip()
        need(3 <= len(why) <= 2000, "Укажите основание изменения")
        values = (
            dumps(deps),
            dumps(zones),
            dumps(quals),
            int(d.get("require_shift") is True),
            int(d.get("require_device") is True),
            u["id"],
            now(),
        )
        if old:
            c.execute(
                "UPDATE staff_profiles SET departments=?,zones=?,qualifications=?,require_shift=?,require_device=?,updated_by=?,updated=?,version=version+1 WHERE user_id=?",
                values + (target["id"],),
            )
        else:
            c.execute(
                "INSERT INTO staff_profiles(departments,zones,qualifications,require_shift,require_device,updated_by,updated,user_id)VALUES(?,?,?,?,?,?,?,?)",
                values + (target["id"],),
            )
        guard_admin(c)
        held = hold_revoked_tasks(s, c, u, [target["id"]], why)
        s.event(
            c,
            u,
            action,
            target["id"],
            details={
                "reason": why,
                "departments": deps,
                "zones": zones,
                "qualifications": quals,
                "held_tasks": held,
            },
        )
        return {"id": target["id"], "held_tasks": held}
    if action == "work.station.save":
        location = s.get(c, "locations", d.get("location_id"), u)
        need(location["kind"] != "virtual", "Выберите физический адрес")
        ident = d.get("id") or uid("station_")
        old = one(c, "SELECT * FROM work_stations WHERE id=?", (ident,))
        need(not d.get("id") or old, "Рабочее место не найдено", 404)
        if old:
            s.scope(u, warehouse=old["warehouse_id"])
            need(
                checked_version(d.get("version", 0)) == old["version"],
                "Рабочее место изменилось",
                409,
                "VERSION_CONFLICT",
            )
            need(
                d.get("physical_confirmed") is True and len(str(d.get("reason", "")).strip()) >= 3,
                "Подтвердите физическое изменение поста и его основание",
            )
        deps = d.get("departments", [])
        need(
            isinstance(deps, list)
            and deps
            and all(
                x in DEPARTMENTS and x not in ("administration", "audit", "customer") for x in deps
            ),
            "Укажите рабочие отделы",
        )
        required = d.get("qualifications", [])
        need(
            isinstance(required, list)
            and all(
                isinstance(x, str) and re.fullmatch(r"[a-zA-Z0-9_-]{2,80}", x) for x in required
            ),
            "Некорректные допуски",
        )
        name = str(d.get("name", "")).strip()
        code = str(d.get("code", "")).strip()
        need(
            2 <= len(name) <= 150 and 2 <= len(code) <= 100,
            "Укажите название и код рабочего места",
        )
        values = (
            location["id"],
            location["warehouse_id"],
            code,
            name,
            dumps(deps),
            dumps(required),
            int(d.get("active", True) is True),
            now(),
        )
        if old:
            c.execute(
                "UPDATE work_stations SET location_id=?,warehouse_id=?,code=?,name=?,departments=?,qualifications=?,active=?,updated=?,version=version+1 WHERE id=?",
                values + (ident,),
            )
        else:
            c.execute(
                "INSERT INTO work_stations(location_id,warehouse_id,code,name,departments,qualifications,active,updated,id)VALUES(?,?,?,?,?,?,?,?,?)",
                values + (ident,),
            )
        s.event(
            c,
            u,
            action,
            ident,
            warehouse=location["warehouse_id"],
            details={"code": code},
        )
        return {"id": ident}
    if action == "work.station.pairing":
        station = one(c, "SELECT * FROM work_stations WHERE id=? AND active=1", (d.get("id"),))
        need(station, "Рабочее место не найдено", 404)
        s.scope(u, warehouse=station["warehouse_id"])
        code = secrets.token_urlsafe(18)
        expires = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat(timespec="seconds")
        ident = uid("pair_")
        c.execute(
            "INSERT INTO work_pairings(id,station_id,code_hash,expires,created_by,created)VALUES(?,?,?,?,?,?)",
            (
                ident,
                station["id"],
                hashlib.sha256(code.encode()).hexdigest(),
                expires,
                u["id"],
                now(),
            ),
        )
        s.event(
            c,
            u,
            action,
            station["id"],
            warehouse=station["warehouse_id"],
            details={"expires": expires},
        )
        return {
            "id": ident,
            "code": code,
            "expires": expires,
            "station_name": station["name"],
        }
    if action == "work.device.revoke":
        device = one(
            c,
            "SELECT d.id,s.warehouse_id FROM work_devices d JOIN work_stations s ON s.id=d.station_id WHERE d.id=?",
            (d.get("id"),),
        )
        need(device, "Устройство не найдено", 404)
        s.scope(u, warehouse=device["warehouse_id"])
        need(len(str(d.get("reason", "")).strip()) >= 3, "Укажите причину отзыва")
        c.execute(
            "UPDATE work_devices SET revoked=1,revoked_by=?,revoked_at=? WHERE id=?",
            (u["id"], now(), device["id"]),
        )
        s.event(
            c,
            u,
            action,
            device["id"],
            warehouse=device["warehouse_id"],
            details={"reason": d["reason"]},
        )
        return {"id": device["id"]}
    if action in ("staff.shift.extend", "staff.shift.cancel"):
        shift = one(c, "SELECT * FROM work_shifts WHERE id=?", (d.get("id"),))
        need(shift, "Смена не найдена", 404)
        s.scope(u, warehouse=shift["warehouse_id"])
        need(
            checked_version(d.get("version", 0)) == shift["version"],
            "Смена изменена",
            409,
            "VERSION_CONFLICT",
        )
        why = str(d.get("reason", "")).strip()
        need(3 <= len(why) <= 1000, "Укажите основание")
        need(shift["status"] == "planned", "Смена отменена", 409)
        if action.endswith("extend"):
            end = parsed_time(d.get("end_at"))
            need(
                parsed_time(shift["end_at"])
                < end
                <= parsed_time(shift["start_at"]) + timedelta(hours=18),
                "Продление только вперёд, суммарно до 18 часов",
            )
            ensure_no_overlap(
                c,
                json.loads(shift["members"]),
                shift["start_at"],
                end.isoformat(timespec="seconds"),
                shift["id"],
            )
            c.execute(
                "UPDATE work_shifts SET end_at=?,version=version+1 WHERE id=?",
                (end.isoformat(timespec="seconds"), shift["id"]),
            )
        else:
            need(
                not one(
                    c,
                    "SELECT id FROM work_clocks WHERE shift_id=? AND ended_at=''",
                    (shift["id"],),
                ),
                "Сначала завершите активные интервалы сотрудников",
                409,
                "SHIFT_HAS_OPEN_CLOCKS",
            )
            c.execute(
                "UPDATE work_shifts SET status='canceled',version=version+1 WHERE id=?",
                (shift["id"],),
            )
        s.event(
            c,
            u,
            action,
            shift["id"],
            warehouse=shift["warehouse_id"],
            details={
                "reason": why,
                "previous_end_at": shift["end_at"],
                "new_end_at": d.get("end_at"),
            },
        )
        return {"id": shift["id"]}
    if action == "staff.shift.plan":
        wh = d.get("warehouse_id")
        s.scope(u, warehouse=wh)
        need(one(c, "SELECT id FROM warehouses WHERE id=?", (wh,)), "Склад не найден")
        dep = d.get("department")
        need(
            dep in DEPARTMENTS and dep not in ("customer", "administration", "audit"),
            "Выберите отдел",
        )
        start = parsed_time(d.get("start_at"))
        end = parsed_time(d.get("end_at"))
        need(
            timedelta(minutes=1) <= end - start <= timedelta(hours=18),
            "Смена длится от минуты до 18 часов",
        )
        members = d.get("members", [])
        need(
            isinstance(members, list)
            and 1 <= len(members) <= 1000
            and len(set(members)) == len(members),
            "Выберите сотрудников",
        )
        for ident in members:
            person = s.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (ident,)))
            need(person and person["role"] not in CLIENT_ROLES, "Сотрудник недоступен")
            from app.modules.identity.access import contains_scope

            need(
                contains_scope(u, person),
                "Сотрудник находится вне вашей области",
                403,
                "FORBIDDEN_CONTEXT",
            )
            s.scope(u, warehouse=wh)
            need(
                not person["warehouses"] or wh in person["warehouses"],
                "Склад недоступен сотруднику",
            )
            need(
                dep in person["work_profile"]["departments"],
                "Отдел не назначен сотруднику",
            )
            ensure_no_overlap(
                c,
                [ident],
                start.isoformat(timespec="seconds"),
                end.isoformat(timespec="seconds"),
            )
        name = str(d.get("name", "")).strip()
        need(2 <= len(name) <= 150, "Укажите название")
        ident = uid("shift_")
        c.execute(
            "INSERT INTO work_shifts(id,warehouse_id,name,department,start_at,end_at,members,created_by,created)VALUES(?,?,?,?,?,?,?,?,?)",
            (
                ident,
                wh,
                name,
                dep,
                start.isoformat(timespec="seconds"),
                end.isoformat(timespec="seconds"),
                dumps(members),
                u["id"],
                now(),
            ),
        )
        s.event(c, u, action, ident, warehouse=wh, details={"members": members})
        return {"id": ident}
    if action.startswith("work.clock."):
        clock = one(c, "SELECT * FROM work_clocks WHERE user_id=? AND ended_at=''", (u["id"],))
        state = action.rsplit(".", 1)[-1]
        at = now()
        why = str(d.get("reason", "")).strip()
        if state == "start":
            need(not clock, "Смена уже начата", 409, "CLOCK_ALREADY_OPEN")
            wh = d.get("warehouse_id")
            s.scope(u, warehouse=wh)
            need(one(c, "SELECT id FROM warehouses WHERE id=?", (wh,)), "Выберите склад")
            station = trusted_station(c, u)
            if u["work_profile"]["require_device"]:
                need(
                    station and station["warehouse_id"] == wh,
                    "Подключите разрешённое рабочее место",
                    403,
                    "WORK_DEVICE_REQUIRED",
                )
            shift = (
                one(
                    c,
                    "SELECT * FROM work_shifts WHERE id=? AND status='planned'",
                    (d.get("shift_id"),),
                )
                if d.get("shift_id")
                else None
            )
            if u["work_profile"]["require_shift"]:
                need(shift, "Выберите назначенную смену", 409, "WORK_SHIFT_REQUIRED")
            if shift:
                need(
                    u["id"] in json.loads(shift["members"])
                    and shift["warehouse_id"] == wh
                    and shift["department"] in u["work_profile"]["departments"],
                    "Смена не назначена сотруднику",
                    403,
                )
                need(
                    parsed_time(shift["start_at"]) - timedelta(minutes=15)
                    <= parsed_time(at)
                    < parsed_time(shift["end_at"]),
                    "Смена ещё не началась или уже закончилась",
                    409,
                    "SHIFT_TIME_WINDOW",
                )
            ident = uid("clock_")
            c.execute(
                "INSERT INTO work_clocks(id,user_id,shift_id,warehouse_id,station_id,state,start_at,segment_at)VALUES(?,?,?,?,?,?,?,?)",
                (
                    ident,
                    u["id"],
                    shift["id"] if shift else None,
                    wh,
                    station["id"] if station else None,
                    "working",
                    at,
                    at,
                ),
            )
        else:
            need(clock, "Сначала начните смену", 409, "CLOCK_NOT_OPEN")
            need(
                checked_version(d.get("version", 0)) == clock["version"],
                "Состояние смены изменилось",
                409,
                "VERSION_CONFLICT",
            )
            need(
                state in ("pause", "wait", "resume", "end"),
                "Неизвестное действие смены",
            )
            next_state = {
                "pause": "pause",
                "wait": "waiting",
                "resume": "working",
                "end": "closed",
            }[state]
            need(next_state != clock["state"], "Состояние уже выбрано", 409)
            if state in ("pause", "wait"):
                need(3 <= len(why) <= 1000, "Укажите причину перерыва или ожидания")
            if state == "end":
                need(
                    not has_custody(c, u),
                    "Сначала завершите или физически передайте активные задания и товары",
                    409,
                    "WORK_CUSTODY_OPEN",
                )
            c.execute(
                "INSERT INTO work_intervals VALUES(?,?,?,?,?,?,?)",
                (
                    uid("interval_"),
                    clock["id"],
                    u["id"],
                    clock["state"],
                    clock["segment_at"],
                    at,
                    why,
                ),
            )
            c.execute(
                "UPDATE work_clocks SET state=?,segment_at=?,ended_at=?,version=version+1 WHERE id=?",
                (next_state, at, at if state == "end" else "", clock["id"]),
            )
            ident = clock["id"]
            wh = clock["warehouse_id"]
        s.event(c, u, action, ident, warehouse=wh, details={"reason": why})
        return {"id": ident, "state": "working" if state == "start" else next_state}
    need(False, "Неизвестная операция персонала")


def task_allowed(s, user, task):
    zones = user.get("work_profile", {}).get("zones", [])
    if not zones:
        return True
    body = json.loads(task["body"]) if isinstance(task["body"], str) else task["body"]
    c = current_connection(s.db)
    if not c:
        with s.db.connect() as connection:
            return task_locations_allowed(connection, user, body)
    return task_locations_allowed(c, user, body)


def task_locations_allowed(c, user, body):
    for line in body.get("lines", []):
        stock = one(c, "SELECT location_id FROM stock WHERE id=?", (line.get("stock_id"),))
        ids = [line.get("destination_id"), stock["location_id"] if stock else None]
        for ident in filter(None, ids):
            loc = one(c, "SELECT warehouse_id,zone FROM locations WHERE id=?", (ident,))
            if loc and not location_allowed(user, loc):
                return False
    return True


def describe(c, user):
    profile = user["work_profile"]
    pages = []
    all_pages = False
    for dept in profile["departments"]:
        if PAGES.get(dept) is None:
            all_pages = True
        else:
            pages.extend(PAGES[dept])
    station = trusted_station(c, user)
    clock = one(c, "SELECT * FROM work_clocks WHERE user_id=? AND ended_at=''", (user["id"],))
    shifts = []
    for row in records(
        c,
        "SELECT * FROM work_shifts WHERE status='planned'AND end_at>? ORDER BY start_at LIMIT 1000",
        (now(),),
    ):
        if user["id"] in json.loads(row["members"]):
            shifts.append({k: v for k, v in row.items() if k != "members"})
    return {
        **profile,
        "blind_unit_count": bool(user.get("blind_unit_count")),
        "pages": None if all_pages else list(dict.fromkeys(pages)),
        "home": "dashboard" if user["role"] in CLIENT_ROLES else "work",
        "station": {
            k: station[k]
            for k in ("id", "name", "code", "warehouse_id", "location_id", "device_id")
        }
        if station
        else None,
        "clock": clock,
        "shifts": shifts,
        "department_options": [{"id": key, "name": value[0]} for key, value in DEPARTMENTS.items()]
        if "staff.read" in user["permissions"]
        else [],
        "device_trust": "Одобренный браузер рабочего места; аппаратная аттестация не применяется",
    }


def fresh(s, c, user):
    actor = s.parse_user(one(c, "SELECT * FROM users WHERE id=? AND active=1", (user["id"],)))
    need(actor, "Пользователь отключён", 401)
    if user.get("_work_device_hash"):
        actor["_work_device_hash"] = user["_work_device_hash"]
    return actor


def metrics(c, user_id, start, end):
    seconds = {"working": 0, "pause": 0, "waiting": 0}
    bounds = (parsed_time(start), parsed_time(end))
    for row in records(
        c,
        "SELECT state,start_at,end_at FROM work_intervals WHERE user_id=? AND start_at<? AND end_at>?",
        (user_id, end, start),
    ):
        if row["state"] in seconds:
            seconds[row["state"]] += max(
                0,
                (
                    min(parsed_time(row["end_at"]), bounds[1])
                    - max(parsed_time(row["start_at"]), bounds[0])
                ).total_seconds(),
            )
    clock = one(c, "SELECT * FROM work_clocks WHERE user_id=? AND ended_at=''", (user_id,))
    if clock and clock["state"] in seconds:
        seconds[clock["state"]] += max(
            0,
            (
                min(datetime.now(timezone.utc), bounds[1])
                - max(parsed_time(clock["segment_at"]), bounds[0])
            ).total_seconds(),
        )
    counts = {
        r["action"]: r["n"]
        for r in records(
            c,
            "SELECT action,count(*)AS n FROM events WHERE user_id=? AND created>=? AND created<? GROUP BY action",
            (user_id, start, end),
        )
    }
    scans = sum(
        counts.get(k, 0)
        for k in (
            "task.scan",
            "tsd.pack.scan",
            "return.scan",
            "cluster.scan",
            "quality.sample.scan",
        )
    )
    return {
        "seconds": seconds,
        "actions": counts,
        "confirmed_scans": scans,
        "scans_per_working_hour": round(scans * 3600 / seconds["working"], 2)
        if seconds["working"]
        else None,
        "time_basis": "Фактически отмеченные рабочие интервалы; перерыв и ожидание исключены",
    }


def directory(s, user, since=None, until=None):
    with s.db.connect() as c:
        u = fresh(s, c, user)
        need(s.permitted(u, "work.read"), "Нет доступа", 403)
        leader = s.permitted(u, "staff.read")
        start = parsed_time(since) if since else datetime.now(timezone.utc) - timedelta(days=7)
        end = parsed_time(until) if until else datetime.now(timezone.utc) + timedelta(seconds=1)
        need(
            timedelta(0) < end - start <= timedelta(days=32),
            "Период отчёта — до 32 дней",
        )
        start = start.isoformat(timespec="seconds")
        end = end.isoformat(timespec="seconds")
        people = []
        from app.modules.identity.access import contains_scope

        for row in records(c, "SELECT * FROM users ORDER BY name,id"):
            person = s.parse_user(row)
            if (
                person["role"] in CLIENT_ROLES
                or (not leader and person["id"] != u["id"])
                or (leader and not contains_scope(u, person))
            ):
                continue
            people.append(
                {
                    "id": person["id"],
                    "name": person["name"],
                    "role": person["role"],
                    "active": person["active"],
                    "owners": person["owners"],
                    "warehouses": person["warehouses"],
                    "profile": person["work_profile"],
                    "metrics": metrics(c, person["id"], start, end),
                }
            )
        shifts = []
        for row in records(
            c,
            "SELECT * FROM work_shifts WHERE start_at<? AND end_at>? ORDER BY start_at DESC",
            (
                (datetime.now(timezone.utc) + timedelta(days=32)).isoformat(timespec="seconds"),
                start,
            ),
        ):
            if (leader and (not u["warehouses"] or row["warehouse_id"] in u["warehouses"])) or u[
                "id"
            ] in json.loads(row["members"]):
                row["members"] = json.loads(row["members"])
                shifts.append(row)
        stations = []
        for row in records(c, "SELECT * FROM work_stations ORDER BY name,id"):
            if u["warehouses"] and row["warehouse_id"] not in u["warehouses"]:
                continue
            if not leader and not set(json.loads(row["departments"])) & set(
                u["work_profile"]["departments"]
            ):
                continue
            row["departments"] = json.loads(row["departments"])
            row["qualifications"] = json.loads(row["qualifications"])
            stations.append(row)
        devices = (
            [
                r
                for r in records(
                    c,
                    "SELECT id,station_id,issued_by,created,expires,revoked,revoked_at FROM work_devices ORDER BY created DESC LIMIT 1000",
                )
                if any(station["id"] == r["station_id"] for station in stations)
            ]
            if s.permitted(u, "workstation.manage")
            else []
        )
        return {
            "people": people,
            "shifts": shifts,
            "stations": stations,
            "devices": devices,
            "work": describe(c, u),
            "period": {"start": start, "end": end},
            "can_manage": s.permitted(u, "staff.manage"),
            "can_plan": s.permitted(u, "staff.shift.plan"),
        }


def workbench(s, user):
    with s.db.connect() as c:
        u = fresh(s, c, user)
        need(s.permitted(u, "work.read"), "Нет доступа к рабочему месту", 403)
        work = describe(c, u)
        deps = set(work["departments"])
        supervisor = bool(deps & {"administration", "supervision"})
        items = []
        seen = set()

        def add(kind, ident, number, label, page, mine=False, stage="", url=""):
            key = kind + ":" + ident
            if key not in seen:
                items.append(
                    {
                        "kind": kind,
                        "id": ident,
                        "number": number,
                        "label": label,
                        "page": page,
                        "mine": mine,
                        "stage": stage,
                        "url": url,
                    }
                )
                seen.add(key)

        if s.permitted(u, "task.read"):
            from app.modules.identity.access import can_execute

            for task in records(
                c,
                "SELECT * FROM tasks WHERE status IN('queued','assigned','in_progress','held')ORDER BY created,id",
            ):
                if not s.visible(u, task) or not task_allowed(s, u, task):
                    continue
                if not supervisor and (
                    task["assignee"] not in (None, "", u["id"]) or not can_execute(s, u, task)
                ):
                    continue
                add(
                    "task",
                    task["id"],
                    task["number"],
                    "Продолжить задание"
                    if task["assignee"] == u["id"]
                    else "Взять свободное задание",
                    "tasks",
                    task["assignee"] == u["id"],
                    task["status"],
                )
        for doc in records(
            c,
            "SELECT d.*,p.stage AS receipt_stage FROM documents d LEFT JOIN receipt_profiles p ON p.document_id=d.id WHERE d.kind IN('receipt','return','order')ORDER BY d.created DESC LIMIT 3000",
        ):
            if not s.visible(u, doc):
                continue
            kind = doc["kind"]
            body = json.loads(doc["body"])
            receipt_stage = (
                doc.get("receipt_stage")
                or body.get("inbound", {}).get("stage")
                or {
                    "expected": "planned",
                    "receiving": "receiving",
                    "partial": "receiving",
                }.get(doc["status"], "")
            )
            if (
                kind == "receipt"
                and (
                    s.permitted(u, "receipt.post")
                    and (deps & {"inbound", "operations"} or supervisor)
                )
                and doc["status"] in ("expected", "receiving", "partial")
                and receipt_stage in ("arrived", "unloading", "receiving", "identification")
            ):
                add(
                    kind,
                    doc["id"],
                    doc["number"],
                    "Начать приёмку прибывшей поставки"
                    if receipt_stage in ("arrived", "unloading")
                    else "Продолжить приёмку на ТСД",
                    "receipts",
                    False,
                    receipt_stage,
                )
            if (
                kind == "receipt"
                and s.permitted(u, "quality.inspect")
                and one(
                    c,
                    "SELECT id FROM receipt_qc_items WHERE document_id=? AND status IN('pending','partial')",
                    (doc["id"],),
                )
            ):
                add(
                    "quality_receipt",
                    doc["id"],
                    doc["number"],
                    "Проверить фактический товар",
                    "quality",
                    False,
                    "quality_control",
                )
            if (
                kind == "return"
                and s.permitted(u, "return.write")
                and (deps & {"quality", "operations"} or supervisor)
                and doc["status"]
                in ("expected", "arrived", "receiving", "review", "identification")
            ):
                add(
                    kind,
                    doc["id"],
                    doc["number"],
                    "Решение товароведа" if doc["status"] == "review" else "Принять возврат",
                    "returns",
                    False,
                    doc["status"],
                    "/?return_id=" + doc["id"] + "#returns",
                )
            if (
                kind == "order"
                and s.permitted(u, "pack.write")
                and doc["status"] in ("picked", "consolidated")
            ):
                session = one(
                    c,
                    "SELECT id,user_id FROM scan_sessions WHERE document_id=? AND kind='packing'AND status='open'",
                    (doc["id"],),
                )
                if supervisor or not session or session["user_id"] == u["id"]:
                    add(
                        "packing",
                        doc["id"],
                        doc["number"],
                        "Продолжить упаковку" if session else "Проверить и упаковать",
                        "packing",
                        bool(session and session["user_id"] == u["id"]),
                        doc["status"],
                        "/tsd?order_id=" + doc["id"],
                    )
            if (
                kind == "order"
                and s.permitted(u, "pack.write")
                and doc["status"] in ("packed", "waiting_fbo", "partially_shipped")
                and one(
                    c,
                    "SELECT id FROM parcels WHERE order_id=? AND status='printed'",
                    (doc["id"],),
                )
            ):
                packed = one(
                    c,
                    "SELECT user_id FROM scan_sessions WHERE id=?",
                    (body.get("packing_session_id"),),
                )
                add(
                    "label_check",
                    doc["id"],
                    doc["number"],
                    "Проверить физические ярлыки готовых коробок",
                    "packing",
                    bool(packed and packed["user_id"] == u["id"]),
                    doc["status"],
                )
            if (
                kind == "order"
                and s.permitted(u, "shipment.write")
                and (deps & {"shipping"} or supervisor)
                and doc["status"] in ("packed", "partially_shipped")
                and one(
                    c,
                    "SELECT id FROM parcels WHERE order_id=? AND status='verified'",
                    (doc["id"],),
                )
                and not one(
                    c,
                    "SELECT h.id FROM carrier_handovers h JOIN carrier_handover_items i ON i.handover_id=h.id WHERE i.order_id=? AND h.status='open'",
                    (doc["id"],),
                )
            ):
                add(
                    "shipping",
                    doc["id"],
                    doc["number"],
                    "Передать места перевозчику",
                    "handover",
                    False,
                    doc["status"],
                )
        if s.permitted(u, "inventory.read"):
            for row in records(
                c,
                "SELECT d.*,r.operator_id,i.custodian_id FROM unit_inventories i JOIN documents d ON d.id=i.id JOIN unit_inventory_rounds r ON r.inventory_id=i.id AND r.number=i.round_number WHERE d.status IN('counting','review')",
            ):
                if s.visible(u, row) and (
                    row["custodian_id"] == u["id"]
                    or row["operator_id"] in (None, u["id"])
                    or s.permitted(u, "inventory.approve")
                ):
                    add(
                        "unit_inventory",
                        row["id"],
                        row["number"],
                        "Продолжить пересчёт тары"
                        if row["status"] == "counting"
                        else "Независимая проверка пересчёта тары",
                        "unit-inventory",
                        row["custodian_id"] == u["id"],
                        row["status"],
                        "/?unit_inventory_id=" + row["id"] + "#unit-inventory",
                    )
        if s.permitted(u, "quality.inspect"):
            for case in records(
                c,
                "SELECT q.*,d.number FROM quality_cases q JOIN documents d ON d.id=q.document_id WHERE q.assigned_to=? AND q.status='in_progress'",
                (u["id"],),
            ):
                if s.visible(u, case):
                    add(
                        "quality_case",
                        case["id"],
                        case["number"],
                        "Продолжить мою проверку качества",
                        "quality",
                        True,
                        url="/?quality_case=" + case["id"] + "#quality",
                    )
        if s.permitted(u, "shipping.handover"):
            for h in records(
                c,
                "SELECT * FROM carrier_handovers WHERE status='open'AND assigned_to=?",
                (u["id"],),
            ):
                if s.visible(u, h):
                    add(
                        "carrier",
                        h["id"],
                        h["number"],
                        "Продолжить мою передачу перевозчику",
                        "handover",
                        True,
                    )
        items.sort(key=lambda row: (not row["mine"], row["kind"], row["number"]))
        return {
            "work": work,
            "items": items[:250],
            "total": len(items),
            "limit": 250,
            "can_clock": s.permitted(u, "staff.clock"),
            "counts": {
                "mine": sum(row["mine"] for row in items),
                "available": sum(not row["mine"] for row in items),
            },
        }
