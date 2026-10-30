"""Schema18: witnessed unpacking and independently posted count differences."""

SCHEMA_UNIT_RESOLUTION = r"""
CREATE TABLE IF NOT EXISTS unit_resolutions(id TEXT PRIMARY KEY,inventory_id TEXT NOT NULL UNIQUE REFERENCES unit_inventories(id),status TEXT NOT NULL DEFAULT 'planned',revision INTEGER NOT NULL DEFAULT 1,operator_id TEXT REFERENCES users(id),lease TEXT NOT NULL DEFAULT '',version INTEGER NOT NULL DEFAULT 1,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS unit_resolution_plans(id TEXT PRIMARY KEY,resolution_id TEXT NOT NULL REFERENCES unit_resolutions(id),revision INTEGER NOT NULL,snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,UNIQUE(resolution_id,revision));
CREATE TABLE IF NOT EXISTS unit_resolution_participants(resolution_id TEXT NOT NULL REFERENCES unit_resolutions(id),user_id TEXT NOT NULL REFERENCES users(id),PRIMARY KEY(resolution_id,user_id));
CREATE TABLE IF NOT EXISTS unit_resolution_places(resolution_id TEXT NOT NULL REFERENCES unit_resolutions(id),parcel_id TEXT NOT NULL REFERENCES parcels(id),status TEXT NOT NULL DEFAULT 'pending',PRIMARY KEY(resolution_id,parcel_id));
CREATE TABLE IF NOT EXISTS unit_resolution_scans(id TEXT PRIMARY KEY,resolution_id TEXT NOT NULL REFERENCES unit_resolutions(id),parcel_barcode TEXT NOT NULL,product_id TEXT NOT NULL REFERENCES products(id),quantity TEXT NOT NULL,analytics TEXT NOT NULL,barcode TEXT NOT NULL,serial_barcode TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS unit_resolution_voids(id TEXT PRIMARY KEY,scan_id TEXT NOT NULL UNIQUE REFERENCES unit_resolution_scans(id),reason TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS unit_resolution_steps(id TEXT PRIMARY KEY,resolution_id TEXT NOT NULL REFERENCES unit_resolutions(id),action TEXT NOT NULL,snapshot TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS unit_resolution_acts(id TEXT PRIMARY KEY,resolution_id TEXT NOT NULL UNIQUE REFERENCES unit_resolutions(id),snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,event_id TEXT NOT NULL REFERENCES events(id),created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
"""
FACTS = {
    "unit_resolutions": ("id", "inventory_id", "created_by", "created"),
    "unit_resolution_plans": (
        "id",
        "resolution_id",
        "revision",
        "snapshot",
        "sha256",
        "created_by",
        "created",
    ),
    "unit_resolution_participants": ("resolution_id", "user_id"),
    "unit_resolution_places": ("resolution_id", "parcel_id"),
    "unit_resolution_scans": (
        "id",
        "resolution_id",
        "parcel_barcode",
        "product_id",
        "quantity",
        "analytics",
        "barcode",
        "serial_barcode",
        "created_by",
        "created",
    ),
    "unit_resolution_voids": ("id", "scan_id", "reason", "created_by", "created"),
    "unit_resolution_steps": (
        "id",
        "resolution_id",
        "action",
        "snapshot",
        "created_by",
        "created",
    ),
    "unit_resolution_acts": (
        "id",
        "resolution_id",
        "snapshot",
        "sha256",
        "event_id",
        "created_by",
        "created",
    ),
}
for table, columns in FACTS.items():
    condition = " OR ".join("NEW." + key + " IS NOT OLD." + key for key in columns)
    SCHEMA_UNIT_RESOLUTION += (
        "\nCREATE TRIGGER IF NOT EXISTS "
        + table
        + "_facts_update BEFORE UPDATE ON "
        + table
        + " WHEN "
        + condition
        + " BEGIN SELECT RAISE(ABORT,'Immutable unit resolution facts');END;"
    )
    SCHEMA_UNIT_RESOLUTION += (
        "\nCREATE TRIGGER IF NOT EXISTS "
        + table
        + "_facts_delete BEFORE DELETE ON "
        + table
        + " BEGIN SELECT RAISE(ABORT,'Unit resolution history is retained');END;"
    )
