"""Glossary packs: export (versions, history log), import (review, choices, source pack,
partial), merge (newest first, removed, counts), and refusing other files."""

import json
import zipfile

import pytest

from jisho_lens.core.ocr_data.packs import DIFFERS, NEW, REMOVED, SAME, USE_THEIRS, PackError
from jisho_lens.core.translation import glossary_packs as gp
from jisho_lens.core.translation.terms import TermStore

CAT = "Azur Promilia JP"


def person(tmp, name, terms, contributor="c0ffee00"):
    s = TermStore(tmp / name, starter=False, contributor=lambda: contributor)
    for ja, en, *cat in terms:
        s.add(ja, en, cat[0] if cat else CAT)
    return s


def export(store, tmp, name, file=None):
    path = tmp / (file or f"{name}.zip")
    gp.apply_export(store, gp.review_export(store), path, name)
    return gp.read_glossary_pack(path)


# ---------- export
def test_export_and_read_back(tmp_path):
    kai = person(tmp_path, "kai", [("キボ", "Kibo"), ("アニマ", "Anima", "")])
    pack = export(kai, tmp_path, "KaiGL")
    assert pack.label == "KaiGL v1" and pack.info.contributor == "c0ffee00"
    assert {(t.ja, t.en, t.category) for t in pack.samples.values()} == {
        ("キボ", "Kibo", CAT), ("アニマ", "Anima", "")}
    assert pack.info.log[0].action == "exported" and pack.info.log[0].samples == 2


def test_version_goes_up_only_when_something_changed(tmp_path):
    kai = person(tmp_path, "kai", [("キボ", "Kibo")])
    assert export(kai, tmp_path, "KaiGL", "a.zip").label == "KaiGL v1"
    assert export(kai, tmp_path, "KaiGL", "b.zip").label == "KaiGL v1"  # unchanged
    kai.add("アニマ", "Anima", CAT)
    p3 = export(kai, tmp_path, "KaiGL", "c.zip")
    assert p3.label == "KaiGL v2" and "1 new" in p3.info.log[0].changes
    assert [e.version for e in p3.info.log] == [2, 1]


def test_export_only_ticked_rows(tmp_path):
    kai = person(tmp_path, "kai", [("キボ", "Kibo"), ("アニマ", "Anima")])
    rows = gp.review_export(kai)
    rows[0].include = False
    gp.apply_export(kai, rows, tmp_path / "x.zip", "KaiGL")
    assert len(gp.read_glossary_pack(tmp_path / "x.zip").samples) == 1
    for r in rows:
        r.include = False
    with pytest.raises(PackError):
        gp.apply_export(kai, rows, tmp_path / "y.zip", "KaiGL")


