"""Compatibility import. Edit app.interfaces.cli.seed, not this file."""

import sys
from app.interfaces.cli import seed as _implementation

sys.modules[__name__] = _implementation
