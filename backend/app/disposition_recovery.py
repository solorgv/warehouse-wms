"""Compatibility import. Edit app.modules.returns.recovery, not this file."""

import sys
from app.modules.returns import recovery as _implementation

sys.modules[__name__] = _implementation
