"""Compatibility import. Edit app.infrastructure.persistence.sqlite, not this file."""

import sys
from app.infrastructure.persistence import sqlite as _implementation

sys.modules[__name__] = _implementation
