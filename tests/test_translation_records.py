"""Phase 5 part 2a: translation records (corrected / ✓ translations, English names) and
how the window uses them (real clicks, a fake DeepL)."""

import copy
import json
import sys
import time
from pathlib import Path

import pytest
from PySide6.QtWidgets import QMessageBox

sys.path.insert(0, str(Path(__file__).parent))
from app_harness import AppHarness  # noqa: E402
from test_translation_core import KEY_FREE, FakeDeepL  # noqa: E402

from jisho_lens.core.translation import TranslationStore  # noqa: E402

SPK = "ルルカ"
OCR = ["村長の家に寄るそ。"]
FIX = ["村長の家に寄るぞ。"]
DEEPL = "Let's stop by the chief's house!"
MINE = "Let's drop by the village chief's house!"


# ---------- the store
def test_records_by_text_ignoring_spaces(tmp_path):
    s = TranslationStore(tmp_path, contributor=lambda: "c0ffee00")
    rec = s.save_correction("村長の家に\n寄るぞ。", MINE, SPK)
    assert rec.is_fix and rec.contributor == "c0ffee00" and rec.speaker == SPK
    assert s.get(" 村長の家に寄るぞ。 ").en == MINE
    assert s.get("村長の家に寄るそ。") is None
    s.confirm("行こう。", "Let's go.")
    assert s.counts() == (1, 1)
    again = TranslationStore(tmp_path)
    assert again.get("村長の家に寄るぞ。").en == MINE and again.counts() == (1, 1)


def test_replace_keeps_created_and_category(tmp_path):
    s = TranslationStore(tmp_path)
    first = s.save_correction("寄るぞ", "A")
    s._load()[first.key].category = "Azur Promilia JP"
    time.sleep(1.1)
    second = s.save_correction("寄るぞ", "B")
    assert second.created == first.created and second.updated != first.updated
    assert second.category == "Azur Promilia JP" and second.en == "B"
    third = s.confirm("寄るぞ", "C")  # a ✓ replaces the correction
    assert not third.is_fix and s.counts() == (0, 1)


def test_remove_and_empty_text(tmp_path):
    s = TranslationStore(tmp_path)
    s.save_correction("寄るぞ", "A")
    assert s.remove("寄る ぞ") and not s.remove("寄るぞ")
    with pytest.raises(ValueError):
        s.save_correction("  \n", "nothing")


def test_names(tmp_path):
    s = TranslationStore(tmp_path)
    assert s.name(SPK) is None and s.name(None) is None and s.name(" ") is None
    assert s.set_name(SPK, "  Ruruka  ")
    assert not s.set_name(SPK, "Ruruka")  # unchanged
    assert TranslationStore(tmp_path).name(f" {SPK} ") == "Ruruka"
    assert s.set_name(SPK, "") and s.name(SPK) is None
    assert not s.set_name("", "Nobody")


def test_damaged_file_is_kept_aside(tmp_path):
    (tmp_path / "records.json").write_text("{not json", encoding="utf-8")
    s = TranslationStore(tmp_path)
    assert s.all() == []
    assert list(tmp_path.glob("records.damaged-*.json"))  # not overwritten
    s.save_correction("寄るぞ", "A")
    assert TranslationStore(tmp_path).get("寄るぞ").en == "A"


def test_odd_entries_are_skipped(tmp_path):
    data = {"format": 1, "records": {
        "a": {"ja": "寄るぞ", "en": "A", "source": "edited"},
        "b": {"ja": "", "en": "B"}, "c": {"ja": "行く", "en": 5}, "d": "x",
        "e": {"ja": "来る", "en": "E", "source": "weird", "extra": 1}},
        "names": {SPK: "Ruruka", "x": 3, "": "y"}}
    (tmp_path / "records.json").write_text(json.dumps(data), encoding="utf-8")
    s = TranslationStore(tmp_path)
    assert sorted(r.ja for r in s.all()) == ["寄るぞ", "来る"]
    assert s.get("来る").is_fix  # an unknown source is read as a correction
    assert s.name(SPK) == "Ruruka"


# ---------- in the window
@pytest.fixture
def deepl():
    return FakeDeepL(english=DEEPL)


def make(tmp_path, deepl, key=KEY_FREE, auto=True):
    return AppHarness(tmp_path, key=key, auto_translate=auto, deepl=deepl)


