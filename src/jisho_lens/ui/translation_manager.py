"""Manage translation data: every corrected (or ✓) translation, with DeepL's translation
next to it (differences highlighted), its source pack, category and the History captures of
its text. Filter, edit (Prev / Next), label or remove a category, delete. Deleting a
corrected translation asks you to type "delete"; one used by a favorite capture is kept."""

from __future__ import annotations

import html
import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from jisho_lens.core.categories import clean_category
from jisho_lens.core.translation.records import TranslationRecord, TranslationStore
from jisho_lens.ui.pack_review import (
    _HTML,
    CategoryBox,
    _HtmlDelegate,
    diff_html,
    fit_rows,
    inline_diff_html,
    keep_rows_fitted,
    plain_tooltip,
)
from jisho_lens.ui.split_editor import ScrollText, flush, split_editor

(COL_TICK, COL_JAPANESE, COL_TRANSLATION, COL_STATUS, COL_HISTORY, COL_SOURCE, COL_CATEGORY,
 COL_UPDATED) = range(8)
ALL, OWN, NONE = None, "\x00own", "\x00none"
STATUS = {True: "Corrected", False: "✓ Good (DeepL)"}


def _when(created: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(created))


def _source(r: TranslationRecord) -> str:
    return r.source_pack if r.source_pack_id else "own data"


def japanese_html(r: TranslationRecord, names=None) -> str:
    """The speaker (and English name) over the Japanese, the changes from what OCR first read
    highlighted in place (red removed, green added); no highlight when nothing changed."""
    name = names(r.speaker) if names and r.speaker else None
    speaker = ""
    if r.speaker or r.ocr_speaker:
        shown = inline_diff_html(r.ocr_speaker or r.speaker, r.speaker) if r.speaker \
            else f"<span style='text-decoration:line-through'>{html.escape(r.ocr_speaker)}</span>"
        speaker = (f"<span style='color:#a9cfff;font-weight:bold'>{shown}"
                   + (f" · {html.escape(name)}" if name else "") + "</span><br>")
    text = inline_diff_html(r.ocr_text, r.ja) if r.ocr_text else html.escape(r.ja)
    return speaker + text.replace("\n", "<br>")


def translation_html(r: TranslationRecord, deepl: str | None, english: str | None = None
                     ) -> str:
    """DeepL's translation → the right one, the differences highlighted (one cell)."""
    english = r.en if english is None else english
    if not r.is_fix and english == r.en or not deepl:
        note = "" if deepl else "<span style='color:#8a8f99'>(DeepL's not cached)</span><br>"
        return note + html.escape(english).replace("\n", "<br>")
    before, after = diff_html(deepl, english)
    return (f"<span style='color:#8a8f99'>DeepL:</span> {before}<br>"
            f"<span style='color:#8a8f99'>Yours:</span> {after}")


