import os, unittest
import test_system as base
import test_postgres as pgbase
from test_carrier_handover import CarrierBehavior
from test_multi_pack import MultiBehavior
from app.containers import page


class ContainerBehavior:
    def register(self, code="TOTE-TEST", **kw):
        return self.act(
            "container.register",
            owner_id="owner_main",
            location_id=self.pack,
            barcode=code,
            name="Многооборотная тара " + code,
            kind="tote",
            physical_confirmed=True,
            reason="Тара физически промаркирована и принята",
            **kw,
        )["id"]

    def container(self, ident, action, **extra):
        row = page(self.svc, self.admin, ident)["unit"]
        return self.act(
            action,
            id=ident,
            version=row["version"],
            barcode=row["barcode"],
            reason="Физически проверенное движение грузовой единицы",
            physical_confirmed=True,
            **extra,
        )

    def test_nested_container_parcel_goods_projection_never_duplicates_stock(self):
        order, parcels = self.packed()
        outer = self.register("TOTE-OUTER")
        inner = self.register("TOTE-INNER")
        self.container(inner, "container.attach", parcel_barcode=parcels[0]["barcode"])
        self.container(
            inner,
            "container.nest",
            parent_id=outer,
            parent_version=page(self.svc, self.admin, outer)["unit"]["version"],
            parent_barcode="TOTE-OUTER",
        )
        record = page(self.svc, self.admin, outer)
        self.assertEqual(len(record["nodes"]), 2)
        self.assertEqual(record["parcels"][0]["order_id"], order)
        self.assertEqual(self.total(), 2)

    def test_parent_cycle_and_double_parcel_membership_are_rejected(self):
        order, parcels = self.packed()
        a = self.register("TOTE-A")
        b = self.register("TOTE-B")
        self.container(a, "container.attach", parcel_barcode=parcels[0]["barcode"])
        self.deny(
            lambda: self.container(b, "container.attach", parcel_barcode=parcels[0]["barcode"]),
            "CONTAINER_PARCEL_IN_USE",
        )
        self.container(
            b,
            "container.nest",
            parent_id=a,
            parent_version=page(self.svc, self.admin, a)["unit"]["version"],
            parent_barcode="TOTE-A",
        )
        self.deny(
            lambda: self.container(
                a,
                "container.nest",
                parent_id=b,
                parent_version=page(self.svc, self.admin, b)["unit"]["version"],
                parent_barcode="TOTE-B",
            )
        )

    def test_empty_confirmation_cannot_erase_unshipped_goods(self):
        order, parcels = self.packed()
        a = self.register()
        self.container(a, "container.attach", parcel_barcode=parcels[0]["barcode"])
        self.deny(lambda: self.container(a, "container.empty.confirm"))
        self.deny(
            lambda: self.container(
                a,
                "container.return_empty",
                empty_checked=True,
                location_id=self.pack,
                location_barcode="PACK-01",
            )
        )
        self.assertEqual(self.total(), 2)

    def test_issue_requires_all_places_actually_shipped_and_return_empty_never_returns_goods(self):
        order, parcels = self.packed()
        a = self.register()
        for parcel in parcels:
            self.container(a, "container.attach", parcel_barcode=parcel["barcode"])
        self.deny(
            lambda: self.container(a, "container.issue", custodian="Перевозчик"),
            "CONTAINER_UNSHIPPED_GOODS",
        )
        h = self.handover(parcels)
        for parcel in parcels:
            self.scan_carrier(h, parcel)
        self.close_carrier(h)
        self.container(a, "container.issue", custodian="Перевозчик принял оборотную тару")
        self.assertEqual(self.total(), 0)
        self.container(
            a,
            "container.return_empty",
            empty_checked=True,
            location_id=self.pack,
            location_barcode="PACK-01",
        )
        self.assertEqual(self.total(), 0)
        self.assertEqual(page(self.svc, self.admin, a)["unit"]["status"], "available")
        self.assertFalse(page(self.svc, self.admin, a)["parcels"])

    def test_nested_move_scans_destination_and_does_not_rewrite_stock_analytics(self):
        order, parcels = self.packed()
        a = self.register("TOTE-A")
        b = self.register("TOTE-B")
        self.container(b, "container.attach", parcel_barcode=parcels[0]["barcode"])
        self.container(
            b,
            "container.nest",
            parent_id=a,
            parent_version=page(self.svc, self.admin, a)["unit"]["version"],
            parent_barcode="TOTE-A",
        )
        before = self.state()["stock"]
        self.container(a, "container.move", location_id=self.loc, location_barcode="A-01-01")
        self.assertTrue(
            all(x["location_id"] == self.loc for x in page(self.svc, self.admin, a)["nodes"])
        )
        self.assertEqual(self.state()["stock"], before)

    def test_cross_client_parcel_cannot_enter_owned_container(self):
        order, parcels = self.packed()
        foreign = self.act(
            "container.register",
            owner_id="foreign",
            location_id=self.pack,
            barcode="FOREIGN-TOTE",
            name="Чужая тара",
            kind="tote",
            physical_confirmed=True,
            reason="Проверяем раздельный учёт клиента",
        )["id"]
        self.deny(
            lambda: self.container(
                foreign, "container.attach", parcel_barcode=parcels[0]["barcode"]
            )
        )

    def test_maintenance_and_retirement_require_empty_leaf_and_are_audited(self):
        a = self.register()
        self.container(a, "container.maintenance")
        self.assertEqual(page(self.svc, self.admin, a)["unit"]["status"], "maintenance")
        self.container(a, "container.activate")
        self.container(a, "container.retire")
        self.deny(lambda: self.container(a, "container.activate"))
        self.assertEqual(len(page(self.svc, self.admin, a)["acts"]), 3)

    def test_barcode_collision_and_stale_version_are_rejected(self):
        self.deny(lambda: self.register("bulk"), "CONTAINER_BARCODE_CONFLICT")
        a = self.register()
        old = page(self.svc, self.admin, a)["unit"]
        self.container(a, "container.maintenance")
        self.deny(
            lambda: self.act(
                "container.activate",
                id=a,
                version=old["version"],
                barcode=old["barcode"],
                physical_confirmed=True,
                reason="Попытка перезаписать старую версию",
            ),
            "VERSION_CONFLICT",
        )

    def test_container_acts_are_immutable(self):
        a = self.register()
        self.container(a, "container.maintenance")
        with self.assertRaises(Exception):
            with self.db.connect() as c:
                c.execute("DELETE FROM handling_unit_acts")

    def test_repack_cannot_silently_remove_a_box_from_reusable_container(self):
        order, parcels = self.packed()
        a = self.register()
        self.container(a, "container.attach", parcel_barcode=parcels[0]["barcode"])
        self.deny(
            lambda: self.act(
                "order.repack",
                id=order,
                version=self.doc(order)["version"],
                parcel_id=parcels[0]["id"],
                barcode=parcels[0]["barcode"],
                reason="Попытка вскрыть место без снятия с тары",
            ),
            "ORDER_IN_CONTAINER",
        )

    def test_inventory_fences_both_physical_unit_and_reserved_accounting_locations(self):
        order, parcels = self.packed()
        a = self.register()
        self.container(a, "container.attach", parcel_barcode=parcels[0]["barcode"])
        self.container(a, "container.move", location_id=self.loc, location_barcode="A-01-01")
        for location in (self.loc, self.pack):
            self.deny(
                lambda: self.act(
                    "inventory.plan",
                    owner_id="owner_main",
                    warehouse_id="wh_main",
                    location_ids=[location],
                    mode="control",
                    reason="Контрольный пересчёт адреса с закрытыми коробками",
                ),
                "CONTAINER_INVENTORY_PROTOCOL",
            )
        self.deny(
            lambda: self.container(a, "container.detach", parcel_barcode=parcels[0]["barcode"]),
            "CONTAINER_PACKING_LOCATION",
        )
        self.container(a, "container.move", location_id=self.pack, location_barcode="PACK-01")
        self.container(a, "container.detach", parcel_barcode=parcels[0]["barcode"])
        self.act(
            "inventory.plan",
            owner_id="owner_main",
            warehouse_id="wh_main",
            location_ids=[self.loc],
            mode="control",
            reason="Тара возвращена и коробки физически сняты",
        )

    def test_unit_move_cannot_enter_address_locked_by_inventory(self):
        a = self.register()
        self.act(
            "inventory.plan",
            owner_id="owner_main",
            warehouse_id="wh_main",
            location_ids=[self.loc],
            mode="blocking",
            reason="Адрес закрыт для физического пересчёта",
        )
        self.deny(
            lambda: self.container(
                a, "container.move", location_id=self.loc, location_barcode="A-01-01"
            ),
            "INVENTORY_LOCKED",
        )

    def test_storage_projects_actual_closed_box_location_without_adding_stock(self):
        from app.storage import browse

        order, parcels = self.packed()
        a = self.register()
        self.container(a, "container.attach", parcel_barcode=parcels[0]["barcode"])
        self.container(a, "container.move", location_id=self.loc, location_barcode="A-01-01")
        view = browse(
            self.svc,
            self.admin,
            {"owner_id": "owner_main", "warehouse_id": "wh_main", "cell_id": self.loc},
        )
        actual = next(x for x in view["orders"] if x["order_id"] == order)
        self.assertEqual(actual["items"][0]["unit_id"], a)
        self.assertTrue(actual["items"][0]["physical_container"])
        self.assertEqual(view["cells"][0]["container_parcels"], 1)
        self.assertEqual(self.total(), 2)


