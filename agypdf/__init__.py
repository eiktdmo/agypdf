"""AgyPDF — Lightweight Paper Reader, Literature Vault & Wacom Lecture Presenter."""

from __future__ import annotations

import os
import sys

__version__ = "0.2.0"


def configure_linux_display_platform() -> None:
    """Apply Wayland/X11 HiDPI safeguards consistent with agymol and agemacs."""
    if sys.platform != "linux":
        return
    if os.environ.get("QT_QPA_PLATFORM"):
        return
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    os.environ.setdefault("QT_SCALE_FACTOR_ROUNDING_POLICY", "PassThrough")
