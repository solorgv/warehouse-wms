"""Compatibility import. Edit app.modules.integration.exchange, not this file."""

import sys
from app.modules.integration import exchange as _implementation

sys.modules[__name__] = _implementation
