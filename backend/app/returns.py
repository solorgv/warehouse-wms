"""Compatibility import. Edit app.modules.returns.receiving, not this file."""

import sys
from app.modules.returns import receiving as _implementation

sys.modules[__name__] = _implementation
