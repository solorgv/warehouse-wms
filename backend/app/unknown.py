"""Compatibility import. Edit app.modules.inbound.unknown, not this file."""

import sys
from app.modules.inbound import unknown as _implementation

sys.modules[__name__] = _implementation
