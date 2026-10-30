"""Compatibility import. Edit app.modules.picking.cluster_pick, not this file."""

import sys
from app.modules.picking import cluster_pick as _implementation

sys.modules[__name__] = _implementation