class EditTranslationsDialog(QDialog):
    """Edit the translations of several records: ◀ Prev / Next ▶; nothing is saved until
    Save changes. Equal to DeepL's (or emptied) removes the correction."""

    def __init__(self, store: TranslationStore, records: list[TranslationRecord],
                 deepl_of, index: int = 0, parent=None, settings_of=None) -> None:
        """`settings_of()`: the app's Settings (the text box height is remembered)."""
        super().__init__(parent)
        self.store, self.records, self.index = store, records, index
        self._deepl_of = deepl_of  # (Japanese) -> DeepL's cached translation or None
        # text key -> (English, English name or None), for the records you changed
        self.changes: dict[str, tuple[str, str | None]] = {}
        self.setWindowTitle("Edit translations")
        self.resize(760, 760)  # room for the text box (fitted to the screen)
        self.info = QLabel()
        self.info.setWordWrap(True)
        # long texts scroll inside these boxes instead of making the dialog taller
        self.japanese = ScrollText(max_height=120)
        self.japanese.setStyleSheet("QTextBrowser { background: transparent; "
                                    "font-size: 18px; }")
        self.deepl = ScrollText(max_height=100)
        self.name_box = QLineEdit()
        self.name_box.setStyleSheet("font-weight: bold;")
        self.editor = QPlainTextEdit()
        self.editor.setStyleSheet("font-size: 16px;")
        self.diff = ScrollText()
        self.warning = QLabel()
        self.warning.setStyleSheet("color: #e0a030;")
        self.warning.setWordWrap(True)
        self.prev_btn = QPushButton("◀ Prev")
        self.next_btn = QPushButton("Next ▶")
        self.position = QLabel()
        self.prev_btn.clicked.connect(lambda _checked=False: self._go(-1))
        self.next_btn.clicked.connect(lambda _checked=False: self._go(1))
        self.save_btn = QPushButton("Save changes")
        self.save_btn.setDefault(True)
        cancel = QPushButton("Cancel")
        self.save_btn.clicked.connect(lambda _checked=False: self._save())
        cancel.clicked.connect(lambda _checked=False: self.reject())
        nav = QHBoxLayout()
        nav.addWidget(self.prev_btn)
        nav.addWidget(self.position)
        nav.addWidget(self.next_btn)
        nav.addStretch(1)
        nav.addWidget(self.save_btn)
        nav.addWidget(cancel)
        layout = QVBoxLayout(self)
        layout.addWidget(self.info)
        layout.addWidget(QLabel("Japanese:"))
        layout.addWidget(self.japanese)
        self.deepl_caption = QLabel("DeepL's translation:")
        layout.addWidget(self.deepl_caption)
        layout.addWidget(self.deepl)
        name_row = QHBoxLayout()
        self.name_caption = QLabel("Name (English):")
        name_row.addWidget(self.name_caption)
        name_row.addWidget(self.name_box, 1)
        layout.addLayout(name_row)
        layout.addWidget(QLabel("Right translation:"))
        # the text box over the differences: drag the divider to change its height
        below = QWidget()
        below_layout = QVBoxLayout(below)
        below_layout.setContentsMargins(0, 0, 0, 0)
        below_layout.addWidget(QLabel("Differences (DeepL → right translation):"))
        below_layout.addWidget(self.diff, 1)
        below_layout.addWidget(self.warning)
        self.splitter = split_editor(self.editor, below, settings_of, "translation_split")
        layout.addWidget(self.splitter, 1)
        layout.addLayout(nav)
        self.editor.textChanged.connect(self._remember)
        self.name_box.textChanged.connect(self._remember)
        self._show()

    def _current(self) -> tuple[str, str | None]:
        english = "\n".join(ln.rstrip() for ln in self.editor.toPlainText().strip()
                            .splitlines())
        return english, " ".join(self.name_box.text().split()) or None

    def _remember(self) -> None:
        r = self.records[self.index]
        english, name = self._current()
        if english != r.en or name != (self.store.name(r.speaker) or None):
            self.changes[r.key] = (english, name)
        else:
            self.changes.pop(r.key, None)
        self._update_labels()

    def _show(self) -> None:
        r = self.records[self.index]
        self.japanese.setText(f"<div style='font-size:18px'>{japanese_html(r)}</div>")
        deepl = (r.deepl or self._deepl_of(r.ja))
        self.deepl.setText(deepl or "(not cached: Translate in the text window asks DeepL)")
        self.deepl_caption.setText("Original translation (DeepL, before your correction):"
                                   if r.deepl else "DeepL's translation:")
        kept = self.changes.get(r.key)
        for w in (self.editor, self.name_box):
            w.blockSignals(True)
        self.editor.setPlainText(kept[0] if kept else r.en)
        self.name_box.setText((kept[1] if kept else self.store.name(r.speaker)) or "")
        self.name_box.setEnabled(bool(r.speaker))
        self.name_box.setPlaceholderText(f"{r.speaker} in English" if r.speaker
                                         else "No speaker")
        for w in (self.editor, self.name_box):
            w.blockSignals(False)
        self._update_labels()
        self.editor.setFocus()

    def _update_labels(self) -> None:
        r = self.records[self.index]
        n = len(self.records)
        self.position.setText(f"{self.index + 1} of {n}")
        self.prev_btn.setEnabled(self.index > 0)
        self.next_btn.setEnabled(self.index < n - 1)
        english, _name = self._current()
        deepl = (r.deepl or self._deepl_of(r.ja))
        status = STATUS[r.is_fix] + (" · changed (not saved yet)" if r.key in self.changes
                                     else "")
        self.info.setText(f"<b>{html.escape(_source(r))}</b> · {status} · "
                          f"{html.escape(r.category or 'no category')} · "
                          f"updated {html.escape((r.updated or r.created).replace('T', ' ')[:16])}")
        if deepl:
            before, after = diff_html(deepl, english)
            self.diff.setText(f"<div style='font-size:15px'>{before}<br>→ {after}</div>")
        else:
            self.diff.setText("<span style='color:#8a8f99'>DeepL's translation isn't cached"
                              "</span>")
        notes = []
        if r.key in self.changes:
            if not english:
                notes.append("Empty: your corrected translation of this text is removed.")
            elif deepl and english == deepl.strip():
                notes.append("Same as DeepL's: not a correction (it is removed).")
            if r.source_pack_id:
                notes.append(f"This translation is from {r.source_pack}: changing it makes it "
                             "your own data and that pack (partial).")
        self.warning.setText(" ".join(notes))
        k = len(self.changes)
        self.save_btn.setText(f"Save changes ({k})" if k else "Save changes")
        self.save_btn.setEnabled(bool(k))

    def _go(self, step: int) -> None:
        self.index = max(0, min(len(self.records) - 1, self.index + step))
        self._show()

    def _save(self) -> None:
        if self.changes:
            self.accept()

    def done(self, result: int) -> None:  # noqa: D102
        flush(self.splitter)  # a divider drag not saved yet
        super().done(result)


