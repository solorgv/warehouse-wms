"""Department workspaces and versioned operational policies, schema16."""

SCHEMA_OPERATIONS = r"""
CREATE TABLE IF NOT EXISTS staff_profiles(user_id TEXT PRIMARY KEY REFERENCES users(id),departments TEXT NOT NULL,zones TEXT NOT NULL DEFAULT '[]',qualifications TEXT NOT NULL DEFAULT '{}',require_shift INTEGER NOT NULL DEFAULT 0,require_device INTEGER NOT NULL DEFAULT 0,version INTEGER NOT NULL DEFAULT 1,updated_by TEXT NOT NULL REFERENCES users(id),updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS work_stations(id TEXT PRIMARY KEY,location_id TEXT NOT NULL REFERENCES locations(id),warehouse_id TEXT NOT NULL REFERENCES warehouses(id),code TEXT NOT NULL UNIQUE,name TEXT NOT NULL,departments TEXT NOT NULL,qualifications TEXT NOT NULL DEFAULT '[]',active INTEGER NOT NULL DEFAULT 1,version INTEGER NOT NULL DEFAULT 1,updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS work_pairings(id TEXT PRIMARY KEY,station_id TEXT NOT NULL REFERENCES work_stations(id),code_hash TEXT NOT NULL UNIQUE,expires TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,used_device_id TEXT);
CREATE TABLE IF NOT EXISTS work_devices(id TEXT PRIMARY KEY,station_id TEXT NOT NULL REFERENCES work_stations(id),token_hash TEXT NOT NULL UNIQUE,issued_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,expires TEXT NOT NULL,revoked INTEGER NOT NULL DEFAULT 0,revoked_by TEXT REFERENCES users(id),revoked_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS work_shifts(id TEXT PRIMARY KEY,warehouse_id TEXT NOT NULL REFERENCES warehouses(id),name TEXT NOT NULL,department TEXT NOT NULL,start_at TEXT NOT NULL,end_at TEXT NOT NULL,members TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'planned',version INTEGER NOT NULL DEFAULT 1,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS work_clocks(id TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id),shift_id TEXT REFERENCES work_shifts(id),warehouse_id TEXT NOT NULL REFERENCES warehouses(id),station_id TEXT REFERENCES work_stations(id),state TEXT NOT NULL,start_at TEXT NOT NULL,segment_at TEXT NOT NULL,ended_at TEXT NOT NULL DEFAULT '',version INTEGER NOT NULL DEFAULT 1);
CREATE UNIQUE INDEX IF NOT EXISTS work_clock_one_open ON work_clocks(user_id)WHERE ended_at='';
CREATE TABLE IF NOT EXISTS work_intervals(id TEXT PRIMARY KEY,clock_id TEXT NOT NULL REFERENCES work_clocks(id),user_id TEXT NOT NULL REFERENCES users(id),state TEXT NOT NULL,start_at TEXT NOT NULL,end_at TEXT NOT NULL,reason TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS work_interval_no_update BEFORE UPDATE ON work_intervals BEGIN SELECT RAISE(ABORT,'Интервал рабочего времени неизменяем');END;
CREATE TRIGGER IF NOT EXISTS work_interval_no_delete BEFORE DELETE ON work_intervals BEGIN SELECT RAISE(ABORT,'История рабочего времени сохраняется');END;
CREATE TABLE IF NOT EXISTS ops_profiles(id TEXT PRIMARY KEY,kind TEXT NOT NULL,code TEXT NOT NULL,name TEXT NOT NULL,owner_id TEXT REFERENCES owners(id),warehouse_id TEXT REFERENCES warehouses(id),category TEXT NOT NULL DEFAULT '',channel TEXT NOT NULL DEFAULT '',priority INTEGER NOT NULL DEFAULT 0,active INTEGER NOT NULL DEFAULT 1,current_revision INTEGER NOT NULL,version INTEGER NOT NULL DEFAULT 1,updated TEXT NOT NULL,UNIQUE(kind,code));
CREATE TABLE IF NOT EXISTS ops_profile_versions(id TEXT PRIMARY KEY,profile_id TEXT NOT NULL REFERENCES ops_profiles(id),revision INTEGER NOT NULL,snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,UNIQUE(profile_id,revision));
CREATE TRIGGER IF NOT EXISTS ops_profile_version_no_update BEFORE UPDATE ON ops_profile_versions BEGIN SELECT RAISE(ABORT,'Опубликованная версия профиля неизменяема');END;
CREATE TRIGGER IF NOT EXISTS ops_profile_version_no_delete BEFORE DELETE ON ops_profile_versions BEGIN SELECT RAISE(ABORT,'Версии профиля сохраняются');END;
CREATE TABLE IF NOT EXISTS product_measurements(id TEXT PRIMARY KEY,product_id TEXT NOT NULL REFERENCES products(id),revision INTEGER NOT NULL,product_version INTEGER NOT NULL,weight_g TEXT NOT NULL,length_mm INTEGER NOT NULL,width_mm INTEGER NOT NULL,height_mm INTEGER NOT NULL,source TEXT NOT NULL,reason TEXT NOT NULL,evidence TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,UNIQUE(product_id,revision));
CREATE TRIGGER IF NOT EXISTS product_measurement_no_update BEFORE UPDATE ON product_measurements BEGIN SELECT RAISE(ABORT,'Измерение товара неизменяемо');END;
CREATE TRIGGER IF NOT EXISTS product_measurement_no_delete BEFORE DELETE ON product_measurements BEGIN SELECT RAISE(ABORT,'История измерений сохраняется');END;
CREATE TABLE IF NOT EXISTS receipt_serial_pool(id TEXT PRIMARY KEY,receipt_id TEXT NOT NULL REFERENCES documents(id),product_id TEXT NOT NULL REFERENCES products(id),serial TEXT NOT NULL,mark_raw TEXT NOT NULL DEFAULT '',created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,used_event_id TEXT REFERENCES events(id),UNIQUE(receipt_id,product_id,serial));
CREATE INDEX IF NOT EXISTS events_actor_created ON events(user_id,created);
CREATE INDEX IF NOT EXISTS work_intervals_actor_period ON work_intervals(user_id,start_at,end_at);
CREATE INDEX IF NOT EXISTS work_shifts_period ON work_shifts(start_at,end_at);
CREATE TABLE IF NOT EXISTS quality_cases(id TEXT PRIMARY KEY,case_index INTEGER NOT NULL,document_id TEXT NOT NULL REFERENCES documents(id),owner_id TEXT NOT NULL REFERENCES owners(id),warehouse_id TEXT NOT NULL REFERENCES warehouses(id),stage TEXT NOT NULL,product_id TEXT NOT NULL REFERENCES products(id),target_id TEXT NOT NULL,profile_version_id TEXT NOT NULL REFERENCES ops_profile_versions(id),status TEXT NOT NULL,snapshot TEXT NOT NULL,assigned_to TEXT NOT NULL REFERENCES users(id),lease TEXT NOT NULL,lease_until TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1,created TEXT NOT NULL,act_id TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS quality_one_open_target ON quality_cases(document_id,stage,product_id,target_id)WHERE status='in_progress';
CREATE INDEX IF NOT EXISTS quality_cases_target ON quality_cases(document_id,product_id,target_id,status);
CREATE TABLE IF NOT EXISTS quality_samples(id TEXT PRIMARY KEY,case_id TEXT NOT NULL REFERENCES quality_cases(id),source_id TEXT NOT NULL,product_id TEXT NOT NULL REFERENCES products(id),quantity TEXT NOT NULL,serial_key TEXT NOT NULL DEFAULT '',barcode TEXT NOT NULL,analytics TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS quality_sample_serial ON quality_samples(case_id,serial_key)WHERE serial_key<>'';
CREATE TABLE IF NOT EXISTS quality_answers(id TEXT PRIMARY KEY,case_id TEXT NOT NULL REFERENCES quality_cases(id),answer_index INTEGER NOT NULL,code TEXT NOT NULL,value TEXT NOT NULL,evidence TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS quality_acts(id TEXT PRIMARY KEY,case_id TEXT NOT NULL UNIQUE REFERENCES quality_cases(id),snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS quality_uses(id TEXT PRIMARY KEY,act_id TEXT NOT NULL REFERENCES quality_acts(id),document_id TEXT NOT NULL REFERENCES documents(id),target_id TEXT NOT NULL,quantity TEXT NOT NULL,action TEXT NOT NULL,event_id TEXT NOT NULL REFERENCES events(id),created TEXT NOT NULL,allocations TEXT NOT NULL DEFAULT '{}',scope_key TEXT NOT NULL DEFAULT '');
CREATE TRIGGER IF NOT EXISTS quality_sample_no_update BEFORE UPDATE ON quality_samples BEGIN SELECT RAISE(ABORT,'Скан образца неизменяем');END;
CREATE TRIGGER IF NOT EXISTS quality_sample_no_delete BEFORE DELETE ON quality_samples BEGIN SELECT RAISE(ABORT,'Скан образца сохраняется');END;
CREATE TRIGGER IF NOT EXISTS quality_answer_no_update BEFORE UPDATE ON quality_answers BEGIN SELECT RAISE(ABORT,'Ответ контроля неизменяем');END;
CREATE TRIGGER IF NOT EXISTS quality_answer_no_delete BEFORE DELETE ON quality_answers BEGIN SELECT RAISE(ABORT,'История ответов сохраняется');END;
CREATE TRIGGER IF NOT EXISTS quality_act_no_update BEFORE UPDATE ON quality_acts BEGIN SELECT RAISE(ABORT,'Акт контроля неизменяем');END;
CREATE TRIGGER IF NOT EXISTS quality_act_no_delete BEFORE DELETE ON quality_acts BEGIN SELECT RAISE(ABORT,'Акт контроля сохраняется');END;
CREATE TRIGGER IF NOT EXISTS quality_use_no_update BEFORE UPDATE ON quality_uses BEGIN SELECT RAISE(ABORT,'Применение решения неизменяемо');END;
CREATE TRIGGER IF NOT EXISTS quality_use_no_delete BEFORE DELETE ON quality_uses BEGIN SELECT RAISE(ABORT,'Применение решения сохраняется');END;
CREATE TABLE IF NOT EXISTS packing_consumptions(id TEXT PRIMARY KEY,document_id TEXT NOT NULL REFERENCES documents(id),session_id TEXT REFERENCES scan_sessions(id),operation_key TEXT NOT NULL UNIQUE,place_id TEXT NOT NULL,revision INTEGER NOT NULL,snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,event_id TEXT NOT NULL REFERENCES events(id),created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS packing_consumption_no_update BEFORE UPDATE ON packing_consumptions BEGIN SELECT RAISE(ABORT,'Расход упаковки неизменяем');END;
CREATE TRIGGER IF NOT EXISTS packing_consumption_no_delete BEFORE DELETE ON packing_consumptions BEGIN SELECT RAISE(ABORT,'История расхода упаковки сохраняется');END;
CREATE TABLE IF NOT EXISTS instruction_runs(id TEXT PRIMARY KEY,document_id TEXT NOT NULL REFERENCES documents(id),profile_version_id TEXT NOT NULL REFERENCES ops_profile_versions(id),code TEXT NOT NULL,scope_key TEXT NOT NULL,snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,event_id TEXT NOT NULL REFERENCES events(id),created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,UNIQUE(document_id,profile_version_id,code,scope_key));
CREATE TRIGGER IF NOT EXISTS instruction_run_no_update BEFORE UPDATE ON instruction_runs BEGIN SELECT RAISE(ABORT,'Выполнение инструкции неизменяемо');END;
CREATE TRIGGER IF NOT EXISTS instruction_run_no_delete BEFORE DELETE ON instruction_runs BEGIN SELECT RAISE(ABORT,'История выполнения инструкции сохраняется');END;
CREATE TABLE IF NOT EXISTS instruction_print_jobs(id TEXT PRIMARY KEY,document_id TEXT NOT NULL REFERENCES documents(id),profile_version_id TEXT NOT NULL REFERENCES ops_profile_versions(id),code TEXT NOT NULL,scope_key TEXT NOT NULL,barcode TEXT NOT NULL UNIQUE,snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,confirmed_run_id TEXT REFERENCES instruction_runs(id));
"""

