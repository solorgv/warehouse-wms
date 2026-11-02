"""Central command-to-permission registry. No request bypasses this boundary."""

ACTION_PERMS = {
    "billing.contract.save": "billing.write",
    "storage.rule.save": "move.write",
    "storage.auto.run": "move.write",
    "order.reserve.partial": "order.reserve",
    "orders.bulk.reserve": "order.reserve",
    "storage.plan": "move.write",
    "storage.cancel": "move.write",
    "storage.retarget": "move.write",
    "storage.return_to_source": "task.move",
    "product.save": "products.write",
    "location.save": "location.write",
    "receipt.create": "receipt.write",
    "receipt.post": "receipt.post",
    "receipt.start": "receipt.post",
    "order.create": "order.write",
    "order.reserve": "order.reserve",
    "order.cancel": "order.cancel",
    "task.claim": "task.execute",
    "task.scan": "task.execute",
    "task.assign": "task.assign",
    "order.pack": "pack.write",
    "parcel.verify": "pack.write",
    "order.ship": "shipment.write",
    "fbo.complete": "order.write",
    "parcel.arrive": "parcel.receive",
    "stock.move": "move.write",
    "stock.quality": "quality.write",
    "stock.long": "move.write",
    "stock.restore": "move.write",
    "return.create": "return.write",
    "return.post": "return.write",
    "inventory.create": "inventory.count",
    "inventory.count": "inventory.count",
    "inventory.approve": "inventory.approve",
    "kit.assemble": "kit.write",
    "document.create": "service.write",
    "document.finish": "service.write",
    "claim.create": "claim.write",
    "claim.resolve": "claim.write",
    "tariff.save": "billing.write",
    "billing.calculate": "billing.write",
    "billing.close": "billing.close",
    "billing.adjust": "billing.write",
    "user.save": "user.write",
    "settings.save": "settings.write",
    "connector.save": "integration.write",
    "outbox.lock": "integration.write",
    "outbox.unlock": "integration.write",
    "owner.create": "organization.write",
    "warehouse.create": "organization.write",
}
ACTION_PERMS.update(
    {
        "container.capacity.save": "container.manage",
        "container.parcel.measure": "pack.write",
    }
)
ACTION_PERMS.update(
    {
        a: "inventory.count"
        for a in (
            "unit_inventory.claim",
            "unit_inventory.scan",
            "unit_inventory.scan.void",
            "unit_inventory.parcel.open",
            "unit_inventory.submit",
            "unit_inventory.handover",
        )
    }
)
ACTION_PERMS.update(
    {
        a: "inventory.approve"
        for a in (
            "unit_inventory.plan",
            "unit_inventory.recount",
            "unit_inventory.approve",
            "unit_inventory.cancel",
        )
    }
)
ACTION_PERMS["staff.norm.publish"] = "labor.norm.manage"
ACTION_PERMS.update(
    {
        a: "inventory.count"
        for a in (
            "unit_inventory.area.move",
            "unit_inventory.resolve.claim",
            "unit_inventory.resolve.begin",
            "unit_inventory.resolve.scan",
            "unit_inventory.resolve.finish",
            "unit_inventory.resolve.reopen",
            "unit_inventory.resolve.void",
            "unit_inventory.resolve.submit",
        )
    }
)
ACTION_PERMS.update(
    {
        a: "inventory.approve"
        for a in (
            "unit_inventory.resolve.prepare",
            "unit_inventory.resolve.post",
            "unit_inventory.resolve.abandon",
            "unit_inventory.resolve.return",
        )
    }
)
ACTION_PERMS["order.discrepancy.restart"] = "order.reserve"
ACTION_PERMS.update(
    {
        "stock.task": "move.write",
        "product.import": "products.write",
        "product.import.preview": "products.write",
        "kit.disassemble": "kit.write",
        "order.release_batch": "order.reserve",
        "file.attach": "files.write",
    }
)
ACTION_PERMS.update(
    {
        "job.export": "report.read",
        "job.cancel": "report.read",
        "job.retry": "report.read",
    }
)
ACTION_PERMS.update({"access.template.save": "access.manage", "access.user.save": "access.manage"})
ACTION_PERMS.update(
    {
        a: "tsd.use"
        for a in (
            "tsd.open",
            "tsd.receipt.add",
            "tsd.pack.scan",
            "tsd.line.remove",
            "tsd.commit",
        )
    }
)
ACTION_PERMS["tsd.cancel"] = "tsd.use"
ACTION_PERMS["tsd.handover"] = "tsd.supervise"
ACTION_PERMS.update(
    {
        a: "tsd.use"
        for a in (
            "tsd.pack.place.add",
            "tsd.pack.place.select",
            "tsd.pack.place.close",
            "tsd.pack.place.reopen",
            "tsd.pack.place.remove",
            "tsd.pack.place.scan_remove",
        )
    }
)
ACTION_PERMS["order.repack"] = "pack.reopen"
ACTION_PERMS.update(
    {
        a: "commerce.write"
        for a in (
            "commerce.order",
            "commerce.payment.confirm",
            "commerce.cancel",
            "commerce.expire",
            "commerce.refund.record",
        )
    }
)
ACTION_PERMS["commerce.release.offline"] = "commerce.offline"
ACTION_PERMS.update(
    {
        a: "inventory.count"
        for a in (
            "inventory.round.claim",
            "inventory.location.select",
            "inventory.location.finish",
            "inventory.location.reopen",
            "inventory.scan",
            "inventory.scan.void",
            "inventory.round.submit",
        )
    }
)
ACTION_PERMS.update(
    {"inventory.photo": "inventory.count", "inventory.photo.archive": "inventory.count"}
)
ACTION_PERMS.update(
    {
        a: "inventory.manage"
        for a in (
            "inventory.plan",
            "inventory.recount",
            "inventory.cancel",
            "inventory.round.handover",
        )
    }
)
ACTION_PERMS.update(
    {
        a: "trip.manage"
        for a in (
            "trip.create",
            "trip.assign",
            "trip.unassign",
            "trip.cancel",
            "pallet.create",
            "pallet.cancel",
        )
    }
)
ACTION_PERMS.update(
    {a: "pallet.pack" for a in ("pallet.add", "pallet.close_scan", "pallet.close", "pallet.remove")}
)
ACTION_PERMS["pallet.reopen"] = "pallet.reopen"
ACTION_PERMS.update(
    {
        "pallet.load": "pallet.load",
        "pallet.unload": "pallet.load",
        "trip.dispatch": "trip.dispatch",
    }
)
ACTION_PERMS.update(
    {
        "receipt.close.request": "receipt.close.request",
        "receipt.close.withdraw": "receipt.close.request",
        "receipt.close.approve": "receipt.close.approve",
        "receipt.close.reject": "receipt.close.approve",
    }
)
ACTION_PERMS.update(
    {
        "counterparty.save": "party.write",
        "receipt.plan": "receipt.write",
        "receipt.stage": "receipt.manage",
        "receipt.hold": "receipt.manage",
        "receipt.resume": "receipt.manage",
        "receipt.cancel": "receipt.cancel",
        "receipt.qc": "quality.write",
    }
)
ACTION_PERMS.update(
    {
        "product.profile": "products.write",
        "media.upload": "media.write",
        "media.archive": "media.write",
        "order.lines.replace": "order.write",
        "order.change.request": "order.write",
        "order.change.approve": "order.reserve",
        "order.change.reject": "order.reserve",
        "order.supplement": "order.write",
        "unknown.receive": "unknown.receive",
        "unknown.assign": "unknown.assign",
        "unknown.propose": "unknown.identify",
        "unknown.post": "unknown.post",
        "unknown.move": "unknown.receive",
        "unknown.reverse": "unknown.post",
    }
)
ACTION_PERMS.update(
    {
        a: "return.write"
        for a in (
            "return.register",
            "return.link",
            "return.arrive",
            "return.open",
            "return.handover",
            "return.scan",
            "return.scan.void",
            "return.submit",
            "return.cancel",
        )
    }
)
ACTION_PERMS.update({"task.shortage": "task.pick", "task.shortage.resolve": "task.assign"})
ACTION_PERMS["return.register"] = "return.request"
ACTION_PERMS["return.resolve"] = "return.write"
ACTION_PERMS["return.legacy.adopt"] = "return.write"
ACTION_PERMS["return.create"] = "return.request"
ACTION_PERMS.update(
    {
        "cluster.cart.register": "cluster.manage",
        "cluster.create": "cluster.plan",
        "cluster.resume": "cluster.plan",
        "cluster.claim": "cluster.execute",
        "cluster.scan": "cluster.execute",
        "cluster.shortage": "cluster.execute",
        "cluster.reverse.scan": "cluster.execute",
        "cluster.pending.return": "cluster.execute",
        "cluster.handover": "cluster.execute",
        "cluster.offer": "cluster.execute",
        "cluster.receive.start": "cluster.receive",
        "cluster.receive.scan": "cluster.receive",
        "cluster.receive.void": "cluster.receive",
        "cluster.receive.complete": "cluster.receive",
        "cluster.processor.handover": "cluster.plan",
        "cluster.slot.empty": "cluster.empty",
        "cluster.close": "cluster.empty",
    }
)
ACTION_PERMS.update(
    {
        a: "return.disposition.execute"
        for a in (
            "disposition.reconcile.start",
            "disposition.reconcile.scan",
            "disposition.reconcile.scan.void",
            "disposition.reconcile.submit",
        )
    }
)
ACTION_PERMS.update(
    {
        a: "return.disposition.reconcile"
        for a in ("disposition.reconcile.approve", "disposition.reconcile.reject")
    }
)
ACTION_PERMS.update(
    {
        a: "return.disposition.execute"
        for a in (
            "disposition.claim",
            "disposition.handover",
            "disposition.scan",
            "disposition.scan.void",
            "disposition.target",
            "disposition.finish",
        )
    }
)
ACTION_PERMS.update(
    {
        "disposition.request": "return.disposition.request",
        "disposition.decide": "return.disposition.approve",
        "disposition.cancel": "return.disposition.request",
        "disposition.authorize": "return.disposition.authorize",
    }
)
ACTION_PERMS["commerce.return.create"] = "commerce.write"
ACTION_PERMS["commerce.return.cancel"] = "commerce.write"
ACTION_PERMS.update(
    {
        "staff.profile.save": "staff.manage",
        "work.station.save": "workstation.manage",
        "work.station.pairing": "workstation.manage",
        "work.device.revoke": "workstation.manage",
        "staff.shift.plan": "staff.shift.plan",
        "staff.shift.extend": "staff.shift.plan",
        "staff.shift.cancel": "staff.shift.plan",
    }
)
ACTION_PERMS.update(
    {
        a: "staff.clock"
        for a in (
            "work.clock.start",
            "work.clock.pause",
            "work.clock.wait",
            "work.clock.resume",
            "work.clock.end",
        )
    }
)
ACTION_PERMS.update(
    {
        "quality.profile.publish": "quality.manage",
        "packing.profile.publish": "packing.profile.manage",
        "catalog.fields.publish": "ops.manage",
        "instruction.profile.publish": "ops.manage",
        "catalog.measure": "catalog.measure",
        "catalog.custom.save": "products.write",
        "receipt.fields.save": "receipt.write",
        "order.fields.save": "order.write",
    }
)
ACTION_PERMS.update(
    {
        a: "quality.inspect"
        for a in (
            "quality.inspection.open",
            "quality.inspection.answer",
            "quality.inspection.renew",
            "quality.inspection.handover",
            "quality.inspection.complete",
            "quality.sample.scan",
        )
    }
)
ACTION_PERMS.update(
    {
        a: "container.manage"
        for a in (
            "container.register",
            "container.maintenance",
            "container.activate",
            "container.retire",
        )
    }
)
ACTION_PERMS.update(
    {
        a: "container.handle"
        for a in (
            "container.attach",
            "container.detach",
            "container.nest",
            "container.unnest",
            "container.move",
            "container.issue",
            "container.return_empty",
            "container.empty.confirm",
        )
    }
)
ACTION_PERMS.update(
    {
        a: "shipping.handover"
        for a in (
            "shipment.handover.open",
            "shipment.handover.scan",
            "shipment.handover.close",
            "shipment.handover.cancel",
            "shipment.handover.transfer",
            "shipment.refusal.resolve",
        )
    }
)
ACTION_PERMS.update(
    {
        a: "pack.write"
        for a in (
            "instruction.complete",
            "instruction.place",
            "instruction.unplace",
            "instruction.print.prepare",
        )
    }
)
ACTION_PERMS.update(
    {
        "quality.inspection.recheck": "quality.manage",
        "quality.inspection.abandon": "quality.manage",
        "quality.serial_pool.save": "receipt.serials.write",
    }
)
