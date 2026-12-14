"""csorchestrator's icon in the GUI: a file per size, rendered by ``assets/render.py``."""

import ctypes
import sys
from pathlib import Path

from PySide6.QtCore import QSize
from PySide6.QtGui import QIcon

ICONS = Path(__file__).parent / "icons"
SIZES = (16, 24, 32, 48, 64, 128, 256)
WINDOWS_APP_ID = "cscosine.csorchestrator"


def app_icon() -> QIcon:
    icon = QIcon()
    for size in SIZES:
        icon.addFile(str(ICONS / f"{size}.png"), QSize(size, size))
    return icon


def own_taskbar_entry() -> None:
    """Windows shows Python's icon in the taskbar, and groups the windows with Python's, unless the process says which
    application it is. Nothing to do elsewhere."""
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(WINDOWS_APP_ID)
