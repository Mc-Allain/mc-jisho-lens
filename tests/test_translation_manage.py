"""Phase 5 part 2b: History with translations, Manage translation data, and deleting
translation data (typed confirmation, favorites kept). Real clicks; a fake DeepL."""

import sys
import time
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QMessageBox, QPushButton

sys.path.insert(0, str(Path(__file__).parent))
from app_harness import AppHarness  # noqa: E402
from test_translation_core import KEY_FREE, FakeDeepL  # noqa: E402
from test_translation_records import DEEPL, MINE, OCR, SPK, edit_tl, settle  # noqa: E402

OTHER = ["別の文です。"]


@pytest.fixture
def h(tmp_path):
    with AppHarness(tmp_path, key=KEY_FREE, deepl=FakeDeepL(english=DEEPL)) as harness:
        yield harness


def corrected(h, crop="c1", lines=OCR, english=MINE):
    h.capture(crop, SPK, lines)
    settle(h)
    edit_tl(h, english)


def good(h, crop="c2", lines=OTHER):
    h.capture(crop, SPK, lines)
    settle(h)
    h.w.tl_confirm_btn.click()


def history(h):
    h.lens.open_history()
    h.pump()
    return h.lens._history_window


def items(hw):
    return [hw.list.item(i).text() for i in range(hw.list.count())]


def manager(h):
    h.lens.open_translation_manager()
    h.pump()
    return h.lens._tl_manager


def row_of(m, ja):
    return next(i for i, r in enumerate(m.records) if r.ja == ja)


def select(m, *jas):
    m.table.clearSelection()
    for ja in jas:
        m.table.selectRow(row_of(m, ja))


def tick(m, *jas):
    for ja in jas:
        m.table.item(row_of(m, ja), 0).setCheckState(Qt.CheckState.Checked)


def yes(monkeypatch):
    asked = []

    def question(*a, **k):
        asked.append(a[2] if len(a) > 2 else "")
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", staticmethod(question))
    monkeypatch.setattr(QMessageBox, "information",
                        staticmethod(lambda *a, **k: asked.append(a[2] if len(a) > 2 else "")))
    return asked


def scripted_edit(monkeypatch, steps):
    """The Edit translations dialog: `steps(dialog)` types and moves; Save changes."""
    from jisho_lens.ui.translation_manager import EditTranslationsDialog

    seen = []

    def run(dialog):
        seen.append(dialog)
        steps(dialog)
        if dialog.save_btn.isEnabled():
            dialog.save_btn.click()
        return dialog.result() or QDialog.DialogCode.Rejected

    monkeypatch.setattr(EditTranslationsDialog, "exec", run)
    return seen


# ---------- History
def test_history_shows_translations_and_marks(h):
    corrected(h)
    good(h)
    h.capture("c3", SPK, ["三つ目。"])
    settle(h)  # DeepL only
    texts = items(history(h))
    assert "corrected translation" in texts[2] and MINE in texts[2]
    assert "✓ translation" in texts[1] and DEEPL in texts[1]
    assert DEEPL in texts[0] and "translation" not in texts[0].split("\n")[0]


def test_history_filter_corrected_translation(h):
    corrected(h)
    h.capture("c1b", SPK, OCR)  # the same text: shares the correction
    good(h)
    hw = history(h)
    hw.filter.setCurrentIndex(hw.filter.findData("tl_corrected"))
    assert len(items(hw)) == 2 and all(MINE in t for t in items(hw))


def test_history_counts(h):
    corrected(h)
    good(h)
    assert "1 corrected translation, 1 marked ✓" in history(h).tl_stats.text()


# ---------- Manage translation data
def test_manage_lists_records_with_history_use(h):
    corrected(h)
    h.favorite(True)
    good(h)
    m = manager(h)
    assert [r.ja for r in m.records] == [OTHER[0], OCR[0]]  # latest first
    i = row_of(m, OCR[0])
    assert m.table.item(i, 3).text() == "Corrected"
    assert m.table.item(i, 4).text().startswith("★ favorite")
    assert m.table.item(i, 5).text() == "own data"
    html = m.table.item(i, 2).data(Qt.ItemDataRole.UserRole + 10)
    assert "DeepL:" in html and "Yours:" in html
    assert "1 corrected, 1 ✓" in m.count.text()


