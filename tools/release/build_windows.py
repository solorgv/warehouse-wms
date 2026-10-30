"""Build the installable WMS with canonical modules and byte-addressed build evidence."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
if os.name != "nt":
    raise SystemExit("The Windows executable must be built on Windows")
subprocess.run(["node", "tools/build_wms_web.mjs"], cwd=ROOT, check=True)
env = dict(os.environ)
env["PYTHONPATH"] = str(ROOT / "backend") + os.pathsep + env.get("PYTHONPATH", "")
subprocess.run(
    [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--distpath",
        str(ROOT / "dist/wms/windows"),
        "--workpath",
        str(ROOT / "build/windows"),
        str(ROOT / "infra/packaging/WarehouseOS.spec"),
    ],
    cwd=ROOT,
    env=env,
    check=True,
)
exe = ROOT / "dist/wms/windows/WarehouseOS.exe"
fingerprints = {}
for name, folder in (("backend", ROOT / "backend/app"), ("static", ROOT / "build/web")):
    fingerprints[name] = {
        path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in folder.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
    }
manifest = {
    "schema": 18,
    "architecture": "split-repository-v1",
    "sha256": hashlib.sha256(exe.read_bytes()).hexdigest(),
    "fingerprints": fingerprints,
    "payment_provider_connected": False,
}
(exe.parent / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
print(json.dumps({"ok": True, "exe": str(exe), "sha256": manifest["sha256"]}))
