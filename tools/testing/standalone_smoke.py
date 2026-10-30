"""Start only this backend on a temporary port/data directory and verify built assets."""

import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
config = json.loads((ROOT / "project.json").read_text(encoding="utf-8"))
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
with tempfile.TemporaryDirectory(prefix=config["app"] + "-standalone-") as temporary:
    folder = Path(temporary)
    command = [
        sys.executable,
        "-m",
        config["package"] + ".interfaces.http.server",
        "--data",
        str(folder / "data"),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
    ]
    if config["app"] == "wms":
        command += ["--no-browser"]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "backend")
    env.pop("WAREHOUSE_DATABASE_URL", None)
    env.pop("WAREHOUSE_TEST_PG_DSN", None)
    env.pop("WAREHOUSE_STATIC_ROOT", None)
    env.pop("MESTO_STATIC_ROOT", None)
    with (folder / "stdout.txt").open("wb") as out, (folder / "stderr.txt").open("wb") as error:
        process = subprocess.Popen(
            command,
            cwd=ROOT / "backend",
            env=env,
            stdout=out,
            stderr=error,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            base = "http://127.0.0.1:" + str(port)
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError("Own temporary backend exited before health check")
                try:
                    with urllib.request.urlopen(base + "/api/health", timeout=1) as response:
                        health = json.load(response)
                    break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("Temporary backend failed to start")
            assert process.poll() is None and health["ok"]
            with urllib.request.urlopen(base + "/", timeout=5) as response:
                html = response.read().decode("utf-8")
            assets = re.findall(r'(?:src|href)=["\']([^"\']+\.(?:js|css)(?:\?[^"\']*)?)["\']', html)
            checked = []
            for asset in assets:
                assert not asset.startswith(("http:", "https:")), asset
                url = base + "/" + asset.lstrip("/")
                with urllib.request.urlopen(url, timeout=5) as response:
                    assert response.status == 200 and response.read(), asset
                checked.append(asset)
            assert checked, "Built frontend entry points missing"
            if config["app"] == "marketplace":
                assert health["payment_mode"] == "disabled"
            report = {
                "ok": True,
                "app": config["app"],
                "own_backend_started": True,
                "fresh_data": True,
                "frontend_assets": checked,
                "other_backend_on_pythonpath": False,
                "payment_provider_connected": False,
            }
            target = ROOT / "build/reports/standalone-smoke.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(report))
        finally:
            if os.name == "nt" and process.poll() is None:
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    capture_output=True,
                    timeout=10,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            elif process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
