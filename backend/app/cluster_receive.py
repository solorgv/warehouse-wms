"""Compatibility import. Edit app.modules.picking.cluster_receive, not this file."""

import sys
from app.modules.picking import cluster_receive as _implementation

sys.modules[__name__] = _implementation
