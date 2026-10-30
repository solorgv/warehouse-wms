"""Server-side roles. Browser visibility never grants a permission."""

ROLE_NAMES = {
    "admin": "Администратор системы",
    "owner": "Администратор клиента",
    "client_operator": "Оператор клиентского кабинета",
    "client_viewer": "Наблюдатель клиентского кабинета",
    "manager": "Менеджер по работе с клиентами",
    "operator": "Оператор склада",
    "receiver": "Приёмщик склада",
    "quality": "Товаровед",
    "picker": "Комплектовщик заказов",
    "packer": "Упаковщик заказов",
    "loader": "Оператор отгрузки",
    "counter": "Специалист по инвентаризации",
    "chief": "Начальник смены",
    "technologist": "Технолог склада",
    "finance": "Финансовый специалист",
    "integrator": "Специалист по интеграциям",
    "auditor": "Аудитор",
}
PERMISSIONS = {
    "dashboard.read",
    "products.read",
    "products.write",
    "stock.read",
    "receipt.read",
    "receipt.write",
    "receipt.post",
    "order.read",
    "order.write",
    "order.reserve",
    "order.cancel",
    "task.read",
    "task.execute",
    "task.assign",
    "pack.write",
    "shipment.read",
    "shipment.write",
    "return.read",
    "return.write",
    "inventory.read",
    "inventory.count",
    "inventory.approve",
    "location.read",
    "location.write",
    "move.write",
    "quality.write",
    "kit.write",
    "service.write",
    "billing.read",
    "billing.write",
    "billing.close",
    "report.read",
    "integration.read",
    "integration.write",
    "user.read",
    "user.write",
    "settings.read",
    "settings.write",
    "audit.read",
    "claim.read",
    "claim.write",
    "files.read",
    "files.write",
}
READ = {
    "dashboard.read",
    "products.read",
    "stock.read",
    "receipt.read",
    "order.read",
    "task.read",
    "shipment.read",
    "return.read",
    "inventory.read",
    "location.read",
    "report.read",
    "claim.read",
    "files.read",
}
ROLES = {
    "admin": PERMISSIONS,
    "owner": {
        "dashboard.read",
        "products.read",
        "products.write",
        "stock.read",
        "receipt.read",
        "receipt.write",
        "order.read",
        "order.write",
        "order.cancel",
        "shipment.read",
        "return.read",
        "billing.read",
        "report.read",
        "claim.read",
        "claim.write",
        "files.read",
        "files.write",
        "user.read",
        "user.write",
    },
    "client_operator": {
        "dashboard.read",
        "products.read",
        "products.write",
        "stock.read",
        "receipt.read",
        "receipt.write",
        "order.read",
        "order.write",
        "order.cancel",
        "shipment.read",
        "return.read",
        "report.read",
        "claim.read",
        "claim.write",
        "files.read",
        "files.write",
    },
    "client_viewer": {
        "dashboard.read",
        "products.read",
        "stock.read",
        "receipt.read",
        "order.read",
        "shipment.read",
        "return.read",
        "report.read",
        "files.read",
    },
    "manager": READ
    | {
        "products.write",
        "receipt.write",
        "order.write",
        "order.cancel",
        "claim.write",
        "files.write",
    },
    "operator": READ
    | {
        "products.write",
        "receipt.write",
        "order.write",
        "order.reserve",
        "order.cancel",
        "task.assign",
        "shipment.write",
        "return.write",
        "move.write",
        "claim.write",
        "files.write",
    },
    "receiver": {
        "dashboard.read",
        "products.read",
        "stock.read",
        "location.read",
        "receipt.read",
        "receipt.post",
        "task.read",
        "task.execute",
        "files.read",
        "files.write",
    },
    "quality": READ
    | {"quality.write", "products.write", "return.write", "claim.write", "files.write"},
    "picker": {
        "dashboard.read",
        "products.read",
        "stock.read",
        "location.read",
        "task.read",
        "task.execute",
        "order.read",
    },
    "packer": {
        "dashboard.read",
        "products.read",
        "stock.read",
        "location.read",
        "order.read",
        "task.read",
        "task.execute",
        "pack.write",
        "files.read",
    },
    "loader": {
        "dashboard.read",
        "products.read",
        "location.read",
        "task.read",
        "task.execute",
        "shipment.read",
        "shipment.write",
        "order.read",
    },
    "counter": {
        "dashboard.read",
        "products.read",
        "location.read",
        "inventory.read",
        "inventory.count",
        "task.read",
        "task.execute",
    },
    "chief": READ
    | {
        "receipt.post",
        "order.reserve",
        "order.cancel",
        "task.assign",
        "task.execute",
        "pack.write",
        "shipment.write",
        "return.write",
        "inventory.count",
        "inventory.approve",
        "move.write",
        "quality.write",
        "kit.write",
        "service.write",
        "claim.write",
        "files.write",
    },
    "technologist": READ
    | {
        "products.write",
        "location.write",
        "kit.write",
        "settings.read",
        "settings.write",
        "service.write",
    },
    "finance": {
        "dashboard.read",
        "products.read",
        "billing.read",
        "billing.write",
        "billing.close",
        "report.read",
        "files.read",
    },
    "integrator": {
        "dashboard.read",
        "products.read",
        "order.read",
        "receipt.read",
        "integration.read",
        "integration.write",
        "settings.read",
        "audit.read",
    },
    "auditor": READ | {"audit.read", "billing.read", "integration.read", "settings.read"},
}
CLIENT_ROLES = {"owner", "client_operator", "client_viewer"}
TASK_PERMISSIONS = {
    "pick": "task.execute",
    "move": "task.execute",
    "reverse": "task.execute",
    "replenishment": "task.execute",
    "receipt": "receipt.post",
}