SCHEMA_OPERATION_FACTS = {
    "quality_cases": [
        "id",
        "case_index",
        "document_id",
        "owner_id",
        "warehouse_id",
        "stage",
        "product_id",
        "target_id",
        "profile_version_id",
        "snapshot",
        "created",
    ],
    "receipt_serial_pool": [
        "id",
        "receipt_id",
        "product_id",
        "serial",
        "mark_raw",
        "created_by",
        "created",
    ],
    "work_devices": [
        "id",
        "station_id",
        "token_hash",
        "issued_by",
        "created",
        "expires",
    ],
    "instruction_print_jobs": [
        "id",
        "document_id",
        "profile_version_id",
        "code",
        "scope_key",
        "barcode",
        "snapshot",
        "sha256",
        "created_by",
        "created",
    ],
}
for _table, _columns in SCHEMA_OPERATION_FACTS.items():
    _condition = " OR ".join("NEW." + key + " IS NOT OLD." + key for key in _columns)
    _marker = {
        "receipt_serial_pool": "OLD.used_event_id IS NOT NULL AND NEW.used_event_id IS NOT OLD.used_event_id",
        "work_devices": "OLD.revoked=1 AND NEW.revoked<>1",
        "instruction_print_jobs": "OLD.confirmed_run_id IS NOT NULL AND NEW.confirmed_run_id IS NOT OLD.confirmed_run_id",
    }.get(_table)
    if _marker:
        _condition += " OR (" + _marker + ")"
    SCHEMA_OPERATIONS += (
        "CREATE TRIGGER IF NOT EXISTS "
        + _table
        + "_facts_update BEFORE UPDATE ON "
        + _table
        + " WHEN "
        + _condition
        + " BEGIN SELECT RAISE(ABORT,'Immutable operational facts');END;"
    )
    SCHEMA_OPERATIONS += (
        "CREATE TRIGGER IF NOT EXISTS "
        + _table
        + "_facts_delete BEFORE DELETE ON "
        + _table
        + " BEGIN SELECT RAISE(ABORT,'Operational history is retained');END;"
    )

