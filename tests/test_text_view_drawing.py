"""The text area never shows black: the page's own dark colour behind it, and Chromium's
covered-window check turned off (the text window never takes focus)."""

import pytest
from PySide6.QtWidgets import QApplication

from jisho_lens import app as appmod
from jisho_lens.ui.render import PAGE_BACKGROUND, page_for_plain


@pytest.mark.parametrize("before,after", [
    (None, "--disable-features=CalculateNativeWinOcclusion"),
    ("", "--disable-features=CalculateNativeWinOcclusion"),
    ("--force-dark-mode", "--force-dark-mode --disable-features=CalculateNativeWinOcclusion"),
])
def test_chromium_flag_added_once_keeping_others(monkeypatch, before, after):
    if before is None:
        monkeypatch.delenv("QTWEBENGINE_CHROMIUM_FLAGS", raising=False)
    else:
        monkeypatch.setenv("QTWEBENGINE_CHROMIUM_FLAGS", before)
    appmod._keep_text_view_drawing()
    appmod._keep_text_view_drawing()  # twice: added once
    import os

    assert os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] == after


def test_view_background_is_the_page_colour():
    QApplication.instance() or QApplication([])
    from jisho_lens.ui.main_window import MainWindow

    w = MainWindow()
    assert w.view.page().backgroundColor().name() == PAGE_BACKGROUND
    assert f"background: {PAGE_BACKGROUND}" in page_for_plain(["テスト"], 20)
    w.close()
    w.deleteLater()