def test_manage_edit_changes_the_window_too(h, monkeypatch):
    corrected(h)
    m = manager(h)
    select(m, OCR[0])

    def steps(d):
        d.editor.setPlainText("NEW ENGLISH")
        d.name_box.setText("Ruruka")

    scripted_edit(monkeypatch, steps)
    m.edit_btn.click()
    h.pump()
    assert h.lens.tl_records.get(OCR[0]).en == "NEW ENGLISH"
    assert h.lens.tl_records.name(SPK) == "Ruruka"
    assert h.w.english == "NEW ENGLISH" and "Ruruka" in h.w.speaker_label.text()
    assert "1 changed" in m.note.text()


@pytest.mark.parametrize("english", [DEEPL, "  "])
def test_manage_edit_to_deepl_or_empty_removes_the_correction(h, monkeypatch, english):
    corrected(h)
    m = manager(h)
    select(m, OCR[0])
    scripted_edit(monkeypatch, lambda d: d.editor.setPlainText(english))
    m.edit_btn.click()
    h.pump()
    assert h.lens.tl_records.get(OCR[0]) is None
    assert h.w.english == DEEPL and h.lens._tl_kind == "deepl"
    assert "back to DeepL's" in m.note.text()


def test_manage_edit_several_prev_next(h, monkeypatch):
    corrected(h)
    corrected(h, "c2", OTHER, "OTHER MINE")
    m = manager(h)
    tick(m, OCR[0], OTHER[0])
    order = []

    def steps(d):
        order.append(d.records[d.index].ja)  # starts at the latest
        d.editor.setPlainText("A")
        d.next_btn.click()
        order.append(d.records[d.index].ja)
        d.editor.setPlainText("B")
        d.prev_btn.click()
        assert d.editor.toPlainText() == "A"  # kept while moving
        assert d.save_btn.text() == "Save changes (2)"

    scripted_edit(monkeypatch, steps)
    assert m.edit_btn.text() == "Edit translations (2)…"
    m.edit_btn.click()
    assert order == [OTHER[0], OCR[0]]
    assert h.lens.tl_records.get(OTHER[0]).en == "A"
    assert h.lens.tl_records.get(OCR[0]).en == "B"


def test_manage_edit_cancel_saves_nothing(h, monkeypatch):
    corrected(h)
    m = manager(h)
    select(m, OCR[0])
    from jisho_lens.ui.translation_manager import EditTranslationsDialog

    def cancel(d):
        d.editor.setPlainText("NOT SAVED")
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(EditTranslationsDialog, "exec", cancel)
    m.edit_btn.click()
    assert h.lens.tl_records.get(OCR[0]).en == MINE


def test_manage_edit_of_a_pack_record_becomes_own(h, monkeypatch):
    corrected(h)
    rec = h.lens.tl_records._load()[h.lens.tl_records.get(OCR[0]).key]
    rec.source_pack, rec.source_pack_id = "KaiTL v2", "abcdef12"
    m = manager(h)
    assert m.table.item(row_of(m, OCR[0]), 5).text() == "KaiTL v2"
    select(m, OCR[0])
    seen = scripted_edit(monkeypatch, lambda d: d.editor.setPlainText("MINE NOW"))
    m.edit_btn.click()
    assert "KaiTL v2" in seen[0].warning.text()
    assert not h.lens.tl_records.get(OCR[0]).source_pack_id
    assert "partial: KaiTL v2" in m.note.text()


