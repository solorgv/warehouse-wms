"""Compatibility import. Edit app.modules.identity.roles, not this file."""

import sys
from app.modules.identity import roles as _implementation

sys.modules[__name__] = _implementation
