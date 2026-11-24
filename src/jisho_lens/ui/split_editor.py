"""A text box with a draggable divider below it (Edit answers / Edit translations): drag to
make the box taller or shorter. The position is remembered in the settings."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QSplitter, QTextBrowser, QWidget

# the frame of an area that scrolls inside itself (text boxes, the merge review's packs),
# so it is clear there can be more than what shows
SCROLL_FRAME = "border: 1px solid #4a5060; border-radius: 4px;"
BOX_BACKGROUND = "#1a1c21"  # inside a framed text box


class _Split(QSplitter):
    """Without a remembered position, the first showing shares the height: about 60 %
    for the text box, 40 % below it, so the divider can be dragged both ways (the text
    box taking all the room left nothing to drag down into)."""

    default_share = 0.6

    def __init__(self) -> None:
        super().__init__(Qt.Orientation.Vertical)
        self.use_default = True

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self.use_default:
            self.use_default = False
            total = sum(self.sizes())
            if total > 0:
                top = int(total * self.default_share)
                self.setSizes([top, total - top])


def split_editor(top: QWidget, bottom: QWidget, settings_of=None, field: str = ""
                 ) -> QSplitter:
    """`top` (the text box) over `bottom`, with a divider between them. `settings_of()`
    returns the app's Settings; `field` is the WindowSettings list the sizes go in."""
    splitter = _Split()
    splitter.setChildrenCollapsible(False)  # neither part can be dragged away to nothing
    splitter.setHandleWidth(9)
    # a thin line in the middle of the 9 px handle (easy to grab), blue on hover
    splitter.setStyleSheet("QSplitter::handle { background: #3a3f4a; margin: 3px 0; } "
                           "QSplitter::handle:hover { background: #5b8fd8; }")
    splitter.addWidget(top)
    splitter.addWidget(bottom)
    splitter.setStretchFactor(0, 1)
    splitter.setStretchFactor(1, 0)
    top.setMinimumHeight(40)
    splitter.handle(1).setToolTip("Drag to make the text box taller or shorter")
    saved = _saved(settings_of, field)
    if saved:
        splitter.setSizes(saved)
        splitter.use_default = False
    if settings_of is not None and field:
        # saved once the dragging pauses (not for every pixel)
        timer = QTimer(splitter)
        timer.setSingleShot(True)
        timer.setInterval(400)
        timer.timeout.connect(lambda: _save(splitter, settings_of, field))
        splitter.splitterMoved.connect(lambda _pos, _i: timer.start())
        splitter.save_timer = timer
    return splitter


def _saved(settings_of, field: str) -> list[int] | None:
    if settings_of is None or not field:
        return None
    try:
        sizes = getattr(settings_of().window, field)
    except AttributeError:
        return None
    if (isinstance(sizes, list) and len(sizes) == 2
            and all(isinstance(s, int) and 0 < s < 10000 for s in sizes)):
        return sizes
    return None  # missing or odd: the default split


def _save(splitter: QSplitter, settings_of, field: str) -> None:
    settings = settings_of()
    sizes = [int(s) for s in splitter.sizes()]
    if len(sizes) == 2 and all(s > 0 for s in sizes):
        setattr(settings.window, field, sizes)
        try:
            settings.save()
        except OSError:
            pass


def flush(splitter: QSplitter) -> None:
    """Save a drag still waiting (the dialog is closing)."""
    timer = getattr(splitter, "save_timer", None)
    if timer is not None and timer.isActive():
        timer.stop()
        timer.timeout.emit()


class ScrollText(QTextBrowser):
    """Read-only text that scrolls inside itself instead of growing: a long text (a 20-line
    capture) can't make the dialog taller than the screen. `max_height` caps it (0: as
    the layout gives it). setText / text like a QLabel; rich text when it looks like HTML."""

    def __init__(self, max_height: int = 0, parent=None) -> None:
        super().__init__(parent)
        self._text = ""
        self.setReadOnly(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setOpenLinks(False)
        self.setMinimumHeight(28)
        self.set_font_size(0)
        self._max = max_height
        if max_height:
            self.setMaximumHeight(max_height)

    def set_font_size(self, px: int) -> None:
        """The framed look (it scrolls inside itself), with a text size (0: the default)."""
        size = f" font-size: {px}px;" if px else ""
        # the scrollbar on the box's own colour too (a scroll area paints the window colour
        # behind its scrollbar otherwise, and the track is transparent)
        self.setStyleSheet(f"QTextBrowser {{ background: {BOX_BACKGROUND}; {SCROLL_FRAME}"
                           f"{size} }} QScrollBar {{ background: {BOX_BACKGROUND}; }}")
        self.document().setDocumentMargin(4)  # not padding: the scrollbar stays at the edge

    def setText(self, text: str) -> None:  # noqa: N802
        self._text = text
        if "<" in text and ">" in text:
            self.setHtml(text)
        else:
            self.setPlainText(text)
        self._fit()

    def text(self) -> str:
        return self._text

    def _fit(self) -> None:
        """Short text: just its height; long text: up to the cap, then it scrolls."""
        if not self._max:
            return
        self.document().setTextWidth(max(100, self.viewport().width()))
        wanted = int(self.document().size().height()) + 12  # + frame and padding
        self.setFixedHeight(max(28, min(self._max, wanted)))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit()
