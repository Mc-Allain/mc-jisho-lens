"""Phase 5 part 1 through the real app (a fake DeepL; nothing is sent to DeepL): auto
translate, the Translate button, the key, the cache, and what happens to the translation
when the Japanese changes."""

import sys
import time
from pathlib import Path

import pytest
from PySide6.QtWidgets import QDialog, QMessageBox

sys.path.insert(0, str(Path(__file__).parent))
from app_harness import AppHarness  # noqa: E402
from test_translation_core import KEY_FREE, FakeDeepL  # noqa: E402

SPK = "ルルカ"
OCR = ["村長の家に寄るそ。"]
FIX = ["村長の家に寄るぞ。"]


@pytest.fixture
def deepl():
    return FakeDeepL(english="Let's stop by the chief's house!")


def make(tmp_path, deepl, key=KEY_FREE, auto=True, collect="yes"):
    return AppHarness(tmp_path, collect=collect, key=key, auto_translate=auto, deepl=deepl)


def settle(h):
    for _ in range(300):
        h.pump(2)
        if h.lens._translation_job is None:
            return
        time.sleep(0.01)
    raise AssertionError("translation didn't come back")


def answer(monkeypatch, yes):
    button = QMessageBox.StandardButton.Yes if yes else QMessageBox.StandardButton.No
    asked = []

    def question(*a, **k):
        asked.append(a[2] if len(a) > 2 else "")
        return button

    monkeypatch.setattr(QMessageBox, "question", staticmethod(question))
    return asked


def button(h):
    b = h.w.translate_btn
    return b.text() if not b.isHidden() else None