SCHEMA_OPERATIONS += """
CREATE TABLE IF NOT EXISTS instruction_placements(id TEXT PRIMARY KEY,run_id TEXT NOT NULL REFERENCES instruction_runs(id),document_id TEXT NOT NULL REFERENCES documents(id),session_id TEXT NOT NULL REFERENCES scan_sessions(id),place_id TEXT NOT NULL,revision INTEGER NOT NULL,snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,event_id TEXT NOT NULL REFERENCES events(id),created TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS instruction_placement_no_update BEFORE UPDATE ON instruction_placements BEGIN SELECT RAISE(ABORT,'Physical placement is immutable');END;
CREATE TRIGGER IF NOT EXISTS instruction_placement_no_delete BEFORE DELETE ON instruction_placements BEGIN SELECT RAISE(ABORT,'Physical placement history is retained');END;
"""

SCHEMA_OPERATIONS += """
CREATE TABLE IF NOT EXISTS handling_units(id TEXT PRIMARY KEY,owner_id TEXT REFERENCES owners(id),warehouse_id TEXT NOT NULL REFERENCES warehouses(id),location_id TEXT NOT NULL REFERENCES locations(id),barcode TEXT NOT NULL UNIQUE,name TEXT NOT NULL,kind TEXT NOT NULL,status TEXT NOT NULL,parent_id TEXT REFERENCES handling_units(id),custodian TEXT NOT NULL DEFAULT '',version INTEGER NOT NULL DEFAULT 1,created TEXT NOT NULL,updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS handling_unit_members(id TEXT PRIMARY KEY,unit_id TEXT NOT NULL REFERENCES handling_units(id),parcel_id TEXT NOT NULL REFERENCES parcels(id),active INTEGER NOT NULL DEFAULT 1,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,ended_at TEXT NOT NULL DEFAULT '',ended_by TEXT REFERENCES users(id),reason TEXT NOT NULL DEFAULT '');
CREATE UNIQUE INDEX IF NOT EXISTS handling_unit_one_parcel ON handling_unit_members(parcel_id)WHERE active=1;
CREATE TABLE IF NOT EXISTS handling_unit_acts(id TEXT PRIMARY KEY,unit_id TEXT NOT NULL REFERENCES handling_units(id),event_id TEXT NOT NULL REFERENCES events(id),snapshot TEXT NOT NULL,created TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS handling_unit_act_no_update BEFORE UPDATE ON handling_unit_acts BEGIN SELECT RAISE(ABORT,'Container act is immutable');END;
CREATE TRIGGER IF NOT EXISTS handling_unit_act_no_delete BEFORE DELETE ON handling_unit_acts BEGIN SELECT RAISE(ABORT,'Container history is retained');END;
CREATE TABLE IF NOT EXISTS carrier_handovers(id TEXT PRIMARY KEY,number TEXT NOT NULL UNIQUE,owner_id TEXT NOT NULL REFERENCES owners(id),warehouse_id TEXT NOT NULL REFERENCES warehouses(id),carrier TEXT NOT NULL,reference TEXT NOT NULL DEFAULT '',status TEXT NOT NULL DEFAULT 'open',assigned_to TEXT NOT NULL REFERENCES users(id),version INTEGER NOT NULL DEFAULT 1,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,closed TEXT NOT NULL DEFAULT '',act_id TEXT);
CREATE TABLE IF NOT EXISTS carrier_handover_items(id TEXT PRIMARY KEY,handover_id TEXT NOT NULL REFERENCES carrier_handovers(id),parcel_id TEXT NOT NULL REFERENCES parcels(id),order_id TEXT NOT NULL REFERENCES documents(id),status TEXT NOT NULL DEFAULT 'expected',created TEXT NOT NULL,UNIQUE(handover_id,parcel_id));
CREATE TABLE IF NOT EXISTS carrier_decisions(id TEXT PRIMARY KEY,item_id TEXT NOT NULL UNIQUE REFERENCES carrier_handover_items(id),handover_id TEXT NOT NULL REFERENCES carrier_handovers(id),parcel_id TEXT NOT NULL REFERENCES parcels(id),order_id TEXT NOT NULL REFERENCES documents(id),decision TEXT NOT NULL,snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,event_id TEXT NOT NULL REFERENCES events(id),created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS carrier_refusal_resolutions(id TEXT PRIMARY KEY,decision_id TEXT NOT NULL UNIQUE REFERENCES carrier_decisions(id),parcel_id TEXT NOT NULL REFERENCES parcels(id),reason TEXT NOT NULL,event_id TEXT NOT NULL REFERENCES events(id),created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS carrier_handover_acts(id TEXT PRIMARY KEY,handover_id TEXT NOT NULL UNIQUE REFERENCES carrier_handovers(id),snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,event_id TEXT NOT NULL REFERENCES events(id),created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS carrier_decision_no_update BEFORE UPDATE ON carrier_decisions BEGIN SELECT RAISE(ABORT,'Carrier decision is immutable');END;
CREATE TRIGGER IF NOT EXISTS carrier_decision_no_delete BEFORE DELETE ON carrier_decisions BEGIN SELECT RAISE(ABORT,'Carrier decision history is retained');END;
CREATE TRIGGER IF NOT EXISTS carrier_resolution_no_update BEFORE UPDATE ON carrier_refusal_resolutions BEGIN SELECT RAISE(ABORT,'Carrier refusal resolution is immutable');END;
CREATE TRIGGER IF NOT EXISTS carrier_resolution_no_delete BEFORE DELETE ON carrier_refusal_resolutions BEGIN SELECT RAISE(ABORT,'Carrier refusal history is retained');END;
CREATE TRIGGER IF NOT EXISTS carrier_act_no_update BEFORE UPDATE ON carrier_handover_acts BEGIN SELECT RAISE(ABORT,'Carrier handover act is immutable');END;
CREATE TRIGGER IF NOT EXISTS carrier_act_no_delete BEFORE DELETE ON carrier_handover_acts BEGIN SELECT RAISE(ABORT,'Carrier handover history is retained');END;
"""

