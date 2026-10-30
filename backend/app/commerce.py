"""Compatibility import. Edit app.modules.commerce.bridge, not this file."""

import sys
from app.modules.commerce import bridge as _implementation

sys.modules[__name__] = _implementation
