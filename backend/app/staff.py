"""Compatibility import. Edit app.modules.workforce.staff, not this file."""

import sys
from app.modules.workforce import staff as _implementation

sys.modules[__name__] = _implementation
