from .base import CaptureBackend
from .adb import AdbCaptureBackend
import sys as _sys

if _sys.platform == "win32":
    from .win32 import Win32CaptureBackend
else:
    Win32CaptureBackend = None

__all__ = ["CaptureBackend", "AdbCaptureBackend", "Win32CaptureBackend"]
