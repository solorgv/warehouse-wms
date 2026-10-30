"""Compatibility import. Edit app.modules.orders.changes, not this file."""

import sys
from app.modules.orders import changes as _implementation

sys.modules[__name__] = _implementation
