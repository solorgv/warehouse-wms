"""Compatibility import. Edit app.interfaces.cli.migrate, not this file."""

import sys
from app.interfaces.cli import migrate as _implementation

if __name__ == "__main__":
    _implementation.main()
else:
    sys.modules[__name__] = _implementation
