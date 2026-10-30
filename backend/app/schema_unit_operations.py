"""Compatibility import. Edit app.infrastructure.persistence.schemas.unit_operations, not this file."""

import sys
from app.infrastructure.persistence.schemas import unit_operations as _implementation

sys.modules[__name__] = _implementation
