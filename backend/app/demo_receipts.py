"""Compatibility import. Edit app.interfaces.cli.demo_receipts, not this file."""

import sys
from app.interfaces.cli import demo_receipts as _implementation

if __name__ == "__main__":
    _implementation.main()
else:
    sys.modules[__name__] = _implementation
