"""Compatibility import. Edit app.modules.inventory.inventory, not this file."""

import sys
from app.modules.inventory import inventory as _implementation

sys.modules[__name__] = _implementation