# ---------- auto translate
def test_auto_translate_shows_english_and_hides_japanese(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        assert h.w.english == "Let's stop by the chief's house!"
        assert h.w.japanese_hidden and button(h) is None
        assert len(deepl.calls) == 1


def test_show_japanese_setting_keeps_both(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        h.lens.settings.translation.show_japanese = True
        h.capture("c1", SPK, OCR)
        settle(h)
        assert h.w.english and not h.w.japanese_hidden


def test_same_text_again_uses_the_cache(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        h.capture("c2", SPK, ["村長の家に 寄るそ。"])  # another crop, same text
        assert h.lens._translation_job is None and h.w.english  # at once
        assert len(deepl.calls) == 1


def test_auto_translate_off_translates_on_demand(tmp_path, deepl):
    with make(tmp_path, deepl, auto=False) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        assert h.w.english is None and button(h) == "Translate" and not deepl.calls
        h.w.translate_btn.click()
        settle(h)
        assert h.w.english and not h.w.japanese_hidden  # auto off: Japanese always shown
        assert button(h) is None


@pytest.mark.parametrize("status,reason", [(456, "quota"), (403, "key"), (429, "busy")])
def test_errors_show_the_japanese_with_the_reason(tmp_path, status, reason):
    with make(tmp_path, FakeDeepL(status=status)) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        assert h.w.english is None and not h.w.japanese_hidden
        assert reason in h.w._english_note.lower()
        assert button(h) == "Translate again"


def test_offline_then_translate_again(tmp_path):
    deepl = FakeDeepL(error=OSError("offline"))
    with make(tmp_path, deepl) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        assert "No connection" in h.w._english_note
        deepl.error = None
        h.w.translate_btn.click()
        settle(h)
        assert h.w.english and h.w._english_note == ""


def test_no_key_offers_add_key(tmp_path, deepl, monkeypatch):
    with make(tmp_path, deepl, key="") as h:
        h.capture("c1", SPK, OCR)
        assert h.w.english is None and button(h) == "Add DeepL key" and not deepl.calls
        from jisho_lens.ui.deepl_key import DeepLKeyDialog

        def type_key(dialog):
            dialog.input.setText(f"  {KEY_FREE}\n")  # pasted with spaces
            dialog.save_btn.click()
            return dialog.result()

        monkeypatch.setattr(DeepLKeyDialog, "exec", type_key)
        h.w.translate_btn.click()
        settle(h)
        assert h.lens.translation.key() == KEY_FREE and h.w.english


def test_add_key_skipped_changes_nothing(tmp_path, deepl, monkeypatch):
    with make(tmp_path, deepl, key="") as h:
        h.capture("c1", SPK, OCR)
        from jisho_lens.ui.deepl_key import DeepLKeyDialog

        monkeypatch.setattr(DeepLKeyDialog, "exec",
                            lambda d: (d.skip_btn.click(), d.result())[1])
        h.w.translate_btn.click()
        assert h.lens.translation.key() == "" and button(h) == "Add DeepL key"


def test_first_launch_asks_once(tmp_path, deepl, monkeypatch):
    with make(tmp_path, deepl, key="") as h:
        from jisho_lens.ui.deepl_key import DeepLKeyDialog

        shown = []
        def skip(dialog):
            shown.append(dialog.skip_btn.text())
            return QDialog.DialogCode.Rejected

        monkeypatch.setattr(DeepLKeyDialog, "exec", skip)
        h.lens.settings.translation.key_asked = False
        h.lens._ask_for_key_once()
        h.lens._ask_for_key_once()
        assert shown == ["Skip"] and h.lens.settings.translation.key_asked


def test_a_late_answer_for_an_older_capture_is_ignored(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        h.capture("c1", SPK, OCR)
        old_job = h.lens._translation_job
        h.capture("c2", SPK, ["別の文です。"])
        settle(h)
        from jisho_lens.core.translation import TranslationOutcome

        h.lens._on_translated(TranslationOutcome(old_job, "\n".join(OCR), "OLD"))
        assert h.w.english != "OLD" and h.w._lines == ["別の文です。"]


# ---------- the Japanese changes
def test_edit_japanese_asks_and_yes_translates(tmp_path, deepl, monkeypatch):
    with make(tmp_path, deepl) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        asked = answer(monkeypatch, yes=True)
        deepl.english = "We'll stop by the chief's house!"
        h.edit(FIX)
        settle(h)
        assert len(asked) == 1 and "translate the corrected Japanese" in asked[0]
        assert h.w.english == "We'll stop by the chief's house!" and len(deepl.calls) == 2


def test_edit_japanese_no_removes_the_translation(tmp_path, deepl, monkeypatch):
    with make(tmp_path, deepl) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        answer(monkeypatch, yes=False)
        h.edit(FIX)
        assert h.w.english is None and not h.w.japanese_hidden
        assert h.w._lines == FIX and button(h) == "Translate" and len(deepl.calls) == 1


def test_edit_only_the_name_keeps_the_translation(tmp_path, deepl, monkeypatch):
    with make(tmp_path, deepl) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        asked = answer(monkeypatch, yes=True)
        h.edit(speaker="リリカ")
        h.edit()  # Save Edit without changes
        assert asked == [] and h.w.english == "Let's stop by the chief's house!"


def test_edit_without_a_translation_asks_nothing(tmp_path, deepl, monkeypatch):
    with make(tmp_path, deepl, auto=False) as h:
        h.capture("c1", SPK, OCR)
        asked = answer(monkeypatch, yes=True)
        h.edit(FIX)
        assert asked == [] and h.w.english is None and not deepl.calls


class SlowDeepL(FakeDeepL):
    def __call__(self, *a):
        time.sleep(0.4)
        return super().__call__(*a)


def test_edit_while_translating_asks(tmp_path, monkeypatch):
    with make(tmp_path, SlowDeepL()) as h:
        h.capture("c1", SPK, OCR)
        assert h.lens._translation_job is not None  # still translating
        asked = answer(monkeypatch, yes=False)
        h.edit(FIX)
        assert len(asked) == 1
        time.sleep(0.6)
        h.pump()
        assert h.w._lines == FIX and h.w.english is None  # the old answer isn't shown


def test_undo_redo_fix_and_save_undo(tmp_path, deepl, monkeypatch):
    with make(tmp_path, deepl) as h:
        answer(monkeypatch, yes=True)
        h.capture("c1", SPK, OCR)
        settle(h)
        deepl.english = "FIXED"
        h.edit(FIX)  # learn the fix; translated again
        settle(h)
        deepl.english = "OCR-READ"
        h.capture("c2", SPK, OCR)  # shows the fix: FIXED from the cache
        assert h.w.english == "FIXED"
        h.undo_fix()  # shows what OCR read: its cached translation
        assert h.w._lines == OCR and h.w.english == "Let's stop by the chief's house!"
        h.redo_fix()
        assert h.w._lines == FIX and h.w.english == "FIXED"
        calls = len(deepl.calls)
        h.undo_fix()
        h.confirm()  # Save Undo: the cached translation of the OCR text is shown: no question
        assert h.w.english == "Let's stop by the chief's house!" and len(deepl.calls) == calls


def test_save_undo_without_a_cached_translation_asks(tmp_path, deepl, monkeypatch):
    with make(tmp_path, deepl, auto=False) as h:
        asked = answer(monkeypatch, yes=False)
        h.capture("c1", SPK, OCR)
        h.edit(FIX)
        h.capture("c2", SPK, OCR)  # the fix is shown
        h.w.translate_btn.click()
        settle(h)
        assert h.w.english
        h.undo_fix()  # the OCR text was never translated
        assert h.w.english is None and button(h) == "Translate"
        h.confirm()  # Save Undo
        assert len(asked) == 1 and h.w.english is None


def test_reopening_from_history_uses_the_cache_only(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        first = h.lens._capture_id
        h.capture("c2", SPK, ["二つ目の文。"])
        settle(h)
        h.lens.translation.cache.clear()
        h.lens.open_capture(first)
        h.pump()
        assert h.w.english is None and button(h) == "Translate" and len(deepl.calls) == 2


def test_settings_change_shows_or_hides_the_japanese(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        import copy

        new = copy.deepcopy(h.lens.settings)
        new.translation.show_japanese = True
        h.lens._apply_settings(new)
        assert h.w.english and not h.w.japanese_hidden
        new = copy.deepcopy(h.lens.settings)
        new.translation.auto = False
        h.lens._apply_settings(new)
        assert h.w.english and not h.w.japanese_hidden


# ---------- Settings: key and cache
def test_settings_key_rows(tmp_path, deepl, monkeypatch):
    with make(tmp_path, deepl) as h:
        h.lens.open_settings()
        sw = h.lens._settings_window
        assert sw.key_status.text().startswith("Saved (Free)")
        sw.key_check_btn.click()
        for _ in range(200):
            h.pump(2)
            if "works" in sw.key_status.text():
                break
            time.sleep(0.01)
        assert "1,200 of 500,000" in sw.key_status.text()
        answer(monkeypatch, yes=True)
        sw.key_remove_btn.click()
        assert h.lens.translation.key() == "" and sw.key_status.text().startswith("Not set")
        assert sw.key_remove_btn.isHidden() and sw.key_set_btn.text() == "Set key…"


def test_settings_auto_off_disables_show_japanese_and_cache_clear(tmp_path, deepl,
                                                                   monkeypatch):
    with make(tmp_path, deepl) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        h.lens.open_settings()
        sw = h.lens._settings_window
        assert "1 translation kept" in sw.cache_note.text()
        sw.auto_translate.click()
        assert not sw.show_japanese.isEnabled()
        answer(monkeypatch, yes=True)
        sw.cache_clear_btn.click()
        assert "0 translations kept" in sw.cache_note.text()
        assert h.lens.translation.cached("\n".join(OCR)) is None


def test_empty_translation_group_leaves_no_double_divider(tmp_path, deepl):
    def groups_shown(h):
        return [g for g in h.w.actions_flow._shown()]

    def translation_shown(h):
        return any(any(getattr(i, "widget", lambda: None)() is h.w.translate_btn
                       or getattr(i, "widget", lambda: None)() is h.w.edit_tl_btn
                       for i in g["items"]) for g in groups_shown(h))

    with make(tmp_path, deepl) as h:
        h.pump()  # no text yet: every translation button is hidden
        assert not translation_shown(h) and len(groups_shown(h)) == 1  # Japanese only
        h.capture("c1", SPK, OCR)
        settle(h)  # translated: Translate hidden, Edit translation and ✓ shown
        assert h.w.translate_btn.isHidden() and not h.w.edit_tl_btn.isHidden()
        assert translation_shown(h)

