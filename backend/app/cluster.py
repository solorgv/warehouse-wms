"""Compatibility import. Edit app.modules.picking.cluster, not this file."""

import sys
from app.modules.picking import cluster as _implementation

sys.modules[__name__] = _implementation
