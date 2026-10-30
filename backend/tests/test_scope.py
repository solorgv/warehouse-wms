import unittest, json
from pathlib import Path


class ScopeTests(unittest.TestCase):
    def test_original_scope_retained_and_linked(self):
        root = Path(__file__).resolve().parents[1] / "docs/requirements"
        matrix = json.loads((root / "requirements.json").read_text(encoding="utf-8"))
        lock = json.loads((root / "scope-lock.json").read_text(encoding="utf-8"))
        requirements = {r["id"] for r in matrix["requirements"]}
        tests = {r["id"] for r in matrix["acceptance_scenarios"]}
        screens = {r["id"] for r in matrix["screens"]}
        self.assertTrue(set(lock["baseline_requirements"]) <= requirements)
        self.assertTrue(set(lock["baseline_scenarios"]) <= tests)
        self.assertTrue(set(lock["baseline_screens"]) <= screens)
        self.assertEqual(len(requirements), matrix["counts"]["requirements"])
        self.assertEqual(len(tests), matrix["counts"]["acceptance_scenarios"])
        for r in matrix["requirements"]:
            for parent in r.get("refines", []):
                self.assertIn(parent, requirements)

    def test_video_scenarios_are_not_misreported_as_executed(self):
        path = Path(__file__).resolve().parents[1] / "docs/requirements/acceptance-video.json"
        scenarios = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(scenarios)
        self.assertTrue(all(r["execution_status"] == "not_executed" for r in scenarios))

    def test_testing_program_preserves_every_requirement_and_acceptance_case(self):
        root = Path(__file__).resolve().parents[1]
        matrix = json.loads(
            (root / "docs/requirements/requirements.json").read_text(encoding="utf-8")
        )
        plan = json.loads(
            (root / "docs/testing/verification-plan.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            {r["id"] for r in matrix["requirements"]}, {r["id"] for r in plan["requirements"]}
        )
        self.assertEqual(
            {r["id"] for r in matrix["acceptance_scenarios"]}, {r["id"] for r in plan["acceptance"]}
        )
        self.assertTrue(all(r["execution_status"] == "not_executed" for r in plan["acceptance"]))
        cases = [r for p in plan["phases"] for r in p["cases"]]
        self.assertTrue(all(r["execution_status"] == "not_executed" for r in cases))
        self.assertEqual(len(cases), len({r["id"] for r in cases}))


if __name__ == "__main__":
    unittest.main()
