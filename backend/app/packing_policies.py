"""Compatibility import. Edit app.modules.packing.policies, not this file."""

import sys
from app.modules.packing import policies as _implementation

sys.modules[__name__] = _implementation
