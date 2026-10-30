"""Compatibility import. Edit app.infrastructure.persistence.schemas.unit_resolution, not this file."""

import sys
from app.infrastructure.persistence.schemas import unit_resolution as _implementation

sys.modules[__name__] = _implementation