# Receiving forwarded parcels is independent of permission to hand goods to a carrier.
PERMISSIONS.add("parcel.receive")
for _role in ("admin", "chief", "operator", "receiver"):
    ROLES[_role].add("parcel.receive")
ROLES["receiver"].add("order.read")

PERMISSIONS.update(
    {
        "media.read",
        "media.write",
        "unknown.read",
        "unknown.receive",
        "unknown.identify",
        "unknown.post",
        "unknown.assign",
        "unknown.unassigned",
    }
)
for _role, _rights in ROLES.items():
    if "products.read" in _rights:
        _rights.add("media.read")
    if "files.write" in _rights:
        _rights.add("media.write")
for _role in (
    "admin",
    "chief",
    "receiver",
    "quality",
    "operator",
    "manager",
    "owner",
    "client_operator",
    "client_viewer",
    "auditor",
):
    ROLES[_role].add("unknown.read")
for _role in ("admin", "chief", "receiver", "quality"):
    ROLES[_role].update({"unknown.receive", "unknown.post", "unknown.unassigned"})
for _role in ("admin", "chief", "quality", "owner", "client_operator"):
    ROLES[_role].add("unknown.identify")
for _role in ("admin", "chief", "quality"):
    ROLES[_role].add("unknown.assign")
for _role in CLIENT_ROLES:
    ROLES[_role].add("location.read")

# Operation capabilities are independent of the user's occupational role.
PERMISSIONS.update(
    {
        "access.read",
        "access.manage",
        "organization.write",
        "system.backup",
        "task.pick",
        "task.move",
        "task.bulk_confirm",
        "pack.override",
        "customer.read",
        "media.moderate",
        "job.manage",
        "tsd.use",
        "tsd.supervise",
    }
)
for _role in ("admin", "chief", "picker", "receiver"):
    ROLES[_role].add("task.move")
for _role in (
    "admin",
    "chief",
    "receiver",
    "picker",
    "packer",
    "loader",
    "counter",
    "quality",
    "operator",
):
    ROLES[_role].add("tsd.use")
for _role in ("admin", "chief"):
    ROLES[_role].add("tsd.supervise")
for _role in ("admin", "owner"):
    ROLES[_role].update({"access.read", "access.manage"})
for _role in ("admin", "chief", "picker"):
    ROLES[_role].add("task.pick")
for _role in ("admin", "chief"):
    ROLES[_role].update({"task.bulk_confirm", "pack.override"})
for _role in ("admin", "chief", "quality"):
    ROLES[_role].add("media.moderate")
for _role, _rights in ROLES.items():
    if _role not in ("picker", "receiver", "counter", "quality", "packer"):
        _rights.add("customer.read")
CLIENT_CEILING = set().union(*(ROLES[r] for r in CLIENT_ROLES))

PERMISSIONS.update({"receipt.close.request", "receipt.close.approve"})
for _role in ("admin", "chief", "operator", "receiver"):
    ROLES[_role].add("receipt.close.request")
for _role in ("admin", "chief", "owner"):
    ROLES[_role].add("receipt.close.approve")
CLIENT_CEILING = set().union(*(ROLES[r] for r in CLIENT_ROLES))
PICK_KINDS = {"pick", "reverse", "parcel_pick", "parcel_reverse", "amend_reverse"}
MOVE_KINDS = {"move", "replenishment", "putaway"}

PERMISSIONS.update({"party.read", "party.write", "receipt.manage", "receipt.cancel"})
for _role, _rights in ROLES.items():
    if "receipt.read" in _rights or "billing.read" in _rights:
        _rights.add("party.read")
    if "products.write" in _rights:
        _rights.add("party.write")
for _role in ("admin", "chief", "operator", "receiver"):
    ROLES[_role].update({"receipt.manage", "receipt.cancel"})
for _role in ("owner", "client_operator"):
    ROLES[_role].add("receipt.cancel")
CLIENT_CEILING = set().union(*(ROLES[r] for r in CLIENT_ROLES))

PERMISSIONS.add("pack.reopen")
for _role in ("admin", "chief"):
    ROLES[_role].add("pack.reopen")

PERMISSIONS.update({"trip.manage", "pallet.pack", "pallet.reopen", "pallet.load", "trip.dispatch"})
for _role in ("admin", "chief"):
    ROLES[_role].update(
        {"trip.manage", "pallet.pack", "pallet.reopen", "pallet.load", "trip.dispatch"}
    )
