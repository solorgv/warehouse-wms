"""Compatibility import. Edit app.modules.inventory.unit_resolution, not this file."""

import sys
from app.modules.inventory import unit_resolution as _implementation

sys.modules[__name__] = _implementation
