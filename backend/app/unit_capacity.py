"""Compatibility import. Edit app.modules.containers.capacity, not this file."""

import sys
from app.modules.containers import capacity as _implementation

sys.modules[__name__] = _implementation
