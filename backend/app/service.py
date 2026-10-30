"""Compatibility import. Edit app.application.service, not this file."""

import sys
from app.application import service as _implementation

sys.modules[__name__] = _implementation
