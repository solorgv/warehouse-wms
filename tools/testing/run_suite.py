"""Run each application in its own process and opt in to isolated PostgreSQL tests."""

import argparse
import json
import os
from pathlib import Path
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
parser = argparse.ArgumentParser()
parser.add_argument("app", choices=["wms"], nargs="?", default="wms")
parser.add_argument("--backend", choices=["sqlite", "postgresql"], default="sqlite")
parser.add_argument("--suite", choices=["all", "smoke", "inventory", "inbound"], default="all")
parser.add_argument("--report", type=Path)
args = parser.parse_args()
app = ROOT / "backend"
sys.path[:0] = [str(app), str(app / "tests")]
if args.backend == "postgresql":
    if not os.environ.get("WAREHOUSE_TEST_PG_DSN"):
        raise SystemExit(
            "Set WAREHOUSE_TEST_PG_DSN to a dedicated test database. No DSN is logged."
        )
else:
    os.environ.pop("WAREHOUSE_TEST_PG_DSN", None)
loader = unittest.defaultTestLoader
suite = loader.discover(str(app / "tests"))


def cases(collection):
    for test in collection:
        if isinstance(test, unittest.TestSuite):
            yield from cases(test)
        else:
            yield test


selected = []
smoke = {
    "test_system",
    "test_commerce",
    "test_multi_pack",
    "test_http",
    "test_service",
    "test_partial_fulfillment",
}
inventory = {"test_unit_resolution", "test_unit_inventory", "test_containers", "test_labor"}
inbound = {
    "test_inbound",
    "test_receipt_start",
    "test_tsd",
    "test_receipt_closure",
    "test_staff",
    "test_department_boundaries",
    "test_access",
}
for test in cases(suite):
    module = test.__class__.__module__
    if args.backend == "postgresql" and not test.__class__.__name__.startswith("Postgres"):
        continue
    if (
        args.suite != "all"
        and module not in {"inventory": inventory, "smoke": smoke, "inbound": inbound}[args.suite]
    ):
        continue
    selected.append(test)
if not selected:
    raise SystemExit("No tests selected; empty suites do not pass")
started = time.monotonic()
result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(selected))
report = {
    "ok": result.wasSuccessful(),
    "app": args.app,
    "backend": args.backend,
    "suite": args.suite,
    "discovered": len(selected),
    "run": result.testsRun,
    "passed": result.testsRun - len(result.skipped) - len(result.errors) - len(result.failures),
    "skipped": len(result.skipped),
    "errors": len(result.errors),
    "failures": len(result.failures),
    "elapsed_seconds": round(time.monotonic() - started, 3),
    "payment_provider_connected": False,
}
if args.report:
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
print(json.dumps(report))
sys.exit(not result.wasSuccessful())
