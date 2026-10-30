"""Compatibility import. Edit app.modules.media.media, not this file."""

import sys
from app.modules.media import media as _implementation

sys.modules[__name__] = _implementation
