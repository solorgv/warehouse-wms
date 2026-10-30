"""Compatibility import. Edit app.modules.packing.instructions, not this file."""

import sys
from app.modules.packing import instructions as _implementation

sys.modules[__name__] = _implementation
