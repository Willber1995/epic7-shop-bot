from .base import InputBackend
from .adb import AdbInputBackend
import sys as _sys

if _sys.platform == "win32":
    from .win32 import Win32InputBackend
else:
    Win32InputBackend = None

__all__ = ["InputBackend", "AdbInputBackend", "Win32InputBackend"]