def settle(h):
    for _ in range(300):
        h.pump(2)
        if h.lens._translation_job is None:
            return
        time.sleep(0.01)
    raise AssertionError("translation didn't come back")


def edit_tl(h, english=None, name="keep", cancel=False, esc=False):
    """Edit translation -> type -> Save Edit / Cancel / Esc (real buttons and keys)."""
    h.w.edit_tl_btn.click()
    assert h.w.tl_stack.currentWidget() is h.w.edit_page  # in the translation area
    if english is not None:
        h.w.editor.setPlainText(english)
    if name != "keep":
        h.w.speaker_edit.setText(name or "")
    if esc:
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        QTest.keyClick(h.w.editor, Qt.Key.Key_Escape)
    else:
        (h.w.tl_cancel_btn if cancel else h.w.edit_tl_btn).click()
    h.pump()


def answer(monkeypatch, yes=True, keep=None):
    asked = []
    button = QMessageBox.StandardButton.Yes if yes else QMessageBox.StandardButton.No

    def question(*a, **k):
        asked.append("yes/no")
        return button

    monkeypatch.setattr(QMessageBox, "question", staticmethod(question))
    import jisho_lens.app as appmod

    def keep_or_deepl(parent, english):
        asked.append(("keep?", english))
        return keep

    monkeypatch.setattr(appmod, "ask_keep_translation", keep_or_deepl)
    return asked


def tl(h):
    """(shown English, kind, mark, ✓ button text, ✓ enabled, Undo Fix shown, Redo shown)"""
    w = h.w
    return (w.english, h.lens._tl_kind, w._english_mark, w.tl_confirm_btn.text(),
            w.tl_confirm_btn.isEnabled(), not w.tl_undo_btn.isHidden(),
            not w.tl_redo_btn.isHidden())


def corrected(h):
    h.capture("c1", SPK, OCR)
    settle(h)
    edit_tl(h, MINE)
    assert h.w.english == MINE