for name in (
    "current",
    "change",
    "start",
    "add",
    "item",
    "commit",
    "parcels",
    "deny",
    "pick",
    "close",
):
    setattr(ContainerBehavior, name, getattr(MultiBehavior, name))
for name in ("packed", "handover", "scan_carrier", "operate", "close_carrier"):
    setattr(ContainerBehavior, name, getattr(CarrierBehavior, name))


class ContainerTests(ContainerBehavior, unittest.TestCase):
    setUpClass = classmethod(base.WarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(base.WarehouseTests.tearDownClass.__func__)
    setUp = base.WarehouseTests.setUp
    tearDown = base.WarehouseTests.tearDown
    act = base.WarehouseTests.act
    state = base.WarehouseTests.state
    user = base.WarehouseTests.user
    receive = base.WarehouseTests.receive
    order = base.WarehouseTests.order
    reserve = base.WarehouseTests.reserve
    ship = base.WarehouseTests.ship
    total = base.WarehouseTests.total
    doc = base.WarehouseTests.doc


@unittest.skipUnless(
    os.environ.get("WAREHOUSE_TEST_PG_DSN"), "PostgreSQL requires explicit isolated DSN"
)
class PostgresContainerTests(ContainerBehavior, unittest.TestCase):
    setUpClass = classmethod(pgbase.PostgresWarehouseTests.setUpClass.__func__)
    tearDownClass = classmethod(pgbase.PostgresWarehouseTests.tearDownClass.__func__)
    setUp = pgbase.PostgresWarehouseTests.setUp
    tearDown = pgbase.PostgresWarehouseTests.tearDown
    act = base.WarehouseTests.act
    state = base.WarehouseTests.state
    user = base.WarehouseTests.user
    receive = base.WarehouseTests.receive
    order = base.WarehouseTests.order
    reserve = base.WarehouseTests.reserve
    ship = base.WarehouseTests.ship
    total = base.WarehouseTests.total
    doc = base.WarehouseTests.doc
