"""Compatibility import. Edit app.modules.returns.disposition, not this file."""

import sys
from app.modules.returns import disposition as _implementation

sys.modules[__name__] = _implementation
