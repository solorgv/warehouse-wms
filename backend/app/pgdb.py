"""Compatibility import. Edit app.infrastructure.persistence.postgres, not this file."""

import sys
from app.infrastructure.persistence import postgres as _implementation

sys.modules[__name__] = _implementation