def test_manage_label_and_remove_category(h):
    corrected(h)
    good(h)
    m = manager(h)
    select(m, OCR[0])  # highlighted only, nothing ticked
    m.label_box.setEditText("Azur Promilia JP")
    m.label_box.lineEdit().returnPressed.emit()
    assert h.lens.tl_records.get(OCR[0]).category == "Azur Promilia JP"
    assert h.lens.tl_records.get(OTHER[0]).category == ""
    m.category_filter.setCurrentIndex(m.category_filter.findData("Azur Promilia JP"))
    assert [m.table.isRowHidden(i) for i in range(2)].count(False) == 1
    m.category_filter.setCurrentIndex(0)
    select(m, OCR[0])
    m.remove_category_btn.click()
    assert h.lens.tl_records.get(OCR[0]).category == ""


def test_manage_filters_and_search(h):
    corrected(h)
    good(h)
    m = manager(h)
    m.status_filter.setCurrentIndex(m.status_filter.findData("confirmed"))
    shown = [m.records[i].ja for i in range(2) if not m.table.isRowHidden(i)]
    assert shown == [OTHER[0]]
    m.status_filter.setCurrentIndex(0)
    m.search.setText("village")  # in MINE
    shown = [m.records[i].ja for i in range(2) if not m.table.isRowHidden(i)]
    assert shown == [OCR[0]]


def test_manage_delete_good_asks_yes_no(h, monkeypatch, typed_confirm):
    good(h)
    m = manager(h)
    yes(monkeypatch)
    select(m, OTHER[0])
    m.delete_btn.click()
    assert typed_confirm.shown == [] and h.lens.tl_records.all() == []


@pytest.mark.parametrize("answer", [None, "delet"])
def test_manage_delete_correction_cancelled(h, typed_confirm, answer):
    corrected(h)
    m = manager(h)
    typed_confirm.answer = answer
    select(m, OCR[0])
    m.delete_btn.click()
    assert "1 of them is corrected translation" in typed_confirm.shown[0][1]
    assert h.lens.tl_records.get(OCR[0]).en == MINE and h.w.english == MINE


def test_manage_delete_correction_typed_shows_deepl(h, typed_confirm):
    corrected(h)
    m = manager(h)
    select(m, OCR[0])
    m.delete_btn.click()
    assert h.lens.tl_records.all() == []
    assert h.w.english == DEEPL and h.lens._tl_kind == "deepl"  # the window follows
    assert "Translations: none" in h.w.data_label.full_text()


def test_manage_delete_keeps_favorites(h, monkeypatch, typed_confirm):
    corrected(h)
    h.favorite(True)
    good(h)
    m = manager(h)
    asked = yes(monkeypatch)
    tick(m, OCR[0], OTHER[0])
    m.delete_btn.click()
    assert h.lens.tl_records.get(OCR[0]) is not None  # favorite: kept
    assert h.lens.tl_records.get(OTHER[0]) is None
    assert typed_confirm.shown == []  # the only correction was a favorite's
    assert any("used by a favorite" in a for a in asked)


def test_manage_delete_only_favorites_explains(h, monkeypatch):
    corrected(h)
    h.favorite(True)
    m = manager(h)
    asked = yes(monkeypatch)
    select(m, OCR[0])
    m.delete_btn.click()
    assert h.lens.tl_records.get(OCR[0]) is not None and "Remove the star" in asked[-1]


# ---------- Clear all and Settings
def clear_all(h):
    hw = history(h)
    btn = next(b for b in hw.findChildren(QPushButton) if b.text() == "Clear all…")
    btn.click()
    h.pump()


def test_clear_all_deletes_translations_but_favorites(h, monkeypatch, typed_confirm):
    corrected(h)
    edit_tl(h, MINE, name="Ruruka")
    h.favorite(True)
    corrected(h, "c2", OTHER, "OTHER MINE")
    h.capture("c3", "リリカ", ["三つ目。"])
    settle(h)
    edit_tl(h, name="Ririka")
    yes(monkeypatch)
    clear_all(h)
    assert "corrected translation" in typed_confirm.shown[0][1]
    assert [r.ja for r in h.lens.tl_records.all()] == [OCR[0]]
    assert h.lens.tl_records.name(SPK) == "Ruruka"  # a favorite's speaker
    assert h.lens.tl_records.name("リリカ") is None
    assert h.lens.translation.cached(OTHER[0]) is not None  # the DeepL cache stays


