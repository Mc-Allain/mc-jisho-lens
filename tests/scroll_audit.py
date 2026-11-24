"""Every scroll area of every window: does its scrollbar track have the colour of the area
it sits in? Used by tests/test_scrollbar_colours.py (and runnable on its own)."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractScrollArea, QApplication, QDialog


def _colour(img, x, y):
    return img.pixelColor(max(0, x), max(0, y)).name()


def audit(window, label: str) -> list[tuple[str, str, str]]:
    """(name, content colour, track colour) for each visible scroll area in `window`,
    with its vertical scrollbar forced on (an area that doesn't scroll now may later)."""
    areas = [a for a in window.findChildren(QAbstractScrollArea) if a.isVisible()]
    if isinstance(window, QAbstractScrollArea):
        areas.insert(0, window)
    policies = []
    for a in areas:
        policies.append((a, a.verticalScrollBarPolicy()))
        a.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
    for _ in range(5):
        QApplication.processEvents()
    img = window.grab().toImage()
    out = []
    for a in areas:
        bar = a.verticalScrollBar()
        if not bar.isVisible() or bar.height() < 30:
            continue
        b = bar.mapTo(window, bar.rect().bottomLeft())
        # the track: next to the handle's bottom end of the groove (the handle is at the top)
        track = _colour(img, b.x() + 1, b.y() - 3)
        vp = a.viewport()
        v = vp.mapTo(window, vp.rect().bottomRight())
        content = _colour(img, v.x() - 3, v.y() - 3)  # an empty corner of the content
        name = f"{label}: {type(a).__name__}" + (f"#{a.objectName()}" if a.objectName()
                                                   else "")
        out.append((name, content, track))
    for a, policy in policies:
        a.setVerticalScrollBarPolicy(policy)
    return out


def all_windows(h) -> list[tuple[str, str, str]]:
    """Open every window and dialog of the app (a harness with some data) and audit them."""
    from jisho_lens.core.ocr_data import review_export
    from jisho_lens.ui import data_manager, translation_manager
    from jisho_lens.ui.merge_list import MergeListDialog
    from jisho_lens.ui.pack_review import PackReviewDialog

    w = h.w
    results = audit(w, "text window")
    w.edit_btn.click()
    results += audit(w, "text window, editing the Japanese")
    w.cancel_edit_btn.click()
    if not w.edit_tl_btn.isHidden():
        w.edit_tl_btn.click()
        results += audit(w, "text window, editing the translation")
        w.tl_cancel_btn.click()
    h.lens.open_settings()
    results += audit(h.lens._settings_window, "Settings")
    h.lens.open_history()
    results += audit(h.lens._history_window, "History")
    h.lens.open_data_manager()
    dm = h.lens._data_manager
    results += audit(dm, "Manage OCR data")
    h.lens.open_translation_manager()
    tm = h.lens._tl_manager
    results += audit(tm, "Manage translation data")

    def run(label):
        def exec_(dialog):
            dialog.show()
            results.extend(audit(dialog, label))
            return QDialog.DialogCode.Rejected
        return exec_

    original = (data_manager.EditAnswersDialog.exec,
                translation_manager.EditTranslationsDialog.exec)
    data_manager.EditAnswersDialog.exec = run("Edit answers")
    translation_manager.EditTranslationsDialog.exec = run("Edit translations")
    try:
        dm.table.selectRow(0)
        dm.edit_btn.click()
        tm.table.selectRow(0)
        tm.edit_btn.click()
    finally:
        (data_manager.EditAnswersDialog.exec,
         translation_manager.EditTranslationsDialog.exec) = original
    review = PackReviewDialog(review_export(h.lens.ocr_data), "export")
    review.show()
    results += audit(review, "Export review")
    review.close()
    merge = MergeListDialog()
    merge.show()
    results += audit(merge, "Merge packs list")
    merge.close()
    from jisho_lens.ui.corrections_dialog import CorrectionsDialog

    corr = CorrectionsDialog(h.lens.corrections)
    corr.show()
    results += audit(corr, "Learned corrections")
    corr.close()
    return results
