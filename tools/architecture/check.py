"""Executable architectural boundaries. Does not open databases or import runtime apps."""

import ast
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]


def inspect(root=ROOT):
    errors = []
    modules = 0
    domain_edges = set()
    exceptions = json.loads(
        (root / "docs/architecture/dependency-exceptions.json").read_text(encoding="utf-8")
    )
    used = set()
    for app, package in (("wms", "app"),):
        base = root / "backend"
        for path in (base / package).rglob("*.py"):
            module = ".".join(path.relative_to(base).with_suffix("").parts)
            parts = module.split(".")
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            modules += 1
            for node in ast.walk(tree):
                imports = (
                    [node.module or ""]
                    if isinstance(node, ast.ImportFrom)
                    else [n.name for n in node.names]
                    if isinstance(node, ast.Import)
                    else []
                )
                for target in imports:
                    if (
                        target.startswith("market.")
                        and package == "app"
                        or target.startswith("app.")
                        and package == "market"
                    ):
                        errors.append(
                            f"{module}: apps must communicate through the HTTP bridge, not import {target}"
                        )
                    if not target.startswith(package + "."):
                        continue
                    target_parts = target.split(".")
                    if len(parts) > 1 and parts[1] == "shared" and target_parts[1] != "shared":
                        errors.append(f"{module}: shared layer depends on {target}")
                    if (
                        len(parts) > 1
                        and parts[1] == "modules"
                        and target_parts[1] in ("application", "interfaces")
                    ):
                        errors.append(f"{module}: business module depends on {target}")
                    if (
                        len(parts) > 1
                        and parts[1] == "infrastructure"
                        and target_parts[1] in ("application", "interfaces", "modules")
                    ):
                        edge = module + " -> " + target
                        if edge not in exceptions:
                            errors.append(edge + ": unreviewed infrastructure inversion")
                        else:
                            used.add(edge)
                    if (
                        len(parts) > 2
                        and parts[1] == "modules"
                        and len(target_parts) > 2
                        and target_parts[1] == "modules"
                        and parts[2] != target_parts[2]
                    ):
                        domain_edges.add(app + ":" + parts[2] + " -> " + target_parts[2])
                    # Canonical code never imports deprecated flat facades.
                    if (
                        len(target_parts) == 2
                        and target_parts[1] not in ("paths", "__init__")
                        and not (base / package / target_parts[1]).is_dir()
                    ):
                        errors.append(f"{module}: canonical code imports legacy facade {target}")
            if len(parts) == 2 and parts[1] not in ("__init__", "paths"):
                if "Compatibility import." not in ast.get_docstring(tree):
                    errors.append(f"{module}: flat business implementation is forbidden")
    unused = set(exceptions) - used
    errors.extend("Stale dependency exception: " + edge for edge in unused)
    baseline = set(
        json.loads(
            (root / "docs/architecture/domain-dependencies.json").read_text(encoding="utf-8")
        )
    )
    errors.extend(
        "Unreviewed cross-domain edge: " + edge for edge in sorted(domain_edges - baseline)
    )
    registry = json.loads(
        (root / "docs/architecture/module-registry.json").read_text(encoding="utf-8")
    )
    for module in registry:
        if not (root / module["path"]).is_dir():
            errors.append("Missing registered module: " + module["path"])
    contracts = root / "packages/contracts"
    for path in contracts.rglob("*.json"):
        json.loads(path.read_text(encoding="utf-8"))
    return {
        "ok": not errors,
        "python_modules": modules,
        "domain_edges": len(domain_edges),
        "registered_modules": len(registry),
        "errors": errors,
    }


if __name__ == "__main__":
    result = inspect()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(not result["ok"])