def test_clear_all_cancelled_keeps_translations(h, typed_confirm):
    corrected(h)
    typed_confirm.answer = None
    clear_all(h)
    assert h.lens.tl_records.get(OCR[0]) is not None


def test_settings_delete_translation_data(h, monkeypatch, typed_confirm):
    corrected(h)
    good(h)
    h.lens.open_settings()
    sw = h.lens._settings_window
    sw.tl_delete_btn.click()
    h.pump()
    assert typed_confirm.shown and typed_confirm.shown[0][2]
    assert h.lens.tl_records.all() == [] and len(h.lens.history.list()) == 2
    assert h.w.english == DEEPL  # the window shows DeepL's for its text now


def test_settings_delete_only_good_asks_yes_no(h, monkeypatch, typed_confirm):
    good(h)
    h.lens.open_settings()
    yes(monkeypatch)
    h.lens._settings_window.tl_delete_btn.click()
    assert typed_confirm.shown == [] and h.lens.tl_records.all() == []


# ---------- Manage OCR data changing a Japanese text
@pytest.mark.parametrize("choice", ["keep", "deepl", None])
def test_manage_ocr_answer_edit_asks_to_keep_the_translation(h, monkeypatch, choice):
    corrected(h)
    sid = h.lens._sample_id
    import jisho_lens.app as appmod

    asked = []
    monkeypatch.setattr(appmod, "ask_keep_translation",
                        lambda parent, english: (asked.append(english), choice)[1])
    h.manage_edit(sid, ["村長の家に寄るぞ。"])
    assert asked == [MINE]
    new = h.lens.tl_records.get("村長の家に寄るぞ。")
    assert (new is not None and new.en == MINE) == (choice == "keep")
    assert h.lens.tl_records.get(OCR[0]).en == MINE  # the old text keeps its own


def test_tray_menu_has_manage_translation_data(h):
    actions = [a.text() for a in h.lens.tray.contextMenu().actions()]
    assert "Manage translation data…" in actions
    time.sleep(0)


# ---------- the original OCR reading and the Japanese column's changes
FIXED = "村長の家に寄るぞ。"
RED, GREEN = "line-through", "#24552e"


def japanese_cell(h, ja):
    m = manager(h)
    return m.table.item(row_of(m, ja), 1).data(Qt.ItemDataRole.UserRole + 10)


def keep_answer(monkeypatch, choice):
    import jisho_lens.app as appmod

    monkeypatch.setattr(appmod, "ask_keep_translation", lambda parent, english: choice)


def test_inline_diff():
    from jisho_lens.ui.pack_review import inline_diff_html

    assert inline_diff_html("寄るぞ", "寄るぞ") == "寄るぞ"
    assert inline_diff_html("", "寄るぞ") == "寄るぞ"
    html = inline_diff_html("寄るそ", "寄るぞ")
    assert RED in html and GREEN in html and "そ" in html and "ぞ" in html


def test_case1_translation_first_then_japanese_kept(h, monkeypatch):
    corrected(h)  # corrected translation of what OCR read
    keep_answer(monkeypatch, "keep")
    h.edit([FIXED])
    rec = h.lens.tl_records.get(FIXED)
    assert rec.en == MINE and rec.ocr_text == OCR[0] and rec.japanese_corrected
    cell = japanese_cell(h, FIXED)
    assert RED in cell and GREEN in cell
    old = japanese_cell(h, OCR[0])  # the old text's record: nothing was corrected
    assert RED not in old and GREEN not in old


def test_case1_without_ocr_data_uses_the_capture(tmp_path, monkeypatch):
    with AppHarness(tmp_path, collect="no", key=KEY_FREE,
                    deepl=FakeDeepL(english=DEEPL)) as h:
        corrected(h)
        keep_answer(monkeypatch, "keep")
        h.edit([FIXED])
        assert h.lens.tl_records.get(FIXED).ocr_text == OCR[0]


