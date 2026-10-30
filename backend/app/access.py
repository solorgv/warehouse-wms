"""Compatibility import. Edit app.modules.identity.access, not this file."""

import sys
from app.modules.identity import access as _implementation

sys.modules[__name__] = _implementation
