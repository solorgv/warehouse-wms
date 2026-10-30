"""Schema17: physical unit limits, blind unit counts and operational metrics."""

SCHEMA_UNIT_OPERATIONS = r"""
CREATE TABLE IF NOT EXISTS handling_unit_specs(id TEXT PRIMARY KEY,unit_id TEXT NOT NULL REFERENCES handling_units(id),revision INTEGER NOT NULL,snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,UNIQUE(unit_id,revision));
CREATE TABLE IF NOT EXISTS parcel_envelopes(id TEXT PRIMARY KEY,parcel_id TEXT NOT NULL REFERENCES parcels(id),revision INTEGER NOT NULL,snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,UNIQUE(parcel_id,revision));
CREATE TABLE IF NOT EXISTS unit_inventories(id TEXT PRIMARY KEY REFERENCES documents(id),unit_id TEXT NOT NULL REFERENCES handling_units(id),mode TEXT NOT NULL,snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,round_number INTEGER NOT NULL DEFAULT 1,custodian_id TEXT REFERENCES users(id),created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS unit_inventory_locks(unit_id TEXT PRIMARY KEY REFERENCES handling_units(id),inventory_id TEXT NOT NULL REFERENCES unit_inventories(id));
CREATE TABLE IF NOT EXISTS unit_inventory_parcel_locks(parcel_id TEXT PRIMARY KEY REFERENCES parcels(id),inventory_id TEXT NOT NULL REFERENCES unit_inventories(id));
CREATE TABLE IF NOT EXISTS unit_inventory_rounds(id TEXT PRIMARY KEY,inventory_id TEXT NOT NULL REFERENCES unit_inventories(id),number INTEGER NOT NULL,status TEXT NOT NULL DEFAULT 'counting',operator_id TEXT REFERENCES users(id),lease TEXT NOT NULL DEFAULT '',version INTEGER NOT NULL DEFAULT 1,created TEXT NOT NULL,submitted TEXT NOT NULL DEFAULT '',UNIQUE(inventory_id,number));
CREATE TABLE IF NOT EXISTS unit_inventory_participants(round_id TEXT NOT NULL REFERENCES unit_inventory_rounds(id),user_id TEXT NOT NULL REFERENCES users(id),PRIMARY KEY(round_id,user_id));
CREATE TABLE IF NOT EXISTS unit_inventory_disclosures(inventory_id TEXT NOT NULL REFERENCES unit_inventories(id),round_number INTEGER NOT NULL,user_id TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,PRIMARY KEY(inventory_id,round_number,user_id));
CREATE TABLE IF NOT EXISTS unit_inventory_scans(id TEXT PRIMARY KEY,round_id TEXT NOT NULL REFERENCES unit_inventory_rounds(id),kind TEXT NOT NULL,barcode TEXT NOT NULL,parent_barcode TEXT NOT NULL DEFAULT '',parcel_barcode TEXT NOT NULL DEFAULT '',product_id TEXT REFERENCES products(id),quantity TEXT NOT NULL DEFAULT '1',analytics TEXT NOT NULL DEFAULT '{}',created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS unit_inventory_voids(id TEXT PRIMARY KEY,scan_id TEXT NOT NULL UNIQUE REFERENCES unit_inventory_scans(id),reason TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS unit_inventory_openings(id TEXT PRIMARY KEY,inventory_id TEXT NOT NULL REFERENCES unit_inventories(id),parcel_id TEXT NOT NULL REFERENCES parcels(id),previous_status TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,UNIQUE(inventory_id,parcel_id));
CREATE TABLE IF NOT EXISTS unit_inventory_acts(id TEXT PRIMARY KEY,inventory_id TEXT NOT NULL UNIQUE REFERENCES unit_inventories(id),snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,event_id TEXT NOT NULL REFERENCES events(id),created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
"""
FACTS = {
    "handling_unit_specs": (
        "id",
        "unit_id",
        "revision",
        "snapshot",
        "sha256",
        "created_by",
        "created",
    ),
    "parcel_envelopes": (
        "id",
        "parcel_id",
        "revision",
        "snapshot",
        "sha256",
        "created_by",
        "created",
    ),
    "unit_inventories": (
        "id",
        "unit_id",
        "mode",
        "snapshot",
        "sha256",
        "created_by",
        "created",
    ),
    "unit_inventory_scans": (
        "id",
        "round_id",
        "kind",
        "barcode",
        "parent_barcode",
        "parcel_barcode",
        "product_id",
        "quantity",
        "analytics",
        "created_by",
        "created",
    ),
    "unit_inventory_voids": ("id", "scan_id", "reason", "created_by", "created"),
    "unit_inventory_openings": (
        "id",
        "inventory_id",
        "parcel_id",
        "previous_status",
        "created_by",
        "created",
    ),
    "unit_inventory_acts": (
        "id",
        "inventory_id",
        "snapshot",
        "sha256",
        "event_id",
        "created_by",
        "created",
    ),
    "unit_inventory_rounds": ("id", "inventory_id", "number", "created"),
    "unit_inventory_participants": ("round_id", "user_id"),
    "unit_inventory_disclosures": (
        "inventory_id",
        "round_number",
        "user_id",
        "created",
    ),
}
from app.infrastructure.persistence.schemas.labor import (
    SCHEMA_LABOR,
    FACTS as LABOR_FACTS,
)

SCHEMA_UNIT_OPERATIONS += SCHEMA_LABOR
FACTS.update(LABOR_FACTS)
for table, columns in FACTS.items():
    condition = " OR ".join("NEW." + column + " IS NOT OLD." + column for column in columns)
    SCHEMA_UNIT_OPERATIONS += (
        "\nCREATE TRIGGER IF NOT EXISTS "
        + table
        + "_facts_update BEFORE UPDATE ON "
        + table
        + " WHEN "
        + condition
        + " BEGIN SELECT RAISE(ABORT,'Immutable unit operation facts');END;"
    )
    SCHEMA_UNIT_OPERATIONS += (
        "\nCREATE TRIGGER IF NOT EXISTS "
        + table
        + "_facts_delete BEFORE DELETE ON "
        + table
        + " BEGIN SELECT RAISE(ABORT,'Unit operation history is retained');END;"
    )
