"""Always-on-top window showing the captured Japanese text (SPEC §3.1 Main window).

Phase 2: words are clickable (popup with reading, romaji, word type, dictionary form),
furigana sits over kanji, and a romaji line can be shown under each line.
"""

from __future__ import annotations

from html import escape as html_escape

from PySide6.QtCore import QEvent, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QBoxLayout,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
    QWidgetItem,
)

from jisho_lens.core.analysis import Token
from jisho_lens.core.ocr import ENGINE_NAMES
from jisho_lens.core.ocr.preprocess import PRESETS
from jisho_lens.dictionary.enrich import PageDictionary
from jisho_lens.ui.render import (
    PAGE_BACKGROUND,
    page_for_message,
    page_for_plain,
    page_for_tokens,
)
from jisho_lens.ui.winapi import exclude_from_capture

# Button colors by what the button does (tinted fill + colored border and text, readable on
# the dark window). Checked toggles (Furigana, Romaji, ★ Favorite, Edit while editing) fill.
BUTTON_COLORS = {
    "capture": "#4a8fe7",  # Re-capture, Retry: read the text again
    "edit": "#e0a030",  # Edit / Save Edit
    "copy": "#3fb6a8",
    "confirm": "#5cbf6a",  # ✓ Correct
    "favorite": "#e8c547",
    "history": "#a27be0",
    "undo": "#e07b4a",  # Undo applied corrections
    "display": "#6fb3e0",  # Furigana, Romaji
    "settings": "#8a8f99",
    "cancel": "#c96b6b",  # Cancel while editing
    "translate": "#e07bb0",  # Translate / Add DeepL key
}

# what the Translate button offers: hidden when the translation is shown automatically
TRANSLATE_TEXTS = {"translate": "Translate", "add_key": "Add DeepL key",
                   "again": "Translate again"}


def _rgba(color: str, alpha: float) -> str:
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return f"rgba({r}, {g}, {b}, {alpha})"


ENGINE_HELP = {
    "windows": "Windows OCR: built in, very fast, least accurate",
    "rapid-v6": "RapidOCR v6: most accurate on game text (default)",
    "rapid-v5-server": "RapidOCR v5 server: large model, very slow, sometimes reads ゛ better",
    "rapid-v4-japan": "RapidOCR v4 Japanese: fast, less accurate",
}
PRESET_HELP = {
    "none": "As captured (usually best)",
    "upscale": "Enlarged: helps very small text",
    "contrast": "Stronger contrast: helps faint text",
    "white-text": "For white text on a busy background",
    "auto": "Picks a filter from the image",
}

_BUTTON_PADDING = 10  # px left and right, as in button_style()


def _fit_bold(button: QPushButton, texts) -> None:
    """Minimum width that fits each of `texts` in bold (the "on" look), so the text isn't
    cut off when the button fills; the button doesn't change size between states."""
    font = QFont(button.font())
    font.setBold(True)
    metrics = QFontMetrics(font)
    widest = max(metrics.horizontalAdvance(t) for t in texts)
    button.setMinimumWidth(widest + 2 * _BUTTON_PADDING + 2 + 6)  # + border, breathing room


def button_style() -> str:
    css = []
    for role, c in BUTTON_COLORS.items():
        sel = f'QPushButton[role="{role}"]'
        css.append(
            f"{sel} {{ background: {_rgba(c, 0.16)}; border: 1px solid {_rgba(c, 0.75)};"
            f" color: {c}; border-radius: 4px; padding: 3px 10px; }}"
            f"{sel}:hover {{ background: {_rgba(c, 0.30)}; border-color: {c}; }}"
            f"{sel}:pressed {{ background: {_rgba(c, 0.45)}; }}"
            f"{sel}:checked, {sel}[active=\"true\"] {{ background: {_rgba(c, 0.85)};"
            f" border-color: {c}; color: #15171b; font-weight: bold; }}"
            f"{sel}:disabled {{ background: transparent; border-color: #3a3d44;"
            f" color: #5d616b; }}")
    return "".join(css)


def _divider() -> QFrame:
    """A thin vertical line between groups of controls."""
    line = QFrame()
    line.setFrameShape(QFrame.Shape.VLine)
    line.setFixedWidth(9)
    line.setStyleSheet("QFrame { color: #4a4e57; background: transparent; margin: 4px 4px; }"
                       "QFrame[frameShape='5'] { border: none; border-left: 1px solid "
                       "#4a4e57; }")
    return line


def _caption(text: str) -> QLabel:
    """The small grey name in front of a group of buttons ("Japanese", "Translation")."""
    label = QLabel(text)
    label.setProperty("caption", True)
    label.setStyleSheet("color: #8a8f99; font-size: 11px; font-weight: bold; "
                        "text-transform: uppercase; padding-right: 2px;")
    return label


