"""Compatibility import. Edit app.infrastructure.persistence.schemas.operations, not this file."""

import sys
from app.infrastructure.persistence.schemas import operations as _implementation

sys.modules[__name__] = _implementation
