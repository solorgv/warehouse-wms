"""Whitelist source handoff. No runtime state, dependencies or private workspace evidence."""

import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[2]
DIRECTORIES = ("backend", "frontend", "packages", "tools", "infra", "docs", ".github", ".vscode")
ROOT_FILES = (
    "project.json",
    "README.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "dev.py",
    "package.json",
    "package-lock.json",
    "pyproject.toml",
    "requirements-dev.txt",
    "requirements-build.txt",
    ".editorconfig",
    ".gitattributes",
    ".gitignore",
    ".dockerignore",
    ".env.example",
    ".prettierrc.json",
    ".prettierignore",
    ".python-version",
    ".node-version",
)
EXCLUDED = {"node_modules", "__pycache__", ".build"}
EXTENSIONS = {
    ".pyc",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".dpapi",
    ".dump",
    ".log",
    ".exe",
    ".tsbuildinfo",
}


def source_files(root=ROOT):
    files = [root / name for name in ROOT_FILES]
    for directory in DIRECTORIES:
        for current, dirs, names in os.walk(root / directory, followlinks=False):
            folder = Path(current)
            dirs[:] = [
                name
                for name in dirs
                if name not in EXCLUDED
                and not (
                    len(folder.relative_to(root).parts) == 2
                    and folder.relative_to(root).parts[0] == "apps"
                    and name in ("static", "release")
                )
                and not (
                    "docs" in folder.relative_to(root).parts and name in ("verification", "screens")
                )
                and not (folder == root / "backend" and name in ("static", "release"))
                and not (folder / name).is_symlink()
                and not getattr(folder / name, "is_junction", lambda: False)()
            ]
            for name in names:
                path = folder / name
                if (
                    path.suffix in EXTENSIONS
                    or name.startswith(".env")
                    and name != ".env.example"
                    or ".sqlite-" in name
                ):
                    continue
                if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
                    raise ValueError("Source handoff cannot follow external links")
                files.append(path)
    return sorted(files)


def main():
    files = source_files()
    selected = set(files)
    for path in (ROOT / "tools").rglob("*"):
        if (
            path.is_file()
            and path.suffix in (".py", ".mjs")
            and "__pycache__" not in path.parts
            and path not in selected
        ):
            raise SystemExit("Required developer tool omitted: " + str(path.relative_to(ROOT)))
    for app, package in (("wms", "app"),):
        for folder in (ROOT / "backend" / package, ROOT / "frontend/src"):
            for path in folder.rglob("*"):
                if (
                    path.is_file()
                    and path.suffix in (".py", ".js", ".ts", ".tsx", ".css")
                    and "__pycache__" not in path.parts
                    and path not in selected
                ):
                    raise SystemExit(
                        "Required runtime source omitted: " + str(path.relative_to(ROOT))
                    )
    sensitive = [
        os.environ.get(name, "") for name in ("MESTO_WMS_PASSWORD", "WAREHOUSE_DATABASE_URL")
    ]
    sensitive = [value.encode() for value in sensitive if len(value) >= 12]
    manifest = {
        "architecture": "split-repository-v1",
        "application": "wms",
        "wms_schema": 18,
        "requirements": 299,
        "acceptance_scenarios": 123,
        "payment_provider_connected": False,
        "private_data_bundled": False,
        "files": [],
    }
    for path in files:
        payload = path.read_bytes()
        if any(secret in payload for secret in sensitive):
            raise SystemExit("Environment credential detected in source; handoff cancelled")
        manifest["files"].append(
            {
                "path": path.relative_to(ROOT).as_posix(),
                "size": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        )
    output = ROOT / "dist/source"
    output.mkdir(parents=True, exist_ok=True)
    archive = output / ("warehouse-wms-source-" + secrets.token_hex(6) + ".zip")
    with zipfile.ZipFile(archive, "x", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for path in files:
            z.write(path, "warehouse-wms/" + path.relative_to(ROOT).as_posix())
        z.writestr(
            "warehouse-wms/MANIFEST.json", json.dumps(manifest, ensure_ascii=False, indent=2)
        )
    with zipfile.ZipFile(archive) as z:
        assert z.testzip() is None
        for item in manifest["files"]:
            assert (
                hashlib.sha256(z.read("warehouse-wms/" + item["path"])).hexdigest()
                == item["sha256"]
            )
    result = {
        "ok": True,
        "archive": archive.relative_to(ROOT).as_posix(),
        "files": len(files),
        "bytes": archive.stat().st_size,
        "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "private_data_bundled": False,
    }
    (output / "latest.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
