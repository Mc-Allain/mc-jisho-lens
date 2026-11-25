"""The glossary: Japanese terms and your English for them, with a category. Settings →
Glossary… edits it (add, edit, delete, which categories are used and in which order);
Add to glossary… in the text window adds a term of the text on screen."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from jisho_lens.core.translation.terms import Term, TermStore, clean
from jisho_lens.ui.pack_review import CategoryBox, plain_tooltip

PACK_FILTER = "Glossary pack (*.zip)"
HEADERS = {3: "Japanese term", 4: "Before (yours)", 5: "After (theirs)"}
EXPORT_HEADERS = {3: "Japanese term", 4: "Japanese term", 5: "English"}

NO_CATEGORY = "No category"
ALL = "\x00all"


def category_label(name: str) -> str:
    return name or NO_CATEGORY


class TermForm(QDialog):
    """Add or edit one term: Japanese, English, category. With `japanese_text` (Add to
    glossary… in the text window) the Japanese term must be in that text."""

    def __init__(self, store: TermStore, term: Term | None = None, ja: str = "",
                 en: str = "", category: str = "", japanese_text: str | None = None,
                 parent=None) -> None:
        super().__init__(parent)
        self.store, self._text = store, japanese_text
        self.setWindowTitle("Edit term" if term else "Add to glossary")
        self.ja = QLineEdit(clean(term.ja if term else ja))
        self.ja.setPlaceholderText("e.g. キボ")
        self.en = QLineEdit(clean(term.en if term else en))
        self.en.setPlaceholderText("e.g. Kibo")
        self.category = CategoryBox(store.category_names())
        self.category.setEditText(term.category if term else category)
        intro = QLabel("DeepL uses your English whenever this Japanese term appears (best for "
                       "names and fixed terms).")
        intro.setWordWrap(True)
        intro.setMinimumWidth(380)
        self.warning = QLabel()
        self.warning.setStyleSheet("color: #e0a030;")
        self.warning.setWordWrap(True)
        form = QFormLayout()
        form.addRow("Japanese term", self.ja)
        form.addRow("English", self.en)
        form.addRow("Category", self.category)
        self.save_btn = QPushButton("Save" if term else "Add")
        self.save_btn.setDefault(True)
        cancel = QPushButton("Cancel")
        self.save_btn.clicked.connect(lambda _checked=False: self.accept())
        cancel.clicked.connect(lambda _checked=False: self.reject())
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.save_btn)
        buttons.addWidget(cancel)
        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addLayout(form)
        layout.addWidget(self.warning)
        layout.addLayout(buttons)
        for box in (self.ja, self.en):
            box.textChanged.connect(self._check)
        self._check()

    def values(self) -> tuple[str, str, str]:
        return clean(self.ja.text()), clean(self.en.text()), self.category.text()

    def _check(self) -> None:
        ja, en, _cat = self.values()
        problem = ""
        if ja and self._text is not None and ja not in self._text \
                and ja not in "".join(self._text.split()):
            problem = "This Japanese term isn't in the text."
        self.warning.setText(problem)
        self.save_btn.setEnabled(bool(ja and en) and not problem)


class GlossaryDialog(QDialog):
    """Settings → Glossary: which categories are used (ticks) and their ranking (higher
    wins when the same Japanese term is in two of them), and the terms: add, edit,
    delete, search, filter by category."""

    changed = Signal()

    def __init__(self, store: TermStore, parent=None) -> None:
        super().__init__(parent)
        self.store = store
        self.setWindowTitle("Glossary")
        self.resize(720, 600)
        self.using = QLabel()  # what your glossary is made of
        self.using.setStyleSheet("color: #a9cfff;")
        self.using.setWordWrap(True)

        cats_caption = QLabel("Use terms from (higher in the list wins when the same "
                              "Japanese term is in two categories):")
        cats_caption.setWordWrap(True)
        self.cats = QListWidget()
        self.cats.setMaximumHeight(120)
        self.cats.itemChanged.connect(self._category_ticked)
        self.cats.itemSelectionChanged.connect(self._update_buttons)
        self.up_btn = QPushButton("▲ Higher")
        self.down_btn = QPushButton("▼ Lower")
        self.up_btn.clicked.connect(lambda _checked=False: self._move(-1))
        self.down_btn.clicked.connect(lambda _checked=False: self._move(1))
        cat_buttons = QVBoxLayout()
        cat_buttons.addWidget(self.up_btn)
        cat_buttons.addWidget(self.down_btn)
        cat_buttons.addStretch(1)
        cat_row = QHBoxLayout()
        cat_row.addWidget(self.cats, 1)
        cat_row.addLayout(cat_buttons)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search Japanese or English…")
        self.filter = QComboBox()
        self.search.textChanged.connect(self._filter)
        self.filter.currentIndexChanged.connect(self._filter)
        bar = QHBoxLayout()
        bar.addWidget(self.search, 1)
        bar.addWidget(self.filter)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Japanese", "English", "Category", "Source"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.cellDoubleClicked.connect(lambda _r, _c: self._edit())
        self.note = QLabel()
        self.note.setStyleSheet("color: #8a8f99;")
        self.note.setWordWrap(True)

        self.add_btn = QPushButton("Add…")
        self.edit_btn = QPushButton("Edit…")
        self.delete_btn = QPushButton("Delete")
        close = QPushButton("Close")
        # sharing, like OCR data packs: each has a review window before anything changes
        self.export_btn = QPushButton("Export pack…")
        self.import_btn = QPushButton("Import pack…")
        self.merge_btn = QPushButton("Merge packs…")
        self.export_btn.clicked.connect(lambda _checked=False: self._export())
        self.import_btn.clicked.connect(lambda _checked=False: self._import())
        self.merge_btn.clicked.connect(lambda _checked=False: self._merge())
        self.add_btn.clicked.connect(lambda _checked=False: self._add())
        self.edit_btn.clicked.connect(lambda _checked=False: self._edit())
        self.delete_btn.clicked.connect(lambda _checked=False: self._delete())
        close.clicked.connect(lambda _checked=False: self.accept())
        buttons = QHBoxLayout()
        for b in (self.add_btn, self.edit_btn, self.delete_btn):
            buttons.addWidget(b)
        buttons.addStretch(1)
        buttons.addWidget(close)
        pack_buttons = QHBoxLayout()
        for b in (self.export_btn, self.import_btn, self.merge_btn):
            pack_buttons.addWidget(b)
        pack_buttons.addStretch(1)

        layout = QVBoxLayout(self)
        layout.addWidget(self.using)
        layout.addWidget(cats_caption)
        layout.addLayout(cat_row)
        layout.addLayout(bar)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.note)
        layout.addLayout(pack_buttons)
        layout.addLayout(buttons)
        self.reload()

    # ---------- data
    def reload(self) -> None:
        self.terms = self.store.all()
        overridden, on = self.store.overridden(), dict(self.store.categories())
        # categories: ticks and ranking
        current = self._selected_category()
        self.cats.blockSignals(True)
        self.cats.clear()
        for name, is_on in self.store.categories():
            n = sum(t.category == name for t in self.terms)
            item = QListWidgetItem(f"{category_label(name)} ({n})")
            item.setData(Qt.ItemDataRole.UserRole, name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if is_on else Qt.CheckState.Unchecked)
            self.cats.addItem(item)
            if name == current:
                self.cats.setCurrentItem(item)
        self.cats.blockSignals(False)
        # the category filter
        chosen = self.filter.currentData()
        self.filter.blockSignals(True)
        self.filter.clear()
        self.filter.addItem("All categories", ALL)
        for name, _on in self.store.categories():
            self.filter.addItem(category_label(name), name)
        index = self.filter.findData(chosen)
        self.filter.setCurrentIndex(index if index >= 0 else 0)
        self.filter.blockSignals(False)
        # the terms
        self.table.setRowCount(len(self.terms))
        for i, t in enumerate(self.terms):
            unused = not on.get(t.category, True) or t.key in overridden
            for col, text in enumerate((t.ja, t.en, category_label(t.category),
                                        t.source_label)):
                item = QTableWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, i)
                if unused:
                    item.setForeground(QColor("#6f7580"))
                    item.setToolTip(
                        "Not used: its category is off" if not on.get(t.category, True)
                        else "Not used: a higher-ranked category has this Japanese term")
                self.table.setItem(i, col, item)
        label, _uses, _own = self.store.using()
        self.using.setText(f"<b>Using:</b> {label}")
        self.using.setToolTip(plain_tooltip("Imported glossary packs, and your own terms. "
                                            "(partial): some of a pack's terms were left "
                                            "out, changed or deleted."))
        self.export_btn.setEnabled(bool(self.terms))
        used = len(self.store.active())
        self.note.setText(f"{len(self.terms)} term{'s' if len(self.terms) != 1 else ''}, "
                          f"{used} used. Grey: not used (category off, or the same term in a "
                          "higher-ranked category)." if self.terms else
                          "No terms yet. Add… one here, or use Add to glossary… in the text "
                          "window.")
        self._filter()

    def _selected_category(self) -> str | None:
        item = self.cats.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _selected(self) -> list[Term]:
        rows = sorted({i.row() for i in self.table.selectedItems()})
        return [self.terms[r] for r in rows if not self.table.isRowHidden(r)]

    def _filter(self) -> None:
        text = self.search.text().strip().lower()
        cat = self.filter.currentData()
        for i, t in enumerate(self.terms):
            hide = (cat not in (None, ALL) and t.category != cat) or (
                text and text not in f"{t.ja}\n{t.en}".lower())
            self.table.setRowHidden(i, bool(hide))
        self._update_buttons()

    def _update_buttons(self) -> None:
        sel = self._selected()
        self.edit_btn.setEnabled(len(sel) == 1)
        self.delete_btn.setEnabled(bool(sel))
        row = self.cats.currentRow()
        self.up_btn.setEnabled(row > 0)
        self.down_btn.setEnabled(0 <= row < self.cats.count() - 1)

    def _done(self) -> None:
        self.reload()
        self.changed.emit()

    # ---------- categories
    def _category_ticked(self, item: QListWidgetItem) -> None:
        self.store.set_on(item.data(Qt.ItemDataRole.UserRole),
                          item.checkState() == Qt.CheckState.Checked)
        self._done()

    def _move(self, step: int) -> None:
        name = self._selected_category()
        if name is None:
            return
        self.store.move(name, step)
        self._done()

    # ---------- terms
    def _add(self) -> None:
        cat = self.filter.currentData()
        form = TermForm(self.store, category="" if cat in (None, ALL) else cat, parent=self)
        if form.exec() == QDialog.DialogCode.Accepted:
            self.store.add(*form.values())
            self._done()

    def _edit(self) -> None:
        sel = self._selected()
        if len(sel) != 1:
            return
        form = TermForm(self.store, term=sel[0], parent=self)
        if form.exec() == QDialog.DialogCode.Accepted:
            self.store.update(sel[0], *form.values())
            self._done()

    def _delete(self) -> None:
        sel = self._selected()
        if not sel:
            return
        if QMessageBox.question(self, "Glossary",
                                f"Delete {len(sel)} term{'s' if len(sel) != 1 else ''}? DeepL "
                                "won't use your English for them any more.",
                                defaultButton=QMessageBox.StandardButton.No) \
                != QMessageBox.StandardButton.Yes:
            return
        for t in sel:
            self.store.remove(t.ja, t.category)
        self._done()

    # ---------- packs (export, import, merge)
    def _pack_name(self, title: str) -> str:
        from PySide6.QtWidgets import QInputDialog

        from jisho_lens.core.ocr_data.provenance import clean_name

        name, ok = QInputDialog.getText(
            self, title, "Your glossary pack name (identifies your packs; each release adds "
            "a version):", text=self.store.provenance.last_name())
        return clean_name(name) if ok else ""

    def _save_path(self, name: str, version: int) -> str:
        from jisho_lens.core.ocr_data.provenance import file_name
        from jisho_lens.ui.file_dialogs import downloads_dir, save_file

        return save_file(self, f"Save glossary pack {name} v{version}",
                         str(downloads_dir() / file_name(name, version)), PACK_FILTER)

    def _export(self) -> None:
        from jisho_lens.core.translation import glossary_packs as gp
        from jisho_lens.ui.pack_review import PackReviewDialog

        rows = gp.review_export(self.store)
        if not rows:
            return
        review = PackReviewDialog(rows, "export", title="Review glossary export",
                                  show_images=False, headers=EXPORT_HEADERS,
                                  cell_html=_term_cells, parent=self)
        if review.exec() != QDialog.DialogCode.Accepted:
            return
        name = self._pack_name("Export glossary")
        if not name:
            return
        version, changes, unchanged = gp.release_preview(
            self.store, name, [r.sample for r in rows if r.include])
        if unchanged:
            QMessageBox.information(self, "Export glossary", f"No changes since {name} "
                                    f"v{version}: it is saved again as v{version}.")
        out = self._save_path(name, version)
        if not out:
            return
        try:
            n = gp.apply_export(self.store, rows, Path(out), name)
        except gp.PackError as exc:
            QMessageBox.warning(self, "Export glossary", f"Not exported: {exc}")
            return
        QMessageBox.information(self, "Export glossary",
                                f"Exported {name} v{version}: {n} terms saved to\n{out}")
        self._done()

    def _import(self) -> None:
        from jisho_lens.core.ocr_data.packs import KEEP_MINE, USE_THEIRS
        from jisho_lens.core.translation import glossary_packs as gp
        from jisho_lens.ui.file_dialogs import downloads_dir, open_file
        from jisho_lens.ui.pack_review import PackReviewDialog

        path = open_file(self, "Import a glossary pack", str(downloads_dir()), PACK_FILTER)
        if not path:
            return
        try:
            pack = gp.read_glossary_pack(Path(path))
        except gp.PackError as exc:
            QMessageBox.warning(self, "Import glossary", f"Not imported: {exc}")
            return
        rows = gp.review_import(self.store, pack)
        if not rows:
            QMessageBox.information(self, "Import glossary", "The pack has no terms.")
            return
        review = PackReviewDialog(
            rows, "import", title=f"Review glossary import — {pack.label}",
            show_images=False, learn_option=False, packs=[pack], headers=HEADERS,
            import_choices=[("Keep mine", KEEP_MINE), ("Use theirs", USE_THEIRS)],
            parent=self)
        if review.exec() != QDialog.DialogCode.Accepted:
            return
        result = gp.apply_import(self.store, rows)
        QMessageBox.information(self, "Import glossary",
                                f"{result.added} added, {result.replaced} replaced with "
                                f"theirs, {result.kept_mine} kept yours, {result.skipped} "
                                "left out.")
        self._done()

    def _merge(self) -> None:
        from jisho_lens.core.translation import glossary_packs as gp
        from jisho_lens.ui.file_dialogs import downloads_dir, open_files
        from jisho_lens.ui.merge_list import MergeListDialog

        paths = open_files(self, "Choose glossary packs to merge", str(downloads_dir()),
                           PACK_FILTER)
        if not paths:
            return
        dlg = MergeListDialog(self, reader=gp.read_glossary_pack, file_filter=PACK_FILTER,
                              count_header="Terms")
        dlg.setWindowTitle("Merge glossary packs")
        dlg.add_paths(paths)
        self._merge_list = dlg
        try:
            while dlg.exec() == QDialog.DialogCode.Accepted:
                if self._merge_packs(list(dlg.packs), dlg):
                    return
        finally:
            self._merge_list = None
            dlg.deleteLater()

    def _merge_packs(self, packs: list, merge_list) -> bool:
        """Review, name and save the merge. False when cancelled (back to the list)."""
        from jisho_lens.core.ocr_data.packs import merge_sources, order_packs
        from jisho_lens.core.translation import glossary_packs as gp
        from jisho_lens.ui.pack_review import PackReviewDialog

        packs = order_packs(packs)
        rows = gp.review_merge(packs)
        if not rows:
            QMessageBox.information(self, "Merge glossary", "The packs have no terms.")
            return False
        made: list = []
        review = PackReviewDialog(
            rows, "merge", title="Review glossary merge", packs=packs, show_images=False,
            headers={3: "Japanese term", 4: "First pack", 5: "Other packs"},
            preview=lambda: ("", merge_sources(made[0].rows if made else rows)),
            rebuild=gp.review_merge,
            add_packs=lambda parent: merge_list.pick_more(parent, parent.packs), parent=self)
        made.append(review)
        accepted = review.exec() == QDialog.DialogCode.Accepted
        merge_list.set_packs(review.packs)
        rows = review.rows
        if not accepted:
            return False
        name = self._pack_name("Merge glossary")
        if not name:
            return False
        version, _changes, unchanged = gp.merge_release_preview(self.store, name, rows)
        if unchanged:
            QMessageBox.information(self, "Merge glossary", f"No changes since {name} "
                                    f"v{version}: it is saved again as v{version}.")
        out = self._save_path(name, version)
        if not out:
            return False
        try:
            n = gp.apply_merge(self.store, rows, Path(out), name)
        except gp.PackError as exc:
            QMessageBox.warning(self, "Merge glossary", f"Not merged: {exc}")
            return False
        QMessageBox.information(self, "Merge glossary",
                                f"Merged {name} v{version}: {n} terms saved to\n{out}")
        self._done()
        return True


def _term_cells(row) -> tuple[str, str]:
    """Export review: the Japanese term and its English, one cell each."""
    import html

    return html.escape(row.sample.ja), html.escape(row.sample.en)
