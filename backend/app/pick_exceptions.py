"""Compatibility import. Edit app.modules.picking.exceptions, not this file."""

import sys
from app.modules.picking import exceptions as _implementation

sys.modules[__name__] = _implementation