# ---------- reading other files
def test_ocr_pack_and_junk_are_refused(tmp_path):
    ocr = tmp_path / "ocr.zip"
    with zipfile.ZipFile(ocr, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format": "jisho-lens-ocr-pack"}))
        zf.writestr("samples/" + "a" * 64 + ".json", "{}")
    with pytest.raises(PackError, match="OCR data pack"):
        gp.read_glossary_pack(ocr)
    (tmp_path / "junk.zip").write_bytes(b"not a zip")
    with pytest.raises(PackError, match="damaged"):
        gp.read_glossary_pack(tmp_path / "junk.zip")
    odd = tmp_path / "odd.zip"
    with zipfile.ZipFile(odd, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format": gp.PACK_FORMAT, "version": 1}))
        zf.writestr("glossary.json", "{}")
        zf.writestr("evil.exe", "x")
    with pytest.raises(PackError, match="unexpected files"):
        gp.read_glossary_pack(odd)


def test_newer_format_is_refused(tmp_path):
    p = tmp_path / "new.zip"
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format": gp.PACK_FORMAT, "version": 99}))
        zf.writestr("glossary.json", json.dumps({"terms": []}))
    with pytest.raises(PackError, match="newer"):
        gp.read_glossary_pack(p)


# ---------- import
def test_import_review_and_choices(tmp_path):
    kai = person(tmp_path, "kai", [("キボ", "Kibo"), ("アニマ", "Anima"), ("ステラ", "Stella")])
    pack = export(kai, tmp_path, "KaiGL")
    me = person(tmp_path, "me", [("キボ", "Kibo"), ("アニマ", "Animus")], contributor="aaaa1111")
    rows = {r.sample.ja: r for r in gp.review_import(me, pack)}
    assert (rows["キボ"].status, rows["アニマ"].status, rows["ステラ"].status) == (
        SAME, DIFFERS, NEW)
    assert rows["アニマ"].before == "Animus" and not rows["キボ"].include
    rows["アニマ"].choice = USE_THEIRS
    result = gp.apply_import(me, list(rows.values()))
    assert (result.added, result.replaced) == (1, 1)
    got = {t.ja: t for t in me.all()}
    assert got["アニマ"].en == "Anima" and got["アニマ"].source_label == "KaiGL v1"
    assert got["ステラ"].contributor == "c0ffee00"  # who added it
    assert got["キボ"].source_label == "own data"  # yours already
    label, _uses, _own = me.using()
    assert label == "KaiGL v1 + own data"


def test_keep_mine_and_unticked(tmp_path):
    kai = person(tmp_path, "kai", [("キボ", "Kibo"), ("ステラ", "Stella")])
    pack = export(kai, tmp_path, "KaiGL")
    me = person(tmp_path, "me", [("キボ", "Hope")])
    rows = gp.review_import(me, pack)
    for r in rows:
        if r.status == NEW:
            r.include = False
    result = gp.apply_import(me, rows)  # キボ: Keep mine (the default)
    assert result.kept_mine == 1 and result.skipped == 1 and result.added == 0
    assert {t.ja: t.en for t in me.all()} == {"キボ": "Hope"}


def test_editing_or_deleting_an_imported_term_makes_the_pack_partial(tmp_path):
    kai = person(tmp_path, "kai", [("キボ", "Kibo"), ("ステラ", "Stella")])
    me = person(tmp_path, "me", [])
    gp.apply_import(me, gp.review_import(me, export(kai, tmp_path, "KaiGL")))
    assert me.using()[0] == "KaiGL v1"
    kibo = next(t for t in me.all() if t.ja == "キボ")
    me.update(kibo, "キボ", "Kibou", CAT)  # changed: yours now
    assert me.using()[0] == "KaiGL v1 (partial) + own data"
    me.remove("ステラ")
    me.remove("キボ")
    assert me.using()[0] == "no data yet"


# ---------- merge
def test_merge_two_packs(tmp_path):
    kai = person(tmp_path, "kai", [("キボ", "Kibo"), ("アニマ", "Anima")])
    mia = person(tmp_path, "mia", [("キボ", "Hope"), ("ステラ", "Stella")], "bbbb2222")
    a, b = export(kai, tmp_path, "KaiGL"), export(mia, tmp_path, "MiaGL")
    rows = gp.review_merge([a, b])
    kibo = next(r for r in rows if r.sample.ja == "キボ")
    assert kibo.status == DIFFERS and [x.truth for x in kibo.answers] == ["Kibo", "Hope"]
    kibo.choice = 1  # use Mia's
    me = person(tmp_path, "me", [])
    gp.apply_merge(me, rows, tmp_path / "Mix.zip", "MixGL")
    merged = gp.read_glossary_pack(tmp_path / "Mix.zip")
    assert {t.ja: t.en for t in merged.samples.values()} == {
        "キボ": "Hope", "アニマ": "Anima", "ステラ": "Stella"}
    names = {e.name for e in merged.info.log}
    assert names == {"MixGL", "KaiGL", "MiaGL"}


def test_merge_newest_first_and_removed(tmp_path):
    kai = person(tmp_path, "kai", [("キボ", "Kibo"), ("アニマ", "Anima")])
    v1 = export(kai, tmp_path, "KaiGL", "v1.zip")
    kai.remove("アニマ")
    kai.add("キボ", "Kibo!", CAT)
    v2 = export(kai, tmp_path, "KaiGL", "v2.zip")
    rows = {r.sample.ja: r for r in gp.review_merge([v1, v2])}
    assert rows["キボ"].answers[0].truth == "Kibo!"  # the newer version first
    assert rows["アニマ"].status == REMOVED and not rows["アニマ"].include
    assert rows["アニマ"].removed_in == "KaiGL v2"


def test_merge_pack_bringing_nothing_is_left_out_of_the_log(tmp_path):
    kai = person(tmp_path, "kai", [("キボ", "Kibo")])
    mia = person(tmp_path, "mia", [("キボ", "Kibo")], "bbbb2222")  # the same term and English
    a, b = export(kai, tmp_path, "KaiGL"), export(mia, tmp_path, "MiaGL")
    rows = gp.review_merge([a, b])
    me = person(tmp_path, "me", [])
    gp.apply_merge(me, rows, tmp_path / "Mix.zip", "MixGL")
    names = {e.name for e in gp.read_glossary_pack(tmp_path / "Mix.zip").info.log}
    assert names == {"MixGL", "KaiGL"}


def test_merge_stops_if_a_pack_changed(tmp_path):
    kai = person(tmp_path, "kai", [("キボ", "Kibo")])
    a = export(kai, tmp_path, "KaiGL")
    rows = gp.review_merge([a])
    a.path.write_bytes(a.path.read_bytes() + b" ")
    with pytest.raises(PackError, match="changed"):
        gp.apply_merge(kai, rows, tmp_path / "Mix.zip", "MixGL")


# ---------- the Glossary window's flows (real windows; dialogs scripted)
@pytest.fixture
def qt():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_review_windows_build_for_every_mode(qt, tmp_path):
    from jisho_lens.ui.pack_review import PackReviewDialog
    from jisho_lens.ui.terms_dialog import EXPORT_HEADERS, HEADERS, _term_cells

    kai = person(tmp_path, "kai", [("キボ", "Kibo"), ("アニマ", "Anima")])
    me = person(tmp_path, "me", [("キボ", "Hope")])
    pack = export(kai, tmp_path, "KaiGL")
    for rows, mode, extra in (
            (gp.review_export(kai), "export", {"headers": EXPORT_HEADERS,
                                               "cell_html": _term_cells}),
            (gp.review_import(me, pack), "import", {"headers": HEADERS, "packs": [pack]}),
            (gp.review_merge([pack]), "merge", {"packs": [pack]})):
        d = PackReviewDialog(rows, mode, show_images=False, learn_option=False, **extra)
        d.show()
        assert d.table.rowCount() == len(rows)
        d.close()


def window_with(qt, tmp_path, monkeypatch, terms):
    from PySide6.QtWidgets import QMessageBox

    from jisho_lens.ui.terms_dialog import GlossaryDialog

    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    store = person(tmp_path, "me", terms)
    return store, GlossaryDialog(store)


def accept_reviews(monkeypatch, step=lambda d: None):
    from PySide6.QtWidgets import QDialog

    from jisho_lens.ui.pack_review import PackReviewDialog

    def run(d):
        step(d)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(PackReviewDialog, "exec", run)


def test_export_flow(qt, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QInputDialog

    from jisho_lens.ui import terms_dialog

    store, w = window_with(qt, tmp_path, monkeypatch, [("キボ", "Kibo")])
    out = tmp_path / "out" / "MyGL-v1.zip"
    accept_reviews(monkeypatch)
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("MyGL", True)))
    monkeypatch.setattr("jisho_lens.ui.file_dialogs.save_file", lambda *a, **k: str(out))
    w.export_btn.click()
    assert gp.read_glossary_pack(out).label == "MyGL v1"
    assert terms_dialog.PACK_FILTER.startswith("Glossary pack")


def test_import_flow_with_use_theirs(qt, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from jisho_lens.core.ocr_data.packs import USE_THEIRS
    from jisho_lens.ui.pack_review import COL_CHOICE

    kai = person(tmp_path, "kai", [("キボ", "Kibo"), ("ステラ", "Stella")])
    pack = export(kai, tmp_path, "KaiGL")
    store, w = window_with(qt, tmp_path, monkeypatch, [("キボ", "Hope")])
    monkeypatch.setattr("jisho_lens.ui.file_dialogs.open_file", lambda *a, **k: str(pack.path))

    def choose_theirs(d):
        row = next(i for i, r in enumerate(d.rows) if r.status == DIFFERS)
        box = d.table.cellWidget(row, COL_CHOICE)
        assert [box.itemText(i) for i in range(box.count())] == ["Keep mine", "Use theirs"]
        box.setCurrentIndex(box.findData(USE_THEIRS))

    accept_reviews(monkeypatch, choose_theirs)
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: None))
    w.import_btn.click()
    assert {t.ja: t.en for t in store.all()} == {"キボ": "Kibo", "ステラ": "Stella"}
    assert "KaiGL v1" in w.using.text()
    assert {w.table.item(i, 3).text() for i in range(w.table.rowCount())} == {"KaiGL v1"}


