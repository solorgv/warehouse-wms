"""Compatibility entry point. The canonical recipe lives in infra/packaging/."""
from pathlib import Path
repository_root = Path(SPECPATH).resolve().parents[2]
canonical = repository_root / 'infra/packaging/WarehouseOS.spec'
SPECPATH = str(canonical.parent)
exec(compile(canonical.read_text(encoding='utf-8'), str(canonical), 'exec'))
