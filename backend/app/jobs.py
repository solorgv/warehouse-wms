"""Compatibility import. Edit app.application.jobs, not this file."""

import sys
from app.application import jobs as _implementation

sys.modules[__name__] = _implementation
