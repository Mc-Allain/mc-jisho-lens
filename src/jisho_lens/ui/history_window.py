"""History window: past captures, plus the OCR data tools (export / import / merge packs)."""

from __future__ import annotations

import html
import time
from pathlib import Path

from PySide6.QtCore import QDateTime, QSize, Qt, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from jisho_lens.core.categories import category_summary
from jisho_lens.core.history import HistoryStore
from jisho_lens.core.ocr_data import (
    OcrDataStore,
    PackError,
    apply_export,
    apply_import,
    apply_merge,
    read_pack,
    review_export,
    review_import,
    review_merge,
    to_test_set,
)
from jisho_lens.core.ocr_data.corrections import CorrectionStore
from jisho_lens.core.ocr_data.packs import (
    merge_release_preview,
    merge_sources,
    order_packs,
    preview_import_label,
    release_preview,
)
from jisho_lens.core.ocr_data.provenance import clean_name, file_name, merge_logs
from jisho_lens.core.settings import Settings
from jisho_lens.core.storage import clear_all
from jisho_lens.ui.file_dialogs import (
    downloads_dir,
    open_file,
    open_files,
    pick_folder,
    save_file,
)
from jisho_lens.ui.pack_review import PackReviewDialog, plain_tooltip

_THUMB = QSize(220, 70)


def _thumb(path: Path) -> QIcon:
    pm = QPixmap(str(path))
    if pm.isNull():
        return QIcon()
    return QIcon(pm.scaled(_THUMB, Qt.AspectRatioMode.KeepAspectRatio,
                           Qt.TransformationMode.SmoothTransformation))


class ExportNamePanel(QWidget):
    """Pack name (remembered), the version it will be saved as, and its history log."""

    def __init__(self, store: OcrDataStore, rows, parent=None) -> None:
        super().__init__(parent)
        self.store, self.rows = store, rows
        self.name = QLineEdit(store.provenance.last_name())
        self.name.setPlaceholderText("Your pack name, e.g. RavenOCR")
        self.name.setMaxLength(40)
        self.version_label = QLabel()
        self.changes_label = QLabel()  # since the last version of this pack
        self.changes_label.setWordWrap(True)
        self.history = QPlainTextEdit()
        self.history.setReadOnly(True)
        self.history.setMaximumHeight(80)
        note = QLabel("Check the pictures before sharing: screenshots can contain player "
                      "names or chat. Game screenshots belong to the game's publisher, so "
                      "share packs privately.")
        note.setWordWrap(True)
        note.setStyleSheet("color: #c9a25a;")
        row = QHBoxLayout()
        row.addWidget(QLabel("Pack name"))
        row.addWidget(self.name, 1)
        row.addWidget(self.version_label)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(row)
        layout.addWidget(self.changes_label)
        layout.addWidget(QLabel("History log of this pack (since its first version):"))
        layout.addWidget(self.history)
        layout.addWidget(note)
        self.name.textChanged.connect(self.update)

    def pack_name(self) -> str:
        return clean_name(self.name.text())

    def update(self) -> None:  # noqa: D102 (also refreshes after labelling)
        name = self.pack_name()
        prov = self.store.provenance
        if not name:
            self.version_label.setText("")
            self.changes_label.setText("")
            self.history.setPlainText("Choose a name that identifies your packs, e.g. "
                                      "RavenOCR. Each export with changes adds a version: "
                                      "v1, v2, …")
            return
        samples = [r.sample for r in self.rows if r.include]
        version, changes, unchanged = release_preview(self.store, name, samples)
        last = version if unchanged else version - 1
        self.version_label.setText(f"→ <b>{html.escape(name)} v{version}</b>"
                                   + (" (same version)" if unchanged else ""))
        if unchanged:
            self.changes_label.setText(
                f"<span style='color:#e0a030'>No changes since {html.escape(name)} "
                f"v{last}: it is saved again as v{last}, without a new version or history "
                "line.</span>")
        elif last:
            self.changes_label.setText(f"Changes since {html.escape(name)} v{last}: "
                                       f"<b>{html.escape(changes)}</b>")
        else:
            self.changes_label.setText("First release of this pack.")
        label, _uses, _own = self.store.using()
        cats = category_summary(r.category for r in self.rows if r.include)
        new = (f"{name} v{version} · today · by {self.store.contributor()[:8]} · exported: "
               f"{label} · {len(samples)} samples · {changes}" + (f" · {cats}" if cats else ""))
        ids = {s.id: s for s in self.store.all()}
        old = [e.line() for e in merge_logs(prov.series_log(name), prov.used_logs(ids))]
        self.history.setPlainText("\n".join(([] if unchanged else [new + "  (this export)"])
                                            + old))