def test_case2_japanese_first_then_translation(h, monkeypatch):
    h.capture("c1", SPK, OCR)
    settle(h)
    yes(monkeypatch)
    h.edit([FIXED])  # the Japanese corrected first (DeepL asked again)
    settle(h)
    edit_tl(h, MINE)
    rec = h.lens.tl_records.get(FIXED)
    assert rec.ocr_text == OCR[0] and rec.ocr_speaker == SPK
    assert GREEN in japanese_cell(h, FIXED)


def test_case2_after_choosing_ask_deepl(h, monkeypatch):
    corrected(h)
    keep_answer(monkeypatch, "deepl")
    h.edit([FIXED])
    settle(h)
    assert h.lens.tl_records.get(FIXED) is None  # nothing stored yet
    edit_tl(h, "LATER")  # corrected later: the reading comes from the OCR data
    assert h.lens.tl_records.get(FIXED).ocr_text == OCR[0]


def test_case2_without_ocr_data_stores_nothing(tmp_path, monkeypatch):
    with AppHarness(tmp_path, collect="no", key=KEY_FREE,
                    deepl=FakeDeepL(english=DEEPL)) as h:
        h.capture("c1", SPK, OCR)
        settle(h)
        yes(monkeypatch)
        h.edit([FIXED])
        settle(h)
        edit_tl(h, MINE)
        rec = h.lens.tl_records.get(FIXED)
        assert rec.ocr_text == "" and not rec.japanese_corrected


def test_never_corrected_has_no_highlight(h):
    corrected(h)
    rec = h.lens.tl_records.get(OCR[0])
    assert rec.ocr_text == "" and not rec.japanese_corrected
    cell = japanese_cell(h, OCR[0])
    assert RED not in cell and GREEN not in cell


def test_good_translation_after_a_japanese_fix(h, monkeypatch):
    h.capture("c1", SPK, OCR)
    settle(h)
    yes(monkeypatch)
    h.edit([FIXED])
    settle(h)
    h.w.tl_confirm_btn.click()  # ✓
    assert h.lens.tl_records.get(FIXED).ocr_text == OCR[0]


def test_speaker_fix_is_highlighted(h, monkeypatch):
    h.capture("c1", SPK, OCR)
    settle(h)
    h.edit(speaker="リリカ")  # only the name corrected
    edit_tl(h, MINE)
    rec = h.lens.tl_records.get(OCR[0])
    assert rec.ocr_speaker == SPK and rec.speaker == "リリカ" and rec.japanese_corrected
    assert RED in japanese_cell(h, OCR[0])


def test_manage_ocr_edit_keep_stores_the_reading(h, monkeypatch):
    corrected(h)
    sid = h.lens._sample_id
    keep_answer(monkeypatch, "keep")
    h.manage_edit(sid, [FIXED])
    assert h.lens.tl_records.get(FIXED).ocr_text == OCR[0]


def test_reading_kept_when_the_record_is_saved_again(h, monkeypatch):
    h.capture("c1", SPK, OCR)
    settle(h)
    yes(monkeypatch)
    h.edit([FIXED])
    settle(h)
    edit_tl(h, MINE)
    m = manager(h)
    select(m, FIXED)
    scripted_edit(monkeypatch, lambda d: d.editor.setPlainText("AGAIN"))
    m.edit_btn.click()  # saved from Manage: the stored reading stays
    rec = h.lens.tl_records.get(FIXED)
    assert rec.en == "AGAIN" and rec.ocr_text == OCR[0]


def test_old_records_without_the_field_load(tmp_path):
    import json

    from jisho_lens.core.translation import TranslationStore

    (tmp_path / "records.json").write_text(json.dumps({"format": 1, "records": {
        "a": {"ja": "寄るぞ", "en": "A", "source": "edited"}}}), encoding="utf-8")
    rec = TranslationStore(tmp_path).get("寄るぞ")
    assert rec.ocr_text == "" and not rec.japanese_corrected


