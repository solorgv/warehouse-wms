"""Compatibility import. Edit app.modules.inbound.closure, not this file."""

import sys
from app.modules.inbound import closure as _implementation

sys.modules[__name__] = _implementation
