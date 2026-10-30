"""identity application operations. Transactions are owned by Service.act."""

from __future__ import annotations
from app.shared.errors import AppError
from app.shared.errors import need
from app.shared.validation import positive
from app.modules.identity.presentation import clean_user
from app.shared.document_permissions import DOC_READ
import json, hashlib, secrets, sqlite3, time, random, copy
from datetime import date, timedelta, datetime, timezone
from decimal import Decimal
from app.infrastructure.persistence.sqlite import (
    now,
    uid,
    dumps,
    dec,
    qty,
    password_hash,
    password_ok,
    one,
    records,
    RetryTransaction,
    current_connection,
)
from app.modules.identity.roles import (
    ROLES,
    ROLE_NAMES,
    CLIENT_ROLES,
    PICK_KINDS,
    MOVE_KINDS,
)
from app.application.permissions import ACTION_PERMS


class IdentityServices:
    def parse_user(self, u, c=None):
        if not u:
            return None
        from app.modules.identity.access import effective

        c = c or current_connection(self.db)
        if c:
            return effective(c, u)
        with self.db.connect() as connection:
            return effective(connection, u)

    def auth(self, token):
        if not token:
            return None
        with self.db.connect() as c:
            s = one(
                c,
                "SELECT * FROM sessions WHERE token_hash=? AND expires>?",
                (hashlib.sha256(token.encode()).hexdigest(), now()),
            )
            if not s:
                return None
            u = self.parse_user(
                one(c, "SELECT * FROM users WHERE id=? AND active=1", (s["user_id"],))
            )
            if u:
                u["csrf"] = s["csrf"]
            return u

    def login(self, username, password):
        with self.db.connect() as c:
            u = one(
                c,
                "SELECT * FROM users WHERE username=? AND active=1",
                (str(username).strip(),),
            )
            need(
                u and password_ok(password, u["password"]),
                "Неверный логин или пароль",
                401,
                "UNAUTHORIZED",
            )
            token = secrets.token_urlsafe(40)
            csrf = secrets.token_urlsafe(24)
            expires = (datetime.now(timezone.utc) + timedelta(hours=12)).isoformat(
                timespec="seconds"
            )
            c.execute(
                "INSERT INTO sessions VALUES(?,?,?,?)",
                (hashlib.sha256(token.encode()).hexdigest(), u["id"], csrf, expires),
            )
            return token, csrf, self.parse_user(u)

    def setup(self, d):
        need(
            len(d.get("password", "")) >= 12,
            "Пароль должен содержать не менее 12 символов",
        )
        with self.db.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            need(not one(c, "SELECT id FROM users LIMIT 1"), "Система уже настроена", 409)
            u = uid("usr_")
            c.execute(
                "INSERT INTO users VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    u,
                    d.get("username", "admin").strip(),
                    d.get("name", "Администратор").strip(),
                    "admin",
                    password_hash(d["password"]),
                    "[]",
                    "[]",
                    1,
                    now(),
                ),
            )
            c.execute(
                "INSERT INTO owners VALUES(?,?,?)",
                ("owner_main", "Моя компания", "MAIN"),
            )
            c.execute(
                "INSERT INTO warehouses VALUES(?,?,?,?)",
                ("wh_main", "Основной склад", "MAIN", ""),
            )
            for code, zone, kind in [
                ("A-01-01", "Основное хранение", "storage"),
                ("RCV-01", "Приёмка", "receiving"),
                ("PACK-01", "Упаковка", "packing"),
                ("RET-01", "Возвраты", "returns"),
                ("MISS-01", "Учётный карантин", "virtual"),
            ]:
                c.execute(
                    "INSERT INTO locations(id,warehouse_id,code,zone,kind) VALUES(?,?,?,?,?)",
                    (uid("loc_"), "wh_main", code, zone, kind),
                )
            return {"ok": True}

    def permitted(self, u, p):
        return bool(u and u.get("active") and p in u.get("permissions", ()))

    def scope(self, u, owner=None, warehouse=None):
        need(u and u["active"], "Сессия недействительна", 401)
        if owner and u["owners"]:
            need(
                owner in u["owners"],
                "Нет доступа к этому владельцу",
                403,
                "FORBIDDEN_CONTEXT",
            )
        if warehouse and u.get("_work_warehouse"):
            need(
                warehouse == u["_work_warehouse"],
                "Операция относится к другому складу рабочего места или смены",
                403,
                "WORK_SHIFT_WAREHOUSE",
            )
        if warehouse and u["warehouses"]:
            need(
                warehouse in u["warehouses"],
                "Нет доступа к этому складу",
                403,
                "FORBIDDEN_CONTEXT",
            )

    def save_user(self, c, u, d):
        from app.modules.identity.access import (
            target_visible,
            contains_scope,
            guard_admin,
            hold_revoked_tasks,
        )

        role = d.get("role", "client_viewer")
        need(role in ROLES, "Неизвестная роль")
        owners = d.get("owners", [])
        warehouses = d.get("warehouses", [])
        need(
            isinstance(owners, list) and isinstance(warehouses, list),
            "Неверная область доступа",
        )
        if u["role"] in CLIENT_ROLES:
            need(role in CLIENT_ROLES, "Клиент не может назначать складские роли", 403)
            need(
                owners and set(owners) <= set(u["owners"]),
                "Нужна область своего клиента",
                403,
            )
            need(
                warehouses and (not u["warehouses"] or set(warehouses) <= set(u["warehouses"])),
                "Нельзя расширять доступ к складам",
                403,
            )
        if role in CLIENT_ROLES:
            need(
                owners and warehouses,
                "Клиентские роли должны иметь явную область доступа",
            )
        need(
            contains_scope(u, {"owners": owners, "warehouses": warehouses}),
            "Нельзя расширять область за пределы своего доступа",
            403,
        )
        ident = d.get("id") or uid("usr_")
        old = one(c, "SELECT * FROM users WHERE id=?", (ident,)) if d.get("id") else None
        need(not d.get("id") or old, "Сотрудник не найден", 404)
        if old:
            need(
                target_visible(u, self.parse_user(old)),
                "Нет доступа к этой учётной записи",
                403,
            )
            need(
                set(self.parse_user(old)["permissions"]) <= set(u["permissions"]),
                "Нельзя менять учётную запись сотрудника с более широкими разрешениями",
                403,
                "DELEGATION_DENIED",
            )
        need(d.get("username") and d.get("name"), "Укажите логин и имя")
        password = d.get("password", "")
        need(old or len(password) >= 12, "Пароль должен быть не короче 12 символов")
        if password:
            need(len(password) >= 12, "Пароль должен быть не короче 12 символов")
        need(
            ident != u["id"] or (int(d.get("active", 1)) and role == u["role"]),
            "Нельзя отключить себя или сменить собственную роль",
        )
        for o in owners:
            need(one(c, "SELECT id FROM owners WHERE id=?", (o,)), "Неизвестный владелец")
        for w in warehouses:
            need(
                one(c, "SELECT id FROM warehouses WHERE id=?", (w,)),
                "Неизвестный склад",
            )
        values = (
            d["username"].strip(),
            d["name"].strip(),
            role,
            password_hash(password) if password else old["password"],
            dumps(owners),
            dumps(warehouses),
            int(d.get("active", 1)),
        )
        if old:
            c.execute(
                "UPDATE users SET username=?,name=?,role=?,password=?,owners=?,warehouses=?,active=? WHERE id=?",
                values + (ident,),
            )
            c.execute("DELETE FROM sessions WHERE user_id=?", (ident,))
        else:
            c.execute(
                "INSERT INTO users VALUES(?,?,?,?,?,?,?,?,?)",
                (ident,) + values + (now(),),
            )
        candidate = self.parse_user(one(c, "SELECT * FROM users WHERE id=?", (ident,)))
        previous = set(self.parse_user(old)["permissions"]) if old else set()
        need(
            set(candidate["permissions"]) <= previous | set(u["permissions"]),
            "Роль предоставляет отсутствующие у вас разрешения",
            403,
            "DELEGATION_DENIED",
        )
        policy = one(c, "SELECT template_id FROM user_access WHERE user_id=?", (ident,))
        if policy and policy["template_id"]:
            template = one(c, "SELECT * FROM access_templates WHERE id=?", (policy["template_id"],))
            need(
                (template["audience"] == "client") == (role in CLIENT_ROLES)
                and (template["audience"] != "client" or set(owners) <= {template["owner_id"]}),
                "Сначала снимите несовместимый шаблон доступа",
            )
        guard_admin(c)
        held = hold_revoked_tasks(
            self, c, u, [ident], "Изменена учётная запись или область доступа"
        )
        self.event(
            c,
            u,
            "user.save",
            ident,
            details={
                "role": role,
                "active": d.get("active", 1),
                "owners": owners,
                "warehouses": warehouses,
                "held_tasks": held,
            },
        )
        return {"id": ident, "held_tasks": held}

    def visible(self, u, r):
        allowed = (not r.get("owner_id") or not u["owners"] or r["owner_id"] in u["owners"]) and (
            not r.get("warehouse_id") or not u["warehouses"] or r["warehouse_id"] in u["warehouses"]
        )
        if allowed and u["owners"] and r.get("action", "").startswith(("trip.", "pallet.")):
            c = current_connection(self.db)
            if c:
                owners = records(
                    c,
                    "SELECT owner_id FROM shipping_trip_clients WHERE trip_id=? OR trip_id IN(SELECT trip_id FROM shipping_pallets WHERE id=?)",
                    (r["object_id"], r["object_id"]),
                )
                allowed = bool(owners) and all(x["owner_id"] in u["owners"] for x in owners)
        return allowed
