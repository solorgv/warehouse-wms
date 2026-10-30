"""Compatibility import. Edit app.interfaces.http.server, not this file."""

import sys
from app.interfaces.http import server as _implementation

if __name__ == "__main__":
    _implementation.main()
else:
    sys.modules[__name__] = _implementation
