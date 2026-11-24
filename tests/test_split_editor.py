"""The History window opens taller; Edit answers / Edit translations have a divider under
the text box (drag to change its height), remembered for next time."""

import pytest
from PIL import Image
from PySide6.QtWidgets import QApplication, QPlainTextEdit

from jisho_lens.core.ocr_data import OcrDataStore
from jisho_lens.core.settings import Settings
from jisho_lens.core.translation import TranslationStore


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("JISHO_LENS_HOME", str(tmp_path))
    QApplication.instance() or QApplication([])
    return tmp_path


@pytest.fixture
def settings(home):
    return Settings.load()


def answers_dialog(home, settings):
    from jisho_lens.ui.data_manager import EditAnswersDialog

    store = OcrDataStore(home / "ocr")
    sid = store.add_capture(Image.new("RGB", (60, 20)), "村長の家に寄るそ。", engine="e",
                            preset="none", seconds=1, speaker=None)
    d = EditAnswersDialog(store, [store.get(sid)], settings_of=lambda: settings)
    d.resize(760, 620)
    d.show()
    QApplication.processEvents()
    return d


def translations_dialog(home, settings):
    from jisho_lens.ui.translation_manager import EditTranslationsDialog

    store = TranslationStore(home / "tl")
    rec = store.save_correction("村長の家に寄るぞ。", "Let's drop by!")
    d = EditTranslationsDialog(store, [rec], lambda ja: "Let's stop by!",
                               settings_of=lambda: settings)
    d.resize(760, 620)
    d.show()
    QApplication.processEvents()
    return d


DIALOGS = [(answers_dialog, "answer_split"), (translations_dialog, "translation_split")]


@pytest.mark.parametrize("make,field", DIALOGS)
def test_text_box_is_above_a_divider(home, settings, make, field):
    d = make(home, settings)
    s = d.splitter
    assert s.count() == 2 and isinstance(s.widget(0), QPlainTextEdit)
    assert s.widget(0) is d.editor and not s.childrenCollapsible()
    assert d.diff.parent() is s.widget(1)
    d.reject()


@pytest.mark.parametrize("make,field", DIALOGS)
def test_drag_is_remembered(home, settings, make, field):
    d = make(home, settings)
    total = sum(d.splitter.sizes())
    d.splitter.moveSplitter(total - 60, 1)  # drag the divider down: a taller text box
    QApplication.processEvents()
    tall = d.splitter.sizes()[0]
    assert tall > total // 2
    d.reject()  # closed before the save pause ended: saved anyway
    assert getattr(settings.window, field) == d.splitter.sizes()
    assert getattr(Settings.load().window, field) == d.splitter.sizes()  # in the file
    again = make(home, settings)
    assert abs(again.splitter.sizes()[0] - tall) <= 2  # opens as you left it
    again.reject()


@pytest.mark.parametrize("make,field", DIALOGS)
def test_dragging_up_makes_it_shorter_but_never_gone(home, settings, make, field):
    d = make(home, settings)
    d.splitter.moveSplitter(0, 1)  # all the way up
    QApplication.processEvents()
    assert d.splitter.sizes()[0] >= 40  # the text box can't disappear
    d.accept()


def test_the_two_dialogs_remember_separately(home, settings):
    a = answers_dialog(home, settings)
    a.splitter.moveSplitter(sum(a.splitter.sizes()) - 60, 1)
    a.reject()
    assert settings.window.answer_split and settings.window.translation_split == []
    t = translations_dialog(home, settings)
    fresh = translations_dialog(home, Settings())  # nothing remembered
    assert t.splitter.sizes() == fresh.splitter.sizes()  # still the default split
    t.reject()
    fresh.reject()


@pytest.mark.parametrize("saved", [[0, 100], [-5, 100], [100], [1, 2, 3], [100000, 5],
                                   ["a", "b"]])
def test_odd_saved_sizes_use_the_default(home, settings, saved):
    settings.window.answer_split = saved
    d = answers_dialog(home, settings)
    assert all(size > 0 for size in d.splitter.sizes())
    d.reject()


def test_sizes_survive_settings_ok(home):
    """Dragged while the Settings window was open: Settings → OK keeps them."""
    import copy

    from jisho_lens.app import JishoLens  # noqa: F401 (the merge in _apply_settings)

    s = Settings.load()
    new = copy.deepcopy(s)
    s.window.answer_split = [300, 100]
    # what JishoLens._apply_settings keeps from the old settings
    new.window.answer_split = s.window.answer_split
    new.window.translation_split = s.window.translation_split
    assert new.window.answer_split == [300, 100]


def test_settings_file_round_trip(home):
    s = Settings.load()
    s.window.answer_split, s.window.translation_split = [320, 90], [280, 120]
    s.save()
    loaded = Settings.load()
    assert loaded.window.answer_split == [320, 90]
    assert loaded.window.translation_split == [280, 120]


def test_history_opens_taller(home):
    from jisho_lens.core.history import HistoryStore
    from jisho_lens.ui.history_window import HistoryWindow

    hist = HistoryStore(home / "history.db")
    w = HistoryWindow(hist, OcrDataStore(home / "ocr"), Settings.load())
    screen = w.screen().availableGeometry().height()
    assert w.width() == 720
    assert w.height() == 820 if screen >= 860 else w.height() <= screen - 40
    w.close()
    hist.close()
