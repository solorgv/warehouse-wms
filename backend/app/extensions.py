"""Compatibility import. Edit app.application.extensions, not this file."""

import sys
from app.application import extensions as _implementation

sys.modules[__name__] = _implementation
