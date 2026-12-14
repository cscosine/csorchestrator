"""Renders the PNG files of the icon from its two SVGs (the sources), in the project venv: ``python assets/render.py``.

- ``csorchestrator-icon.svg``: from 48 px; ``csorchestrator-icon-small.svg``: without the score, up to 32 px.
- The GUI's window icon, a file per size: ``src/csorchestrator/application/gui/icons/``.
- ``csorchestrator-icon.png`` (512 px) and ``social-preview.png`` (1280 x 640, uploaded by hand: the repository's
  settings on GitHub, Social preview).
"""

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRectF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter  # noqa: E402
from PySide6.QtSvg import QSvgRenderer  # noqa: E402

ASSETS = Path(__file__).resolve().parent
GUI_ICONS = ASSETS.parent / "src/csorchestrator/application/gui/icons"
SMALL = (16, 24, 32)
LARGE = (48, 64, 128, 256)


def _render(svg: str, to: Path, width: int, height: int, box: QRectF, background: QColor) -> None:
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(background)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    QSvgRenderer(str(ASSETS / svg)).render(painter, box)
    painter.end()
    if not image.save(str(to)):
        raise SystemExit(f"not written: {to}")


def main() -> None:
    _app = QGuiApplication([])
    clear = QColor(Qt.GlobalColor.transparent)
    for size in SMALL + LARGE:
        svg = "csorchestrator-icon-small.svg" if size in SMALL else "csorchestrator-icon.svg"
        _render(svg, GUI_ICONS / f"{size}.png", size, size, QRectF(0, 0, size, size), clear)
    _render("csorchestrator-icon.svg", ASSETS / "csorchestrator-icon.png", 512, 512, QRectF(0, 0, 512, 512), clear)
    white = QColor(Qt.GlobalColor.white)
    _render("csorchestrator-icon.svg", ASSETS / "social-preview.png", 1280, 640, QRectF(384, 64, 512, 512), white)


if __name__ == "__main__":
    main()