def test_edit_translation_saves_a_correction(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        assert tl(h) == (DEEPL, "deepl", "", "✓ Good translation", True, False, False)
        edit_tl(h, MINE)
        assert tl(h) == (MINE, "edited", "Corrected translation", "✓ Saved", False, True,
                         False)
        assert h.lens.tl_records.get("\n".join(OCR)).en == MINE
        assert h.w.tl_chip.full_text() == "own data"


def test_same_text_again_shows_the_correction_without_deepl(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        corrected(h)
        calls = len(deepl.calls)
        h.lens.translation.cache.clear()
        h.lens.translation.keys.delete()  # no key, nothing cached: still shown
        h.capture("c2", SPK, ["村長の家に 寄るそ。"])
        assert h.w.english == MINE and h.lens._tl_kind == "edited"
        assert len(deepl.calls) == calls and h.w.translate_btn.isHidden()


def test_auto_translate_off_shows_nothing_until_translate(tmp_path, deepl):
    with make(tmp_path, deepl, auto=False) as h:
        h.capture("c1", SPK, OCR)
        h.w.translate_btn.click()
        settle(h)
        edit_tl(h, MINE)
        calls = len(deepl.calls)
        h.capture("c2", SPK, OCR)  # corrected translation exists: still not shown
        assert h.w.english is None and h.w.translate_btn.text() == "Translate"
        assert h.w.edit_tl_btn.isHidden() and h.w.tl_confirm_btn.isHidden()
        h.w.translate_btn.click()  # your correction, at once, no DeepL
        assert h.w.english == MINE and h.lens._tl_kind == "edited"
        assert h.lens._translation_job is None and len(deepl.calls) == calls
        assert not h.w.japanese_hidden  # auto off: the Japanese is always shown
        first = h.lens._capture_id
        h.capture("c3", SPK, ["二つ目。"])
        h.lens.open_capture(first)  # reopening: nothing either
        h.pump()
        assert h.w.english is None


def test_auto_translate_off_translate_uses_the_cache(tmp_path, deepl):
    with make(tmp_path, deepl, auto=False) as h:
        h.capture("c1", SPK, OCR)
        h.w.translate_btn.click()
        settle(h)
        h.capture("c2", SPK, OCR)
        assert h.w.english is None  # cached, but not shown
        h.w.translate_btn.click()
        assert h.w.english == DEEPL and len(deepl.calls) == 1


def test_auto_translate_off_translate_without_key_uses_known(tmp_path, deepl):
    with make(tmp_path, deepl, auto=False) as h:
        h.capture("c1", SPK, OCR)
        h.w.translate_btn.click()
        settle(h)
        edit_tl(h, MINE)
        h.lens.translation.keys.delete()
        h.capture("c2", SPK, OCR)
        assert h.w.translate_btn.text() == "Add DeepL key"
        h.w.translate_btn.click()  # your correction needs no key: no key dialog
        assert h.w.english == MINE


def test_auto_off_ocr_undo_fix_hides_the_translation(tmp_path, deepl, monkeypatch):
    with make(tmp_path, deepl, auto=False) as h:
        answer(monkeypatch, yes=False)
        h.capture("c1", SPK, OCR)
        h.edit(FIX)  # nothing was shown: no question
        h.capture("c2", SPK, OCR)
        h.w.translate_btn.click()
        settle(h)
        h.undo_fix()
        assert h.w.english is None and h.w.translate_btn.text() == "Translate"


def test_auto_off_edit_only_the_name_keeps_a_shown_translation(tmp_path, deepl,
                                                               monkeypatch):
    with make(tmp_path, deepl, auto=False) as h:
        asked = answer(monkeypatch)
        h.capture("c1", SPK, OCR)
        h.w.translate_btn.click()
        settle(h)
        h.edit(speaker="リリカ")
        assert asked == [] and h.w.english == DEEPL

def test_edit_equal_to_deepl_is_no_fix(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        edit_tl(h, DEEPL + "  ")  # unchanged (spaces only): nothing to save
        assert h.lens.tl_records.get(OCR[0]) is None
        corrected(h)
        edit_tl(h, DEEPL)  # back to DeepL's: the correction goes
        assert "same as DeepL" in h.status and h.lens.tl_records.get(OCR[0]) is None
        assert h.lens._tl_kind == "deepl" and h.w._english_mark == ""


def test_emptied_translation_removes_the_correction(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        corrected(h)
        edit_tl(h, "   ")
        assert h.lens.tl_records.get(OCR[0]) is None and h.w.english == DEEPL
        assert "removed" in h.status


def test_cancel_and_esc_save_nothing(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        edit_tl(h, MINE, cancel=True)
        edit_tl(h, MINE, name="Ruruka", esc=True)
        assert h.lens.tl_records.all() == [] and h.w.english == DEEPL
        assert h.lens.tl_records.name(SPK) is None
        assert h.w.stack.currentWidget() is not h.w.edit_page


def visible(h):
    w = h.w
    names = {w.edit_btn: "Edit", w.cancel_edit_btn: "Cancel", w.undo_btn: "Undo",
             w.redo_btn: "Redo", w.confirm_btn: "✓", w.copy_btn: "Copy",
             w.translate_btn: "Translate", w.edit_tl_btn: "Edit translation",
             w.tl_cancel_btn: "TL Cancel", w.tl_undo_btn: "TL Undo", w.tl_redo_btn: "TL Redo",
             w.tl_confirm_btn: "TL ✓", w.tl_copy_btn: "TL Copy"}
    return {n for b, n in names.items() if not b.isHidden()}


def fixed_and_corrected(h, monkeypatch):
    """The Japanese fixed (Undo Fix offered) and a corrected translation (TL Undo Fix)."""
    import jisho_lens.app as appmod

    monkeypatch.setattr(appmod, "ask_keep_translation", lambda parent, english: "keep")
    corrected(h)
    h.edit(FIX)  # learn the Japanese fix; keep the corrected translation
    h.capture("c2", SPK, OCR)  # the fix is shown: Undo Fix; the correction: TL Undo Fix
    assert h.w.english == MINE


def test_each_edit_shows_only_its_own_save_and_cancel(tmp_path, deepl, monkeypatch):
    with make(tmp_path, deepl) as h:
        fixed_and_corrected(h, monkeypatch)
        before = visible(h)
        assert before == {"Edit", "Undo", "✓", "Copy", "Edit translation", "TL Undo",
                          "TL ✓", "TL Copy"}
        h.w.edit_tl_btn.click()  # Edit translation: its Save Edit + Cancel, nothing else
        assert visible(h) == {"Edit translation", "TL Cancel"}
        assert h.w.edit_tl_btn.text() == "Save Edit"
        assert h.w.editor.toPlainText() == MINE
        assert h.w.speaker_caption.text() == "Name (English)"
        h.w.tl_cancel_btn.click()
        assert visible(h) == before
        h.w.edit_btn.click()  # Edit (Japanese): its Save Edit + Cancel, nothing else
        assert visible(h) == {"Edit", "Cancel"}
        assert h.w.edit_btn.text() == "Save Edit"
        assert h.w.editor.toPlainText() == FIX[0]
        h.w.cancel_edit_btn.click()
        assert visible(h) == before


def test_save_edit_brings_the_buttons_back(tmp_path, deepl, monkeypatch):
    with make(tmp_path, deepl) as h:
        fixed_and_corrected(h, monkeypatch)
        edit_tl(h, "ANOTHER")  # Save Edit on the translation
        assert {"Edit", "Copy", "Edit translation", "TL Copy"} <= visible(h)
        assert "Cancel" not in visible(h) and "TL Cancel" not in visible(h)


def test_edit_with_nothing_translated(tmp_path, deepl):
    with make(tmp_path, deepl, auto=False) as h:
        h.capture("c1", SPK, OCR)
        assert visible(h) == {"Edit", "✓", "Copy", "Translate"}
        h.w.edit_btn.click()
        assert visible(h) == {"Edit", "Cancel"}  # Translate hidden while editing too
        h.w.cancel_edit_btn.click()
        assert visible(h) == {"Edit", "✓", "Copy", "Translate"}


def test_copy_translation(tmp_path, deepl):
    from PySide6.QtGui import QGuiApplication

    with make(tmp_path, deepl) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        h.w.tl_copy_btn.click()
        assert QGuiApplication.clipboard().text() == DEEPL
        assert h.status == "Translation copied"
        h.w.copy_btn.click()  # the Japanese Copy still copies the Japanese
        assert QGuiApplication.clipboard().text() == OCR[0]


def test_translation_arriving_while_editing_the_japanese_stays_hidden(tmp_path):
    from test_translation_window import SlowDeepL

    with make(tmp_path, SlowDeepL(english=DEEPL)) as h:
        h.capture("c1", SPK, OCR)  # translating…
        h.w.edit_btn.click()
        time.sleep(0.6)
        h.pump(20)  # DeepL answered meanwhile
        assert visible(h) == {"Edit", "Cancel"}
        h.w.cancel_edit_btn.click()
        assert "Edit translation" in visible(h) and h.w.english == DEEPL

def test_undo_redo_fix_on_the_translation(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        corrected(h)
        h.w.tl_undo_btn.click()
        h.pump()
        english, kind, mark, ok_text, ok_on, undo, redo = tl(h)
        assert (english, ok_text, ok_on, undo, redo) == (DEEPL, "Save Undo", True, False,
                                                         True)
        assert "Redo Fix" in mark
        h.w.tl_redo_btn.click()
        assert tl(h)[:2] == (MINE, "edited")
        assert h.lens.tl_records.get(OCR[0]).en == MINE  # nothing saved by looking


def test_undo_fix_asks_deepl_when_not_cached(tmp_path):
    deepl = FakeDeepL(english=DEEPL)
    with make(tmp_path, deepl) as h:
        corrected(h)
        h.lens.translation.cache.clear()
        deepl.error = OSError("offline")
        h.w.tl_undo_btn.click()  # the stored original: shown even offline, uncached
        assert h.w.english == DEEPL
        h.w.tl_redo_btn.click()
        rec = h.lens.tl_records._load()[h.lens.tl_records.get(OCR[0]).key]
        rec.deepl = ""  # a record saved before originals were stored
        h.w.tl_undo_btn.click()
        settle(h)
        assert h.w.english is None and "No connection" in h.w._english_note
        assert not h.w.tl_redo_btn.isHidden()  # Redo Fix still brings yours back
        h.w.tl_redo_btn.click()
        assert h.w.english == MINE


def test_save_undo_keeps_deepl_as_good(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        corrected(h)
        h.w.tl_undo_btn.click()
        h.w.tl_confirm_btn.click()  # Save Undo
        h.pump()
        rec = h.lens.tl_records.get(OCR[0])
        assert rec.en == DEEPL and not rec.is_fix
        assert tl(h)[1:5] == ("confirmed", "✓ Good translation", "✓ Saved", False)
        h.capture("c2", SPK, OCR)
        assert h.w.english == DEEPL and h.w.tl_undo_btn.isHidden()


def test_save_edit_after_undo_fix_is_save_undo(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        corrected(h)
        h.w.tl_undo_btn.click()
        edit_tl(h)  # Save Edit without changes
        rec = h.lens.tl_records.get(OCR[0])
        assert rec.en == DEEPL and not rec.is_fix and "Undo saved" in h.status


def test_good_translation_survives_a_cleared_cache(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        h.w.tl_confirm_btn.click()
        assert tl(h)[1:5] == ("confirmed", "✓ Good translation", "✓ Saved", False)
        h.lens.translation.cache.clear()
        calls = len(deepl.calls)
        h.capture("c2", SPK, OCR)
        assert h.w.english == DEEPL and len(deepl.calls) == calls
        edit_tl(h, MINE)  # correcting a ✓ one makes it a correction
        assert h.lens.tl_records.get(OCR[0]).is_fix


def test_english_name(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        h.lens.settings.translation.show_japanese = True
        h.capture("c1", SPK, OCR)
        settle(h)
        edit_tl(h, name="Ruruka")  # only the name
        assert h.status == "Name saved" and h.lens.tl_records.all() == []
        assert h.w.speaker_label.text() == f"{SPK} · Ruruka"
        h.lens.settings.translation.show_japanese = False
        h.capture("c2", SPK, ["別の文。"])  # same speaker, another text
        settle(h)
        assert h.w.speaker_label.text() == "Ruruka"  # Japanese hidden: the English name
        edit_tl(h, name="")
        assert h.lens.tl_records.name(SPK) is None and h.w.speaker_label.text() == SPK


def test_no_speaker_name_box_without_a_speaker(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        h.capture("c1", None, OCR)
        settle(h)
        h.w.edit_tl_btn.click()
        assert not h.w.speaker_edit.isEnabled()
        h.w.cancel_edit_btn.click()
        assert h.w.speaker_edit.isEnabled()  # the Japanese edit can still add one


# ---------- the Japanese changes: the three checks
def test_new_text_with_its_own_correction_is_shown_without_question(tmp_path, deepl,
                                                                     monkeypatch):
    with make(tmp_path, deepl) as h:
        h.capture("c0", SPK, FIX)
        settle(h)
        edit_tl(h, "FIX-TRANSLATION")
        corrected(h)  # OCR text with its own correction
        asked = answer(monkeypatch)
        h.edit(FIX)
        assert asked == [] and h.w.english == "FIX-TRANSLATION"
        assert h.lens.tl_records.get(OCR[0]).en == MINE  # the old text keeps its own


@pytest.mark.parametrize("choice", ["keep", "deepl", None])
def test_old_correction_keep_or_ask_deepl(tmp_path, deepl, monkeypatch, choice):
    with make(tmp_path, deepl) as h:
        corrected(h)
        asked = answer(monkeypatch, keep=choice)
        deepl.english = "DEEPL-FOR-FIX"
        h.edit(FIX)
        settle(h)
        assert asked == [("keep?", MINE)]
        new = h.lens.tl_records.get(FIX[0])
        if choice == "keep":
            assert h.w.english == MINE and new.en == MINE and new.is_fix
        elif choice == "deepl":
            assert h.w.english == "DEEPL-FOR-FIX" and new is None
        else:
            assert h.w.english is None and new is None
        assert h.lens.tl_records.get(OCR[0]).en == MINE  # untouched


def test_old_good_translation_counts_as_deepl_only(tmp_path, deepl, monkeypatch):
    with make(tmp_path, deepl) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        h.w.tl_confirm_btn.click()  # ✓ (not a correction)
        asked = answer(monkeypatch, yes=False)
        h.edit(FIX)
        assert asked == ["yes/no"] and h.w.english is None


def test_ocr_undo_redo_fix_with_corrected_translations(tmp_path, deepl, monkeypatch):
    with make(tmp_path, deepl) as h:
        h.lens.settings.translation.show_japanese = True  # the Japanese section on screen
        corrected(h)  # OCR text: corrected translation MINE
        answer(monkeypatch, keep="deepl")
        deepl.english = "DEEPL-FOR-FIX"
        h.edit(FIX)  # learn the OCR fix; DeepL for the fixed text
        settle(h)
        edit_tl(h, "FIX-TRANSLATION")
        h.capture("c2", SPK, OCR)  # the OCR fix is shown, with its corrected translation
        assert h.w._lines == FIX and h.w.english == "FIX-TRANSLATION"
        h.undo_fix()  # what OCR read: its own corrected translation
        assert h.w._lines == OCR and h.w.english == MINE
        assert h.w._english_mark == "Corrected translation"
        h.redo_fix()
        assert h.w.english == "FIX-TRANSLATION" and h.lens._tl_kind == "edited"


def test_reopen_from_history_and_settings_keep_the_mark(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        corrected(h)
        first = h.lens._capture_id
        h.capture("c2", SPK, ["別の文。"])
        settle(h)
        h.lens.open_capture(first)
        h.pump()
        assert h.w.english == MINE and h.w._english_mark == "Corrected translation"
        new = copy.deepcopy(h.lens.settings)
        new.translation.show_japanese = True
        h.lens._apply_settings(new)
        assert h.w._english_mark == "Corrected translation" and not h.w.japanese_hidden


@pytest.mark.parametrize("state", ["deepl", "corrected", "undone"])
@pytest.mark.parametrize("width", [380, 440, 680])
def test_translation_buttons_never_overlap(tmp_path, deepl, state, width):
    from test_phase4_scenarios import _bottom_controls_rects

    with make(tmp_path, deepl) as h:
        if state == "deepl":
            h.capture("c1", SPK, OCR)
            settle(h)
        else:
            corrected(h)
            if state == "undone":
                h.w.tl_undo_btn.click()
        h.w.resize(width, 320)
        h.pump(40)
        rects = _bottom_controls_rects(h.w)
        for i, (a, ra) in enumerate(rects):
            assert h.w.rect().contains(ra), (a.text(), width, state)
            for b, rb in rects[i + 1:]:
                assert not ra.intersects(rb), (a.text(), b.text(), width, state)


# ---------- Retranslate
def test_retranslate_asks_deepl_again_not_the_cache(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        assert h.w.tl_retranslate_btn.isHidden()  # nothing translated yet
        h.capture("c1", SPK, OCR)
        settle(h)
        assert not h.w.tl_retranslate_btn.isHidden()
        calls = len(deepl.translate_calls())
        deepl.english = "Let's visit the chief's house!"
        h.w.tl_retranslate_btn.click()
        settle(h)
        assert len(deepl.translate_calls()) == calls + 1
        assert tl(h)[:3] == ("Let's visit the chief's house!", "deepl", "")
        h.capture("c2", SPK, OCR)  # the cache now has the new one
        assert h.w.english == "Let's visit the chief's house!"
        assert len(deepl.translate_calls()) == calls + 1


def test_retranslate_keeps_your_correction(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        corrected(h)
        deepl.english = "New DeepL."
        h.w.tl_retranslate_btn.click()
        settle(h)
        english, kind, mark, ok_text, ok_on, undo, redo = tl(h)
        assert (english, ok_text, ok_on, undo, redo) == ("New DeepL.", "Save Undo", True,
                                                         False, True)
        assert "Redo Fix" in mark
        assert h.lens.tl_records.get(OCR[0]).en == MINE  # nothing saved by looking
        h.w.tl_redo_btn.click()
        assert tl(h)[:2] == (MINE, "edited")
        h.w.tl_retranslate_btn.click()
        settle(h)
        h.w.tl_confirm_btn.click()  # Save Undo keeps the new one
        h.pump()
        rec = h.lens.tl_records.get(OCR[0])
        assert rec.en == "New DeepL." and not rec.is_fix


def test_retranslate_hidden_while_editing_and_without_key(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        h.w.edit_tl_btn.click()
        h.pump()
        assert h.w.tl_retranslate_btn.isHidden()
        h.w.tl_cancel_btn.click()
        h.pump()
        assert not h.w.tl_retranslate_btn.isHidden()
        h.lens.translation.keys.delete()
        calls = len(deepl.translate_calls())
        h.w.tl_retranslate_btn.click()
        h.pump()
        assert h.w.english is None and len(deepl.translate_calls()) == calls
        assert "key" in h.w._english_note.lower()


def test_retranslate_failure_shows_the_reason(tmp_path, deepl):
    with make(tmp_path, deepl) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        deepl.error = OSError("offline")
        h.w.tl_retranslate_btn.click()
        settle(h)
        assert h.w.english is None and "No connection" in h.w._english_note
        assert not h.w.translate_btn.isHidden()  # Translate again
