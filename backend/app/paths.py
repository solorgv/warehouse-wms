"""Static resources are built separately; frozen Windows apps carry their own copy."""

import os
import sys
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent
REPOSITORY_ROOT = APP_ROOT.parent
STATIC_ROOT = (
    Path(getattr(sys, "_MEIPASS", APP_ROOT)) / "static"
    if getattr(sys, "frozen", False)
    else Path(os.environ.get("WAREHOUSE_STATIC_ROOT") or REPOSITORY_ROOT / "build/web")
)
