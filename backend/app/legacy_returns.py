"""Compatibility import. Edit app.modules.returns.legacy, not this file."""

import sys
from app.modules.returns import legacy as _implementation

sys.modules[__name__] = _implementation
