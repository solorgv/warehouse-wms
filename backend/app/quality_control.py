"""Compatibility import. Edit app.modules.quality.inspections, not this file."""

import sys
from app.modules.quality import inspections as _implementation

sys.modules[__name__] = _implementation