class GroupFlow(QLayout):
    """Groups of controls in rows. A group that doesn't fit after another starts a new row;
    a group wider than the whole row wraps its own controls onto more lines, indented under
    its caption. A divider shows only between groups on the same line; a group whose
    controls are all hidden takes no room."""

    SPACING = 6

    def __init__(self, groups: list[tuple], align_right: bool = False,
                 trailing: QWidget | None = None) -> None:
        """`trailing`: a widget kept at the right edge of the last line (a value such as
        "OCR DATA own data"); it moves to a line of its own when the buttons need the room."""
        super().__init__()
        self.setContentsMargins(0, 0, 0, 0)
        self.changed = None  # called when a group's size changes (a button shown/hidden)
        self._groups: list[dict] = []
        self._trailing = None
        if trailing is not None:
            self.addChildWidget(trailing)
            self._trailing = QWidgetItem(trailing)
        for i, group in enumerate(groups):
            items = []  # QWidgetItem, or an int: a gap in pixels
            caption = None
            for w in group:
                if w == "gap":
                    items.append(self.SPACING)
                    continue
                if isinstance(w, str) and w.startswith("caption:"):
                    w = caption = _caption(w.removeprefix("caption:"))
                self.addChildWidget(w)
                items.append(QWidgetItem(w))
            divider = None
            if i:
                self.addChildWidget(line := _divider())
                divider = QWidgetItem(line)
            self._groups.append({"divider": divider, "items": items, "caption": caption})

    # ---- QLayout
    def addItem(self, item) -> None:  # noqa: N802
        raise NotImplementedError("GroupFlow takes its groups in the constructor")

    def _flat(self) -> list:
        out = []
        for g in self._groups:
            if g["divider"] is not None:
                out.append(g["divider"])
            out.extend(i for i in g["items"] if not isinstance(i, int))
        if self._trailing is not None:
            out.append(self._trailing)
        return out

    def count(self) -> int:
        return len(self._flat())

    def itemAt(self, index: int):  # noqa: N802
        flat = self._flat()
        return flat[index] if 0 <= index < len(flat) else None

    def takeAt(self, index: int):  # noqa: N802
        return None

    def expandingDirections(self):  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._place(QRect(0, 0, width, 0), apply=False)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.one_row_width(), self._place(QRect(0, 0, 10**6, 0), apply=False))

    def minimumSize(self) -> QSize:  # noqa: N802
        widest = 0
        for g in self._shown():
            parts = self._visible(g)
            cap = self._caption_width(g)
            widest = max([widest] + [cap + self._width(i) for i in parts
                                     if not self._is_caption(g, i)])
        return QSize(widest, self._place(QRect(0, 0, max(widest, 1), 0), apply=False))

    def invalidate(self) -> None:
        super().invalidate()
        if getattr(self, "changed", None) is not None:
            self.changed()

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._place(rect, apply=True)

    # ---- measuring
    @staticmethod
    def _width(item) -> int:
        return item if isinstance(item, int) else item.sizeHint().width()

    @staticmethod
    def _is_caption(g: dict, item) -> bool:
        return not isinstance(item, int) and item.widget() is g["caption"]

    def _visible(self, g: dict) -> list:
        return [i for i in g["items"] if isinstance(i, int) or not i.widget().isHidden()]

    def _caption_width(self, g: dict) -> int:
        cap = g["caption"]
        return cap.sizeHint().width() + self.SPACING if cap is not None else 0

    def _shown(self) -> list[dict]:
        """Groups with a visible control (a caption alone doesn't count)."""
        return [g for g in self._groups
                if any(not isinstance(i, int) and not i.widget().isHidden()
                       and i.widget() is not g["caption"] for i in g["items"])]

    def _group_width(self, g: dict) -> int:
        parts = self._visible(g)
        return sum(self._width(i) for i in parts) + self.SPACING * max(0, len(parts) - 1)

    def one_row_width(self) -> int:
        """The width everything needs on one line."""
        shown = self._shown()
        width = sum(self._group_width(g) for g in shown)
        for g in shown[1:]:
            d = g["divider"]
            width += (d.sizeHint().width() if d is not None else 0) + 2 * self.SPACING
        if self._trailing_shown():
            width += 3 * self.SPACING + self._trailing.sizeHint().width()
        return width

    def _trailing_shown(self) -> bool:
        return self._trailing is not None and not self._trailing.widget().isHidden()

    def _line_height(self) -> int:
        heights = [i.sizeHint().height() for g in self._shown() for i in self._visible(g)
                   if not isinstance(i, int)]
        if self._trailing_shown():
            heights.append(self._trailing.sizeHint().height())
        return max(heights, default=0)

    # ---- placing
    def _place(self, rect: QRect, apply: bool) -> int:
        """Lay the groups out in `rect` (or only measure); returns the height used."""
        shown = self._shown()
        if not shown and not self._trailing_shown():
            if apply:
                self._hide_unused(set())
            return 0
        line_h = self._line_height()
        left, right = rect.x(), rect.x() + max(rect.width(), 1)
        x, y, line_has_items = left, rect.y(), False
        used_dividers: set[int] = set()

        def new_line():
            nonlocal x, y, line_has_items
            x, y, line_has_items = left, y + line_h + self.SPACING, False

        def put(item, width):
            if apply and not isinstance(item, int):
                h = min(line_h, item.sizeHint().height())
                item.setGeometry(QRect(x, y + (line_h - h) // 2, width, h))

        for g in shown:
            d = g["divider"]
            lead = (d.sizeHint().width() + 2 * self.SPACING) if d is not None else 0
            width = self._group_width(g)
            if line_has_items and x + lead + width > right:
                new_line()  # the whole group goes to the next line
            if line_has_items and d is not None:
                if apply:
                    d.setGeometry(QRect(x + self.SPACING, y, d.sizeHint().width(), line_h))
                used_dividers.add(id(d))
                x += lead
            elif line_has_items:
                x += self.SPACING
            indent = x + self._caption_width(g)  # wrapped lines of this group start here
            first = True
            for item in self._visible(g):
                w = self._width(item)
                if not first and x + w > right and x > indent:
                    x, y = indent, y + line_h + self.SPACING  # wrap inside the group
                put(item, w)
                x += w + (0 if isinstance(item, int) else self.SPACING)
                first = False
            x -= self.SPACING  # no space after the group's last control
            line_has_items = True
        if self._trailing_shown():
            item = self._trailing
            width = min(item.sizeHint().width(), right - left)
            if line_has_items and x + 3 * self.SPACING + width > right:
                x, y = left, y + line_h + self.SPACING  # its own line, still at the right
            if apply:
                h = min(line_h, item.sizeHint().height())
                item.setGeometry(QRect(right - width, y + (line_h - h) // 2, width, h))
        if apply:
            self._hide_unused(used_dividers)
        return y + line_h - rect.y()

    def _hide_unused(self, used_dividers: set[int]) -> None:
        """Dividers not between two groups on a line, and the controls of empty groups."""
        shown = {id(g) for g in self._shown()}
        for g in self._groups:
            d = g["divider"]
            if d is not None and id(d) not in used_dividers:
                d.setGeometry(QRect())
            if id(g) not in shown and g["caption"] is not None:
                g["caption"].setGeometry(QRect())  # a caption alone isn't shown


class ElideLabel(QLabel):
    """A one-line label that shortens its text with … when the window is narrow (the full
    text is in the hover text)."""

    def __init__(self, text: str = "") -> None:
        super().__init__()
        self._full = text
        self.setMinimumWidth(40)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._elide()

    def set_full_text(self, text: str) -> None:
        self._full = text
        self._elide()

    def full_text(self) -> str:
        return self._full

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        self.setText(self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight,
                                                   max(0, self.width())))


class ValueChip(QWidget):
    """'OCR DATA [own data]': a small grey caption, then the value in a tinted box in the
    colour of what it is about; dimmed when the value is "none". Long values are shortened
    with … (the full text and details are in the hover text)."""

    VALUE_MIN = 90  # the value keeps at least this much (its first words)

    def __init__(self, caption: str, color: str, short: str = "") -> None:
        super().__init__()
        self._color = color
        self._captions = (caption.upper(), (short or caption).upper())
        self.caption = QLabel(self._captions[0])
        self.caption.setStyleSheet("color: #8a8f99; font-size: 10px; font-weight: bold;")
        self.caption.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self.value = _ChipValue()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addWidget(self.caption)
        row.addWidget(self.value, 1)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        self.set_value("none")

    def set_value(self, text: str, details: str = "") -> None:
        empty = text.strip().lower() in ("", "none")
        color = "#6f7580" if empty else self._color
        self.value.setStyleSheet(
            f"color: {color}; font-size: 12px; font-weight: bold; padding: 1px 6px; "
            f"border: 1px solid {_rgba(color, 0.55)}; border-radius: 4px; "
            f"background: {_rgba(color, 0.0 if empty else 0.14)};")
        self.value.set_full_text(text or "none")
        self.setToolTip(details)

    def full_text(self) -> str:
        return self.value.full_text()

    def set_short(self, short: bool) -> None:
        """A narrow window: the short caption ("OCR", "TL"); it never gets cut."""
        self.caption.setText(self._captions[1 if short else 0])

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        value = min(self.value.sizeHint().width(), self.VALUE_MIN)
        return QSize(self.caption.sizeHint().width() + 4 + value,
                     super().minimumSizeHint().height())


class _StatusLabel(QLabel):
    """The status message: shortened with … when there is no room (it gives way to the
    data labels), the whole message on hover; text() is always the whole message."""

    def __init__(self) -> None:
        super().__init__()
        self._full = ""
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)

    def setText(self, text: str) -> None:  # noqa: N802
        self._full = text or ""
        self.setToolTip(self._full)
        self._elide()

    def text(self) -> str:
        return self._full

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.fontMetrics().horizontalAdvance(self._full) + 4,
                     super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(30, super().minimumSizeHint().height())

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        super().setText(self.fontMetrics().elidedText(
            self._full, Qt.TextElideMode.ElideRight, max(0, self.width())))


class _ChipValue(ElideLabel):
    """As wide as its text when there is room (not stretched), shortened with … when not."""

    def __init__(self) -> None:
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)

    def sizeHint(self) -> QSize:  # noqa: N802
        hint = super().sizeHint()
        width = self.fontMetrics().horizontalAdvance(self.full_text()) + 16
        return QSize(width, hint.height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(40, super().minimumSizeHint().height())

    def _elide(self) -> None:
        room = max(0, self.width() - 14)  # inside the padding and border
        self.setText(self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight,
                                                   room))


class MainWindow(QWidget):
    recapture_requested = Signal()
    retry_requested = Signal(str, str)  # engine, preset
    settings_requested = Signal()
    confirm_requested = Signal()  # ✓ Correct: OCR read this capture right
    history_requested = Signal()
    favorite_toggled = Signal(bool)  # star the whole phrase (History capture)
    undo_corrections_requested = Signal()  # show what OCR read before my corrections
    redo_corrections_requested = Signal()  # show the fix again
    text_edited = Signal(list, object)  # new lines, speaker's name (None = no speaker)
    geometry_changed = Signal(list)
    display_changed = Signal(bool, bool)  # furigana, romaji
    translate_requested = Signal()  # Translate / Add DeepL key / Translate again
    split_changed = Signal(list)  # the Japanese / translation divider was dragged
    term_requested = Signal()  # Add to glossary… (a term of the text on screen)
    retranslate_requested = Signal()  # Retranslate: ask DeepL again for this text
    translation_edited = Signal(str, object)  # English, the speaker's English name (None)
    translation_confirm_requested = Signal()  # ✓ Good translation / Save Undo
    translation_undo_requested = Signal()  # show DeepL's translation instead of your fix
    translation_redo_requested = Signal()  # show your fix again

    def __init__(self, font_size: int = 22, furigana: bool = True, romaji: bool = False) -> None:
        super().__init__(
            None,
            Qt.WindowType.Window
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,  # no taskbar button
        )
        self.setWindowTitle("Jisho Lens")
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMinimumSize(380, 170)
        self._font_size = font_size
        self._tokens: list[list[Token]] = []
        self._lines: list[str] = []
        self._speaker: str | None = None
        self._message: tuple[str, bool] | None = None
        self._dictionary: PageDictionary | None = None
        # the translation shown below the text (or instead of it), and a note
        # ("Translating…", why there is none)
        self._english: str | None = None
        self._english_note = ""
        self._hide_japanese = False
        self._en_speaker: str | None = None  # the speaker's English name
        self._english_mark = ""  # "Corrected translation" above the translation
        self._edit_target = "ja"  # what the edit page edits: "ja" (text) or "en" (translation)
        self._tl_undone = False  # Undo Fix on the translation: Save Edit saves what's shown

        self.speaker_label = QLabel()
        self.speaker_label.setStyleSheet("color: #a9cfff; font-weight: bold; font-size: 15px;")
        self.furigana_btn = QPushButton("Furigana")
        self.romaji_btn = QPushButton("Romaji")
        for b, on in ((self.furigana_btn, furigana), (self.romaji_btn, romaji)):
            b.setCheckable(True)
            b.setChecked(on)
            b.toggled.connect(self._display_toggled)
        self.status_label = _StatusLabel()
        self.status_label.setStyleSheet("color: #8a8f99; font-size: 12px;")
        # what your OCR data is made of, always shown ("RavenOCR v2 + own data")
        # what the data is made of, as two labelled values: OCR data in the blue of
        # re-reading the Japanese, Translations in the pink of the translation buttons
        self.ocr_chip = ValueChip("OCR data", BUTTON_COLORS["capture"], "OCR")
        self.tl_chip = ValueChip("Translations", BUTTON_COLORS["translate"], "TL")
        top = QHBoxLayout()
        top.addWidget(self.speaker_label)
        top.addSpacing(8)
        top.addStretch(1)
        top.addWidget(self.status_label)
        self.undo_btn = QPushButton("Undo Fix")
        self.undo_btn.setToolTip("Show the text as OCR read it, without your earlier fixes "
                                 "(nothing is saved; Redo Fix brings them back)")
        self.undo_btn.setVisible(False)
        self.undo_btn.clicked.connect(self.undo_corrections_requested)
        self.redo_btn = QPushButton("Redo Fix")
        self.redo_btn.setToolTip("Show your fix again")
        self.redo_btn.setVisible(False)
        self.redo_btn.clicked.connect(self.redo_corrections_requested)
        top.addWidget(_divider())  # display options
        top.addWidget(self.furigana_btn)
        top.addWidget(self.romaji_btn)

        self.view = QWebEngineView()
        # the page's own dark colour (as in render.py): a part of the view the page hasn't
        # drawn yet (e.g. just after the view grew) shows this, not black
        self.view.page().setBackgroundColor(QColor(PAGE_BACKGROUND))
        self.view.setStyleSheet(f"background: {PAGE_BACKGROUND};")
        self.editor = QPlainTextEdit()
        self.editor.setStyleSheet(
            f"background:#1d1f24; color:#f1f1f1; font-size:{font_size}px;"
            "font-family:'Yu Gothic UI','Meiryo'; border:1px solid #3d7dd8;"
        )
        # edit mode: the speaker's name above the text
        self.speaker_edit = QLineEdit()
        self.speaker_edit.setPlaceholderText("No speaker")
        self.speaker_edit.setStyleSheet("background:#1d1f24; color:#a9cfff; font-weight:bold;"
                                        "border:1px solid #3d7dd8; padding:2px 6px;")
        self.edit_page = QWidget()
        edit_layout = QVBoxLayout(self.edit_page)
        edit_layout.setContentsMargins(0, 0, 0, 0)
        speaker_row = QHBoxLayout()
        self.speaker_caption = QLabel("Speaker")
        speaker_row.addWidget(self.speaker_caption)
        speaker_row.addWidget(self.speaker_edit, 1)
        edit_layout.addLayout(speaker_row)
        edit_layout.addWidget(self.editor, 1)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.view)
        self.stack.addWidget(self.edit_page)
        self._editing: str | None = None  # "ja" / "en" while an edit is open
        # the translation: its own scrollable area
        self.tl_view = QTextBrowser()
        self.tl_view.setOpenLinks(False)
        self.tl_view.setFrameShape(QFrame.Shape.NoFrame)
        # the space around the text is the document's margin, not the box's padding (that
        # would push the scrollbar in from the right edge)
        # its scrollbar on the same colour as the text (the track is transparent, and a
        # scroll area paints the window colour behind it otherwise)
        self.tl_view.setStyleSheet(f"QTextBrowser {{ background: {PAGE_BACKGROUND}; "
                                   "color: #e9e4d8; } "
                                   f"QScrollBar {{ background: {PAGE_BACKGROUND}; }}")
        self.tl_view.document().setDocumentMargin(10)
        self.tl_stack = QStackedWidget()  # the translation, or its editor while editing
        self.tl_stack.addWidget(self.tl_view)
        self.tl_note = QLabel()  # "Translating…", or why there is no translation
        self.tl_note.setWordWrap(True)
        self.tl_note.setStyleSheet("color: #8a8f99; font-size: 13px;")

        self.recapture_btn = QPushButton("Re-capture")
        self.edit_btn = QPushButton("Edit")
        self.cancel_edit_btn = QPushButton("Cancel")  # shown while editing
        self.cancel_edit_btn.setToolTip("Stop editing without saving (Esc)")
        self.cancel_edit_btn.setVisible(False)
        self.cancel_edit_btn.clicked.connect(
            lambda _checked=False: self._leave_edit_mode(save=False))
        self.editor.installEventFilter(self)  # Esc in the editor = Cancel
        self.speaker_edit.installEventFilter(self)
        self.copy_btn = QPushButton("Copy")
        self.confirm_btn = QPushButton("✓ Correct")
        self.confirm_btn.setToolTip("OCR read this correctly: keep it as a checked sample "
                                    "(only when OCR data collection is on)")
        self.confirm_btn.setVisible(False)
        self.history_btn = QPushButton("History")
        self.favorite_btn = QPushButton("☆ Favorite")
        self.favorite_btn.setCheckable(True)
        self.favorite_btn.setToolTip("Keep this phrase in History. Favorites can't be deleted "
                                     "until you remove the star.")
        self.favorite_btn.setVisible(False)
        self.favorite_btn.clicked.connect(self._favorite_clicked)
        self.engine_box = QComboBox()
        self.engine_box.addItems(ENGINE_NAMES)
        self.engine_box.setToolTip("OCR engine: the program that reads the text in the image")
        for i, name in enumerate(ENGINE_NAMES):
            self.engine_box.setItemData(i, ENGINE_HELP.get(name, ""), Qt.ItemDataRole.ToolTipRole)
        self.preset_box = QComboBox()
        self.preset_box.addItems(PRESETS)
        self.preset_box.setToolTip("Image filter: how the captured image is prepared before "
                                   "the OCR engine reads it")
        for i, name in enumerate(PRESETS):
            self.preset_box.setItemData(i, PRESET_HELP.get(name, ""), Qt.ItemDataRole.ToolTipRole)
        engine_label = QLabel("OCR engine")
        engine_label.setBuddy(self.engine_box)
        preset_label = QLabel("Image filter")
        preset_label.setBuddy(self.preset_box)
        for label in (engine_label, preset_label):
            label.setStyleSheet("color: #8a8f99; font-size: 12px;")
        self.retry_btn = QPushButton("Retry")
        self.retry_btn.setToolTip("Read the same capture again with this OCR engine and "
                                  "image filter")
        self.settings_btn = QPushButton("Settings")
        # bottom bar: actions on the left, OCR controls on the right; on a narrow window the
        # OCR controls wrap to a second row (see _fit_bottom_bar)
        # a group that doesn't fit goes to the next row (no overlapping buttons on a narrow
        # window); the groups are set up below
        self.actions_bar = QWidget()
        self.translate_btn = QPushButton("Translate")
        self.translate_btn.setToolTip("Translate this text to English (DeepL)")
        self.translate_btn.clicked.connect(lambda _checked=False: self.translate_requested.emit())
        self.edit_tl_btn = QPushButton("Edit translation")
        self.edit_tl_btn.setToolTip("Correct the translation (and the speaker's English name); "
                                    "your correction is shown for this text from now on")
        self.edit_tl_btn.clicked.connect(lambda _checked=False: self._toggle_edit("en"))
        self.tl_undo_btn = QPushButton("Undo Fix")
        self.tl_undo_btn.setToolTip("Show DeepL's translation instead of your corrected one "
                                    "(nothing is saved; Redo Fix brings yours back)")
        self.tl_undo_btn.clicked.connect(
            lambda _checked=False: self.translation_undo_requested.emit())
        self.tl_redo_btn = QPushButton("Redo Fix")
        self.tl_redo_btn.setToolTip("Show your corrected translation again")
        self.tl_redo_btn.clicked.connect(
            lambda _checked=False: self.translation_redo_requested.emit())
        self.tl_confirm_btn = QPushButton("✓ Good translation")
        self.tl_confirm_btn.clicked.connect(
            lambda _checked=False: self.translation_confirm_requested.emit())
        self.tl_retranslate_btn = QPushButton("Retranslate")
        self.tl_retranslate_btn.setToolTip("Ask DeepL again for this text (with your current "
                                           "glossary); your own translation is kept")
        self.tl_retranslate_btn.clicked.connect(
            lambda _checked=False: self.retranslate_requested.emit())
        self.tl_term_btn = QPushButton("Add to glossary…")
        self.tl_term_btn.setToolTip("Add a term of this text to your glossary (キボ → Kibo): "
                                    "DeepL uses your English for it from now on")
        self.tl_term_btn.clicked.connect(lambda _checked=False: self.term_requested.emit())
        self.tl_copy_btn = QPushButton("Copy")
        self.tl_copy_btn.setToolTip("Copy the translation")
        self.tl_copy_btn.clicked.connect(lambda _checked=False: self._copy_translation())
        self.tl_cancel_btn = QPushButton("Cancel")  # shown while editing the translation
        self.tl_cancel_btn.setToolTip("Stop editing the translation without saving (Esc)")
        self.tl_cancel_btn.clicked.connect(
            lambda _checked=False: self._leave_edit_mode(save=False))
        for b in (self.edit_tl_btn, self.tl_undo_btn, self.tl_redo_btn, self.tl_confirm_btn,
                  self.tl_cancel_btn, self.tl_copy_btn, self.tl_term_btn,
                  self.tl_retranslate_btn):
            b.setVisible(False)
        # which translation buttons the app wants; while editing, only what that edit needs
        # is shown (the others are hidden, not just disabled)
        self._tl_want = {self.translate_btn: False, self.edit_tl_btn: False,
                         self.tl_undo_btn: False, self.tl_redo_btn: False,
                         self.tl_confirm_btn: False, self.tl_copy_btn: False,
                         self.tl_term_btn: False, self.tl_retranslate_btn: False}
        # the same for the Japanese group (Edit, Cancel and Copy are shown whenever there's
        # text; Undo / Redo Fix and ✓ when the app says so)
        self._ja_want = {self.undo_btn: False, self.redo_btn: False,
                         self.confirm_btn: False, self.copy_btn: True}
        # groups by what they act on: the Japanese text | its translation; then the
        # general ones | reading the capture again (OCR). Each has a small caption, so the
        # two Undo Fix / Redo Fix / Cancel can't be mixed up.
        self.ja_bar = QWidget()
        # each row ends with what its data is made of, at the right edge
        self.ja_flow = GroupFlow([
            ("caption:Japanese", self.edit_btn, self.cancel_edit_btn, self.undo_btn,
             self.redo_btn, self.confirm_btn, self.copy_btn)], trailing=self.ocr_chip)
        self.ja_bar.setLayout(self.ja_flow)
        self.tl_bar = QWidget()
        self.tl_flow = GroupFlow([
            ("caption:Translation", self.translate_btn, self.tl_retranslate_btn,
             self.edit_tl_btn, self.tl_cancel_btn,
             self.tl_undo_btn, self.tl_redo_btn, self.tl_confirm_btn, self.tl_term_btn,
             self.tl_copy_btn)],
            trailing=self.tl_chip)
        self.tl_bar.setLayout(self.tl_flow)
        # at the bottom of the window: the general ones | reading the capture again
        self.actions_flow = GroupFlow([
            ("caption:General", self.recapture_btn, self.favorite_btn, self.history_btn,
             self.settings_btn)])
        self.actions_bar.setLayout(self.actions_flow)
        self.ocr_bar = QWidget()
        self.ocr_flow = GroupFlow([
            ("caption:Reading", engine_label, self.engine_box, "gap", preset_label,
             self.preset_box, self.retry_btn)])
        self.ocr_bar.setLayout(self.ocr_flow)
        self._fit_timer = QTimer(self)  # one row or two, again after buttons show/hide
        self._fit_timer.setSingleShot(True)
        self._fit_timer.setInterval(0)
        self._fit_timer.timeout.connect(self._fit_bottom_bar)
        for flow in (self.ja_flow, self.tl_flow, self.actions_flow, self.ocr_flow):
            flow.changed = self._fit_timer.start
        self.bottom = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.bottom.addWidget(self.actions_bar, 1)
        self.bottom.addWidget(self.ocr_bar)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 8)
        layout.addLayout(top)
        layout.addWidget(self._build_sections(), 1)
        layout.addLayout(self.bottom)
        roles = {
            "capture": (self.recapture_btn, self.retry_btn), "edit": (self.edit_btn,),
            "cancel": (self.cancel_edit_btn, self.tl_cancel_btn),
            "copy": (self.copy_btn, self.tl_copy_btn), "confirm": (self.confirm_btn,),
            "favorite": (self.favorite_btn,), "history": (self.history_btn,),
            "undo": (self.undo_btn, self.redo_btn),
            "display": (self.furigana_btn, self.romaji_btn),
            "settings": (self.settings_btn,),
            "translate": (self.translate_btn, self.edit_tl_btn, self.tl_confirm_btn,
                          self.tl_term_btn, self.tl_retranslate_btn),
        }
        roles["undo"] += (self.tl_undo_btn, self.tl_redo_btn)
        # every text a button can show (its width must fit the widest one, in bold)
        texts = {self.edit_btn: ("Edit", "Save Edit"),
                 self.favorite_btn: ("☆ Favorite", "★ Favorite"),
                 self.confirm_btn: ("✓ Correct", "✓ Saved", "Save Undo"),
                 self.translate_btn: tuple(TRANSLATE_TEXTS.values()),
                 self.edit_tl_btn: ("Edit translation", "Save Edit"),
                 self.tl_confirm_btn: ("✓ Good translation", "✓ Saved", "Save Undo")}
        for role, buttons in roles.items():
            for b in buttons:
                b.setProperty("role", role)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                _fit_bold(b, texts.get(b, (b.text(),)))
        self.setStyleSheet(
            "QWidget { background: #25272d; color: #e6e6e6; }"
            "QPushButton, QComboBox { padding: 3px 8px; }"
            + button_style()
        )

        self.recapture_btn.clicked.connect(self.recapture_requested)
        self.edit_btn.clicked.connect(self._toggle_edit)
        self.copy_btn.clicked.connect(self._copy)
        self.confirm_btn.clicked.connect(self.confirm_requested)
        self.history_btn.clicked.connect(self.history_requested)
        self.retry_btn.clicked.connect(
            lambda: self.retry_requested.emit(self.engine_box.currentText(),
                                              self.preset_box.currentText())
        )
        self.settings_btn.clicked.connect(self.settings_requested)

        self._geometry_timer = QTimer(self, singleShot=True, interval=500)
        self._geometry_timer.timeout.connect(self._emit_geometry)
        self._excluded = False
        self.show_message("Press the capture hotkey and select Japanese text.")

    # ---------- the two sections ----------
    def _build_sections(self) -> QSplitter:
        """The Japanese (framed, scrollable; its buttons below) over the translation
        (framed, scrollable; its buttons below), with a draggable divider between them."""
        from jisho_lens.ui.split_editor import SCROLL_FRAME

        self.ja_frame = QFrame()
        self.ja_frame.setObjectName("jaframe")
        self.ja_frame.setStyleSheet(f"QFrame#jaframe {{ {SCROLL_FRAME} }}")
        frame_box = QVBoxLayout(self.ja_frame)
        frame_box.setContentsMargins(1, 1, 1, 1)
        frame_box.addWidget(self.stack)
        self.ja_section = QWidget()
        ja = QVBoxLayout(self.ja_section)
        ja.setContentsMargins(0, 0, 0, 0)
        ja.setSpacing(4)
        ja.addWidget(self.ja_frame, 1)
        ja.addWidget(self.ja_bar)
        self.tl_frame = QFrame()
        self.tl_frame.setObjectName("tlframe")
        self.tl_frame.setStyleSheet(f"QFrame#tlframe {{ {SCROLL_FRAME} }}")
        tl_box = QVBoxLayout(self.tl_frame)
        tl_box.setContentsMargins(1, 1, 1, 1)
        tl_box.addWidget(self.tl_stack)
        self.tl_section = QWidget()
        tl = QVBoxLayout(self.tl_section)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(4)
        tl.addWidget(self.tl_frame, 1)
        tl.addWidget(self.tl_note)
        tl.addWidget(self.tl_bar)
        self.split = QSplitter(Qt.Orientation.Vertical)
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(9)
        self.split.setStyleSheet("QSplitter::handle { background: #3a3f4a; margin: 3px 0; } "
                                 "QSplitter::handle:hover { background: #5b8fd8; }")
        self.split.addWidget(self.ja_section)
        self.split.addWidget(self.tl_section)
        self.split.handle(1).setToolTip("Drag to give the Japanese or the translation more room")
        self._split_timer = QTimer(self)  # saved once the dragging pauses
        self._split_timer.setSingleShot(True)
        self._split_timer.setInterval(400)
        self._split_timer.timeout.connect(self._split_dragged)
        self._split_wanted: list[int] | None = None  # applied when both sections show
        self._both_shown = False
        self.split.splitterMoved.connect(lambda _pos, _i: self._split_timer.start())
        return self.split

    def restore_split(self, sizes: list[int]) -> None:
        """The divider where it was left (sizes saved by the app). Applied now if both
        sections show, otherwise as soon as they do (a hidden section has no size)."""
        if (isinstance(sizes, list) and len(sizes) == 2
                and all(isinstance(s, int) and 0 < s < 10000 for s in sizes)):
            self._split_wanted = list(sizes)
            if self._both_shown:
                self.split.setSizes(self._split_wanted)

    def _split_dragged(self) -> None:
        self._split_wanted = self.split.sizes()
        self.split_changed.emit(self._split_wanted)

    def _update_sections(self) -> None:
        """Each section shows only when it has something to show, with its own buttons:
        the Japanese unless auto translate hides it (or the translation is being edited);
        the translation when there is one, a note or a Translate button (not while the
        Japanese is being edited). Without a translation the section shrinks to its note
        and buttons."""
        has_text = bool(self._lines) and self._message is None
        editing = self._editing
        show_ja = editing != "en" and not (self.japanese_hidden and editing is None)
        has_tl = self._english is not None or editing == "en"
        tl_buttons = any(self._tl_want.values()) if hasattr(self, "_tl_want") else False
        show_tl = editing != "ja" and has_text and (has_tl or bool(self._english_note)
                                                    or tl_buttons)
        self.ja_section.setVisible(show_ja)
        self.tl_section.setVisible(show_tl)
        both = show_ja and show_tl and has_tl
        if both and not self._both_shown and self._split_wanted:
            # both back on screen: the divider where you left it
            QTimer.singleShot(0, lambda: self._split_wanted and self._both_shown
                              and self.split.setSizes(self._split_wanted))
        self._both_shown = both
        self.tl_frame.setVisible(has_tl)
        self.tl_note.setVisible(not has_tl and bool(self._english_note))
        self.tl_note.setText(self._english_note)
        # no translation: only the note and buttons, the divider can't stretch it
        self.tl_section.setMaximumHeight(16777215 if has_tl else
                                         self.tl_section.sizeHint().height())

    # ---------- the translation ----------
    def _render_english(self) -> None:
        """The translation, with its mark ("Corrected translation") above it."""
        body = html_escape(self._english or "").replace("\n", "<br>")
        mark = (f"<div style='color:#e07bb0; font-size:12px'>{html_escape(self._english_mark)}"
                "</div>" if self._english_mark else "")
        size = max(12, int(self._font_size * 0.8))
        # the mark and the text as blocks of their own (the mark sits above the text)
        self.tl_view.setHtml(f"<div style='font-family:\"Segoe UI\"; font-size:{size}px'>"
                             f"{mark}<p style='margin:0'>{body}</p></div>")

    # ---------- content ----------
    def set_engine_preset(self, engine: str, preset: str) -> None:
        self.engine_box.setCurrentText(engine)
        self.preset_box.setCurrentText(preset)

    def set_font_size(self, size: int) -> None:
        self._font_size = size
        self._render()

    def show_busy(self, message: str = "Reading…") -> None:
        self.status_label.setText(message)
        self._set_buttons_enabled(False)

    def end_busy(self, message: str) -> None:
        """Busy state ended without new text (e.g. the capture was cancelled)."""
        self.status_label.setText(message)
        self._set_buttons_enabled(True)

    def show_message(self, message: str, error: bool = False) -> None:
        self._tokens, self._lines, self._speaker = [], [], None
        self._english, self._english_note = None, ""
        self._message = (message, error)
        self.speaker_label.setText("")
        self._render()
        self._set_buttons_enabled(True)

    def show_text(self, lines: list[str], tokens: list[list[Token]], speaker: str | None,
                  status: str | None = None, dictionary: PageDictionary | None = None) -> None:
        self._lines, self._tokens, self._speaker = list(lines), tokens, speaker
        self._dictionary = dictionary
        self._english, self._english_note = None, ""  # a new text: its translation follows
        self._en_speaker = None
        has_words = bool(tokens)
        for b in (self.furigana_btn, self.romaji_btn):
            b.setEnabled(has_words)
            b.setToolTip("" if has_words else "Word splitting is off (Settings)")
        self._message = None
        self.speaker_label.setText(speaker or "")
        if status is not None:
            self.status_label.setText(status)
        self._leave_edit_mode(save=False)
        self._render()
        self._set_buttons_enabled(True)

    def text(self) -> str:
        return "\n".join(self._lines)

    # ---------- translation ----------
    def set_translation(self, english: str | None, note: str = "",
                        hide_japanese: bool = False, en_speaker: str | None = None,
                        mark: str = "") -> None:
        """Show `english` below the text, or instead of it with `hide_japanese` (auto
        translate). Without a translation the text is always shown, with `note` (why).
        `en_speaker`: the speaker's English name (shown with the translation)."""
        self._english, self._english_note = english, note
        self._hide_japanese = bool(english) and hide_japanese
        self._en_speaker = en_speaker
        self._english_mark = mark if english else ""
        self._show_speaker()
        self._render_english()
        self._update_sections()

    def _show_speaker(self) -> None:
        ja, en = self._speaker or "", self._en_speaker or ""
        if en and self._english:
            self.speaker_label.setText(en if self.japanese_hidden else f"{ja} · {en}")
        else:
            self.speaker_label.setText(ja)

    def set_translation_controls(self, shown: bool, corrected: bool = False,
                                 saved: bool = False, undone: bool = False) -> None:
        """The translation's buttons: Edit translation while one is shown; Undo Fix for a
        corrected one, Redo Fix after it; ✓ Good translation / ✓ Saved / Save Undo."""
        self._tl_undone = undone
        self._tl_want[self.edit_tl_btn] = shown
        self._tl_want[self.tl_undo_btn] = shown and corrected and not undone
        self._tl_want[self.tl_redo_btn] = undone
        self._tl_want[self.tl_confirm_btn] = shown
        self._tl_want[self.tl_copy_btn] = shown
        self._tl_want[self.tl_term_btn] = shown and not undone
        self._tl_want[self.tl_retranslate_btn] = shown
        self.tl_confirm_btn.setEnabled(shown and not saved)
        if undone:
            text, tip = ("Save Undo", "Keep DeepL's translation as right (your corrected "
                         "translation of this text is removed)")
        elif saved:
            text, tip = "✓ Saved", "This translation is saved as the right one for this text"
        else:
            text, tip = ("✓ Good translation", "DeepL translated this right: keep it as the "
                         "translation of this text (kept on this computer, not shared)")
        self.tl_confirm_btn.setText(text)
        self.tl_confirm_btn.setToolTip(tip)
        self._apply_edit_visibility()

    def _apply_edit_visibility(self) -> None:
        """The same rule for both groups. Editing one: only its Save Edit and Cancel are
        shown, and the other group is hidden (no ✓, Undo / Redo Fix or Copy while editing).
        Not editing: the buttons the app wants."""
        if not hasattr(self, "_ja_want"):
            return  # still being built
        target = self._editing
        groups = (("ja", self.edit_btn, self.cancel_edit_btn, self._ja_want),
                  ("en", self.edit_tl_btn, self.tl_cancel_btn, self._tl_want))
        for name, edit, cancel, wants in groups:
            for button, want in wants.items():
                if target is None:
                    button.setVisible(want)
                else:  # editing: this group shows only Save Edit / Cancel, the other none
                    button.setVisible(target == name and button is edit)
            cancel.setVisible(target == name)
            if name == "ja":
                edit.setVisible(target in (None, "ja"))
        self._update_sections()

    @property
    def english(self) -> str | None:
        return self._english

    @property
    def japanese_hidden(self) -> bool:
        return self._hide_japanese and bool(self._english)

    def set_translate_button(self, mode: str | None) -> None:
        """None hides it; "translate", "add_key" or "again"."""
        self._tl_want[self.translate_btn] = mode is not None
        self._apply_edit_visibility()
        if mode is not None:
            self.translate_btn.setText(TRANSLATE_TEXTS[mode])
            self.translate_btn.setToolTip({
                "translate": "Translate this text to English (DeepL)",
                "add_key": "Translation needs a DeepL key: add one in Settings",
                "again": "Ask DeepL again",
            }[mode])

    def _render(self) -> None:
        if self._message is not None:
            message, error = self._message
            html = page_for_message(message, self._font_size, error=error)
        elif not self._lines:
            html = page_for_message("No Japanese text found. Try Retry with another engine or "
                                    "preset, or Edit.", self._font_size)
        elif not self._tokens:
            html = page_for_plain(self._lines, self._font_size)
        else:
            html = page_for_tokens(self._tokens, self._font_size,
                                   self.furigana_btn.isChecked(), self.romaji_btn.isChecked(),
                                   self._dictionary)
        self.view.setHtml(html)
        self._render_english()
        self._update_sections()

    def _display_toggled(self) -> None:
        furi, rom = self.furigana_btn.isChecked(), self.romaji_btn.isChecked()
        # update in place (keeps an open popup); no full re-render needed
        self.view.page().runJavaScript(
            f"setOpt('furi', {str(furi).lower()}); setOpt('romaji', {str(rom).lower()});")
        self.display_changed.emit(furi, rom)

    def set_collecting(self, collecting: bool, confirmed: bool = False,
                       undone: bool = False) -> None:
        """The ✓ button, shown only while OCR data collection is on for the capture:
        "✓ Saved" (disabled) when the text and name shown are what's saved; "Save Undo"
        after Undo (the text as OCR read it isn't saved yet); otherwise "✓ Correct"."""
        self._undone = collecting and undone  # Save Edit then saves even without changes
        self._ja_want[self.confirm_btn] = collecting
        self.confirm_btn.setEnabled(collecting and not confirmed)
        if confirmed:
            text, tip = "✓ Saved", "The text and name shown are saved as the right answer"
        elif undone:
            text, tip = ("Save Undo", "Save the text and name as OCR read them as the right "
                         "answer (your earlier fix is replaced)")
        else:
            text, tip = ("✓ Correct", "OCR read this correctly: keep it as a checked sample "
                         "(only when OCR data collection is on)")
        self.confirm_btn.setText(text)
        self.confirm_btn.setToolTip(tip)
        self._apply_edit_visibility()

    def set_favorite(self, available: bool, favorite: bool = False) -> None:
        """Show the star while the text on screen is a History capture."""
        self.favorite_btn.setVisible(available)
        self.favorite_btn.setChecked(favorite)
        self.favorite_btn.setText("★ Favorite" if favorite else "☆ Favorite")

    def _favorite_clicked(self, checked: bool) -> None:
        self.favorite_btn.setText("★ Favorite" if checked else "☆ Favorite")
        self.favorite_toggled.emit(checked)

    def set_data_labels(self, ocr: str, ocr_details: str, translations: str,
                        tl_details: str) -> None:
        """What the OCR data and the translation data are made of ("own data",
        "KaiOCR v4 (partial) + own data", "none"), each with its hover details."""
        self.ocr_chip.set_value(ocr, ocr_details)
        self.tl_chip.set_value(translations, tl_details)

    def set_corrections(self, count: int, redo: bool = False) -> None:
        """Undo Fix while the text has `count` > 0 of your earlier fixes; Redo Fix (instead)
        after Undo Fix, while the fix can be shown again."""
        self._ja_want[self.undo_btn] = count > 0 and not redo
        self._ja_want[self.redo_btn] = redo
        self._apply_edit_visibility()

    def _set_buttons_enabled(self, enabled: bool) -> None:
        for w in (self.recapture_btn, self.edit_btn, self.copy_btn, self.retry_btn,
                  self.confirm_btn, self.translate_btn):
            w.setEnabled(enabled)

    # ---------- edit / copy ----------
    @staticmethod
    def _set_active(button: QPushButton, active: bool) -> None:
        """Filled look for a button that is "on" without being checkable (Edit → Save Edit)."""
        button.setProperty("active", "true" if active else "false")
        button.style().unpolish(button)
        button.style().polish(button)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if (obj in (self.editor, self.speaker_edit) and event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_Escape):
            self._leave_edit_mode(save=False)
            return True
        return super().eventFilter(obj, event)

    def _toggle_edit(self, target: str = "ja") -> None:
        """Edit (the Japanese) or Edit translation (the English): the same edit page."""
        if not isinstance(target, str):  # clicked(bool)
            target = "ja"
        if self._editing is not None:
            self._leave_edit_mode(save=True)
            return
        self._edit_target = target
        button = self.edit_btn if target == "ja" else self.edit_tl_btn
        if target == "ja":
            self.editor.setPlainText(self.text())
            self.speaker_edit.setText(self._speaker or "")
            self.speaker_caption.setText("Speaker")
            self.speaker_edit.setPlaceholderText("No speaker")
        else:
            self.editor.setPlainText(self._english or "")
            self.speaker_edit.setText(self._en_speaker or "")
            self.speaker_caption.setText("Name (English)")
            self.speaker_edit.setPlaceholderText(
                f"{self._speaker} in English" if self._speaker else "No speaker")
            self.speaker_edit.setEnabled(bool(self._speaker))
        # the editor opens where the text is: the Japanese area or the translation area
        home = self.stack if target == "ja" else self.tl_stack
        if self.edit_page.parentWidget() is not home:
            home.addWidget(self.edit_page)
        home.setCurrentWidget(self.edit_page)
        self._editing = target
        button.setText("Save Edit")
        button.setToolTip("Save the edited " + ("text" if target == "ja" else "translation"))
        self._set_active(button, True)
        self._apply_edit_visibility()
        self._fit_bottom_bar()
        self.activateWindow()
        self.editor.setFocus()

    def _leave_edit_mode(self, save: bool) -> None:
        if self._editing is None:
            return
        self._editing = None
        if self.edit_page.parentWidget() is not self.stack:
            self.stack.addWidget(self.edit_page)  # back home (out of the translation area)
        self.stack.setCurrentWidget(self.view)
        self.tl_stack.setCurrentWidget(self.tl_view)
        self.edit_btn.setText("Edit")
        self.edit_btn.setToolTip("")
        self._set_active(self.edit_btn, False)
        self.edit_tl_btn.setText("Edit translation")
        self.edit_tl_btn.setToolTip("Correct the translation (and the speaker's English "
                                    "name); your correction is shown for this text from now on")
        self._set_active(self.edit_tl_btn, False)
        self.speaker_edit.setEnabled(True)
        target, self._edit_target = self._edit_target, "ja"
        self._apply_edit_visibility()
        if save and target == "en":
            english = "\n".join(ln.rstrip() for ln in self.editor.toPlainText().strip()
                                .splitlines())
            name = " ".join(self.speaker_edit.text().split()) or None
            # after Undo Fix the translation shown isn't saved yet: Save Edit keeps it
            if (english != (self._english or "") or name != (self._en_speaker or None)
                    or self._tl_undone):
                self.translation_edited.emit(english, name)
            return
        if save:
            new_lines = [ln.strip() for ln in self.editor.toPlainText().splitlines()
                         if ln.strip()]
            speaker = " ".join(self.speaker_edit.text().split()) or None
            # after Undo Fix the shown text isn't saved yet: Save Edit keeps it (like Save Undo)
            if (new_lines != self._lines or speaker != (self._speaker or None)
                    or getattr(self, "_undone", False)):
                # the app re-analyzes and calls show_text
                self.text_edited.emit(new_lines, speaker)

    def _copy_translation(self) -> None:
        if self._english:
            QGuiApplication.clipboard().setText(self._english)
            self.status_label.setText("Translation copied")

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self.text())
        self.status_label.setText("Copied")

    # ---------- window behaviour ----------
    def present(self) -> None:
        """Show without taking focus from the game."""
        if not self.isVisible():
            self.show()
        self.raise_()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self._excluded:
            self._excluded = exclude_from_capture(int(self.winId()))

    def restore_geometry(self, geometry: list[int]) -> None:
        if len(geometry) == 4:
            rect = QRect(*geometry)
            if any(s.availableGeometry().intersects(rect) for s in QGuiApplication.screens()):
                self.setGeometry(rect)
                return
        screen = QGuiApplication.primaryScreen().availableGeometry()
        self.resize(680, 260)
        self.move(screen.right() - 700, screen.bottom() - 300)

    def moveEvent(self, event) -> None:  # noqa: N802
        super().moveEvent(event)
        self._geometry_timer.start()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        for chip in (self.ocr_chip, self.tl_chip):  # narrow: "OCR" / "TL"
            chip.set_short(self.width() < 620)
        self._fit_bottom_bar()
        self._geometry_timer.start()

    def _fit_bottom_bar(self) -> None:
        """One row when everything fits, otherwise the OCR controls go to a second row."""
        m = self.layout().contentsMargins()
        room = self.width() - m.left() - m.right()
        need = (self.actions_flow.one_row_width() + self.bottom.spacing()
                + self.ocr_flow.one_row_width())
        direction = (QBoxLayout.Direction.LeftToRight if room >= need
                     else QBoxLayout.Direction.TopToBottom)
        if self.bottom.direction() != direction:
            self.bottom.setDirection(direction)
        # each bar reserves the height of its rows (the window layout doesn't ask the flows
        # for height-for-width, so wrapped rows would otherwise overlap)
        width = room if direction == QBoxLayout.Direction.TopToBottom else 10**6
        for bar, flow in ((self.actions_bar, self.actions_flow), (self.ocr_bar, self.ocr_flow),
                          (self.ja_bar, self.ja_flow), (self.tl_bar, self.tl_flow)):
            height = flow.heightForWidth(room if bar in (self.ja_bar, self.tl_bar) else width)
            if bar.minimumHeight() != height:
                bar.setMinimumHeight(height)
        # the window can't get shorter than its buttons need (plus some text area): on a
        # narrow window the groups wrap onto more lines
        bars = [self.actions_bar.minimumHeight(), self.ocr_bar.minimumHeight()]
        bottom = (sum(bars) + self.bottom.spacing()
                  if direction == QBoxLayout.Direction.TopToBottom else max(bars))
        layout = self.layout()
        text_area = max(60, self.split.minimumSizeHint().height())
        need = (m.top() + m.bottom() + self._top_bar_height() + text_area + bottom
                + 2 * layout.spacing())
        if self.minimumHeight() != max(170, need):
            self.setMinimumHeight(max(170, need))
            if self.isVisible():  # it may have grown past the screen's bottom: back on it
                from jisho_lens.ui.fit_screen import fit_on_screen

                QTimer.singleShot(0, lambda: self.isVisible() and fit_on_screen(self))

    def _top_bar_height(self) -> int:
        return max(self.furigana_btn.sizeHint().height(), self.speaker_label.sizeHint().height())

    def _emit_geometry(self) -> None:
        g = self.geometry()
        self.geometry_changed.emit([g.x(), g.y(), g.width(), g.height()])

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        # Closing only hides; the app keeps running in the tray.
        event.ignore()
        self.hide()
