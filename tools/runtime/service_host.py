"""Windowless local service host launched by Windows Explorer, outside a chat command."""

import argparse
import json
import os
from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parents[2]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--app", choices=("wms",), required=True)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--demo", action="store_true")
    args = parser.parse_args()
    if args.demo and args.app != "wms":
        parser.error("--demo applies only to WMS")
    if not 1024 <= args.port <= 65535:
        parser.error("Use an unprivileged local port")
    data = args.data.resolve()
    if not data.is_dir():
        parser.error("Existing data directory required; no working data is created or replaced")
    logs = ROOT / ".local/run"
    logs.mkdir(parents=True, exist_ok=True)
    prefix = args.app + "-" + str(args.port)
    sys.stdout = (logs / (prefix + ".out.log")).open("a", encoding="utf-8", buffering=1)
    sys.stderr = (logs / (prefix + ".err.log")).open("a", encoding="utf-8", buffering=1)
    sys.stdin = open(os.devnull, encoding="utf-8")
    app = ROOT / "backend"
    module = "app.interfaces.http.server" if args.app == "wms" else "market.interfaces.http.server"
    record = {
        "app": args.app,
        "pid": os.getpid(),
        "parent_pid": os.getppid(),
        "port": args.port,
        "data": str(data),
        "source": str(app),
        "launcher": "windows_shell_windowless",
    }
    (logs / (prefix + ".json")).write_text(json.dumps(record, indent=2), encoding="utf-8")
    os.chdir(app)
    sys.path.insert(0, str(app))
    sys.argv = [module, "--host", "127.0.0.1", "--port", str(args.port), "--data", str(data)]
    if args.app == "wms":
        sys.argv += ["--no-browser"] + (["--demo"] if args.demo else [])
    runpy.run_module(module, run_name="__main__")


if __name__ == "__main__":
    main()
