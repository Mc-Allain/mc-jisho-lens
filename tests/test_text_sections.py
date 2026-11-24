"""The text window's two sections: the Japanese (framed, scrollable, its buttons below)
over the translation (framed, scrollable, its buttons below), a remembered divider between
them, each shown only when it has something to show."""

import sys
import time
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).parent))
from app_harness import AppHarness  # noqa: E402
from test_translation_core import KEY_FREE, FakeDeepL  # noqa: E402
from test_translation_records import DEEPL, MINE, OCR, SPK, edit_tl, settle  # noqa: E402


class Harness:
    def __init__(self, tmp_path, auto=True, show_japanese=True, deepl=None):
        self.h = AppHarness(tmp_path, key=KEY_FREE, auto_translate=auto,
                            deepl=deepl or FakeDeepL(english=DEEPL))
        self.show_japanese = show_japanese

    def __enter__(self):
        h = self.h.__enter__()
        h.lens.settings.translation.show_japanese = self.show_japanese
        return h

    def __exit__(self, *exc):
        self.h.__exit__(*exc)


@pytest.fixture
def h(tmp_path):
    with Harness(tmp_path) as harness:
        yield harness


def shown(h):
    w = h.w
    return (not w.ja_section.isHidden(), not w.tl_section.isHidden(),
            not w.tl_frame.isHidden())


# ---------- which section shows
def test_both_sections_after_a_translated_capture(h):
    h.capture("c1", SPK, OCR)
    settle(h)
    assert shown(h) == (True, True, True)
    assert h.w.ja_bar.isAncestorOf(h.w.edit_btn) and h.w.tl_bar.isAncestorOf(h.w.edit_tl_btn)
    assert h.w.ja_section.isAncestorOf(h.w.ja_bar)  # buttons under their own text
    assert h.w.tl_section.isAncestorOf(h.w.tl_bar)


def test_japanese_hidden_by_auto_translate(tmp_path):
    with Harness(tmp_path, show_japanese=False) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        assert shown(h) == (False, True, True)  # the Japanese section and its buttons


def test_no_translation_shrinks_to_its_buttons(tmp_path):
    with Harness(tmp_path, auto=False) as h:
        h.capture("c1", SPK, OCR)
        assert shown(h) == (True, True, False)  # only the Translate button
        assert not h.w.translate_btn.isHidden()
        assert h.w.tl_section.maximumHeight() < 200
        h.w.translate_btn.click()
        settle(h)
        assert shown(h) == (True, True, True)
        assert h.w.tl_section.maximumHeight() > 10000  # the divider can size it again


def test_error_note_shows_in_the_translation_section(tmp_path):
    with Harness(tmp_path, deepl=FakeDeepL(status=456)) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        assert shown(h) == (True, True, False)
        assert not h.w.tl_note.isHidden() and "quota" in h.w.tl_note.text().lower()


def test_no_text_yet_only_the_message(h):
    assert shown(h)[:2] == (True, False)


# ---------- editing in place
def test_edit_translation_opens_in_the_translation_area(h):
    h.capture("c1", SPK, OCR)
    settle(h)
    h.w.edit_tl_btn.click()
    assert h.w.tl_stack.currentWidget() is h.w.edit_page
    assert shown(h)[:2] == (False, True)  # the Japanese section is hidden
    h.w.tl_cancel_btn.click()
    assert h.w.stack.isAncestorOf(h.w.edit_page)  # back home
    assert h.w.tl_stack.currentWidget() is h.w.tl_view and shown(h) == (True, True, True)


def test_edit_japanese_opens_in_the_japanese_area(h):
    h.capture("c1", SPK, OCR)
    settle(h)
    h.w.edit_btn.click()
    assert h.w.stack.currentWidget() is h.w.edit_page
    assert shown(h)[:2] == (True, False)  # the translation section is hidden
    h.w.cancel_edit_btn.click()
    assert shown(h) == (True, True, True)


def test_edit_translation_then_japanese_edit_still_works(h):
    h.capture("c1", SPK, OCR)
    settle(h)
    edit_tl(h, MINE)  # saved in the translation area
    assert h.w.english == MINE and h.w.tl_stack.currentWidget() is h.w.tl_view
    h.w.edit_btn.click()  # the editor is back in the Japanese area
    assert h.w.stack.currentWidget() is h.w.edit_page and h.w.editor.toPlainText() == OCR[0]
    h.w.cancel_edit_btn.click()


# ---------- the divider
def test_divider_is_remembered(h):
    h.capture("c1", SPK, OCR)
    settle(h)
    h.w.resize(700, 600)
    h.pump(20)
    total = sum(h.w.split.sizes())
    h.w.split.moveSplitter(int(total * 0.3), 1)
    time.sleep(0.5)
    h.pump(20)
    saved = h.lens.settings.window.text_split
    assert saved == h.w.split.sizes() and saved[0] < saved[1]
    from jisho_lens.ui.main_window import MainWindow

    other = MainWindow()  # as the app does: restored before any text is shown
    other.resize(700, 600)
    other.show()
    other.restore_split(saved)
    other.show_text(OCR, [], SPK, "")
    other.set_translation(DEEPL)  # both sections on screen: the divider as left
    for _ in range(5):
        QApplication.processEvents()
    assert abs(other.split.sizes()[0] - saved[0]) < 40
    other.close()


@pytest.mark.parametrize("sizes", [[], [0, 10], [5], ["a", "b"], [10**6, 1]])
def test_odd_divider_sizes_are_ignored(h, sizes):
    before = h.w.split.sizes()
    h.w.restore_split(sizes)
    assert h.w.split.sizes() == before
