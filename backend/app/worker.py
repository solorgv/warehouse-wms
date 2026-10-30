"""Compatibility import. Edit app.application.export_worker, not this file."""

import sys
from app.application import export_worker as _implementation

if __name__ == "__main__":
    _implementation.main()
else:
    sys.modules[__name__] = _implementation