_OPERATION_EXTRA_FACTS = {
    "handling_units": ["id", "owner_id", "warehouse_id", "barcode", "kind", "created"],
    "handling_unit_members": ["id", "unit_id", "parcel_id", "created_by", "created"],
    "carrier_handover_items": ["id", "handover_id", "parcel_id", "order_id", "created"],
    "carrier_handovers": [
        "id",
        "number",
        "owner_id",
        "warehouse_id",
        "carrier",
        "reference",
        "created_by",
        "created",
    ],
}
SCHEMA_OPERATION_FACTS.update(_OPERATION_EXTRA_FACTS)
for _table, _columns in _OPERATION_EXTRA_FACTS.items():
    _condition = " OR ".join("NEW." + key + " IS NOT OLD." + key for key in _columns)
    _marker = {
        "handling_unit_members": "OLD.active=0 AND NEW.active<>0",
        "carrier_handover_items": "OLD.status<>'expected'AND NEW.status IS NOT OLD.status",
        "carrier_handovers": "OLD.status='closed'AND (NEW.status IS NOT OLD.status OR NEW.closed IS NOT OLD.closed OR NEW.act_id IS NOT OLD.act_id)",
    }.get(_table)
    if _marker:
        _condition += " OR (" + _marker + ")"
    SCHEMA_OPERATIONS += (
        "\nCREATE TRIGGER IF NOT EXISTS "
        + _table
        + "_facts_update BEFORE UPDATE ON "
        + _table
        + " WHEN "
        + _condition
        + " BEGIN SELECT RAISE(ABORT,'Immutable operational facts');END;"
    )
    SCHEMA_OPERATIONS += (
        "\nCREATE TRIGGER IF NOT EXISTS "
        + _table
        + "_facts_delete BEFORE DELETE ON "
        + _table
        + " BEGIN SELECT RAISE(ABORT,'Operational history is retained');END;"
    )

from app.infrastructure.persistence.schemas.unit_operations import (
    SCHEMA_UNIT_OPERATIONS,
    FACTS as UNIT_FACTS,
)

SCHEMA_OPERATIONS += SCHEMA_UNIT_OPERATIONS
SCHEMA_OPERATION_FACTS.update(UNIT_FACTS)
from app.infrastructure.persistence.schemas.unit_resolution import (
    SCHEMA_UNIT_RESOLUTION,
    FACTS as UNIT_RESOLUTION_FACTS,
)

SCHEMA_OPERATIONS += SCHEMA_UNIT_RESOLUTION
SCHEMA_OPERATION_FACTS.update(UNIT_RESOLUTION_FACTS)
