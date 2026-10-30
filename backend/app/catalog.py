"""Compatibility import. Edit app.modules.catalog.catalog, not this file."""

import sys
from app.modules.catalog import catalog as _implementation

sys.modules[__name__] = _implementation
