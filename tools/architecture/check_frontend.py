"""Resolve source imports and reject feature -> application-shell dependencies."""

import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]


def check(root=ROOT):
    errors = []
    count = 0
    for app in ("wms",):
        base = root / "frontend/src"
        for source in base.rglob("*"):
            if source.suffix not in (".ts", ".tsx", ".js"):
                continue
            text = source.read_text(encoding="utf-8")
            for spec in re.findall(r"""(?:from\s*|import\s*\(?\s*)["'](\.[^"']+)["']""", text):
                raw = spec.partition("?")[0]
                target = (source.parent / raw).resolve()
                variants = [
                    target,
                    *[target.with_suffix(suffix) for suffix in (".ts", ".tsx", ".js", ".css")],
                    target / "index.ts",
                ]
                if not any(path.is_file() for path in variants):
                    errors.append(f"{source.relative_to(root)}: unresolved import {spec}")
                if not target.is_relative_to(base.resolve()):
                    errors.append(f"{source.relative_to(root)}: source import leaves frontend")
                if "features" in source.relative_to(base).parts and target.is_relative_to(
                    base / "app"
                ):
                    errors.append(f"{source.relative_to(root)}: feature imports application shell")
                count += 1
            if source.suffix == ".js":
                result = subprocess.run(
                    ["node", "--check", str(source)], capture_output=True, text=True
                )
                if result.returncode:
                    errors.append(result.stderr)
    return errors, count


if __name__ == "__main__":
    errors, imports = check()
    print(
        json.dumps(
            {"ok": not errors, "frontend_imports": imports, "errors": errors}, ensure_ascii=False
        )
    )
    sys.exit(bool(errors))
