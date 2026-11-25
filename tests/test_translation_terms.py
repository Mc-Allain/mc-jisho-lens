"""Remembered term fixes: the store, DeepL's glossary (a fake DeepL; nothing is sent to
DeepL), the cache following the terms, and the window (Remember term…, Settings)."""

import sys
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QDialog, QMessageBox

sys.path.insert(0, str(Path(__file__).parent))
from app_harness import AppHarness  # noqa: E402
from test_translation_core import KEY_FREE, FakeDeepL  # noqa: E402
from test_translation_records import edit_tl, settle  # noqa: E402

from jisho_lens.core.translation import (  # noqa: E402
    DeepLCache,
    DeepLProvider,
    MemoryKeyStore,
    TranslationService,
)
from jisho_lens.core.translation.terms import TermStore, clean  # noqa: E402

SPK = "ルルカ"
JA = ["キボの家に寄るぞ。"]
DEEPL = "Let's stop by Hope's house!"
MINE = "Let's stop by Kibo's house!"


# ---------- the store
def test_add_replace_remove_and_entries(tmp_path):
    s = TermStore(tmp_path, starter=False)
    assert s.entries() == "" and s.entries_hash() == ""
    s.add(" キボ ", "Kibo", "Azur Promilia JP")
    s.add("アニマ", "Anima\tX")  # a tab can't be in a glossary entry; no category
    assert s.entries() == "アニマ\tAnima X\nキボ\tKibo"
    first = s.entries_hash()
    s.add("キボ", "Kibou", "Azur Promilia JP")  # same term and category: the English changes
    assert s.entries_hash() != first and len(s.all()) == 2
    assert TermStore(tmp_path, starter=False).entries() == s.entries()  # kept on disk
    assert s.remove("アニマ") and not s.remove("アニマ")
    with pytest.raises(ValueError):
        s.add("  ", "Kibo")
    assert clean("a\n b\tc") == "a b c"


def test_terms_are_independent_of_corrections(tmp_path):
    s = TermStore(tmp_path, starter=False)
    s.add("キボ", "Kibo")
    assert not hasattr(s, "prune")  # nothing removes a term but you
    assert TermStore(tmp_path, starter=False).entries() == "キボ\tKibo"


def test_categories_on_off_and_ranking(tmp_path):
    s = TermStore(tmp_path, starter=False)
    s.add("キボ", "Kibo", "Azur Promilia JP")
    s.add("キボ", "Hope", "Other game")
    s.add("アニマ", "Anima", "Other game")
    assert s.categories() == [("Azur Promilia JP", True), ("Other game", True)]
    assert s.entries() == "アニマ\tAnima\nキボ\tKibo"  # the higher-ranked category wins
    assert s.overridden() == {("Other game", "キボ")}
    s.move("Other game", -1)  # rank it higher
    assert s.entries() == "アニマ\tAnima\nキボ\tHope"
    s.set_on("Other game", False)  # its terms aren't used at all
    assert s.entries() == "キボ\tKibo" and s.overridden() == set()
    again = TermStore(tmp_path, starter=False)  # ranking and on/off are kept
    assert again.categories() == [("Other game", False), ("Azur Promilia JP", True)]


def test_emptied_category_keeps_its_place(tmp_path):
    s = TermStore(tmp_path, starter=False)
    s.add("キボ", "Kibo", "A")
    s.add("アニマ", "Anima", "B")
    s.set_on("A", False)
    s.remove("キボ", "A")
    assert s.categories() == [("B", True)]  # not listed while empty
    s.add("キボ", "Kibo", "A")
    assert s.categories() == [("A", False), ("B", True)]  # back where it was, still off


def test_update_a_term(tmp_path):
    s = TermStore(tmp_path, starter=False)
    term = s.add("キボ", "Kibo", "A")
    s.update(term, "キボウ", "Kibou", "B")
    assert [(t.ja, t.en, t.category) for t in s.all()] == [("キボウ", "Kibou", "B")]
    with pytest.raises(ValueError):
        s.update(s.all()[0], "", "x", "B")
    assert [(t.ja, t.en) for t in s.all()] == [("キボウ", "Kibou")]  # nothing lost


