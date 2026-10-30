"""Compatibility import. Edit app.modules.catalog.operating_profiles, not this file."""

import sys
from app.modules.catalog import operating_profiles as _implementation

sys.modules[__name__] = _implementation
