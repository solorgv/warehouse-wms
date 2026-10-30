"""Compatibility import. Edit app.modules.containers.containers, not this file."""

import sys
from app.modules.containers import containers as _implementation

sys.modules[__name__] = _implementation