def test_older_file_terms_get_no_category(tmp_path):
    import json

    (tmp_path / "terms.json").write_text(json.dumps({"format": 1, "terms": [
        {"ja": "キボ", "en": "Kibo", "records": ["x"]}]}), encoding="utf-8")
    s = TermStore(tmp_path, starter=False)
    assert [(t.ja, t.category) for t in s.all()] == [("キボ", "")]
    assert s.categories() == [("", True)] and s.entries() == "キボ\tKibo"


def test_damaged_file_starts_empty(tmp_path):
    (tmp_path / "terms.json").write_text("{nope", encoding="utf-8")
    s = TermStore(tmp_path, starter=False)
    assert s.all() == []
    s.add("キボ", "Kibo")
    assert TermStore(tmp_path, starter=False).entries() == "キボ\tKibo"


# ---------- DeepL's glossary
def test_glossary_calls():
    http = FakeDeepL(english=MINE)
    p = DeepLProvider(KEY_FREE, http=http)
    assert p.create_glossary("キボ\tKibo") == "g1"
    p.translate("キボ", "g1")
    p.delete_glossary("g1")
    (m1, path1, body1), (m2, path2, _b) = http.glossary_calls()
    assert (m1, path1) == ("POST", "glossaries")
    assert body1 == {"name": "mc-jisho-lens terms", "source_lang": "ja", "target_lang": "en",
                     "entries": "キボ\tKibo", "entries_format": "tsv"}
    assert (m2, path2) == ("DELETE", "glossaries/g1")
    assert http.translate_calls()[0]["glossary_id"] == "g1"
    p.translate("キボ")
    assert "glossary_id" not in http.translate_calls()[1]


@pytest.fixture
def qapp():
    return QCoreApplication.instance() or QCoreApplication([])


def service(tmp_path, http):
    terms = TermStore(tmp_path / "terms", starter=False)
    s = TranslationService(MemoryKeyStore(KEY_FREE), DeepLCache(tmp_path / "cache"),
                           http=http, terms=terms)
    out = []
    s.finished.connect(out.append)
    return s, terms, out


def wait(out, n):
    for _ in range(300):
        QCoreApplication.processEvents()
        if len(out) >= n:
            return
        time.sleep(0.01)
    raise AssertionError("no answer")


def test_no_terms_no_glossary(qapp, tmp_path):
    http = FakeDeepL()
    s, _terms, out = service(tmp_path, http)
    s.request("寄るぞ")
    wait(out, 1)
    assert http.glossary_calls() == [] and "glossary_id" not in http.translate_calls()[0]


def test_glossary_uploaded_once_and_again_when_terms_change(qapp, tmp_path):
    http = FakeDeepL(english=MINE)
    s, terms, out = service(tmp_path, http)
    terms.add("キボ", "Kibo")
    s.request("キボの家")
    s.request("キボが来た")
    wait(out, 2)
    assert [c[:2] for c in http.glossary_calls()] == [("POST", "glossaries")]  # once
    assert all(b["glossary_id"] == "g1" for b in http.translate_calls())
    terms.add("アニマ", "Anima")
    s.request("アニマだ")
    wait(out, 3)
    assert [c[:2] for c in http.glossary_calls()] == [
        ("POST", "glossaries"), ("DELETE", "glossaries/g1"), ("POST", "glossaries")]
    assert http.translate_calls()[-1]["glossary_id"] == "g2"
    for t in terms.all():
        terms.remove(t.ja)
    s.request("最後の文")
    wait(out, 4)
    assert http.glossary_calls()[-1][:2] == ("DELETE", "glossaries/g2")
    assert "glossary_id" not in http.translate_calls()[-1]


def test_cache_follows_the_terms(qapp, tmp_path):
    http = FakeDeepL(english=DEEPL)
    s, terms, out = service(tmp_path, http)
    s.request("キボの家")
    wait(out, 1)
    assert s.cached("キボの家") == DEEPL
    terms.add("キボ", "Kibo")
    assert s.cached("キボの家") is None  # translated again, with the term
    http.english = MINE
    s.request("キボの家")
    wait(out, 2)
    assert out[-1].english == MINE and not out[-1].cached and s.cached("キボの家") == MINE


