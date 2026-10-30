"""Compatibility import. Edit app.modules.devices.tsd, not this file."""

import sys
from app.modules.devices import tsd as _implementation

sys.modules[__name__] = _implementation
