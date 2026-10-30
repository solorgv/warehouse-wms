"""Exercise real boundaries by injecting invalid imports into temporary copies."""

import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
PROJECT = json.loads((ROOT / "project.json").read_text(encoding="utf-8"))
PACKAGE = PROJECT["package"]
spec = importlib.util.spec_from_file_location(
    "architecture_check", ROOT / "tools/architecture/check.py"
)
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)


class ArchitectureTests(unittest.TestCase):
    def test_current_source_obeys_declared_boundaries(self):
        result = checker.inspect()
        self.assertTrue(result["ok"], result["errors"])

    def sandbox(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        shutil.copytree(
            ROOT / "backend" / PACKAGE,
            root / "backend" / PACKAGE,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        shutil.copytree(ROOT / "docs/architecture", root / "docs/architecture")
        shutil.copytree(ROOT / "packages/contracts", root / "packages/contracts")
        return root

    def test_direct_import_of_the_other_backend_is_rejected(self):
        root = self.sandbox()
        other = "market" if PACKAGE == "app" else "app"
        (root / "backend" / PACKAGE / "modules/returns/invalid.py").write_text(
            f"from {other}.infrastructure.persistence.sqlite import Database\n"
        )
        self.assertTrue(
            any("apps must communicate" in text for text in checker.inspect(root)["errors"])
        )

    def test_business_module_cannot_depend_on_http_transport(self):
        root = self.sandbox()
        (root / "backend" / PACKAGE / "modules/returns/invalid.py").write_text(
            f"from {PACKAGE}.interfaces.http.server import Server\n"
        )
        self.assertTrue(
            any("business module depends" in text for text in checker.inspect(root)["errors"])
        )

    def test_shared_layer_cannot_import_dispatcher(self):
        root = self.sandbox()
        (root / "backend" / PACKAGE / "shared/invalid.py").write_text(
            f"from {PACKAGE}.application.service import Service\n"
        )
        self.assertTrue(
            any("shared layer depends" in text for text in checker.inspect(root)["errors"])
        )

    def test_the_other_implementation_is_not_shipped(self):
        self.assertFalse((ROOT / "backend" / ("market" if PACKAGE == "app" else "app")).exists())
        self.assertFalse((ROOT / "apps").exists())

    def test_product_scope_or_payment_runtime_is_preserved(self):
        if PACKAGE == "app":
            data = json.loads(
                (ROOT / "backend/docs/requirements/requirements.json").read_text(encoding="utf-8")
            )
            self.assertEqual(data["counts"]["requirements"], 299)
            self.assertEqual(data["counts"]["acceptance_scenarios"], 123)
        else:
            source = (ROOT / "backend/market/interfaces/http/server.py").read_text(encoding="utf-8")
            self.assertIn('payment_mode="disabled"', source)
