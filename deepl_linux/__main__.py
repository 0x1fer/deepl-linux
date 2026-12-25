import ctypes
import sys

# gtk4-layer-shell (for the selection icon) only works when it is loaded before libwayland.
try:
    ctypes.CDLL("libgtk4-layer-shell.so.0")
except OSError:
    pass  # no icon then

from .app import main  # noqa: E402

sys.exit(main())
