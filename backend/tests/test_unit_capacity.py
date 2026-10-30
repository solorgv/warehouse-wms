import os, unittest
import test_system as base
import test_postgres as pgbase
from test_containers import ContainerBehavior
from app.containers import page


class UnitCapacityBehavior:
    def spec(self, unit, **capacity):
        row = page(self.svc, self.admin, unit)["unit"]
        return self.act(
            "container.capacity.save",
            id=unit,
            version=row["version"],
            barcode=row["barcode"],
            capacity=capacity,
            physical_confirmed=True,
            reason="Ручное измерение параметров оборотной тары",
        )

    def envelope(self, parcel, *dims):
        return self.act(
            "container.parcel.measure",
            parcel_id=parcel["id"],
            barcode=parcel["barcode"],
            outer_mm=list(dims),
            physical_confirmed=True,
            reason="Измерены наружные размеры фактической коробки",
        )

    def test_nested_parcel_limit_is_checked_at_every_ancestor(self):
        order, parcels = self.packed()
        root = self.register("ROOT")
        child = self.register("CHILD")
        self.spec(root, max_parcels=1)
        self.container(
            child,
            "container.nest",
            parent_id=root,
            parent_version=page(self.svc, self.admin, root)["unit"]["version"],
            parent_barcode="ROOT",
        )
        self.container(child, "container.attach", parcel_barcode=parcels[0]["barcode"])
        self.deny(
            lambda: self.container(child, "container.attach", parcel_barcode=parcels[1]["barcode"]),
            "UNIT_PARCELS_EXCEEDED",
        )
        self.assertEqual(len(page(self.svc, self.admin, root)["parcels"]), 1)
        self.assertEqual(self.total(), 2)

    def test_adding_child_contents_invalidates_ancestor_version(self):
        order, parcels = self.packed()
        root = self.register("ROOT")
        child = self.register("CHILD")
        self.container(
            child,
            "container.nest",
            parent_id=root,
            parent_version=page(self.svc, self.admin, root)["unit"]["version"],
            parent_barcode="ROOT",
        )
        old = page(self.svc, self.admin, root)["unit"]
        self.container(child, "container.attach", parcel_barcode=parcels[0]["barcode"])
        self.deny(
            lambda: self.act(
                "container.move",
                id=root,
                version=old["version"],
                barcode="ROOT",
                location_id=self.loc,
                location_barcode="A-01-01",
                reason="Устаревший состав родительской тары",
                physical_confirmed=True,
            ),
            "VERSION_CONFLICT",
        )

    def test_unknown_child_tare_is_not_zero_for_declared_gross_limit(self):
        order, parcels = self.packed()
        root = self.register("ROOT")
        child = self.register("CHILD")
        self.spec(root, tare_g="5", max_gross_g="150")
        self.container(child, "container.attach", parcel_barcode=parcels[0]["barcode"])
        self.deny(
            lambda: self.container(
                child,
                "container.nest",
                parent_id=root,
                parent_version=page(self.svc, self.admin, root)["unit"]["version"],
                parent_barcode="ROOT",
            ),
            "UNIT_WEIGHT_UNKNOWN",
        )
        self.spec(child, tare_g="10")
        self.container(
            child,
            "container.nest",
            parent_id=root,
            parent_version=page(self.svc, self.admin, root)["unit"]["version"],
            parent_barcode="ROOT",
        )
        self.assertEqual(
            page(self.svc, self.admin, root)["capacity"]["loads"][root]["gross_g"], "115"
        )

    def test_physical_measurements_persist_violations_and_block_shipping_until_unloaded(self):
        order, parcels = self.packed()
        unit = self.register()
        self.spec(unit, tare_g="10", max_gross_g="200")
        self.container(unit, "container.attach", parcel_barcode=parcels[0]["barcode"])
        result = self.spec(unit, tare_g="10", max_gross_g="100")
        self.assertTrue(result["issues"])
        self.deny(lambda: self.handover([parcels[0]]), "UNIT_WEIGHT_EXCEEDED")
        self.container(unit, "container.detach", parcel_barcode=parcels[0]["barcode"])
        self.handover([parcels[0]])

    def test_outer_geometry_and_aggregate_volume_are_required_for_limited_unit(self):
        order, parcels = self.packed()
        unit = self.register()
        self.spec(unit, inner_mm=[100, 100, 100], outer_mm=[110, 110, 110])
        self.deny(
            lambda: self.container(unit, "container.attach", parcel_barcode=parcels[0]["barcode"]),
            "UNIT_DIMENSIONS_UNKNOWN",
        )
        self.envelope(parcels[0], 100, 100, 100)
        self.container(unit, "container.attach", parcel_barcode=parcels[0]["barcode"])
        self.envelope(parcels[1], 100, 100, 100)
        self.deny(
            lambda: self.container(unit, "container.attach", parcel_barcode=parcels[1]["barcode"]),
            "UNIT_VOLUME_EXCEEDED",
        )

    def test_new_envelope_does_not_silently_relabel_weight_and_cannot_bypass_size_limit(self):
        order, parcels = self.packed()
        unit = self.register()
        self.spec(unit, inner_mm=[100, 100, 100])
        before = parcels[0]["weight_g"]
        self.envelope(parcels[0], 120, 50, 50)
        self.deny(
            lambda: self.container(unit, "container.attach", parcel_barcode=parcels[0]["barcode"]),
            "UNIT_DIMENSIONS_EXCEEDED",
        )
        self.assertEqual(
            next(x for x in self.state()["parcels"] if x["id"] == parcels[0]["id"])["weight_g"],
            before,
        )

    def test_direct_children_limit_and_no_zero_unknown_conflation(self):
        root = self.register("ROOT")
        child = self.register("CHILD")
        self.spec(root, max_children=0, tare_g="0")
        self.deny(
            lambda: self.container(
                child,
                "container.nest",
                parent_id=root,
                parent_version=page(self.svc, self.admin, root)["unit"]["version"],
                parent_barcode="ROOT",
            ),
            "UNIT_CHILDREN_EXCEEDED",
        )
        self.assertEqual(
            page(self.svc, self.admin, root)["capacity"]["loads"][root]["gross_g"], "0"
        )

    def test_limits_and_envelope_histories_are_immutable(self):
        order, parcels = self.packed()
        unit = self.register()
        self.spec(unit, tare_g="5")
        self.envelope(parcels[0], 100, 100, 100)
        for table in ("handling_unit_specs", "parcel_envelopes"):
            with self.assertRaises(Exception):
                with self.db.connect() as c:
                    c.execute("DELETE FROM " + table)

    def test_bad_dimension_and_negative_or_fractional_count_limits_are_rejected(self):
        unit = self.register()
        self.deny(lambda: self.spec(unit, outer_mm=[100.5, 100, 100]))
        self.deny(lambda: self.spec(unit, max_children="1.5"))
        self.deny(lambda: self.spec(unit, tare_g="-1"))


for name in (
    "register",
    "container",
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
    "packed",
    "handover",
    "scan_carrier",
    "operate",
    "close_carrier",
):
    setattr(UnitCapacityBehavior, name, getattr(ContainerBehavior, name))


class UnitCapacityTests(UnitCapacityBehavior, unittest.TestCase):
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
    os.environ.get("WAREHOUSE_TEST_PG_DSN"), "Explicit isolated PostgreSQL DSN required"
)
class PostgresUnitCapacityTests(UnitCapacityBehavior, unittest.TestCase):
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