def test_refused_glossary_translates_without_and_isnt_retried(qapp, tmp_path):
    http = FakeDeepL(english=DEEPL)
    http.glossary_status = 403
    s, terms, out = service(tmp_path, http)
    terms.add("キボ", "Kibo")
    s.request("一")
    s.request("二")
    wait(out, 2)
    assert all(o.english == DEEPL for o in out)  # still translated
    assert len(http.glossary_calls()) == 1  # not tried for every text
    terms.add("アニマ", "Anima")  # the terms changed: tried again
    s.request("三")
    wait(out, 3)
    assert len(http.glossary_calls()) == 2


# ---------- the window
@pytest.fixture
def h(tmp_path):
    with AppHarness(tmp_path, key=KEY_FREE, deepl=FakeDeepL(english=DEEPL)) as harness:
        harness.lens.settings.translation.show_japanese = True
        yield harness


def translated(h):
    h.capture("c1", SPK, JA)
    settle(h)


def add_form(monkeypatch, ja, en, category="", accept=True):
    from jisho_lens.ui.terms_dialog import TermForm

    seen = []

    def run(form):
        seen.append(form.category.currentText())  # the suggested category
        form.ja.setText(ja)
        form.en.setText(en)
        form.category.setEditText(category)
        seen.append((form.save_btn.isEnabled(), form.warning.text()))
        if accept and form.save_btn.isEnabled():
            form.save_btn.click()
        else:
            form.reject()
        return form.result()

    monkeypatch.setattr(TermForm, "exec", run)
    return seen


def test_button_for_any_translation_shown(h):
    translated(h)
    assert not h.w.tl_term_btn.isHidden()  # DeepL's translation too
    assert h.w.tl_term_btn.text() == "Add to glossary…"
    h.w.tl_confirm_btn.click()
    assert not h.w.tl_term_btn.isHidden()
    edit_tl(h, MINE)
    h.w.tl_undo_btn.click()
    assert h.w.tl_term_btn.isHidden()  # looking at DeepL's after Undo Fix
    h.w.tl_redo_btn.click()
    h.w.edit_tl_btn.click()
    assert h.w.tl_term_btn.isHidden()  # editing: only Save Edit / Cancel
    h.w.tl_cancel_btn.click()
    assert not h.w.tl_term_btn.isHidden()


def test_add_to_glossary_from_the_window(h, monkeypatch):
    translated(h)
    seen = add_form(monkeypatch, "キボ", "Kibo", "Azur Promilia JP")
    h.w.tl_term_btn.click()
    assert seen[1] == (True, "")
    terms = h.lens.translation.terms
    assert [(t.ja, t.en, t.category) for t in terms.all()] == [
        ("キボ", "Kibo", "Azur Promilia JP")]
    assert "Added to glossary" in h.status
    seen = add_form(monkeypatch, "アニマ", "Anima", "Azur Promilia JP", accept=False)
    h.w.tl_term_btn.click()
    assert seen[0] == "Azur Promilia JP"  # the category used last is suggested


@pytest.mark.parametrize("ja,en,ok", [("アニマ", "Anima", False), ("", "Kibo", False),
                                      ("キボ", "", False), ("キボ", "Anything", True)])
def test_window_form_needs_the_term_in_the_text(h, monkeypatch, ja, en, ok):
    translated(h)
    seen = add_form(monkeypatch, ja, en, accept=False)
    h.w.tl_term_btn.click()
    assert seen[1][0] is ok
    if ja == "アニマ":
        assert "isn't in the text" in seen[1][1]


def test_term_stays_when_its_correction_goes(h, monkeypatch, typed_confirm):
    translated(h)
    edit_tl(h, MINE)
    add_form(monkeypatch, "キボ", "Kibo")
    h.w.tl_term_btn.click()
    edit_tl(h, "Let's stop by Hope's place!")
    h.lens.open_translation_manager()
    h.pump()
    m = h.lens._tl_manager
    m.table.selectRow(0)
    m.delete_btn.click()
    assert h.lens.translation.terms.entries() == "キボ\tKibo"


def test_next_translations_use_the_glossary(h, monkeypatch):
    translated(h)
    add_form(monkeypatch, "キボ", "Kibo")
    h.w.tl_term_btn.click()
    http = h.lens.translation._http
    h.capture("c2", SPK, ["キボが来た。"])
    settle(h)
    assert http.translate_calls()[-1]["glossary_id"] == "g1"