# ---------- the original DeepL translation a correction was made from
def translation_cell(h, ja):
    m = manager(h)
    return m.table.item(row_of(m, ja), 2).data(Qt.ItemDataRole.UserRole + 10)


def test_keep_after_japanese_edit_keeps_the_real_original(h, monkeypatch):
    corrected(h)  # DeepL's translation of the old text: DEEPL; yours: MINE
    keep_answer(monkeypatch, "keep")
    h.edit([FIXED])
    rec = h.lens.tl_records.get(FIXED)
    assert rec.en == MINE and rec.is_fix and rec.deepl == DEEPL
    cell = translation_cell(h, FIXED)
    assert "DeepL:" in cell and "Yours:" in cell  # still shown as a correction of DEEPL
    assert "not cached" not in cell
    assert h.lens.translation.cached(FIXED) is None  # DeepL wasn't asked for the new text


def test_undo_fix_after_keep_shows_the_old_texts_deepl(h, monkeypatch):
    corrected(h)
    keep_answer(monkeypatch, "keep")
    h.edit([FIXED])
    calls = len(h.lens.translation._http.calls)
    h.w.tl_undo_btn.click()
    h.pump()
    assert h.w.english == DEEPL and h.lens._tl_undone
    assert len(h.lens.translation._http.calls) == calls  # no new DeepL request
    h.w.tl_redo_btn.click()
    assert h.w.english == MINE


def test_save_undo_after_keep_keeps_the_original(h, monkeypatch):
    corrected(h)
    keep_answer(monkeypatch, "keep")
    h.edit([FIXED])
    h.w.tl_undo_btn.click()
    h.w.tl_confirm_btn.click()  # Save Undo
    rec = h.lens.tl_records.get(FIXED)
    assert rec.en == DEEPL and not rec.is_fix and rec.deepl == DEEPL


def test_edit_back_to_the_original_is_no_fix(h, monkeypatch):
    corrected(h)
    keep_answer(monkeypatch, "keep")
    h.edit([FIXED])
    edit_tl(h, DEEPL)  # the old text's DeepL: no correction any more
    assert h.lens.tl_records.get(FIXED) is None and "same as DeepL" in h.status


def test_original_carries_through_two_japanese_edits(h, monkeypatch):
    corrected(h)
    keep_answer(monkeypatch, "keep")
    h.edit([FIXED])
    h.edit(["村長の家に寄るぞ！"])
    rec = h.lens.tl_records.get("村長の家に寄るぞ！")
    assert rec.en == MINE and rec.deepl == DEEPL


def test_edit_translation_stores_deepls(h):
    corrected(h)
    assert h.lens.tl_records.get(OCR[0]).deepl == DEEPL
    edit_tl(h, "SECOND")  # saved again: the original stays
    assert h.lens.tl_records.get(OCR[0]).deepl == DEEPL


def test_ask_deepl_after_japanese_edit_is_unchanged(h, monkeypatch):
    corrected(h)
    keep_answer(monkeypatch, "deepl")
    h.lens.translation._http.english = "NEW DEEPL"
    h.edit([FIXED])
    settle(h)
    assert h.w.english == "NEW DEEPL" and h.lens.tl_records.get(FIXED) is None


def test_manage_ocr_keep_stores_the_original(h, monkeypatch):
    corrected(h)
    keep_answer(monkeypatch, "keep")
    h.manage_edit(h.lens._sample_id, [FIXED])
    assert h.lens.tl_records.get(FIXED).deepl == DEEPL


def test_records_without_an_original_use_the_cache(tmp_path):
    import json

    from jisho_lens.core.translation import TranslationStore

    (tmp_path / "records.json").write_text(json.dumps({"format": 1, "records": {
        "a": {"ja": "寄るぞ", "en": "A", "source": "edited"}}}), encoding="utf-8")
    assert TranslationStore(tmp_path).get("寄るぞ").deepl == ""