def test_import_flow_refuses_an_ocr_pack(qt, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    ocr = tmp_path / "ocr.zip"
    with zipfile.ZipFile(ocr, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format": "jisho-lens-ocr-pack"}))
    store, w = window_with(qt, tmp_path, monkeypatch, [])
    warned = []
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda *a, **k: warned.append(a[2])))
    monkeypatch.setattr("jisho_lens.ui.file_dialogs.open_file", lambda *a, **k: str(ocr))
    w.import_btn.click()
    assert warned and "OCR data pack" in warned[0] and store.all() == []


def test_merge_flow(qt, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDialog, QInputDialog

    from jisho_lens.ui.merge_list import MergeListDialog

    a = export(person(tmp_path, "kai", [("キボ", "Kibo")]), tmp_path, "KaiGL")
    b = export(person(tmp_path, "mia", [("ステラ", "Stella")], "bbbb2222"), tmp_path, "MiaGL")
    store, w = window_with(qt, tmp_path, monkeypatch, [])
    out = tmp_path / "Mix.zip"
    monkeypatch.setattr("jisho_lens.ui.file_dialogs.open_files",
                        lambda *a2, **k: [str(a.path), str(b.path)])
    lists = []

    def list_step(d):
        lists.append([p.label for p in d.packs])
        d.merge_btn.click()
        return d.result() or QDialog.DialogCode.Accepted

    monkeypatch.setattr(MergeListDialog, "exec", list_step)
    accept_reviews(monkeypatch)
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a2, **k: ("MixGL", True)))
    monkeypatch.setattr("jisho_lens.ui.file_dialogs.save_file", lambda *a2, **k: str(out))
    w.merge_btn.click()
    assert lists == [["KaiGL v1", "MiaGL v1"]]
    merged = gp.read_glossary_pack(out)
    assert {t.ja for t in merged.samples.values()} == {"キボ", "ステラ"}
