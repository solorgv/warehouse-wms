"""Compatibility import. Edit app.interfaces.desktop.launcher, not this file."""

import sys
from app.interfaces.desktop import launcher as _implementation

if __name__ == "__main__":
    _implementation.main()
else:
    sys.modules[__name__] = _implementation