ROLES["operator"].add("trip.manage")
ROLES["loader"].update({"pallet.pack", "pallet.load"})
ROLES["packer"].update({"shipment.read", "pallet.pack"})

PERMISSIONS.add("inventory.manage")
for _role in ("admin", "chief"):
    ROLES[_role].add("inventory.manage")

PERMISSIONS.update({"commerce.write", "commerce.manage"})
PERMISSIONS.add("commerce.offline")
ROLES["integrator"].add("commerce.write")

PERMISSIONS.add("return.request")
for _role in (
    "admin",
    "chief",
    "operator",
    "quality",
    "manager",
    "owner",
    "client_operator",
):
    ROLES[_role].add("return.request")
CLIENT_CEILING = set().union(*(ROLES[r] for r in CLIENT_ROLES))

PERMISSIONS.update(
    {
        "return.disposition.request",
        "return.disposition.approve",
        "return.disposition.execute",
        "return.disposition.authorize",
    }
)
for _role in ("admin", "chief", "quality", "operator", "owner", "client_operator"):
    ROLES[_role].add("return.disposition.request")
ROLES["owner"].add("return.disposition.approve")
for _role in ("admin", "chief", "quality"):
    ROLES[_role].add("return.disposition.execute")
for _role in ("admin", "chief"):
    ROLES[_role].add("return.disposition.authorize")
# Full administrator retains all permission keys, but cannot act as the client.
ROLES["admin"].add("return.disposition.approve")
CLIENT_CEILING = set().union(*(ROLES[r] for r in CLIENT_ROLES))

PERMISSIONS.add("return.disposition.reconcile")
for _role in ("admin", "chief"):
    ROLES[_role].add("return.disposition.reconcile")

PERMISSIONS.update(
    {
        "cluster.read",
        "cluster.manage",
        "cluster.plan",
        "cluster.execute",
        "cluster.receive",
        "cluster.empty",
    }
)
for _role, _rights in ROLES.items():
    if "task.read" in _rights:
        _rights.add("cluster.read")
for _role in ("admin", "chief"):
    ROLES[_role].add("cluster.manage")
for _role in ("admin", "chief", "operator"):
    ROLES[_role].add("cluster.plan")
for _role in ("admin", "chief", "picker"):
    ROLES[_role].add("cluster.execute")
for _role in ("admin", "chief", "packer"):
    ROLES[_role].add("cluster.receive")
for _role in ("admin", "chief", "picker", "packer", "loader"):
    ROLES[_role].add("cluster.empty")

PERMISSIONS.update(
    {
        "work.read",
        "staff.read",
        "staff.manage",
        "staff.clock",
        "staff.shift.plan",
        "workstation.manage",
        "quality.read",
        "quality.manage",
        "quality.inspect",
        "catalog.measure",
        "ops.read",
        "ops.manage",
        "packing.profile.read",
        "packing.profile.manage",
        "container.manage",
        "container.handle",
        "shipping.handover",
    }
)
for _role in ROLES:
    ROLES[_role].add("work.read")
for _role in set(ROLES) - CLIENT_ROLES - {"auditor"}:
    ROLES[_role].add("staff.clock")
for _role in ("admin", "chief"):
    ROLES[_role].update(
        {
            "staff.read",
            "staff.shift.plan",
            "workstation.manage",
            "quality.read",
            "quality.manage",
            "quality.inspect",
            "catalog.measure",
            "ops.read",
            "ops.manage",
            "packing.profile.read",
            "packing.profile.manage",
            "container.manage",
            "container.handle",
            "shipping.handover",
        }
    )
ROLES["admin"].add("staff.manage")
ROLES["quality"].update({"quality.read", "quality.inspect", "catalog.measure", "ops.read"})
ROLES["technologist"].update(
    {
        "quality.read",
        "quality.manage",
        "catalog.measure",
        "ops.read",
        "ops.manage",
        "packing.profile.read",
        "packing.profile.manage",
        "container.manage",
    }
)
ROLES["packer"].update({"packing.profile.read", "container.handle"})
ROLES["loader"].update({"shipping.handover", "container.handle"})
CLIENT_CEILING = set().union(*(ROLES[r] for r in CLIENT_ROLES))

PERMISSIONS.add("container.read")
for _role in ("admin", "chief", "packer", "loader", "technologist", "auditor"):
    ROLES[_role].add("container.read")

PERMISSIONS.add("receipt.serials.write")
for _role in (
    "admin",
    "chief",
    "technologist",
    "manager",
    "operator",
    "owner",
    "client_operator",
):
    ROLES[_role].add("receipt.serials.write")
CLIENT_CEILING = set().union(*(ROLES[r] for r in CLIENT_ROLES))

for _role in ("packer", "technologist"):
    ROLES[_role].add("media.write")

ROLES["counter"].add("container.read")

ROLES["counter"].add("media.write")

PERMISSIONS.add("labor.norm.manage")
for _role in ("admin", "chief", "technologist"):
    ROLES[_role].add("labor.norm.manage")
