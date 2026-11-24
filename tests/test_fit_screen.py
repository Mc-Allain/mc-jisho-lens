"""Every window opens inside the screen: never taller than the area above the taskbar, moved
back when it opens partly off-screen; Settings scrolls; the edit dialogs leave room to drag
the text box taller."""

import sys
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QVBoxLayout, QWidget

sys.path.insert(0, str(Path(__file__).parent))
from app_harness import AppHarness  # noqa: E402

from jisho_lens.ui import fit_screen  # noqa: E402
from jisho_lens.ui.fit_screen import fit_on_screen, should_fit  # noqa: E402


@pytest.fixture
def h(tmp_path):
    with AppHarness(tmp_path) as harness:
        yield harness


def settle(seconds=0.15):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.01)


def inside(w, area=None) -> bool:
    area = area or w.screen().availableGeometry()
    return area.contains(w.frameGeometry())


def small_screen(monkeypatch, width=1280, height=600):
    """Pretend the screen's free area is small (a laptop, or a large taskbar)."""
    area = QRect(0, 0, width, height)
    monkeypatch.setattr(fit_screen, "_screen_area", lambda widget: QRect(area))
    return area


# ---------- the rule
def test_which_windows_are_fitted():
    QApplication.instance() or QApplication([])
    framed = QDialog()
    popup = QWidget(None, Qt.WindowType.Popup)
    overlay = QWidget(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool)
    inner = QLabel("x", framed)
    assert should_fit(framed) and should_fit(QWidget())
    assert not should_fit(popup) and not should_fit(overlay) and not should_fit(inner)


def test_too_tall_window_is_shrunk(h, monkeypatch):
    area = small_screen(monkeypatch)
    d = QDialog()
    d.resize(700, 1400)
    d.show()
    settle()
    assert d.frameGeometry().height() <= area.height() and inside(d, area)
    d.close()


def test_window_opening_low_is_moved_up(h, monkeypatch):
    area = small_screen(monkeypatch)
    d = QDialog()
    d.resize(500, 300)
    d.move(900, 500)  # bottom would be at ~830 on a 600 px screen
    d.show()
    settle()
    assert inside(d, area) and d.frameGeometry().height() > 290  # moved, not shrunk
    d.close()


def test_window_off_the_left_and_top_is_moved_in(h, monkeypatch):
    area = small_screen(monkeypatch)
    d = QDialog()
    d.resize(400, 200)
    d.move(-300, -150)
    d.show()
    settle()
    assert inside(d, area)
    d.close()


def test_window_that_cannot_shrink_shows_its_top(h, monkeypatch):
    area = small_screen(monkeypatch, height=300)
    d = QDialog()
    box = QVBoxLayout(d)
    tall = QWidget()
    tall.setMinimumHeight(500)  # can't be made smaller
    box.addWidget(tall)
    d.move(100, 200)
    d.show()
    settle()
    assert d.frameGeometry().top() >= area.top()  # the title bar stays reachable
    d.close()


def test_window_that_fits_is_left_alone(h):
    d = QDialog()
    d.resize(400, 300)
    d.move(200, 200)
    d.show()
    settle()
    before = d.frameGeometry()
    fit_on_screen(d)
    assert d.frameGeometry() == before
    d.close()


# ---------- the app's windows
def open_all(h):
    """Every window and dialog the app opens."""
    h.capture("c1", "ルルカ", ["村長の家に寄るそ。"])
    h.edit(["村長の家に寄るぞ。"])
    h.lens.open_settings()
    h.lens.open_history()
    h.lens.open_data_manager()
    h.lens.open_translation_manager()
    h.lens.open_about()
    settle(0.3)
    return [h.w, h.lens._settings_window, h.lens._history_window, h.lens._data_manager,
            h.lens._tl_manager, h.lens._about]


def test_every_app_window_fits_this_screen(h):
    for w in open_all(h):
        assert inside(w), (w.windowTitle(), w.frameGeometry(),
                           w.screen().availableGeometry())


def test_every_app_window_fits_a_small_screen(h, monkeypatch):
    area = small_screen(monkeypatch, 1280, 620)
    windows = open_all(h)
    for w in windows:
        fit_on_screen(w)  # as on Show
        assert inside(w, area), (w.windowTitle(), w.frameGeometry())


def test_settings_scrolls_and_keeps_ok_visible(h, monkeypatch):
    area = small_screen(monkeypatch, 1280, 500)
    h.lens.open_settings()
    settle()
    sw = h.lens._settings_window
    fit_on_screen(sw)
    assert inside(sw, area) and sw.scroll.verticalScrollBar().maximum() > 0
    from PySide6.QtWidgets import QDialogButtonBox

    ok = sw.findChild(QDialogButtonBox)
    assert sw.rect().contains(QRect(ok.mapTo(sw, ok.rect().topLeft()), ok.size()))


@pytest.mark.parametrize("which", ["answers", "translations"])
def test_edit_dialogs_leave_room_to_drag(h, which):
    from PIL import Image

    from jisho_lens.ui.data_manager import EditAnswersDialog
    from jisho_lens.ui.translation_manager import EditTranslationsDialog

    if which == "answers":
        sid = h.lens.ocr_data.add_capture(Image.new("RGB", (60, 20)), "寄るそ", engine="e",
                                          preset="none", seconds=1, speaker=None)
        d = EditAnswersDialog(h.lens.ocr_data, [h.lens.ocr_data.get(sid)])
    else:
        rec = h.lens.tl_records.save_correction("寄るぞ", "Stop by")
        d = EditTranslationsDialog(h.lens.tl_records, [rec], lambda ja: None)
    d.show()
    settle()
    assert inside(d)
    start = d.splitter.sizes()[0]
    d.splitter.moveSplitter(sum(d.splitter.sizes()) - 40, 1)  # drag down
    settle(0.05)
    assert d.splitter.sizes()[0] > start + 50  # it really grew (down to the
    # differences area's own minimum)
    d.reject()
