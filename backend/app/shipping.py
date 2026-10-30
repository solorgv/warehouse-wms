"""Compatibility import. Edit app.modules.shipping.shipping, not this file."""

import sys
from app.modules.shipping import shipping as _implementation

sys.modules[__name__] = _implementation
