"""Compatibility import. Edit app.modules.workforce.labor, not this file."""

import sys
from app.modules.workforce import labor as _implementation

sys.modules[__name__] = _implementation
