"""Compatibility import. Edit app.modules.shipping.carrier_handover, not this file."""

import sys
from app.modules.shipping import carrier_handover as _implementation

sys.modules[__name__] = _implementation
