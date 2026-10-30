from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH).resolve().parents[1]
app_root = root / "backend"
static_root = root / "build/web"
assert (static_root / "index.html").is_file(), "Run python dev.py build wms first"
a = Analysis(
    [str(app_root / "launch.py")],
    pathex=[str(app_root)],
    binaries=[],
    datas=[(str(static_root), "static")],
    hiddenimports=collect_submodules("app") + ["psycopg_binary", "psycopg_binary.pq", "psycopg_binary._psycopg", "psycopg_pool"],
    hookspath=[], hooksconfig={}, runtime_hooks=[], excludes=[],
    noarchive=False, optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [], name="WarehouseOS",
    debug=False, bootloader_ignore_signals=False, strip=False, upx=True,
    upx_exclude=[], runtime_tmpdir=None, console=False,
    disable_windowed_traceback=False, argv_emulation=False,
    target_arch=None, codesign_identity=None, entitlements_file=None,
)