# ---------- Settings → Glossary…
def glossary(h, monkeypatch, steps):
    from jisho_lens.ui.terms_dialog import GlossaryDialog

    def run(dialog):
        steps(dialog)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(GlossaryDialog, "exec", run)
    h.lens.open_settings()
    assert h.lens._settings_window.terms_btn.text() == "Glossary…"
    h.lens._settings_window.terms_btn.click()


def test_settings_add_edit_delete(h, monkeypatch):
    def steps(d):
        add_form(monkeypatch, "キボ", "Kibo", "Azur Promilia JP")
        d.add_btn.click()
        assert d.table.rowCount() == 1 and d.table.item(0, 2).text() == "Azur Promilia JP"
        add_form(monkeypatch, "キボ", "Hope", "Azur Promilia JP")
        d.table.selectRow(0)
        d.edit_btn.click()
        assert d.table.item(0, 1).text() == "Hope"
        monkeypatch.setattr(QMessageBox, "question",
                            staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
        d.table.selectRow(0)
        d.delete_btn.click()
        assert d.table.rowCount() == 0

    glossary(h, monkeypatch, steps)
    assert h.lens.translation.terms.all() == []


def test_settings_add_without_any_text(h, monkeypatch):
    def steps(d):
        seen = add_form(monkeypatch, "アニマ", "Anima")  # no text on screen needed here
        d.add_btn.click()
        assert seen[1] == (True, "")

    glossary(h, monkeypatch, steps)
    assert h.lens.translation.terms.entries() == "アニマ\tAnima"


def test_settings_categories_tick_and_rank(h, monkeypatch):
    from PySide6.QtCore import Qt

    terms = h.lens.translation.terms
    terms.add("キボ", "Kibo", "Azur Promilia JP")
    terms.add("キボ", "Hope", "Other game")

    def steps(d):
        assert [d.cats.item(i).text() for i in range(d.cats.count())] == [
            "Azur Promilia JP (1)", "Other game (1)"]
        grey = d.table.item(1, 1).foreground().color().name()
        assert grey == "#6f7580"  # Hope: same term, lower-ranked: not used
        d.cats.setCurrentRow(1)
        d.up_btn.click()  # rank Other game higher
        assert terms.entries() == "キボ\tHope"
        d.cats.item(0).setCheckState(Qt.CheckState.Unchecked)  # turn Other game off
        assert terms.entries() == "キボ\tKibo"

    glossary(h, monkeypatch, steps)


def test_settings_search_and_filter(h, monkeypatch):
    terms = h.lens.translation.terms
    terms.add("キボ", "Kibo", "A")
    terms.add("アニマ", "Anima", "B")

    def steps(d):
        d.search.setText("anim")
        shown = [d.table.item(i, 0).text() for i in range(d.table.rowCount())
                 if not d.table.isRowHidden(i)]
        assert shown == ["アニマ"]
        d.search.setText("")
        d.filter.setCurrentIndex(d.filter.findData("A"))
        shown = [d.table.item(i, 0).text() for i in range(d.table.rowCount())
                 if not d.table.isRowHidden(i)]
        assert shown == ["キボ"]

    glossary(h, monkeypatch, steps)


# ---------- the starting list (Azur Promilia JP)
def test_starting_list_added_once(tmp_path):
    from jisho_lens.core.translation.terms import STARTER, STARTER_CATEGORY

    s = TermStore(tmp_path)
    got = {(t.ja, t.en) for t in s.all() if t.category == STARTER_CATEGORY}
    assert got == set(STARTER) and ("キボ", "Kibo") in got
    assert s.categories() == [(STARTER_CATEGORY, True)]
    s.remove("キボ", STARTER_CATEGORY)  # deleted: it doesn't come back
    again = TermStore(tmp_path)
    assert all(t.ja != "キボ" for t in again.all())


def test_starting_list_keeps_your_english(tmp_path):
    from jisho_lens.core.translation.terms import STARTER_CATEGORY

    s = TermStore(tmp_path, starter=False)
    s.add("キボ", "Kibou", STARTER_CATEGORY)
    s.add("アニマ", "Anima")
    again = TermStore(tmp_path)  # the list arrives with an update of the app
    terms = {(t.ja, t.category): t.en for t in again.all()}
    assert terms[("キボ", STARTER_CATEGORY)] == "Kibou"  # yours stays
    assert terms[("プロミリア", STARTER_CATEGORY)] == "Promilia"
    assert terms[("アニマ", "")] == "Anima"
