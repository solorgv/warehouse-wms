"""Compatibility import. Edit app.modules.storage.storage, not this file."""

import sys
from app.modules.storage import storage as _implementation

sys.modules[__name__] = _implementation
