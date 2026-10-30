"""Compatibility import. Edit app.infrastructure.persistence.schemas.labor, not this file."""

import sys
from app.infrastructure.persistence.schemas import labor as _implementation

sys.modules[__name__] = _implementation
