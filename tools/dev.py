"""Cross-platform commands with explicit app, database and artifact boundaries."""

import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import venv

ROOT = Path(__file__).resolve().parents[1]
APPS = {"wms": ROOT / "backend"}


def run(args, *, cwd=ROOT, env=None):
    subprocess.run([str(value) for value in args], cwd=cwd, env=env, check=True)


def python():
    candidate = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return str(candidate) if candidate.exists() else sys.executable


def app_env(app):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(APPS[app]) + os.pathsep + env.get("PYTHONPATH", "")
    return env


def main():
    parser = argparse.ArgumentParser(description="warehouse-wms: независимый проект")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser(
        "bootstrap", help="Create .venv, install pinned Python and npm workspace dependencies"
    )
    sub.add_parser("doctor", help="Inspect tools and canonical app paths without changing services")
    sub.add_parser("architecture", help="Enforce dependency boundaries, contracts and import paths")
    sub.add_parser("checks", help="Architecture, Python syntax/lint/format and frontend checks")
    fmt = sub.add_parser("format")
    fmt.add_argument("--check", action="store_true")
    build = sub.add_parser("build")
    build.add_argument("app", choices=["all", *APPS], default="all", nargs="?")
    serve = sub.add_parser("serve")
    serve.add_argument("app", choices=APPS, nargs="?", default="wms")
    serve.add_argument("--data", type=Path)
    serve.add_argument("--port", type=int)
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--demo", action="store_true", help="WMS synthetic demo only")
    test = sub.add_parser("test")
    test.add_argument("app", choices=["all", "architecture", *APPS], nargs="?", default="wms")
    test.add_argument("--backend", choices=["sqlite", "postgresql"], default="sqlite")
    test.add_argument("--suite", choices=["all", "smoke", "inventory", "inbound"], default="all")
    test.add_argument("--report", type=Path)
    migrate = sub.add_parser("migrate")
    migrate.add_argument("app", choices=["wms"])
    package = sub.add_parser("package")
    package.add_argument("kind", choices=["source", "windows"])
    args = parser.parse_args()
    try:
        if args.command == "bootstrap":
            if not (ROOT / ".venv").exists():
                venv.EnvBuilder(with_pip=True).create(ROOT / ".venv")
            run([python(), "-m", "pip", "install", "-r", "requirements-dev.txt"])
            run([shutil.which("npm") or "npm", "ci", "--ignore-scripts"])
        elif args.command == "doctor":
            result = {
                "python": sys.version.split()[0],
                "executable": sys.executable,
                "node": shutil.which("node"),
                "npm": shutil.which("npm"),
                "git": shutil.which("git"),
                "apps": {key: str(path) for key, path in APPS.items()},
                "dependencies": {
                    key: importlib.util.find_spec(key) is not None
                    for key in ("PIL", "psycopg", "ruff")
                },
                "payment_runtime": "disabled",
                "schema": 18,
            }
            print(json.dumps(result, ensure_ascii=False, indent=2))
            if sys.version_info < (3, 12) or not result["node"]:
                raise SystemExit("Python 3.12+ and Node 22.12+ are required")
        elif args.command == "architecture":
            run([python(), "tools/architecture/check.py"])
        elif args.command == "checks":
            run([python(), "tools/architecture/check.py"])
            run([python(), "-m", "ruff", "check", "backend", "tools", "dev.py"])
            run([python(), "-m", "ruff", "format", "--check", "backend", "tools", "dev.py"])
            run(["node", "tools/format_frontend.mjs", "--check"])
            run(["node", "tools/build_wms_web.mjs", "--check-only"])
            run([python(), "tools/architecture/check_frontend.py"])
        elif args.command == "format":
            run(
                [
                    python(),
                    "-m",
                    "ruff",
                    "format",
                    *(["--check"] if args.check else []),
                    "backend",
                    "tools",
                    "dev.py",
                ]
            )
            run(["node", "tools/format_frontend.mjs", *(["--check"] if args.check else [])])
        elif args.command == "build":
            for app in APPS if args.app == "all" else [args.app]:
                run(
                    [
                        "node",
                        "tools/build_" + ("wms" if app == "wms" else "marketplace") + "_web.mjs",
                    ]
                )
        elif args.command == "serve":
            if args.demo and args.app != "wms":
                parser.error(
                    "--demo is available only for WMS; Marketplace admin setup is explicit"
                )
            data = (args.data or ROOT / ".local/data" / args.app).resolve()
            module = (
                "app.interfaces.http.server"
                if args.app == "wms"
                else "market.interfaces.http.server"
            )
            port = args.port or (8768 if args.app == "wms" else 8770)
            command = [python(), "-m", module, "--data", data, "--port", port, "--host", args.host]
            if args.app == "wms":
                command += ["--no-browser"] + (["--demo"] if args.demo else [])
            run(command, cwd=APPS[args.app], env=app_env(args.app))
        elif args.command == "test":
            if args.app == "architecture":
                run([python(), "-m", "unittest", "discover", "-s", "tools/tests", "-v"])
            else:
                if args.backend == "postgresql" and args.app in ("all", "marketplace"):
                    parser.error(
                        "PostgreSQL tests belong to WMS. Marketplace currently uses SQLite."
                    )
                for app in APPS if args.app == "all" else [args.app]:
                    command = [
                        python(),
                        "tools/testing/run_suite.py",
                        app,
                        "--backend",
                        args.backend,
                        "--suite",
                        args.suite,
                    ]
                    if args.report:
                        if args.app == "all":
                            parser.error("Use separate --report files for each app")
                        command += ["--report", args.report]
                    run(command, env=app_env(app))
        elif args.command == "migrate":
            if not os.environ.get("WAREHOUSE_DATABASE_URL", "").startswith(
                ("postgresql://", "postgres://")
            ):
                parser.error(
                    "Set an owner-only WAREHOUSE_DATABASE_URL in the environment; it is never printed"
                )
            run([python(), "-m", "app.interfaces.cli.migrate"], cwd=APPS["wms"], env=app_env("wms"))
        elif args.command == "package":
            run(
                [python(), "tools/release/package_source.py"]
                if args.kind == "source"
                else [python(), "tools/release/build_windows.py"]
            )
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.returncode) from None
    except KeyboardInterrupt:
        raise SystemExit(130) from None


if __name__ == "__main__":
    main()
