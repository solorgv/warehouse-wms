"""Build the static guide from maintained routes and the unchanged acceptance plan.

Run from any directory: python tools/documentation/build_scenario_guide.py [--check].
No application data or acceptance results are read or written.
"""

import argparse
import ast
import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "backend/docs"
OUTPUT = ROOT / "frontend/public/help/scenarios/catalog.json"
PHASE_ROUTES = {
    "P01": ["full-cycle"],
    "P02": ["roles", "department-setup", "shift", "isolation", "market-staff"],
    "P03": ["goods-receipt", "serial", "fractional", "find-supplies"],
    "P04": ["storage", "find-supplies", "unit-capacity"],
    "P05": ["arrival", "receipt-hold", "demo500", "goods-receipt"],
    "P06": ["receive", "partial", "network"],
    "P07": ["unknown"],
    "P08": ["quality", "batch"],
    "P09": ["storage", "long-storage"],
    "P10": ["order", "shortage", "edit-new", "edit-picked", "cancel-new", "cancel-picked"],
    "P11": ["pick", "pick-shortage", "cluster", "network", "handover-session"],
    "P12": ["pack", "repack", "pack-extra"],
    "P13": ["forwarding"],
    "P14": ["ship", "incomplete-load", "fbo", "carrier-handover", "empty-tare"],
    "P15": ["return-intake", "empty-return", "return-disposition", "claim", "return-market"],
    "P16": ["inventory", "inventory-race", "found", "unit-count", "unit-resolution"],
    "P17": ["kit", "service", "finance", "processing-rules"],
    "P18": ["integration"],
    "P19": ["reports", "find-supplies"],
    "P20": ["network", "isolation"],
    "P21": ["shift", "department-setup", "pack-extra"],
    "P22": [],
    "P23": ["full-cycle", "market-cycle"],
}
# Indexing links help navigate the original tests; they do not imply implementation.
AT_GROUPS = {
    "P02": [1, 2, 67, 68],
    "P05": [3, 4, 5],
    "P06": [6, 10, 11, 12, 13, 14, 15, 16, 18],
    "P07": [7, 8, 9],
    "P08": [17, 54, 55],
    "P09": [19, 20, 21, 22, 23, 24, 56, 57],
    "P10": [25, 26, 27, 32, 33, 66, 71],
    "P11": [28, 29, 30, 31],
    "P12": [34, 35, 36, 37, 38, 39, 40],
    "P14": [41, 42, 43, 44, 45],
    "P15": [46, 47, 48, 49, 50, 51],
    "P16": [52, 53],
    "P17": [58, 59, 60],
    "P18": [61, 62, 63, 64, 65],
    "P20": [69],
    "P22": [70],
    "P13": [72, 73, 74, 75, 76, 77],
    "P19": [78, 79, 80],
}
VIDEO_PHASES = [
    "P13",
    "P13",
    "P03",
    "P18",
    "P13",
    "P02",
    "P03",
    "P09",
    "P04",
    "P08",
    "P07",
    "P07",
    "P19",
    "P11",
    "P21",
    "P02",
    "P02",
    "P21",
    "P21",
    "P21",
    "P18",
    "P10",
    "P11",
    "P11",
    "P04",
    "P11",
    "P09",
    "P17",
    "P17",
    "P19",
    "P18",
    "P10",
    "P18",
    "P19",
    "P18",
    "P21",
    "P21",
    "P21",
    "P20",
    "P22",
    "P01",
    "P23",
    "P23",
]
EXTERNAL_AT = {"AT-027", "AT-036", "AT-038", "AT-065", "AT-069", "AT-070"} | {
    f"AT-VID-{number:03d}" for number in [4, 15, 18, 19, 20, 21, 33, 35, 36, 37, 38, 39, 40, 42, 43]
}


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    authored = load(DOCS / "testing/scenario-routes.json")
    plan = load(DOCS / "testing/verification-plan.json")
    requirements = load(DOCS / "requirements/requirements.json")
    # Parse role labels without importing the service or touching its database.
    tree = ast.parse(
        (ROOT / "backend/app/modules/identity/roles.py").read_text(encoding="utf-8-sig")
    )
    roles = next(
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "ROLE_NAMES" for t in node.targets)
    )
    assert len(roles) == 17
    roles |= {
        "buyer": "Покупатель",
        "seller": "Владелец / сотрудник магазина",
        "market_admin": "Администратор маркетплейса",
        "test": "Исполнитель проверки",
    }
    routes = authored["routes"]
    by_id = {route["id"]: route for route in routes}
    assert len(by_id) == len(routes)
    assert set(roles) - {"test"} <= {role for r in routes for role in r["roles"]}
    navigation = set(
        re.findall(
            r"\['([a-z-]+)', '[^']+',",
            (ROOT / "frontend/src/app/main.tsx").read_text(encoding="utf-8-sig"),
        )
    )
    staff_tree = ast.parse(
        (ROOT / "backend/app/modules/workforce/staff.py").read_text(encoding="utf-8-sig")
    )
    department = {
        target.id: ast.literal_eval(node.value)
        for node in staff_tree.body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name) and target.id in {"PAGES", "DEFAULTS"}
    }
    for route in routes:
        route["manual"] = []
        route["acceptance"] = []
        for step in route["steps"]:
            if step.get("href") == "/#units":
                raise ValueError("Use the actual containers route, not units")
            assert step["role"] in roles, step
            assert step["text"].strip(), step
            if step.get("href", "").startswith("/#"):
                assert step["href"][2:] in navigation, step
            workspace = step.get("workspace_href", "")
            assert workspace and step.get("workspace_label"), (route["id"], step)
            assert (
                workspace == "/tsd"
                or (workspace.startswith("/#") and workspace[2:] in navigation)
                or workspace
                in {
                    "http://127.0.0.1:8770/#catalog",
                    "http://127.0.0.1:8770/#cart",
                    "http://127.0.0.1:8770/#orders",
                    "http://127.0.0.1:8770/#returns",
                    "http://127.0.0.1:8770/#admin",
                    "http://127.0.0.1:8770/#intakes",
                }
            ), (route["id"], workspace)
            if workspace.startswith("/#"):
                pages = department["PAGES"][department["DEFAULTS"][step["role"]]]
                assert pages is None or workspace[2:] in pages, (
                    route["id"],
                    step["role"],
                    workspace,
                )
            assert not step.get("route") or step["route"] in by_id, step
        assert all(i in by_id for i in route["requires"])
        assert all(b["id"] in by_id for b in route["branches"])
    manual = []
    phases = {p["id"]: p for p in plan["phases"]}
    for phase in plan["phases"]:
        related = PHASE_ROUTES[phase["id"]]
        for case in phase["cases"]:
            manual.append(
                dict(
                    id=case["id"],
                    title=case["title"],
                    category=phase["title"],
                    kind="manual",
                    description="Проверочная карта исходной программы. Пошаговые клики доступны по ссылкам ниже; полный исходный текст сохранён в конце карточки.",
                    roles=phase["roles"],
                    prerequisites=[phase["setup"]],
                    requires=related,
                    availability="external"
                    if phase["id"] in {"P18", "P20", "P21", "P22"}
                    else "criteria",
                    notice="Это критерии проверки, а не обещание готовности всего блока. Роли исходной программы — участники проверки; конкретного исполнителя и меню смотрите в связанном пошаговом маршруте. Если функция, оборудование или внешний контур недоступны, отметьте «Нужны условия» и запишите причину.",
                    steps=[
                        dict(
                            role="test",
                            text=s,
                            **(
                                {"route": related[0]}
                                if related
                                else {"href": "/help/verification.html"}
                            ),
                        )
                        for s in case["steps"]
                    ],
                    result=case["expected"],
                    checks=[
                        "Негативный случай: " + case["negative"],
                        "Зафиксировать доказательства: " + case["evidence"],
                        "Критерий завершения этапа: " + phase["exit_gate"],
                    ],
                    branches=[],
                    original=case,
                )
            )
            for id in related:
                by_id[id]["manual"].append(case["id"])
    phase_for_at = {
        f"AT-{number:03d}": phase for phase, numbers in AT_GROUPS.items() for number in numbers
    }
    phase_for_at |= {f"AT-VID-{i:03d}": phase for i, phase in enumerate(VIDEO_PHASES, 1)}
    acceptance = []
    original_cases = {c["id"]: c for c in requirements["acceptance_scenarios"]}
    assert len(original_cases) == 123 and len(manual) == 65 and len(phases) == 23
    assert set(phase_for_at) == set(original_cases)
    for case in plan["acceptance"]:
        original = original_cases[case["id"]]
        assert case["scenario"] == original["scenario"] and case["expected"] == original["expected"]
        phase = phases[phase_for_at[case["id"]]]
        related = PHASE_ROUTES[phase["id"]]
        acceptance.append(
            dict(
                id=case["id"],
                title=case["scenario"],
                kind="acceptance",
                category=phase["title"],
                description="Исходный приёмочный сценарий ТЗ / обследования видео. Это отдельный критерий проверки, не готовая функция по умолчанию.",
                roles=phase["roles"],
                prerequisites=[phase["setup"]],
                requires=related,
                availability="external" if case["id"] in EXTERNAL_AT else "criteria",
                notice="Начните со связанного рабочего маршрута, затем проверьте именно этот дополнительный случай. Если он не поддержан текущей версией, отметьте «Нужны условия» или «Есть ошибка». Обычный успешный проход не закрывает этот критерий автоматически.",
                steps=[
                    dict(
                        role="test",
                        text="Подготовьте отдельные учебные документы и исполнителей по условиям выше. Откройте связанный пошаговый маршрут, если он есть.",
                    ),
                    dict(role="test", text=case["scenario"]),
                    dict(
                        role="test",
                        text="Сверьте фактический результат с критерием: " + case["expected"],
                    ),
                ],
                result=case["expected"],
                checks=[
                    "Сохранить номера документов, фактический результат, ошибку и доказательства без паролей и токенов."
                ],
                branches=[],
                original=original,
            )
        )
        for id in related:
            by_id[id]["acceptance"].append(case["id"])
    assert len(acceptance) == 123 and len(requirements["requirements"]) == 299
    for item in acceptance:
        for step in item["steps"]:
            if item["requires"]:
                step["route"] = item["requires"][0]
            else:
                step["href"] = "/help/verification.html"
    payload = dict(
        revision=authored["revision"],
        roles=roles,
        routes=routes,
        manual=manual,
        acceptance=acceptance,
        counts=dict(
            routes=len(routes), manual=65, acceptance=123, requirements=299, phases=23, wms_roles=17
        ),
        source_sha256={
            str(p.relative_to(ROOT)).replace("\\", "/"): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in [
                DOCS / "testing/scenario-routes.json",
                DOCS / "testing/verification-plan.json",
                DOCS / "requirements/requirements.json",
            ]
        },
    )
    encoded = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if args.check:
        assert OUTPUT.read_text(encoding="utf-8") == encoded, (
            "Guide data is stale; run this builder"
        )
    else:
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT.write_text(encoded, encoding="utf-8")
    print(json.dumps(dict(ok=True, check=args.check, counts=payload["counts"]), ensure_ascii=False))


if __name__ == "__main__":
    main()
