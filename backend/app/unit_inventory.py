"""Compatibility import. Edit app.modules.inventory.unit_inventory, not this file."""

import sys
from app.modules.inventory import unit_inventory as _implementation

sys.modules[__name__] = _implementation
