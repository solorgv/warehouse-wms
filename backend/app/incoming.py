"""Compatibility import. Edit app.modules.inbound.incoming, not this file."""

import sys
from app.modules.inbound import incoming as _implementation

sys.modules[__name__] = _implementation
