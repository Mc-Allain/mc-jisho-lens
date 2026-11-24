"""Keep every window inside the screen it opens on: never taller or wider than the area above
the taskbar, and moved back when part of it is off-screen (dialogs open centred on their
parent, and the text window sits low on the screen)."""

from __future__ import annotations

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QWidget

MARGIN = 8  # pixels kept free at the screen's edges


def should_fit(widget: QWidget) -> bool:
    """Framed windows and dialogs; not popups, tooltips or the full-screen capture
    overlay (frameless)."""
    if not widget.isWindow():
        return False
    kind = widget.windowType()
    if kind not in (Qt.WindowType.Window, Qt.WindowType.Dialog, Qt.WindowType.Tool):
        return False
    return not widget.windowFlags() & Qt.WindowType.FramelessWindowHint


def _screen_area(widget: QWidget) -> QRect | None:
    frame = widget.frameGeometry()
    screen = (QGuiApplication.screenAt(frame.center()) or widget.screen()
              or QGuiApplication.primaryScreen())
    return screen.availableGeometry() if screen is not None else None


def fit_on_screen(widget: QWidget) -> None:
    """Shrink the window to the screen's free area if needed, then move it fully onto it."""
    area = _screen_area(widget)
    if area is None or not widget.isVisible():
        return
    area = area.adjusted(MARGIN, MARGIN, -MARGIN, -MARGIN)
    frame, inner = widget.frameGeometry(), widget.geometry()
    extra_w, extra_h = frame.width() - inner.width(), frame.height() - inner.height()
    width = min(inner.width(), area.width() - extra_w)
    height = min(inner.height(), area.height() - extra_h)
    if (width, height) != (inner.width(), inner.height()):
        widget.resize(max(width, widget.minimumWidth()), max(height, widget.minimumHeight()))
        frame = widget.frameGeometry()
    x = min(max(frame.left(), area.left()), area.right() - frame.width() + 1)
    y = min(max(frame.top(), area.top()), area.bottom() - frame.height() + 1)
    x, y = max(x, area.left()), max(y, area.top())  # bigger than the area: top-left shows
    if (x, y) != (frame.left(), frame.top()):
        widget.move(x, y)
