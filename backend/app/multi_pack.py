"""Compatibility import. Edit app.modules.packing.multi_place, not this file."""

import sys
from app.modules.packing import multi_place as _implementation

sys.modules[__name__] = _implementation
