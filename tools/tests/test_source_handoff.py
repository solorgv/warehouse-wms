"""Source package contains the full local app, never runtime secrets or state."""

import json
from pathlib import Path
import unittest
from tools.release.package_source import source_files

ROOT = Path(__file__).resolve().parents[2]
PROJECT = json.loads((ROOT / "project.json").read_text(encoding="utf-8"))


class SourceHandoffTests(unittest.TestCase):
    def test_backend_frontend_and_tools_are_included(self):
        files = {path.relative_to(ROOT).as_posix() for path in source_files()}
        self.assertIn("backend/" + PROJECT["package"] + "/interfaces/http/server.py", files)
        self.assertIn("frontend/package.json", files)
        self.assertIn("package-lock.json", files)
        self.assertIn("project.json", files)
        self.assertIn("tools/release/package_source.py", files)
        if PROJECT["app"] == "wms":
            self.assertIn("frontend/src/features/verification/VerificationCenter.tsx", files)
            self.assertIn("backend/docs/requirements/requirements.json", files)
            self.assertIn("tools/release/build_windows.py", files)

    def test_private_data_and_dependencies_are_excluded(self):
        for path in source_files():
            relative = path.relative_to(ROOT)
            self.assertNotIn(
                relative.parts[0], ("work", "outputs", ".local", ".venv", "dist", "build")
            )
            self.assertNotIn("node_modules", relative.parts)
            self.assertNotIn(path.suffix, (".sqlite", ".dpapi", ".dump", ".db"))
