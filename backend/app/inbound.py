"""Compatibility import. Edit app.modules.inbound.receiving, not this file."""

import sys
from app.modules.inbound import receiving as _implementation

sys.modules[__name__] = _implementation
