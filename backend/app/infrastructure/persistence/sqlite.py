from app.shared.primitives import now, uid, dumps, dec, qty, password_hash, password_ok
import sqlite3, json, secrets, hashlib, hmac
from pathlib import Path
from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
from contextvars import ContextVar
from contextlib import contextmanager

_connections = ContextVar("warehouse_connections", default={})


class DecimalSum:
    def __init__(self):
        self.value = Decimal(0)

    def step(self, value):
        if value is not None:
            self.value += Decimal(str(value))

    def finalize(self):
        return str(self.value)


def current_connection(db):
    return _connections.get().get(id(db))


@contextmanager
def bind_connection(db, connection):
    token = _connections.set({**_connections.get(), id(db): connection})
    try:
        yield connection
    finally:
        _connections.reset(token)


class RetryTransaction(Exception):
    pass


SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS owners(id TEXT PRIMARY KEY,name TEXT NOT NULL,code TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS warehouses(id TEXT PRIMARY KEY,name TEXT NOT NULL,code TEXT NOT NULL UNIQUE,address TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,username TEXT NOT NULL UNIQUE,name TEXT NOT NULL,role TEXT NOT NULL,password TEXT NOT NULL,owners TEXT NOT NULL DEFAULT '[]',warehouses TEXT NOT NULL DEFAULT '[]',active INTEGER NOT NULL DEFAULT 1,created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id),csrf TEXT NOT NULL,expires TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS access_templates(id TEXT PRIMARY KEY,name TEXT NOT NULL,audience TEXT NOT NULL,owner_id TEXT REFERENCES owners(id),permissions TEXT NOT NULL,description TEXT NOT NULL DEFAULT '',active INTEGER NOT NULL DEFAULT 1,version INTEGER NOT NULL DEFAULT 1,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,updated TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS access_templates_scope ON access_templates(audience,owner_id,active);
CREATE TABLE IF NOT EXISTS user_access(user_id TEXT PRIMARY KEY REFERENCES users(id),template_id TEXT REFERENCES access_templates(id),grants TEXT NOT NULL DEFAULT '[]',denies TEXT NOT NULL DEFAULT '[]',version INTEGER NOT NULL DEFAULT 1,updated_by TEXT NOT NULL REFERENCES users(id),updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS locations(id TEXT PRIMARY KEY,warehouse_id TEXT NOT NULL REFERENCES warehouses(id),code TEXT NOT NULL,zone TEXT NOT NULL DEFAULT 'Хранение',kind TEXT NOT NULL DEFAULT 'storage',blocked INTEGER NOT NULL DEFAULT 0,max_weight TEXT NOT NULL DEFAULT '0',max_volume TEXT NOT NULL DEFAULT '0',temperature TEXT NOT NULL DEFAULT 'ambient',UNIQUE(warehouse_id,code));
CREATE TABLE IF NOT EXISTS products(id TEXT PRIMARY KEY,owner_id TEXT NOT NULL REFERENCES owners(id),sku TEXT NOT NULL,name TEXT NOT NULL,type TEXT NOT NULL DEFAULT 'good',unit TEXT NOT NULL DEFAULT 'шт',barcodes TEXT NOT NULL DEFAULT '[]',tracking TEXT NOT NULL DEFAULT 'bulk',expiry_required INTEGER NOT NULL DEFAULT 0,min_days INTEGER NOT NULL DEFAULT 0,weight_g TEXT NOT NULL DEFAULT '0',length_mm INTEGER NOT NULL DEFAULT 0,width_mm INTEGER NOT NULL DEFAULT 0,height_mm INTEGER NOT NULL DEFAULT 0,temperature TEXT NOT NULL DEFAULT 'ambient',price TEXT NOT NULL DEFAULT '0',active INTEGER NOT NULL DEFAULT 1,attributes TEXT NOT NULL DEFAULT '{}',bom TEXT NOT NULL DEFAULT '[]',version INTEGER NOT NULL DEFAULT 1,created TEXT NOT NULL,UNIQUE(owner_id,sku));
CREATE TABLE IF NOT EXISTS stock(id TEXT PRIMARY KEY,owner_id TEXT NOT NULL REFERENCES owners(id),warehouse_id TEXT NOT NULL REFERENCES warehouses(id),product_id TEXT NOT NULL REFERENCES products(id),location_id TEXT NOT NULL REFERENCES locations(id),lot TEXT NOT NULL DEFAULT '',expiry TEXT NOT NULL DEFAULT '',serial TEXT NOT NULL DEFAULT '',mark_raw TEXT NOT NULL DEFAULT '',quality TEXT NOT NULL DEFAULT 'useful',state TEXT NOT NULL DEFAULT 'stock',lpn TEXT NOT NULL DEFAULT '',quantity TEXT NOT NULL DEFAULT '0',version INTEGER NOT NULL DEFAULT 1,UNIQUE(owner_id,warehouse_id,product_id,location_id,lot,expiry,serial,quality,state,lpn));
CREATE TABLE IF NOT EXISTS documents(id TEXT PRIMARY KEY,number TEXT NOT NULL UNIQUE,kind TEXT NOT NULL,owner_id TEXT NOT NULL REFERENCES owners(id),warehouse_id TEXT NOT NULL REFERENCES warehouses(id),status TEXT NOT NULL,body TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,updated TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS reservations(id TEXT PRIMARY KEY,order_id TEXT NOT NULL REFERENCES documents(id),stock_id TEXT NOT NULL REFERENCES stock(id),quantity TEXT NOT NULL,stage TEXT NOT NULL DEFAULT 'picking',UNIQUE(order_id,stock_id));
CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY,number TEXT NOT NULL UNIQUE,kind TEXT NOT NULL,document_id TEXT REFERENCES documents(id),owner_id TEXT NOT NULL REFERENCES owners(id),warehouse_id TEXT NOT NULL REFERENCES warehouses(id),status TEXT NOT NULL DEFAULT 'queued',assignee TEXT REFERENCES users(id),lease TEXT NOT NULL DEFAULT '',body TEXT NOT NULL,created TEXT NOT NULL,updated TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS parcels(id TEXT PRIMARY KEY,order_id TEXT NOT NULL REFERENCES documents(id),barcode TEXT NOT NULL UNIQUE,weight_g TEXT NOT NULL,boxes INTEGER NOT NULL DEFAULT 1,status TEXT NOT NULL DEFAULT 'printed',body TEXT NOT NULL,created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY,action TEXT NOT NULL,object_id TEXT NOT NULL,user_id TEXT NOT NULL REFERENCES users(id),owner_id TEXT NOT NULL DEFAULT '',warehouse_id TEXT NOT NULL DEFAULT '',details TEXT NOT NULL,created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS movements(id TEXT PRIMARY KEY,event_id TEXT NOT NULL REFERENCES events(id),product_id TEXT NOT NULL REFERENCES products(id),owner_id TEXT NOT NULL,warehouse_id TEXT NOT NULL,from_id TEXT NOT NULL DEFAULT '',to_id TEXT NOT NULL DEFAULT '',quantity TEXT NOT NULL,reason TEXT NOT NULL,created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS charges(id TEXT PRIMARY KEY,event_id TEXT NOT NULL REFERENCES events(id),owner_id TEXT NOT NULL,warehouse_id TEXT NOT NULL,service TEXT NOT NULL,quantity TEXT NOT NULL,rate TEXT NOT NULL,amount TEXT NOT NULL,period TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'open',UNIQUE(event_id,service));
CREATE TABLE IF NOT EXISTS tariffs(id TEXT PRIMARY KEY,owner_id TEXT NOT NULL DEFAULT '',service TEXT NOT NULL,name TEXT NOT NULL,rate TEXT NOT NULL,unit TEXT NOT NULL DEFAULT 'операция',active INTEGER NOT NULL DEFAULT 1,version INTEGER NOT NULL DEFAULT 1,UNIQUE(owner_id,service));
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS connectors(id TEXT PRIMARY KEY,name TEXT NOT NULL,kind TEXT NOT NULL,owner_id TEXT NOT NULL DEFAULT '',environment TEXT NOT NULL DEFAULT 'test',status TEXT NOT NULL DEFAULT 'not_configured',body TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS files(id TEXT PRIMARY KEY,document_id TEXT NOT NULL REFERENCES documents(id),name TEXT NOT NULL,mime TEXT NOT NULL,path TEXT NOT NULL,created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS commands(command_id TEXT PRIMARY KEY,user_id TEXT NOT NULL,request_hash TEXT NOT NULL,result TEXT NOT NULL,created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS outbox(id TEXT PRIMARY KEY,event_id TEXT NOT NULL REFERENCES events(id),owner_id TEXT NOT NULL,kind TEXT NOT NULL,body TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'pending',locked_by TEXT NOT NULL DEFAULT '[]',unlock_request INTEGER NOT NULL DEFAULT 0,created TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS stock_lookup ON stock(owner_id,warehouse_id,product_id,state,quality);
CREATE INDEX IF NOT EXISTS reservations_stock ON reservations(stock_id);
CREATE INDEX IF NOT EXISTS documents_scope ON documents(owner_id,warehouse_id,kind,status);
CREATE INDEX IF NOT EXISTS tasks_queue ON tasks(warehouse_id,status,created);
CREATE INDEX IF NOT EXISTS events_created ON events(created);
CREATE TABLE IF NOT EXISTS attachments(id TEXT PRIMARY KEY,document_id TEXT NOT NULL REFERENCES documents(id),name TEXT NOT NULL,mime TEXT NOT NULL,data BLOB NOT NULL,user_id TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS incoming_parcels(id TEXT PRIMARY KEY,barcode TEXT NOT NULL,owner_id TEXT NOT NULL REFERENCES owners(id),warehouse_id TEXT NOT NULL REFERENCES warehouses(id),order_id TEXT NOT NULL REFERENCES documents(id),location_id TEXT REFERENCES locations(id),status TEXT NOT NULL,received_by TEXT REFERENCES users(id),received_at TEXT,created TEXT NOT NULL,updated TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1,UNIQUE(warehouse_id,barcode));
CREATE INDEX IF NOT EXISTS incoming_order ON incoming_parcels(order_id,status);
CREATE TABLE IF NOT EXISTS counters(name TEXT PRIMARY KEY,value BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,kind TEXT NOT NULL,owner_id TEXT NOT NULL REFERENCES owners(id),warehouse_id TEXT NOT NULL REFERENCES warehouses(id),created_by TEXT NOT NULL REFERENCES users(id),request_key TEXT NOT NULL,request_hash TEXT NOT NULL,payload TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'queued',attempts INTEGER NOT NULL DEFAULT 0,max_attempts INTEGER NOT NULL DEFAULT 5,available_at TEXT NOT NULL,lease_owner TEXT NOT NULL DEFAULT '',lease_token INTEGER NOT NULL DEFAULT 0,lease_until TEXT NOT NULL DEFAULT '',progress BIGINT NOT NULL DEFAULT 0,result TEXT NOT NULL DEFAULT '{}',error_code TEXT NOT NULL DEFAULT '',created TEXT NOT NULL,updated TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1,UNIQUE(created_by,request_key));
CREATE INDEX IF NOT EXISTS jobs_ready ON jobs(status,available_at,created,id);
CREATE INDEX IF NOT EXISTS jobs_expired ON jobs(status,lease_until,id);
CREATE INDEX IF NOT EXISTS jobs_user ON jobs(created_by,created,id);
CREATE TABLE IF NOT EXISTS media(id TEXT PRIMARY KEY,entity_type TEXT NOT NULL,entity_id TEXT NOT NULL,category TEXT NOT NULL,owner_id TEXT REFERENCES owners(id),warehouse_id TEXT REFERENCES warehouses(id),name TEXT NOT NULL,mime TEXT NOT NULL,caption TEXT NOT NULL DEFAULT '',sha256 TEXT NOT NULL,data BLOB NOT NULL,thumbnail BLOB,thumbnail_mime TEXT,width INTEGER NOT NULL DEFAULT 0,height INTEGER NOT NULL DEFAULT 0,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,archived INTEGER NOT NULL DEFAULT 0,UNIQUE(entity_type,entity_id,sha256));
CREATE INDEX IF NOT EXISTS media_entity ON media(entity_type,entity_id,archived,created);
CREATE TABLE IF NOT EXISTS order_changes(id TEXT PRIMARY KEY,order_id TEXT NOT NULL REFERENCES documents(id),owner_id TEXT NOT NULL REFERENCES owners(id),warehouse_id TEXT NOT NULL REFERENCES warehouses(id),status TEXT NOT NULL,base_version INTEGER NOT NULL,base_hash TEXT NOT NULL,proposed_lines TEXT NOT NULL,reason TEXT NOT NULL,requested_by TEXT NOT NULL REFERENCES users(id),approved_by TEXT REFERENCES users(id),decision_reason TEXT NOT NULL DEFAULT '',created TEXT NOT NULL,updated TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1);
CREATE UNIQUE INDEX IF NOT EXISTS order_changes_open ON order_changes(order_id) WHERE status IN('pending','reversing');
CREATE INDEX IF NOT EXISTS order_changes_scope ON order_changes(owner_id,warehouse_id,status,created);
CREATE TABLE IF NOT EXISTS document_links(parent_id TEXT NOT NULL REFERENCES documents(id),child_id TEXT NOT NULL REFERENCES documents(id),kind TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,PRIMARY KEY(parent_id,child_id,kind));
CREATE INDEX IF NOT EXISTS document_links_child ON document_links(child_id,kind);
CREATE TABLE IF NOT EXISTS unknown_items(id TEXT PRIMARY KEY,number TEXT NOT NULL UNIQUE,incoming_code TEXT NOT NULL,observed_barcodes TEXT NOT NULL DEFAULT '[]',owner_id TEXT REFERENCES owners(id),owner_candidates TEXT NOT NULL DEFAULT '[]',warehouse_id TEXT NOT NULL REFERENCES warehouses(id),receipt_id TEXT REFERENCES documents(id),location_id TEXT NOT NULL REFERENCES locations(id),quantity TEXT NOT NULL,unit TEXT NOT NULL,description TEXT NOT NULL,weight_g TEXT NOT NULL DEFAULT '0',length_mm INTEGER NOT NULL DEFAULT 0,width_mm INTEGER NOT NULL DEFAULT 0,height_mm INTEGER NOT NULL DEFAULT 0,status TEXT NOT NULL DEFAULT 'awaiting_identification',proposal TEXT NOT NULL DEFAULT '[]',conversion TEXT NOT NULL DEFAULT '{}',created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,updated TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1,UNIQUE(warehouse_id,incoming_code));
CREATE INDEX IF NOT EXISTS unknown_scope ON unknown_items(owner_id,warehouse_id,status,created);
CREATE INDEX IF NOT EXISTS unknown_location ON unknown_items(location_id,status);
CREATE TABLE IF NOT EXISTS scan_sessions(id TEXT PRIMARY KEY,kind TEXT NOT NULL,document_id TEXT NOT NULL REFERENCES documents(id),user_id TEXT NOT NULL REFERENCES users(id),owner_id TEXT NOT NULL REFERENCES owners(id),warehouse_id TEXT NOT NULL REFERENCES warehouses(id),status TEXT NOT NULL DEFAULT 'open',body TEXT NOT NULL,created TEXT NOT NULL,updated TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1);
CREATE UNIQUE INDEX IF NOT EXISTS scan_sessions_open ON scan_sessions(document_id,user_id,kind)WHERE status='open';
CREATE INDEX IF NOT EXISTS scan_sessions_user ON scan_sessions(user_id,status,updated,id);
CREATE TABLE IF NOT EXISTS counterparties(id TEXT PRIMARY KEY,owner_id TEXT NOT NULL REFERENCES owners(id),code TEXT NOT NULL,name TEXT NOT NULL,legal_name TEXT NOT NULL,country TEXT NOT NULL,types TEXT NOT NULL,body TEXT NOT NULL DEFAULT '{}',active INTEGER NOT NULL DEFAULT 1,version INTEGER NOT NULL DEFAULT 1,created TEXT NOT NULL,updated TEXT NOT NULL,UNIQUE(owner_id,code));
CREATE INDEX IF NOT EXISTS counterparties_owner ON counterparties(owner_id,active,name,id);
CREATE TABLE IF NOT EXISTS receipt_profiles(document_id TEXT PRIMARY KEY REFERENCES documents(id),importer_id TEXT REFERENCES counterparties(id),supplier_id TEXT REFERENCES counterparties(id),stage TEXT NOT NULL,expected_at TEXT NOT NULL DEFAULT '',priority INTEGER NOT NULL DEFAULT 0,dock_code TEXT NOT NULL DEFAULT '',quality_required INTEGER NOT NULL DEFAULT 0,require_arrival INTEGER NOT NULL DEFAULT 0,dataset_id TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS receipt_profiles_stage ON receipt_profiles(stage,expected_at,document_id);
CREATE INDEX IF NOT EXISTS receipt_profiles_importer ON receipt_profiles(importer_id,document_id);
CREATE INDEX IF NOT EXISTS receipt_profiles_dataset ON receipt_profiles(dataset_id,document_id);
CREATE TABLE IF NOT EXISTS receipt_line_index(document_id TEXT NOT NULL REFERENCES documents(id),product_id TEXT NOT NULL REFERENCES products(id),planned_quantity TEXT NOT NULL,PRIMARY KEY(document_id,product_id));
CREATE INDEX IF NOT EXISTS receipt_line_product ON receipt_line_index(product_id,document_id);
CREATE TABLE IF NOT EXISTS receipt_qc_items(id TEXT PRIMARY KEY,document_id TEXT NOT NULL REFERENCES documents(id),movement_id TEXT NOT NULL UNIQUE REFERENCES movements(id),stock_id TEXT NOT NULL REFERENCES stock(id),quantity TEXT NOT NULL,reviewed TEXT NOT NULL DEFAULT '0',status TEXT NOT NULL DEFAULT 'pending',version INTEGER NOT NULL DEFAULT 1,created TEXT NOT NULL,updated TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS receipt_qc_document ON receipt_qc_items(document_id,status,id);
CREATE INDEX IF NOT EXISTS receipt_qc_stock ON receipt_qc_items(stock_id,status);
CREATE TABLE IF NOT EXISTS receipt_movements(document_id TEXT NOT NULL REFERENCES documents(id),movement_id TEXT NOT NULL UNIQUE REFERENCES movements(id),active INTEGER NOT NULL DEFAULT 1,PRIMARY KEY(document_id,movement_id));
CREATE INDEX IF NOT EXISTS receipt_movements_document ON receipt_movements(document_id,active,movement_id);
CREATE TABLE IF NOT EXISTS receipt_closures(id TEXT PRIMARY KEY,document_id TEXT NOT NULL REFERENCES documents(id),snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'pending',requested_by TEXT NOT NULL REFERENCES users(id),requested_at TEXT NOT NULL,reason TEXT NOT NULL,base_status TEXT NOT NULL,base_stage TEXT NOT NULL,document_version INTEGER NOT NULL,decided_by TEXT REFERENCES users(id),decided_at TEXT NOT NULL DEFAULT '',decision_reason TEXT NOT NULL DEFAULT '',version INTEGER NOT NULL DEFAULT 1);
CREATE UNIQUE INDEX IF NOT EXISTS receipt_closure_pending ON receipt_closures(document_id)WHERE status='pending';
CREATE INDEX IF NOT EXISTS receipt_closure_history ON receipt_closures(document_id,requested_at,id);
CREATE TRIGGER IF NOT EXISTS receipt_closure_snapshot_immutable BEFORE UPDATE OF document_id,snapshot,sha256,requested_by,requested_at,reason,base_status,base_stage,document_version ON receipt_closures BEGIN SELECT RAISE(ABORT,'Снимок акта неизменяем');END;
CREATE TRIGGER IF NOT EXISTS receipt_closure_delete_immutable BEFORE DELETE ON receipt_closures BEGIN SELECT RAISE(ABORT,'История актов неизменяема');END;
CREATE TABLE IF NOT EXISTS commerce_orders(order_id TEXT PRIMARY KEY REFERENCES documents(id),source TEXT NOT NULL,external_id TEXT NOT NULL,checkout_id TEXT NOT NULL,owner_id TEXT NOT NULL REFERENCES owners(id),warehouse_id TEXT NOT NULL REFERENCES warehouses(id),amount_minor BIGINT NOT NULL,currency TEXT NOT NULL,status TEXT NOT NULL,fingerprint TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),expires_at TEXT NOT NULL,created TEXT NOT NULL,updated TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1,UNIQUE(source,external_id));
CREATE INDEX IF NOT EXISTS commerce_orders_scope ON commerce_orders(owner_id,warehouse_id,status,expires_at);
CREATE INDEX IF NOT EXISTS commerce_orders_checkout ON commerce_orders(source,checkout_id);
CREATE TABLE IF NOT EXISTS commerce_return_links(order_id TEXT NOT NULL REFERENCES documents(id),return_id TEXT NOT NULL UNIQUE REFERENCES documents(id),PRIMARY KEY(order_id,return_id));
CREATE TABLE IF NOT EXISTS commerce_payment_events(id TEXT PRIMARY KEY,order_id TEXT NOT NULL REFERENCES documents(id),provider TEXT NOT NULL,provider_id TEXT NOT NULL,kind TEXT NOT NULL,amount_minor BIGINT NOT NULL,currency TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,event_id TEXT NOT NULL REFERENCES events(id),UNIQUE(order_id,provider,provider_id,kind));
CREATE TRIGGER IF NOT EXISTS commerce_payment_immutable_update BEFORE UPDATE ON commerce_payment_events BEGIN SELECT RAISE(ABORT,'Факт платежа неизменяем');END;
CREATE TRIGGER IF NOT EXISTS commerce_payment_immutable_delete BEFORE DELETE ON commerce_payment_events BEGIN SELECT RAISE(ABORT,'История платежей неизменяема');END;
CREATE TABLE IF NOT EXISTS inventory_scopes(inventory_id TEXT NOT NULL REFERENCES documents(id),location_id TEXT NOT NULL REFERENCES locations(id),snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,created TEXT NOT NULL,PRIMARY KEY(inventory_id,location_id));
CREATE INDEX IF NOT EXISTS inventory_scopes_location ON inventory_scopes(location_id,inventory_id);
CREATE TABLE IF NOT EXISTS inventory_locks(owner_id TEXT NOT NULL REFERENCES owners(id),location_id TEXT NOT NULL REFERENCES locations(id),inventory_id TEXT NOT NULL REFERENCES documents(id),created TEXT NOT NULL,PRIMARY KEY(owner_id,location_id));
CREATE INDEX IF NOT EXISTS inventory_locks_document ON inventory_locks(inventory_id);
CREATE TABLE IF NOT EXISTS inventory_rounds(id TEXT PRIMARY KEY,inventory_id TEXT NOT NULL REFERENCES documents(id),number INTEGER NOT NULL,status TEXT NOT NULL,operator_id TEXT REFERENCES users(id),active_location_id TEXT REFERENCES locations(id),created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,submitted_at TEXT NOT NULL DEFAULT '',reason TEXT NOT NULL,UNIQUE(inventory_id,number));
CREATE TABLE IF NOT EXISTS inventory_participants(round_id TEXT NOT NULL REFERENCES inventory_rounds(id),user_id TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,PRIMARY KEY(round_id,user_id));
CREATE TABLE IF NOT EXISTS inventory_disclosures(inventory_id TEXT NOT NULL REFERENCES documents(id),round_number INTEGER NOT NULL,user_id TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,PRIMARY KEY(inventory_id,round_number,user_id));
CREATE TABLE IF NOT EXISTS inventory_round_locations(round_id TEXT NOT NULL REFERENCES inventory_rounds(id),location_id TEXT NOT NULL REFERENCES locations(id),status TEXT NOT NULL,scanned_at TEXT NOT NULL DEFAULT '',finished_by TEXT REFERENCES users(id),finished_at TEXT NOT NULL DEFAULT '',PRIMARY KEY(round_id,location_id));
CREATE TABLE IF NOT EXISTS inventory_scans(id TEXT PRIMARY KEY,round_id TEXT NOT NULL REFERENCES inventory_rounds(id),location_id TEXT NOT NULL REFERENCES locations(id),product_id TEXT NOT NULL REFERENCES products(id),stock_key TEXT NOT NULL,serial_key TEXT NOT NULL DEFAULT '',quantity TEXT NOT NULL,analytics TEXT NOT NULL,barcode TEXT NOT NULL,serial_barcode TEXT NOT NULL DEFAULT '',product_snapshot TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,voided INTEGER NOT NULL DEFAULT 0,voided_by TEXT REFERENCES users(id),voided_at TEXT NOT NULL DEFAULT '',reason TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS inventory_scans_round ON inventory_scans(round_id,location_id,voided,id);
CREATE UNIQUE INDEX IF NOT EXISTS inventory_serial_once ON inventory_scans(round_id,serial_key)WHERE serial_key<>''AND voided=0;
CREATE TABLE IF NOT EXISTS inventory_missing(id TEXT PRIMARY KEY,inventory_id TEXT NOT NULL REFERENCES documents(id),owner_id TEXT NOT NULL REFERENCES owners(id),warehouse_id TEXT NOT NULL REFERENCES warehouses(id),stock_id TEXT NOT NULL REFERENCES stock(id),analytics TEXT NOT NULL,quantity TEXT NOT NULL,remaining TEXT NOT NULL,created TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS inventory_missing_stock ON inventory_missing(stock_id);
CREATE INDEX IF NOT EXISTS inventory_missing_scope ON inventory_missing(owner_id,warehouse_id,created,id);
CREATE TABLE IF NOT EXISTS inventory_acts(id TEXT PRIMARY KEY,inventory_id TEXT NOT NULL UNIQUE REFERENCES documents(id),snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,event_id TEXT NOT NULL REFERENCES events(id));
CREATE TRIGGER IF NOT EXISTS inventory_scope_immutable_update BEFORE UPDATE ON inventory_scopes BEGIN SELECT RAISE(ABORT,'Снимок инвентаризации неизменяем');END;
CREATE TRIGGER IF NOT EXISTS inventory_scope_immutable_delete BEFORE DELETE ON inventory_scopes BEGIN SELECT RAISE(ABORT,'История инвентаризации неизменяема');END;
CREATE TRIGGER IF NOT EXISTS inventory_scan_immutable_update BEFORE UPDATE OF round_id,location_id,product_id,stock_key,serial_key,quantity,analytics,barcode,serial_barcode,product_snapshot,created_by,created ON inventory_scans BEGIN SELECT RAISE(ABORT,'Исходный скан неизменяем');END;
CREATE TRIGGER IF NOT EXISTS inventory_scan_immutable_delete BEFORE DELETE ON inventory_scans BEGIN SELECT RAISE(ABORT,'История сканов неизменяема');END;
CREATE TRIGGER IF NOT EXISTS inventory_act_immutable_update BEFORE UPDATE ON inventory_acts BEGIN SELECT RAISE(ABORT,'Акт инвентаризации неизменяем');END;
CREATE TRIGGER IF NOT EXISTS inventory_act_immutable_delete BEFORE DELETE ON inventory_acts BEGIN SELECT RAISE(ABORT,'Акт инвентаризации неизменяем');END;
CREATE TABLE IF NOT EXISTS shipping_trips(id TEXT PRIMARY KEY,number TEXT NOT NULL UNIQUE,warehouse_id TEXT NOT NULL REFERENCES warehouses(id),status TEXT NOT NULL,body TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,updated TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS shipping_trips_queue ON shipping_trips(warehouse_id,status,created,id);
CREATE TABLE IF NOT EXISTS shipping_trip_clients(trip_id TEXT NOT NULL REFERENCES shipping_trips(id),owner_id TEXT NOT NULL REFERENCES owners(id),PRIMARY KEY(trip_id,owner_id));
CREATE INDEX IF NOT EXISTS shipping_trip_clients_owner ON shipping_trip_clients(owner_id,trip_id);
CREATE TABLE IF NOT EXISTS shipping_trip_orders(id TEXT PRIMARY KEY,trip_id TEXT NOT NULL REFERENCES shipping_trips(id),order_id TEXT NOT NULL REFERENCES documents(id),active INTEGER NOT NULL DEFAULT 1,created TEXT NOT NULL,removed_at TEXT NOT NULL DEFAULT '',removed_by TEXT REFERENCES users(id),reason TEXT NOT NULL DEFAULT '');
CREATE UNIQUE INDEX IF NOT EXISTS shipping_order_active ON shipping_trip_orders(order_id) WHERE active=1;
CREATE INDEX IF NOT EXISTS shipping_trip_orders_lookup ON shipping_trip_orders(trip_id,active,order_id);
CREATE TABLE IF NOT EXISTS shipping_pallets(id TEXT PRIMARY KEY,barcode TEXT NOT NULL UNIQUE,trip_id TEXT NOT NULL REFERENCES shipping_trips(id),warehouse_id TEXT NOT NULL REFERENCES warehouses(id),location_id TEXT NOT NULL REFERENCES locations(id),status TEXT NOT NULL,body TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,updated TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS shipping_pallets_trip ON shipping_pallets(trip_id,status,id);
CREATE TABLE IF NOT EXISTS shipping_members(id TEXT PRIMARY KEY,pallet_id TEXT NOT NULL REFERENCES shipping_pallets(id),parcel_id TEXT NOT NULL REFERENCES parcels(id),order_id TEXT NOT NULL REFERENCES documents(id),owner_id TEXT NOT NULL REFERENCES owners(id),active INTEGER NOT NULL DEFAULT 1,added_by TEXT NOT NULL REFERENCES users(id),added_at TEXT NOT NULL,removed_by TEXT REFERENCES users(id),removed_at TEXT NOT NULL DEFAULT '',reason TEXT NOT NULL DEFAULT '');
CREATE UNIQUE INDEX IF NOT EXISTS shipping_member_active ON shipping_members(parcel_id) WHERE active=1;
CREATE INDEX IF NOT EXISTS shipping_member_pallet ON shipping_members(pallet_id,active,parcel_id);
CREATE INDEX IF NOT EXISTS shipping_member_order ON shipping_members(order_id,active);
CREATE TABLE IF NOT EXISTS shipping_manifests(id TEXT PRIMARY KEY,pallet_id TEXT NOT NULL REFERENCES shipping_pallets(id),composition_version INTEGER NOT NULL,snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,status TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,invalidated_by TEXT REFERENCES users(id),invalidated_at TEXT NOT NULL DEFAULT '',reason TEXT NOT NULL DEFAULT '');
CREATE UNIQUE INDEX IF NOT EXISTS shipping_manifest_valid ON shipping_manifests(pallet_id) WHERE status='valid';
CREATE TRIGGER IF NOT EXISTS shipping_manifest_immutable_update BEFORE UPDATE OF pallet_id,composition_version,snapshot,sha256,created_by,created ON shipping_manifests BEGIN SELECT RAISE(ABORT,'Снимок описи неизменяем');END;
CREATE TRIGGER IF NOT EXISTS shipping_manifest_immutable_delete BEFORE DELETE ON shipping_manifests BEGIN SELECT RAISE(ABORT,'История описей неизменяема');END;
CREATE TABLE IF NOT EXISTS shipping_dispatches(id TEXT PRIMARY KEY,trip_id TEXT NOT NULL UNIQUE REFERENCES shipping_trips(id),snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS shipping_dispatch_immutable_update BEFORE UPDATE ON shipping_dispatches BEGIN SELECT RAISE(ABORT,'Акт передачи неизменяем');END;
CREATE TRIGGER IF NOT EXISTS shipping_dispatch_immutable_delete BEFORE DELETE ON shipping_dispatches BEGIN SELECT RAISE(ABORT,'Акт передачи неизменяем');END;
CREATE TABLE IF NOT EXISTS pick_incidents(id TEXT PRIMARY KEY,task_id TEXT NOT NULL REFERENCES tasks(id),order_id TEXT NOT NULL REFERENCES documents(id),owner_id TEXT NOT NULL REFERENCES owners(id),warehouse_id TEXT NOT NULL REFERENCES warehouses(id),product_id TEXT NOT NULL REFERENCES products(id),stock_id TEXT NOT NULL REFERENCES stock(id),location_id TEXT NOT NULL REFERENCES locations(id),destination_id TEXT NOT NULL REFERENCES locations(id),expected TEXT NOT NULL,confirmed TEXT NOT NULL,missing TEXT NOT NULL,inventory_id TEXT NOT NULL REFERENCES documents(id),status TEXT NOT NULL,reason TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,resolved_by TEXT REFERENCES users(id),resolved_at TEXT NOT NULL DEFAULT '',resolution TEXT NOT NULL DEFAULT '',version INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS pick_incidents_task_status ON pick_incidents(task_id,status);
CREATE TRIGGER IF NOT EXISTS pick_incident_facts_guard BEFORE UPDATE OF task_id,order_id,owner_id,warehouse_id,product_id,stock_id,location_id,destination_id,expected,confirmed,missing,inventory_id,reason,created_by,created ON pick_incidents BEGIN SELECT RAISE(ABORT,'Исходные факты недостачи неизменяемы');END;
CREATE TRIGGER IF NOT EXISTS pick_incident_no_delete BEFORE DELETE ON pick_incidents BEGIN SELECT RAISE(ABORT,'История недостачи сохраняется');END;
CREATE TABLE IF NOT EXISTS return_cases(return_id TEXT PRIMARY KEY REFERENCES documents(id),owner_id TEXT NOT NULL REFERENCES owners(id),warehouse_id TEXT NOT NULL REFERENCES warehouses(id),source_order TEXT REFERENCES documents(id),kind TEXT NOT NULL,expected TEXT NOT NULL,parcel_barcode TEXT NOT NULL DEFAULT '',return_barcode TEXT NOT NULL UNIQUE,external_source TEXT NOT NULL DEFAULT '',external_id TEXT NOT NULL DEFAULT '',fingerprint TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,received_by TEXT REFERENCES users(id),received_at TEXT NOT NULL DEFAULT '',version INTEGER NOT NULL DEFAULT 1);
CREATE UNIQUE INDEX IF NOT EXISTS return_external_key ON return_cases(external_source,external_id)WHERE external_id<>'';
CREATE TABLE IF NOT EXISTS return_scans(id TEXT PRIMARY KEY,return_id TEXT NOT NULL REFERENCES return_cases(return_id),source_order TEXT NOT NULL REFERENCES documents(id),product_id TEXT NOT NULL REFERENCES products(id),quantity TEXT NOT NULL,lot TEXT NOT NULL DEFAULT '',expiry TEXT NOT NULL DEFAULT '',serial TEXT NOT NULL DEFAULT '',mark_raw TEXT NOT NULL DEFAULT '',quality TEXT NOT NULL,barcode TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,voided INTEGER NOT NULL DEFAULT 0,voided_by TEXT REFERENCES users(id),void_reason TEXT NOT NULL DEFAULT '',voided_at TEXT NOT NULL DEFAULT '');
CREATE UNIQUE INDEX IF NOT EXISTS return_scans_unique_serial ON return_scans(source_order,product_id,serial)WHERE serial<>''AND voided=0;
CREATE INDEX IF NOT EXISTS return_scans_case ON return_scans(return_id,created,id);
CREATE TABLE IF NOT EXISTS return_qc(scan_id TEXT PRIMARY KEY REFERENCES return_scans(id),return_id TEXT NOT NULL REFERENCES return_cases(return_id),quality TEXT NOT NULL,reviewed_by TEXT NOT NULL REFERENCES users(id),reviewed_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS return_acts(id TEXT PRIMARY KEY,return_id TEXT NOT NULL UNIQUE REFERENCES return_cases(return_id),snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS return_act_no_update BEFORE UPDATE ON return_acts BEGIN SELECT RAISE(ABORT,'Акт возврата неизменяем');END;
CREATE TRIGGER IF NOT EXISTS return_act_no_delete BEFORE DELETE ON return_acts BEGIN SELECT RAISE(ABORT,'Акт возврата сохраняется');END;
CREATE TABLE IF NOT EXISTS return_shortages(id TEXT PRIMARY KEY,return_id TEXT NOT NULL REFERENCES return_cases(return_id),product_id TEXT NOT NULL REFERENCES products(id),quantity TEXT NOT NULL,reason TEXT NOT NULL,created TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS return_scan_no_delete BEFORE DELETE ON return_scans BEGIN SELECT RAISE(ABORT,'Исходный скан возврата сохраняется');END;
CREATE TRIGGER IF NOT EXISTS return_scan_facts_guard BEFORE UPDATE OF return_id,source_order,product_id,quantity,lot,expiry,serial,mark_raw,quality,barcode,created_by,created ON return_scans BEGIN SELECT RAISE(ABORT,'Исходный скан возврата неизменяем');END;
CREATE TRIGGER IF NOT EXISTS return_qc_no_update BEFORE UPDATE ON return_qc BEGIN SELECT RAISE(ABORT,'Решение по возврату неизменяемо');END;
CREATE TRIGGER IF NOT EXISTS return_qc_no_delete BEFORE DELETE ON return_qc BEGIN SELECT RAISE(ABORT,'Решение по возврату сохраняется');END;
CREATE TRIGGER IF NOT EXISTS return_shortage_no_update BEFORE UPDATE ON return_shortages BEGIN SELECT RAISE(ABORT,'История недовложения возврата неизменяема');END;
CREATE TRIGGER IF NOT EXISTS return_shortage_no_delete BEFORE DELETE ON return_shortages BEGIN SELECT RAISE(ABORT,'История недовложения возврата сохраняется');END;
CREATE TABLE IF NOT EXISTS return_holds(id TEXT PRIMARY KEY,return_id TEXT NOT NULL REFERENCES return_cases(return_id),movement_id TEXT NOT NULL UNIQUE REFERENCES movements(id),stock_id TEXT NOT NULL REFERENCES stock(id),quantity TEXT NOT NULL,remaining TEXT NOT NULL CHECK(CAST(remaining AS NUMERIC)>=0 AND CAST(remaining AS NUMERIC)<=CAST(quantity AS NUMERIC)),analytics TEXT NOT NULL,created TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS return_holds_stock ON return_holds(stock_id);
CREATE INDEX IF NOT EXISTS return_holds_return ON return_holds(return_id);
CREATE TRIGGER IF NOT EXISTS return_hold_facts_guard BEFORE UPDATE OF return_id,movement_id,stock_id,quantity,analytics,created ON return_holds BEGIN SELECT RAISE(ABORT,'Происхождение карантина неизменяемо');END;
CREATE TRIGGER IF NOT EXISTS return_hold_no_delete BEFORE DELETE ON return_holds BEGIN SELECT RAISE(ABORT,'История карантина сохраняется');END;
CREATE TABLE IF NOT EXISTS disposition_decisions(id TEXT PRIMARY KEY,document_id TEXT NOT NULL UNIQUE REFERENCES documents(id),snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS disposition_authorizations(id TEXT PRIMARY KEY,document_id TEXT NOT NULL REFERENCES documents(id),lease TEXT NOT NULL,snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,executor TEXT NOT NULL REFERENCES users(id),UNIQUE(document_id,lease));
CREATE TABLE IF NOT EXISTS disposition_acts(id TEXT PRIMARY KEY,document_id TEXT NOT NULL UNIQUE REFERENCES documents(id),snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS disposition_scans(id TEXT PRIMARY KEY,document_id TEXT NOT NULL REFERENCES documents(id),kind TEXT NOT NULL,hold_id TEXT NOT NULL DEFAULT '',stock_id TEXT NOT NULL REFERENCES stock(id),product_id TEXT NOT NULL REFERENCES products(id),quantity TEXT NOT NULL,barcode TEXT NOT NULL,source_barcode TEXT NOT NULL,analytics TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,voided INTEGER NOT NULL DEFAULT 0,voided_by TEXT REFERENCES users(id),void_reason TEXT NOT NULL DEFAULT '',voided_at TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS disposition_material_stock ON disposition_scans(stock_id,document_id)WHERE kind='material'AND voided=0;
CREATE INDEX IF NOT EXISTS disposition_scans_document ON disposition_scans(document_id,created,id);
CREATE TRIGGER IF NOT EXISTS disposition_scan_facts_guard BEFORE UPDATE OF document_id,kind,hold_id,stock_id,product_id,quantity,barcode,source_barcode,analytics,created_by,created ON disposition_scans BEGIN SELECT RAISE(ABORT,'Физические сканы неизменяемы');END;
CREATE TRIGGER IF NOT EXISTS disposition_scan_no_delete BEFORE DELETE ON disposition_scans BEGIN SELECT RAISE(ABORT,'Сканы сохраняются');END;
CREATE TRIGGER IF NOT EXISTS disposition_decisions_no_update BEFORE UPDATE ON disposition_decisions BEGIN SELECT RAISE(ABORT,'Решения и акты неизменяемы');END;
CREATE TRIGGER IF NOT EXISTS disposition_decisions_no_delete BEFORE DELETE ON disposition_decisions BEGIN SELECT RAISE(ABORT,'Решения и акты неизменяемы');END;
CREATE TRIGGER IF NOT EXISTS disposition_authorizations_no_update BEFORE UPDATE ON disposition_authorizations BEGIN SELECT RAISE(ABORT,'Решения и акты неизменяемы');END;
CREATE TRIGGER IF NOT EXISTS disposition_authorizations_no_delete BEFORE DELETE ON disposition_authorizations BEGIN SELECT RAISE(ABORT,'Решения и акты неизменяемы');END;
CREATE TRIGGER IF NOT EXISTS disposition_acts_no_update BEFORE UPDATE ON disposition_acts BEGIN SELECT RAISE(ABORT,'Решения и акты неизменяемы');END;
CREATE TRIGGER IF NOT EXISTS disposition_acts_no_delete BEFORE DELETE ON disposition_acts BEGIN SELECT RAISE(ABORT,'Решения и акты неизменяемы');END;
CREATE TABLE IF NOT EXISTS pick_carts(id TEXT PRIMARY KEY,warehouse_id TEXT NOT NULL REFERENCES warehouses(id),barcode TEXT NOT NULL UNIQUE,name TEXT NOT NULL,temperature TEXT NOT NULL DEFAULT 'ambient',max_weight TEXT NOT NULL DEFAULT '0',max_volume TEXT NOT NULL DEFAULT '0',active INTEGER NOT NULL DEFAULT 1,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pick_slots(id TEXT PRIMARY KEY,cart_id TEXT NOT NULL REFERENCES pick_carts(id),position INTEGER NOT NULL,barcode TEXT NOT NULL UNIQUE,location_id TEXT NOT NULL UNIQUE REFERENCES locations(id),UNIQUE(cart_id,position));
CREATE TABLE IF NOT EXISTS pick_clusters(document_id TEXT PRIMARY KEY REFERENCES documents(id),cart_id TEXT NOT NULL REFERENCES pick_carts(id),assignee TEXT REFERENCES users(id),lease TEXT NOT NULL DEFAULT '',station_id TEXT REFERENCES locations(id),active INTEGER NOT NULL DEFAULT 1);
CREATE UNIQUE INDEX IF NOT EXISTS pick_cluster_active_cart ON pick_clusters(cart_id)WHERE active=1;
CREATE TABLE IF NOT EXISTS pick_cluster_members(id TEXT PRIMARY KEY,cluster_id TEXT NOT NULL REFERENCES pick_clusters(document_id),order_id TEXT NOT NULL REFERENCES documents(id),task_id TEXT NOT NULL REFERENCES tasks(id),slot_id TEXT NOT NULL REFERENCES pick_slots(id),position INTEGER NOT NULL,stage TEXT NOT NULL DEFAULT 'reserved',active INTEGER NOT NULL DEFAULT 1,offered_to TEXT REFERENCES users(id),processor_id TEXT REFERENCES users(id),receipt_lease TEXT NOT NULL DEFAULT '',receipt_version INTEGER NOT NULL DEFAULT 1,received_by TEXT REFERENCES users(id),received_at TEXT NOT NULL DEFAULT '',UNIQUE(cluster_id,order_id));
CREATE UNIQUE INDEX IF NOT EXISTS pick_member_active_order ON pick_cluster_members(order_id)WHERE active=1;
CREATE UNIQUE INDEX IF NOT EXISTS pick_member_active_slot ON pick_cluster_members(slot_id)WHERE active=1;
CREATE TABLE IF NOT EXISTS pick_cluster_items(id TEXT PRIMARY KEY,member_id TEXT NOT NULL REFERENCES pick_cluster_members(id),source_stock_id TEXT NOT NULL REFERENCES stock(id),product_id TEXT NOT NULL REFERENCES products(id),original_quantity TEXT NOT NULL,target_quantity TEXT NOT NULL,deposited TEXT NOT NULL DEFAULT '0',pending TEXT NOT NULL DEFAULT '0',pending_barcode TEXT NOT NULL DEFAULT '',result_stock_id TEXT REFERENCES stock(id),source_snapshot TEXT NOT NULL,product_snapshot TEXT NOT NULL,replacement_id TEXT NOT NULL DEFAULT '',position INTEGER NOT NULL,status TEXT NOT NULL DEFAULT 'open',UNIQUE(member_id,source_stock_id,replacement_id));
CREATE INDEX IF NOT EXISTS pick_items_member ON pick_cluster_items(member_id,status,position);
CREATE TABLE IF NOT EXISTS pick_cluster_scans(id TEXT PRIMARY KEY,cluster_id TEXT NOT NULL REFERENCES pick_clusters(document_id),member_id TEXT REFERENCES pick_cluster_members(id),item_id TEXT REFERENCES pick_cluster_items(id),kind TEXT NOT NULL,barcode TEXT NOT NULL,quantity TEXT NOT NULL DEFAULT '0',details TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,voided INTEGER NOT NULL DEFAULT 0,voided_by TEXT REFERENCES users(id),void_reason TEXT NOT NULL DEFAULT '',voided_at TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS pick_scans_member ON pick_cluster_scans(member_id,kind,voided);
CREATE TABLE IF NOT EXISTS pick_cluster_acts(id TEXT PRIMARY KEY,cluster_id TEXT NOT NULL REFERENCES pick_clusters(document_id),member_id TEXT REFERENCES pick_cluster_members(id),kind TEXT NOT NULL,snapshot TEXT NOT NULL,sha256 TEXT NOT NULL,created_by TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL,UNIQUE(member_id,kind));
CREATE TRIGGER IF NOT EXISTS pick_cluster_scan_facts BEFORE UPDATE OF cluster_id,member_id,item_id,kind,barcode,quantity,details,created_by,created ON pick_cluster_scans BEGIN SELECT RAISE(ABORT,'Фактический скан кластера неизменяем');END;
CREATE TRIGGER IF NOT EXISTS pick_cluster_scan_delete BEFORE DELETE ON pick_cluster_scans BEGIN SELECT RAISE(ABORT,'История кластера сохраняется');END;
CREATE TRIGGER IF NOT EXISTS pick_cluster_act_update BEFORE UPDATE ON pick_cluster_acts BEGIN SELECT RAISE(ABORT,'Акт кластера неизменяем');END;
CREATE TRIGGER IF NOT EXISTS pick_cluster_act_delete BEFORE DELETE ON pick_cluster_acts BEGIN SELECT RAISE(ABORT,'Акт кластера сохраняется');END;
CREATE TABLE IF NOT EXISTS demo_datasets(id TEXT PRIMARY KEY,manifest TEXT NOT NULL,created TEXT NOT NULL,updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS demo_dataset_items(dataset_id TEXT NOT NULL REFERENCES demo_datasets(id),ordinal INTEGER NOT NULL,document_id TEXT NOT NULL REFERENCES documents(id),scenario TEXT NOT NULL,status TEXT NOT NULL,updated TEXT NOT NULL,PRIMARY KEY(dataset_id,ordinal),UNIQUE(dataset_id,document_id));
CREATE TRIGGER IF NOT EXISTS audit_immutable_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT,'Журнал событий неизменяем');END;
CREATE TRIGGER IF NOT EXISTS audit_immutable_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT,'Журнал событий неизменяем');END;
CREATE TRIGGER IF NOT EXISTS movements_immutable_update BEFORE UPDATE ON movements BEGIN SELECT RAISE(ABORT,'Журнал движения неизменяем');END;
CREATE TRIGGER IF NOT EXISTS movements_immutable_delete BEFORE DELETE ON movements BEGIN SELECT RAISE(ABORT,'Журнал движения неизменяем');END;
"""

from contextlib import contextmanager

from app.infrastructure.persistence.schemas.operations import SCHEMA_OPERATIONS

SCHEMA += SCHEMA_OPERATIONS


class Database:
    kind = "sqlite"

    def __new__(cls, path):
        if str(path).startswith(("postgresql://", "postgres://")):
            from app.infrastructure.persistence.postgres import PostgresDatabase

            return PostgresDatabase(path)
        return super().__new__(cls)

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as c:
            c.executescript(SCHEMA)
            c.execute("PRAGMA journal_mode=WAL")
            from app.modules.inbound.receiving import backfill

            backfill(c)

    @contextmanager
    def connect(self):
        c = sqlite3.connect(self.path, timeout=20)
        c.row_factory = sqlite3.Row
        c.create_aggregate("decimal_sum", 1, DecimalSum)
        c.create_function(
            "lower",
            1,
            lambda value: str(value).casefold() if value is not None else None,
            deterministic=True,
        )
        c.execute("PRAGMA foreign_keys=ON")
        try:
            with bind_connection(self, c):
                yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    def backup(self, destination):
        with self.connect() as source:
            dest = sqlite3.connect(destination)
            try:
                source.backup(dest)
                dest.commit()
            finally:
                dest.close()


def rowdict(r):
    return dict(r) if r else None


def records(c, sql, args=()):
    return [dict(r) for r in c.execute(sql, args)]


def one(c, sql, args=()):
    r = c.execute(sql, args).fetchone()
    return dict(r) if r else None