class TranslationManagerWindow(QDialog):
    changed = Signal()  # records were edited, labelled or deleted

    def __init__(self, store: TranslationStore, deepl_of=lambda ja: None,
                 usage=lambda: {}, parent=None, settings_of=None) -> None:
        super().__init__(parent)
        self._settings_of = settings_of
        self.setWindowTitle("Manage translation data")
        self.resize(1180, 680)
        self.store = store
        self._deepl_of = deepl_of  # (Japanese) -> DeepL's cached translation or None
        self._usage_of = usage  # () -> {text key: [(capture id, time, favorite)]}
        self._usage: dict = {}
        self.records: list[TranslationRecord] = []
        self._ticked: set[str] = set()  # text keys ticked (kept across reloads)

        self.source_filter = QComboBox()
        self.category_filter = QComboBox()
        self.status_filter = QComboBox()
        self.status_filter.addItem("All", ALL)
        self.status_filter.addItem("Corrected", "edited")
        self.status_filter.addItem("✓ Good (DeepL)", "confirmed")
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search Japanese or English…")
        for box in (self.source_filter, self.category_filter, self.status_filter):
            box.currentIndexChanged.connect(self._filter)
        self.search.textChanged.connect(self._filter)
        all_btn = QPushButton("Select all")
        none_btn = QPushButton("Select none")
        all_btn.setToolTip("Tick every row shown")
        none_btn.setToolTip("Untick every row shown")
        all_btn.clicked.connect(lambda _checked=False: self._tick_shown(True))
        none_btn.clicked.connect(lambda _checked=False: self._tick_shown(False))
        bar = QHBoxLayout()
        for w in (QLabel("Show"), self.status_filter, self.source_filter,
                  self.category_filter):
            bar.addWidget(w)
        bar.addWidget(self.search, 1)
        bar.addWidget(all_btn)
        bar.addWidget(none_btn)

        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(["", "Japanese", "Translation", "Status",
                                              "In History", "Source pack", "Category",
                                              "Updated"])
        self.table.setColumnWidth(COL_TICK, 32)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setItemDelegate(_HtmlDelegate(self.table))
        self.table.verticalHeader().setVisible(False)
        self.table.setWordWrap(True)
        header = self.table.horizontalHeader()
        for col in (COL_JAPANESE, COL_TRANSLATION):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
        for col, width in ((COL_STATUS, 110), (COL_HISTORY, 110), (COL_SOURCE, 140),
                           (COL_CATEGORY, 130), (COL_UPDATED, 120)):
            self.table.setColumnWidth(col, width)
        self.table.itemChanged.connect(self._item_changed)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.cellDoubleClicked.connect(
            lambda row, col: self._edit(self.records[row]) if col != COL_TICK else None)
        keep_rows_fitted(self.table)

        self.edit_btn = QPushButton("Edit translation…")
        self.edit_btn.clicked.connect(lambda _checked=False: self._edit())
        self.label_box = CategoryBox(store.categories())
        self.label_box.setToolTip("Pick a category, or type one and press Enter: the ticked "
                                  "rows (or the highlighted row, if none is ticked) get it.")
        self.label_box.activated.connect(lambda _=0: self._label())
        self.label_box.lineEdit().returnPressed.connect(self._label)
        self.remove_category_btn = QPushButton("Remove category")
        self.remove_category_btn.clicked.connect(lambda _checked=False: self._label(""))
        self.delete_btn = QPushButton("Delete…")
        self.delete_btn.clicked.connect(lambda _checked=False: self._delete())
        for button, longest in ((self.edit_btn, "Edit translations (999)…"),
                                (self.delete_btn, "Delete selected (999)…")):
            button.setMinimumWidth(button.fontMetrics().horizontalAdvance(longest) + 28)
        close = QPushButton("Close")
        close.clicked.connect(lambda _checked=False: self.accept())
        self.note = QLabel()
        self.note.setStyleSheet("color: #8a8f99;")
        actions = QHBoxLayout()
        actions.addWidget(self.edit_btn)
        actions.addWidget(QLabel("Label as"))
        actions.addWidget(self.label_box)
        actions.addWidget(self.remove_category_btn)
        actions.addWidget(self.delete_btn)
        actions.addWidget(self.note, 1)
        actions.addWidget(close)

        self.count = QLabel()
        layout = QVBoxLayout(self)
        layout.addLayout(bar)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.count)
        layout.addLayout(actions)
        self.reload()

    # ---------- data ----------
    def reload(self) -> None:
        self.records = self.store.all()  # latest first
        try:
            self._usage = self._usage_of() or {}
        except Exception:  # noqa: BLE001
            self._usage = {}
        self._fill_filters()
        self._ticked &= {r.key for r in self.records}
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.records))
        for i, r in enumerate(self.records):
            self._fill_row(i, r)
        self.table.blockSignals(False)
        fit_rows(self.table)
        self._filter()

    def _fill_filters(self) -> None:
        sources = sorted({r.source_pack for r in self.records if r.source_pack_id},
                         key=str.lower)
        cats = sorted({r.category for r in self.records if r.category}, key=str.lower)
        self.label_box.set_names(cats)
        for box, first, extra, items in (
                (self.source_filter, "All sources", (OWN, "own data"), sources),
                (self.category_filter, "All categories", (NONE, "No category"), cats)):
            current = box.currentData()
            box.blockSignals(True)
            box.clear()
            box.addItem(first, ALL)
            if box is self.source_filter:
                box.addItem(extra[1], extra[0])
            for name in items:
                box.addItem(name, name)
            if box is self.category_filter:
                box.addItem(extra[1], extra[0])
            idx = box.findData(current)
            box.setCurrentIndex(idx if idx >= 0 else 0)
            box.blockSignals(False)

    def _fill_row(self, i: int, r: TranslationRecord) -> None:
        def item(text: str = "", tip: str = "") -> QTableWidgetItem:
            it = QTableWidgetItem(text)
            it.setData(Qt.ItemDataRole.UserRole, r.key)
            if tip:
                it.setToolTip(plain_tooltip(tip))
            return it

        tick = item()
        tick.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable
                      | Qt.ItemFlag.ItemIsSelectable)
        tick.setCheckState(Qt.CheckState.Checked if r.key in self._ticked
                           else Qt.CheckState.Unchecked)
        self.table.setItem(i, COL_TICK, tick)
        ja = item("", "Changes from what OCR first read: red removed, green added"
                  if r.japanese_corrected else "")
        ja.setData(_HTML, japanese_html(r, self.store.name))
        self.table.setItem(i, COL_JAPANESE, ja)
        en = item()
        en.setData(_HTML, translation_html(r, (r.deepl or self._deepl_of(r.ja))))
        self.table.setItem(i, COL_TRANSLATION, en)
        self.table.setItem(i, COL_STATUS, item(STATUS[r.is_fix]))
        used = self._usage.get(r.key, [])
        favs = [u for u in used if u[2]]
        if favs:
            text = "★ favorite" + (f" (+{len(used) - 1})" if len(used) > 1 else "")
        else:
            text = f"{len(used)} capture{'s' if len(used) != 1 else ''}" if used else "—"
        tip = ("History captures of this text:\n" + "\n".join(
            f"{'★ ' if fav else ''}{_when(created)}"
            + (" (favorite: kept until the star is removed)" if fav else "")
            for _cid, created, fav in used) if used else "No capture of this text in History")
        self.table.setItem(i, COL_HISTORY, item(text, tip))
        source = item(_source(r))
        if not r.source_pack_id:
            source.setForeground(Qt.GlobalColor.gray)
        self.table.setItem(i, COL_SOURCE, source)
        self.table.setItem(i, COL_CATEGORY, item(r.category or "—"))
        self.table.setItem(i, COL_UPDATED, item((r.updated or r.created).replace("T", " ")[:16]))

    # ---------- filters ----------
    def _visible(self, r: TranslationRecord) -> bool:
        src, cat, status = (self.source_filter.currentData(), self.category_filter.currentData(),
                            self.status_filter.currentData())
        text = self.search.text().strip().lower()
        if src == OWN and r.source_pack_id or src not in (ALL, OWN) and r.source_pack != src:
            return False
        if cat == NONE and r.category or cat not in (ALL, NONE) and r.category != cat:
            return False
        if status is not None and r.source != status:
            return False
        return not text or text in f"{r.ja}\n{r.en}\n{r.speaker}".lower()

    def _filter(self) -> None:
        shown = 0
        for i, r in enumerate(self.records):
            hide = not self._visible(r)
            self.table.setRowHidden(i, hide)
            shown += not hide
        fixes = sum(r.is_fix for r in self.records)
        self.count.setText(f"{shown} of {len(self.records)} shown ({fixes} corrected, "
                           f"{len(self.records) - fixes} ✓)")
        self._selection_changed()

    # ---------- selection ----------
    def _selected(self) -> list[TranslationRecord]:
        """The ticked rows shown (latest first); with nothing ticked, the highlighted row."""
        ticked = [r for i, r in enumerate(self.records)
                  if r.key in self._ticked and not self.table.isRowHidden(i)]
        if ticked:
            return ticked
        rows = sorted({i.row() for i in self.table.selectedItems()})
        return [self.records[r] for r in rows if not self.table.isRowHidden(r)]

    def _item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != COL_TICK:
            return
        key = self.records[item.row()].key
        if item.checkState() == Qt.CheckState.Checked:
            self._ticked.add(key)
        else:
            self._ticked.discard(key)
        self._selection_changed()

    def _tick_shown(self, on: bool) -> None:
        self.table.blockSignals(True)
        for i, r in enumerate(self.records):
            if self.table.isRowHidden(i):
                continue
            (self._ticked.add if on else self._ticked.discard)(r.key)
            self.table.item(i, COL_TICK).setCheckState(
                Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self.table.blockSignals(False)
        self._selection_changed()

    def _selection_changed(self) -> None:
        sel = self._selected()
        n = len(sel)
        self.edit_btn.setEnabled(bool(sel))
        self.edit_btn.setText(f"Edit translations ({n})…" if n > 1 else "Edit translation…")
        self.delete_btn.setEnabled(bool(sel))
        self.label_box.setEnabled(bool(sel))
        self.remove_category_btn.setEnabled(any(r.category for r in sel))
        what = "ticked" if self._ticked & {r.key for r in sel} else "selected"
        self.delete_btn.setText(f"Delete {what} ({n})…" if n > 1 else "Delete…")

    def _done(self, note: str) -> None:
        self.note.setText(note)
        self.reload()
        self.changed.emit()

    # ---------- actions ----------
    def _edit(self, start: TranslationRecord | None = None) -> None:
        sel = self._selected()
        if not isinstance(start, TranslationRecord):
            start = None
        if start is not None and start not in sel:
            sel = [start]
        if not sel:
            return
        dlg = EditTranslationsDialog(self.store, sel, self._deepl_of,
                                     sel.index(start) if start in sel else 0, self,
                                     self._settings_of)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.changes:
            return
        by_key = {r.key: r for r in sel}
        packs, removed, changed = set(), 0, 0
        for key, (english, name) in dlg.changes.items():
            r = by_key[key]
            if r.speaker:
                self.store.set_name(r.speaker, name)
            if english == r.en:
                continue  # only the name
            if r.source_pack_id:
                packs.add(r.source_pack)
            deepl = (r.deepl or self._deepl_of(r.ja))
            if not english or (deepl and english == deepl.strip()):
                self.store.remove(r.ja)  # back to DeepL's: no correction
                removed += 1
            else:
                self.store.save_correction(r.ja, english, r.speaker)
                changed += 1
        parts = [f"{changed} changed"] if changed else []
        if removed:
            parts.append(f"{removed} back to DeepL's (correction removed)")
        note = ", ".join(parts) or "names saved"
        if packs:
            note += f" (now your own data; partial: {', '.join(sorted(packs))})"
        self._done(note)

    def _label(self, category: str | None = None) -> None:
        sel = self._selected()
        if not sel:
            return
        category = clean_category(self.label_box.text() if category is None else category)
        if not category:
            self.label_box.setEditText("")
        n = sum(self.store.set_category(r.ja, category) for r in sel)
        self._done(f"{n} labelled “{category}”" if category
                   else f"category removed from {n}" if n else "no category to remove")

    def _delete(self) -> None:
        sel = self._selected()
        if not sel:
            return
        self._usage = self._usage_of() or {}
        keep = [r for r in sel if any(u[2] for u in self._usage.get(r.key, []))]
        go = [r for r in sel if r not in keep]
        text = f"Delete {len(go)} translation{'s' if len(go) != 1 else ''} from your data?"
        packs = sorted({r.source_pack for r in go if r.source_pack_id})
        if packs:
            text += f"\n\nThese packs will show as (partial): {', '.join(packs)}."
        if keep:
            text += (f"\n\n{len(keep)} kept: used by a favorite capture in History. Remove "
                     "the star in History first to delete it.")
        if not go:
            QMessageBox.information(self, "Delete", text)
            return
        fixes = sum(r.is_fix for r in go)
        if fixes:
            from jisho_lens.ui.confirm_dialog import confirm_delete

            note = (f"{fixes} of them {'is' if fixes == 1 else 'are'} corrected "
                    f"translation{'s' if fixes != 1 else ''}: your own work, lost for good.")
            if not confirm_delete(self, "Delete", f"{text}\n\n{note} This can't be undone."):
                return
        elif QMessageBox.question(self, "Delete", text + "\n\nThis can't be undone.",
                                  defaultButton=QMessageBox.StandardButton.No) \
                != QMessageBox.StandardButton.Yes:
            return
        for r in go:
            self.store.remove(r.ja)
        self._done(f"{len(go)} deleted")