class DeleteRangeDialog(QDialog):
    """Delete captures taken between two times (favorites are kept)."""

    def __init__(self, history: HistoryStore, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Delete a time range")
        self.history = history
        oldest = history.list(limit=1_000_000)
        start = QDateTime.fromSecsSinceEpoch(int(oldest[-1].created_at)) if oldest \
            else QDateTime.currentDateTime()
        self.start = QDateTimeEdit(start)
        self.end = QDateTimeEdit(QDateTime.currentDateTime().addSecs(60))
        for w in (self.start, self.end):
            w.setCalendarPopup(True)
            w.setDisplayFormat("yyyy-MM-dd HH:mm")
            w.dateTimeChanged.connect(self._update)
        self.info = QLabel()
        buttons = QDialogButtonBox()
        self.delete_btn = buttons.addButton("Delete", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form = QFormLayout(self)
        form.addRow("From", self.start)
        form.addRow("To", self.end)
        form.addRow(self.info)
        form.addRow(buttons)
        self._update()

    def span(self) -> tuple[float, float]:
        # minutes are shown, so "To" includes the whole minute
        return (self.start.dateTime().toSecsSinceEpoch(),
                self.end.dateTime().toSecsSinceEpoch() + 59.999)

    def _update(self) -> None:
        start, end = self.span()
        if end < start:
            self.info.setText("“To” is before “From”.")
            self.delete_btn.setEnabled(False)
            return
        n, fav = self.history.count_range(start, end)
        text = f"{n} capture{'s' if n != 1 else ''} will be deleted."
        if fav:
            text += f" {fav} favorite{'s' if fav != 1 else ''} kept."
        self.info.setText(text)
        self.delete_btn.setEnabled(n > 0)


FILTERS = [("All", "all"), ("★ Favorites", "favorites"), ("Corrected", "corrected"),
           ("Corrected translation", "tl_corrected")]


class HistoryWindow(QWidget):
    open_requested = Signal(int)  # capture id
    changed = Signal()  # captures or collected data were deleted
    manage_requested = Signal()  # open Manage OCR data
    manage_translations_requested = Signal()  # open Manage translation data

    def __init__(self, history: HistoryStore, data: OcrDataStore, settings: Settings,
                 corrections: CorrectionStore | None = None, translations=None,
                 deepl_of=None) -> None:
        """`translations`: your corrected / ✓ translations (TranslationStore);
        `deepl_of(japanese)`: DeepL's cached translation, or None."""
        super().__init__(None, Qt.WindowType.Window)
        self.setWindowTitle("Jisho Lens — History")
        self.history, self.data, self.settings = history, data, settings
        self.corrections = corrections
        self.translations = translations
        self._deepl_of = deepl_of or (lambda _text: None)

        self.filter = QComboBox()
        for label, key in FILTERS:
            self.filter.addItem(label, key)
        self.filter.currentIndexChanged.connect(self.refresh)
        self.count = QLabel()
        self.count.setStyleSheet("color: #8a8f99;")
        top = QHBoxLayout()
        top.addWidget(QLabel("Show"))
        top.addWidget(self.filter)
        top.addStretch(1)
        top.addWidget(self.count)

        self.list = QListWidget()
        self.list.setIconSize(_THUMB)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.itemDoubleClicked.connect(self._open)
        self.list.itemSelectionChanged.connect(self._selection_changed)
        self.open_btn = QPushButton("Open")
        self.favorite_btn = QPushButton("☆ Favorite")
        self.delete_btn = QPushButton("Delete")
        self.delete_btn.setToolTip("Delete the selected captures (Ctrl/Shift-click to select "
                                   "several). Favorites are kept.")
        range_btn = QPushButton("Delete range…")
        range_btn.setToolTip("Delete captures taken between two times")
        clear_btn = QPushButton("Clear history…")
        clear_btn.setToolTip("Delete all captures from History; collected OCR data is kept")
        clear_all_btn = QPushButton("Clear all…")
        clear_all_btn.setToolTip("Delete History, collected OCR data, learned corrections and "
                                 "translation data (favorites are kept)")
        self.open_btn.clicked.connect(lambda: self._open(self.list.currentItem()))
        self.favorite_btn.clicked.connect(self._toggle_favorite)
        self.delete_btn.clicked.connect(self._delete)
        range_btn.clicked.connect(self._delete_range)
        clear_btn.clicked.connect(self._delete_all)
        clear_all_btn.clicked.connect(self._clear_all)
        buttons = QHBoxLayout()
        for b in (self.open_btn, self.favorite_btn, self.delete_btn, range_btn):
            buttons.addWidget(b)
        buttons.addStretch(1)
        buttons.addWidget(clear_btn)
        buttons.addWidget(clear_all_btn)

        # OCR data (opt-in collection, local only)
        self.data_box = QGroupBox("OCR data (kept only on this computer)")
        self.data_stats = QLabel()
        self.data_stats.setWordWrap(True)
        self.data_using = QLabel()
        self.data_using.setWordWrap(True)
        self.data_using.setStyleSheet("color: #a9cfff;")
        export_btn = QPushButton("Export pack…")
        import_btn = QPushButton("Import pack…")
        merge_btn = QPushButton("Merge packs…")
        testset_btn = QPushButton("Export as OCR test set…")
        export_btn.clicked.connect(self._export)
        import_btn.clicked.connect(self._import)
        merge_btn.clicked.connect(self._merge)
        testset_btn.clicked.connect(self._test_set)
        manage_btn = QPushButton("Manage OCR data…")
        manage_btn.setToolTip("Every sample with its source pack, category and status: "
                              "filter, edit, label or delete")
        manage_btn.clicked.connect(self.manage_requested)
        data_buttons = QHBoxLayout()
        for b in (manage_btn, export_btn, import_btn, merge_btn, testset_btn):
            data_buttons.addWidget(b)
        data_layout = QVBoxLayout(self.data_box)
        data_layout.addWidget(self.data_using)
        data_layout.addWidget(self.data_stats)
        data_layout.addLayout(data_buttons)

        # translation data (your corrected / ✓ translations, local only)
        self.tl_box = QGroupBox("Translation data (kept only on this computer)")
        self.tl_stats = QLabel()
        self.tl_stats.setWordWrap(True)
        manage_tl_btn = QPushButton("Manage translation data…")
        manage_tl_btn.setToolTip("Every corrected or ✓ translation with DeepL's next to it: "
                                 "filter, edit, label or delete")
        manage_tl_btn.clicked.connect(self.manage_translations_requested)
        tl_buttons = QHBoxLayout()
        tl_buttons.addWidget(manage_tl_btn)
        tl_buttons.addStretch(1)
        tl_layout = QVBoxLayout(self.tl_box)
        tl_layout.addWidget(self.tl_stats)
        tl_layout.addLayout(tl_buttons)
        self.tl_box.setVisible(translations is not None)

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.list, 1)
        layout.addLayout(buttons)
        layout.addWidget(self.data_box)
        layout.addWidget(self.tl_box)
        self.resize(720, 820)
        screen = self.screen().availableGeometry() if self.screen() else None
        if screen is not None and screen.height() < 860:  # a smaller screen: fit it
            self.resize(720, max(400, screen.height() - 40))

    # ---------- history ----------
    def refresh(self) -> None:
        self.list.clear()
        show = self.filter.currentData() or "all"
        if show == "tl_corrected":  # captures whose text has a corrected translation
            captures = [c for c in self.history.list(show="all")
                        if (r := self._record_of(c)) is not None and r.is_fix]
        else:
            captures = self.history.list(show=show)
        for c in captures:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(c.created_at))
            marks = ["★"] if c.favorite else []
            if c.edited_text is not None:
                marks.append("edited")
            sample = self.data.get(c.sample_id) if c.sample_id else None
            if sample is not None:
                marks.append("✓ checked" if sample.checked else "collected")
                if sample.source_pack_id:
                    marks.append(f"from {sample.source_pack}")
            head = f"{when}  ·  {c.engine or ''}" + (f"  ·  {', '.join(marks)}" if marks else "")
            preview = " / ".join(c.lines)[:80]
            if c.speaker:
                preview = f"{c.speaker}: {preview}"
            english, kind = self._translation_of(c)
            if kind:
                marks.append(kind)
                head = (f"{when}  ·  {c.engine or ''}"
                        + (f"  ·  {', '.join(marks)}" if marks else ""))
            text = f"{head}\n{preview}"
            if english:
                text += "\n" + english.replace("\n", " / ")[:100]
            item = QListWidgetItem(_thumb(c.image_path), text)
            item.setData(Qt.ItemDataRole.UserRole, c.id)
            item.setData(Qt.ItemDataRole.UserRole + 1, c.favorite)
            self.list.addItem(item)
        total = self.history.count()
        self.count.setText(f"{len(captures)} shown · {total} in History · "
                           f"{self.history.favorite_count()} ★")
        self._selection_changed()
        self._refresh_data()

    def _record_of(self, capture):
        if self.translations is None:
            return None
        return self.translations.get("\n".join(capture.lines))

    def _translation_of(self, capture) -> tuple[str | None, str]:
        """(the translation to show, its mark): yours first, else DeepL's cached one."""
        record = self._record_of(capture)
        if record is not None:
            return record.en, ("corrected translation" if record.is_fix
                               else "✓ translation")
        try:
            return self._deepl_of("\n".join(capture.lines)), ""
        except Exception:  # noqa: BLE001
            return None, ""

    def _selected(self) -> list[tuple[int, bool]]:
        return [(i.data(Qt.ItemDataRole.UserRole), bool(i.data(Qt.ItemDataRole.UserRole + 1)))
                for i in self.list.selectedItems()]

    def _selection_changed(self) -> None:
        sel = self._selected()
        self.open_btn.setEnabled(len(sel) == 1)
        self.favorite_btn.setEnabled(bool(sel))
        all_fav = bool(sel) and all(f for _, f in sel)
        self.favorite_btn.setText("★ Remove star" if all_fav else "☆ Favorite")
        deletable = [cid for cid, f in sel if not f]
        self.delete_btn.setEnabled(bool(deletable))
        self.delete_btn.setText(f"Delete ({len(deletable)})" if len(deletable) > 1
                                else "Delete")

    def _refresh_data(self) -> None:
        st = self.data.stats()
        state = {"yes": "on", "no": "off", "ask": "not set (you'll be asked)"}[
            self.settings.data.collect if self.settings.data.collect in ("yes", "no", "ask")
            else "ask"]
        mb = self.data.size_bytes() / 1024 / 1024
        limit = self.settings.data.max_mb
        text = (f"Collection is {state} (Settings → OCR data). {st['samples']} samples "
                f"({mb:.1f} MB{f' of {limit} MB' if limit else ''}), "
                f"{st['checked']} checked ({st['edited']} edited, {st['confirmed']} ✓). "
                "Checked samples are kept until you delete them.")
        if st["needs_review"]:
            text += f" {st['needs_review']} need review (different answers after merging)."
        self.data_stats.setText(text)
        label, _uses, _own = self.data.using()
        self.data_using.setText(f"<b>Using:</b> {html.escape(label)}")
        self.data_using.setToolTip(plain_tooltip(self.data.using_details()))
        if self.translations is not None:
            fixes, good = self.translations.counts()
            self.tl_stats.setText(f"{fixes} corrected translation{'s' if fixes != 1 else ''}, "
                                  f"{good} marked ✓ (own data). They are shown instead of "
                                  "DeepL's for their text and kept until you delete them.")

    def _current_id(self) -> int | None:
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _open(self, item) -> None:
        if item is not None:
            self.open_requested.emit(item.data(Qt.ItemDataRole.UserRole))

    def _toggle_favorite(self) -> None:
        sel = self._selected()
        if not sel:
            return
        favorite = not all(f for _, f in sel)
        for cid, _ in sel:
            self.history.set_favorite(cid, favorite)
        if favorite:  # the star protects the sample with each capture's own text
            from jisho_lens.core.storage import relink_captures

            relink_captures(self.history, self.data, {cid for cid, _ in sel})
        self.refresh()
        self.changed.emit()

    def _delete(self) -> None:
        sel = self._selected()
        ids = [cid for cid, f in sel if not f]
        if not ids:
            return
        if len(ids) > 1 and QMessageBox.question(
                self, "Delete", f"Delete {len(ids)} captures from History?") \
                != QMessageBox.StandardButton.Yes:
            return
        self.history.delete_many(ids)
        self.refresh()
        self.changed.emit()

    def _delete_range(self) -> None:
        dlg = DeleteRangeDialog(self.history, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            gone = self.history.delete_range(*dlg.span())
            self.refresh()
            self.changed.emit()
            QMessageBox.information(self, "Delete a time range",
                                    f"Deleted {len(gone)} captures.")

    def _kept_note(self) -> str:
        fav = self.history.favorite_count()
        return (f"\n\n{fav} favorite{'s' if fav != 1 else ''} will be kept (remove the "
                "star first to delete them).") if fav else ""

    def _delete_all(self) -> None:
        if QMessageBox.question(
                self, "Clear history",
                "Delete all captures from History?\n\nCollected OCR data and learned "
                f"corrections are kept (use Clear all for those).{self._kept_note()}") \
                == QMessageBox.StandardButton.Yes:
            self.history.delete_all()
            self.refresh()
            self.changed.emit()

    def _clear_all(self) -> None:
        st = self.data.stats()
        text = (f"Delete all History captures, all {st['samples']} collected OCR samples "
                f"(including {st['checked']} corrected or ✓ ones) and the learned "
                f"corrections from this computer?\n\nThis can't be undone."
                f"{self._kept_note()}")
        fixes = self.data.fix_count(self.history.favorite_sample_ids())
        tl_fixes = 0
        if self.translations is not None:
            from jisho_lens.core.translation.records import favorite_texts

            tl_fixes = self.translations.fix_count(favorite_texts(self.history)[0])
            n = len(self.translations.all())
            text = text.replace("and the learned corrections",
                                f"the learned corrections and {n} saved translation"
                                f"{'s' if n != 1 else ''}")
        if fixes or tl_fixes:  # your own corrections: type to confirm
            from jisho_lens.ui.confirm_dialog import confirm_delete, fixes_note

            notes = [fixes_note(fixes)] if fixes else []
            if tl_fixes:
                notes.append(f"{tl_fixes} corrected translation{'s' if tl_fixes != 1 else ''}"
                             " (your own work) will be lost for good.")
            if not confirm_delete(self, "Clear all", f"{text}\n\n" + "\n".join(notes)):
                return
        elif QMessageBox.question(self, "Clear all", text,
                                  defaultButton=QMessageBox.StandardButton.No) \
                != QMessageBox.StandardButton.Yes:
            return
        captures, samples, kept = clear_all(self.history, self.data,
                                            self.corrections or CorrectionStore(),
                                            self.translations)
        self.refresh()
        self.changed.emit()
        QMessageBox.information(self, "Clear all",
                                f"Deleted {captures} captures and {samples} samples."
                                + (f" Kept {kept} favorites." if kept else ""))

    # ---------- data packs ----------
    def _export(self) -> None:
        rows = review_export(self.data)
        if not rows:
            QMessageBox.information(self, "Export", "No samples fixed with Edit yet: nothing "
                                    "to export. (Samples OCR read right, or never checked, "
                                    "stay on this computer.)")
            return
        panel = ExportNamePanel(self.data, rows)
        dlg = PackReviewDialog(rows, "export", title="Review export", extra=panel,
                               on_change=panel.update, parent=self)
        dlg.requirements.append(lambda: "" if panel.pack_name() else
                                "Enter a pack name in the Pack name box to export.")
        panel.name.textChanged.connect(lambda _=0: dlg.refresh_ok())
        panel.update()
        dlg.refresh_ok()
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name = panel.pack_name()
        version, _changes, _same = release_preview(
            self.data, name, [r.sample for r in rows if r.include])
        default = str(downloads_dir() / file_name(name, version))
        path = save_file(self, "Save OCR data pack", default, "OCR data pack (*.zip)")
        if path:
            n = apply_export(self.data, rows, Path(path), name)
            QMessageBox.information(self, "Export", f"Exported {name} v{version}: {n} samples "
                                                    f"to\n{path}")

    def _import(self) -> None:
        path = open_file(self, "Import OCR data pack", str(downloads_dir()),
                         "OCR data pack (*.zip)")
        if not path:
            return
        try:
            pack = read_pack(Path(path))
            rows = review_import(self.data, pack)
        except PackError as exc:
            QMessageBox.warning(self, "Import", f"Not imported: {exc}")
            return
        if not rows:
            QMessageBox.information(self, "Import", "Nothing to import: the pack has no samples "
                                    f"fixed with Edit ({pack.skipped} others left out).")
            return
        used = self.data.size_bytes() / 1024 / 1024
        dlg = PackReviewDialog(rows, "import", title=f"Review import — {pack.label}",
                               skipped=pack.skipped, space=(used, self.settings.data.max_mb),
                               packs=[pack],
                               preview=lambda: preview_import_label(self.data, rows),
                               parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            result = apply_import(self.data, rows,
                                  self.corrections if dlg.learn_fixes else None)
        except PackError as exc:
            QMessageBox.warning(self, "Import", f"Import stopped: {exc}")
            return
        QMessageBox.information(self, "Import", result.summary())
        self._refresh_data()
        self.changed.emit()

    def _merge(self) -> None:
        """Choose packs (several at once), then the Merge packs list: Add more from other
        folders, Remove, Merge (the review), Cancel. Cancelling a later step comes back to
        the list."""
        from jisho_lens.ui.merge_list import PACK_FILTER, MergeListDialog

        paths = open_files(self, "Choose packs to merge", str(downloads_dir()), PACK_FILTER)
        if not paths:
            return
        self._merge_list = dlg = MergeListDialog(self)
        dlg.add_paths(paths)
        try:
            while dlg.exec() == QDialog.DialogCode.Accepted:
                if self._merge_packs(list(dlg.packs), dlg):
                    return
        finally:
            self._merge_list = None
            dlg.deleteLater()

    def _merge_packs(self, packs: list, merge_list=None) -> bool:
        """Review, name and save the merge. False when cancelled or stopped (back to the
        list, which shows the packs the review ended with)."""
        packs = order_packs(packs)
        rows = review_merge(packs)
        if not rows:
            QMessageBox.information(self, "Merge", "Nothing to merge: the packs have no "
                                    "samples fixed with Edit.")
            return False
        made: list = []  # the review window, once built (the preview follows its rows)
        dlg = PackReviewDialog(
            rows, "merge", title="Review merge", skipped=sum(p.skipped for p in packs),
            packs=packs, preview=lambda: ("", merge_sources(made[0].rows if made else rows)),
            parent=self,
            rebuild=review_merge,
            add_packs=(lambda parent: merge_list.pick_more(parent, parent.packs))
            if merge_list is not None else None)
        made.append(dlg)
        accepted = dlg.exec() == QDialog.DialogCode.Accepted
        if merge_list is not None:
            merge_list.set_packs(dlg.packs)
        rows = dlg.rows
        if not accepted:
            return False
        name, ok = QInputDialog.getText(
            self, "Merged pack name",
            "Your pack name (identifies your packs; each release adds a version):",
            text=self.data.provenance.last_name())
        name = clean_name(name)
        if not ok or not name:
            return False
        version, changes, unchanged = merge_release_preview(self.data, name, rows)
        if unchanged:
            QMessageBox.information(self, "Merge", f"No changes since {name} v{version}: it "
                                    f"is saved again as v{version}, without a new version.")
        out = save_file(self, f"Save merged pack {name} v{version}",
                        str(downloads_dir() / file_name(name, version)), "OCR data pack (*.zip)")
        if not out:
            return False
        try:
            count = apply_merge(rows, Path(out), self.data.contributor(), name, self.data)
        except PackError as exc:
            QMessageBox.warning(self, "Merge", f"Not merged: {exc}")
            return False
        QMessageBox.information(self, "Merge", f"Merged {name} v{version}: {count} samples "
                                                f"saved to\n{out}")
        return True

    def _test_set(self) -> None:
        folder = pick_folder(self, "Folder for the OCR test set", str(downloads_dir()))
        if folder:
            n = to_test_set(self.data, Path(folder))
            QMessageBox.information(
                self, "OCR test set",
                f"Wrote {n} checked samples to\n{folder}\n\n"
                "Run: uv run python tools/ocr_bench.py \"<that folder>\"")
