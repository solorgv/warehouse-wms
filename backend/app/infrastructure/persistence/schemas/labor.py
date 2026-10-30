SCHEMA_LABOR = r"""
CREATE TABLE IF NOT EXISTS labor_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS labor_norms(id TEXT PRIMARY KEY,code TEXT NOT NULL UNIQUE,name TEXT NOT NULL,owner_id TEXT REFERENCES owners(id),warehouse_id TEXT REFERENCES warehouses(id),operation TEXT NOT NULL,metric TEXT NOT NULL,unit TEXT NOT NULL,priority INTEGER NOT NULL DEFAULT 0,active INTEGER NOT NULL DEFAULT 1,current_revision INTEGER NOT NULL DEFAULT 1,version INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS labor_norm_versions(id TEXT PRIMARY KEY,norm_id TEXT NOT NULL REFERENCES labor_norms(id),revision INTEGER NOT NULL,snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,UNIQUE(norm_id,revision));
CREATE TABLE IF NOT EXISTS labor_facts(id TEXT PRIMARY KEY,event_id TEXT NOT NULL REFERENCES events(id),fact_key TEXT NOT NULL,user_id TEXT NOT NULL REFERENCES users(id),clock_id TEXT REFERENCES work_clocks(id),shift_id TEXT REFERENCES work_shifts(id),owner_id TEXT NOT NULL,warehouse_id TEXT NOT NULL,zone TEXT NOT NULL,department TEXT NOT NULL,operation TEXT NOT NULL,metric TEXT NOT NULL,quantity TEXT NOT NULL,unit TEXT NOT NULL,rework INTEGER NOT NULL,category TEXT NOT NULL,norm_version_id TEXT REFERENCES labor_norm_versions(id),norm_seconds TEXT,snapshot TEXT NOT NULL,created TEXT NOT NULL,UNIQUE(event_id,fact_key));
CREATE INDEX IF NOT EXISTS labor_facts_worker_period ON labor_facts(user_id,created);
CREATE INDEX IF NOT EXISTS labor_facts_scope_period ON labor_facts(owner_id,warehouse_id,created);
"""
FACTS = {
    "labor_norms": (
        "id",
        "code",
        "owner_id",
        "warehouse_id",
        "operation",
        "metric",
        "unit",
    ),
    "labor_norm_versions": (
        "id",
        "norm_id",
        "revision",
        "snapshot",
        "sha256",
        "created_by",
        "created",
    ),
    "labor_facts": (
        "id",
        "event_id",
        "fact_key",
        "user_id",
        "clock_id",
        "shift_id",
        "owner_id",
        "warehouse_id",
        "zone",
        "department",
        "operation",
        "metric",
        "quantity",
        "unit",
        "rework",
        "category",
        "norm_version_id",
        "norm_seconds",
        "snapshot",
        "created",
    ),
    "labor_meta": ("key", "value"),
}
