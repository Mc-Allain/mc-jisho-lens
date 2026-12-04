"""Jisho Lens tray application (Phase 1).

Flow: hotkey -> frozen, dimmed screen -> drag a rectangle -> OCR in the background ->
always-on-top window with the Japanese text (Edit / Copy / Re-capture / Retry).
"""

from __future__ import annotations

import getpass
import logging
import os
import sys
import time

from PIL import Image
from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QSystemTrayIcon, QWidget

from jisho_lens import __version__, components
from jisho_lens.core.analysis import SPLITTING_MODES
from jisho_lens.core.analysis.pipeline import analyze_text
from jisho_lens.core.capture import Rect, grab_desktop, grab_rect
from jisho_lens.core.displays import (
    describe_displays,
    enable_per_monitor_dpi_awareness,
    get_displays,
)
from jisho_lens.core.history import HistoryStore
from jisho_lens.core.hotkey import ESC, HotkeyManager
from jisho_lens.core.logs import setup_logging
from jisho_lens.core.ocr.worker import OcrOutcome, OcrService
from jisho_lens.core.ocr_data import OcrDataStore
from jisho_lens.core.ocr_data.corrections import CorrectionStore
from jisho_lens.core.ocr_data.store import png_bytes, sample_id
from jisho_lens.core.settings import Settings
from jisho_lens.ui import winapi
from jisho_lens.ui.capture_overlay import CaptureOverlay
from jisho_lens.ui.fit_screen import fit_on_screen, should_fit
from jisho_lens.ui.icons import app_icon
from jisho_lens.ui.main_window import MainWindow
from jisho_lens.ui.pack_review import plain_tooltip
from jisho_lens.ui.settings_window import SettingsWindow

log = logging.getLogger("jisho_lens")

_INSTANCE_NAME = f"mc-jisho-lens-{getpass.getuser()}"


def _another_instance_running() -> bool:
    """If the app is already running, ask it to show its window and return True."""
    sock = QLocalSocket()
    sock.connectToServer(_INSTANCE_NAME)
    if sock.waitForConnected(300):
        sock.write(b"show")
        sock.waitForBytesWritten(300)
        sock.disconnectFromServer()
        return True
    return False


def _screen_info() -> dict:
    try:
        d = get_displays()[0]
        return {"width": d.width, "height": d.height, "scale": d.scale_percent}
    except Exception:  # noqa: BLE001
        return {}


class _ChildrenOnTop(QObject):
    """Stacking of the windows that belong to the text window (History, Settings, About,
    dialogs, message boxes): in front when opened or clicked, behind when the user focuses
    something else (the text window or another app). Moving between them doesn't count."""

    def __init__(self, lens: JishoLens) -> None:
        super().__init__()
        self.lens = lens

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        kind = event.type()
        if kind == QEvent.Type.Show and isinstance(obj, QWidget) and should_fit(obj):
            # every window opens inside the screen (once Windows has placed its frame)
            QTimer.singleShot(0, lambda w=obj: _fit_if_alive(w))
        if kind in (QEvent.Type.Show, QEvent.Type.WindowActivate, QEvent.Type.WindowDeactivate) \
                and isinstance(obj, QWidget) and obj.isWindow() and self._is_child(obj):
            hwnd = int(obj.winId())
            if kind == QEvent.Type.Show:
                # not owned by the text window: an owned window can never go behind it
                if self.lens._window is not None \
                        and winapi.owner(hwnd) == int(self.lens._window.winId()):
                    winapi.set_owner(hwnd, 0)
                winapi.set_topmost(hwnd)  # in front when opened
            elif kind == QEvent.Type.WindowActivate:
                if time.monotonic() >= self.lens._settle_until:
                    winapi.set_topmost(hwnd)  # clicked / focused again: in front
            else:
                # focus moved; see where it went once Windows has finished switching
                QTimer.singleShot(50, self.lens._focus_moved)
        return False

    def _is_child(self, window: QWidget) -> bool:
        text_window = self.lens._window
        return (text_window is not None and window is not text_window
                and _descends_from(window, text_window))


def _fit_if_alive(widget: QWidget) -> None:
    try:
        fit_on_screen(widget)
    except RuntimeError:  # closed and deleted meanwhile
        pass


def _descends_from(widget: QWidget, ancestor: QWidget) -> bool:
    """True if `ancestor` is up the parent chain, across windows (isAncestorOf stops at
    window boundaries)."""
    w = widget.parentWidget()
    while w is not None:
        if w is ancestor:
            return True
        w = w.parentWidget()
    return False


def _depth(widget: QWidget) -> int:
    n, w = 0, widget.parentWidget()
    while w is not None:
        n, w = n + 1, w.parentWidget()
    return n


class JishoLens:
    def __init__(self, app: QApplication) -> None:
        self.app = app
        from jisho_lens.ui.scrollbars import apply_to

        apply_to(app)  # one scrollbar design in every window
        self.settings = Settings.load()
        self._excluded: list = []  # child windows left out of the capture being taken
        self._settle_until = 0.0  # ignore activations until then (overlay closing)
        self._on_top = _ChildrenOnTop(self)
        app.installEventFilter(self._on_top)
        self._overlay: CaptureOverlay | None = None
        self._last_image: Image.Image | None = None
        self._pending_job: int | None = None
        self._delay_timer: QTimer | None = None  # capture delay running (Esc cancels it)
        self._starting = False  # between the hotkey and the selection overlay
        self._settings_window: SettingsWindow | None = None
        self._history_window = None
        # History (core) and OCR data collection (opt-in, local only)
        self.history = HistoryStore()
        self.ocr_data = OcrDataStore()
        self._capture_id: int | None = None  # History row of the capture on screen
        self._sample_id: str | None = None  # OCR data sample of it, when collecting
        # Remember my corrections (only while collecting): fixes learned from Edit
        self.corrections = CorrectionStore()
        self._ocr_lines: list[str] | None = None  # text as OCR read it, before corrections
        self._ocr_speaker: str | None = None  # the speaker's name as OCR read it
        self._undone = False  # Undo shows what OCR read; not saved until Save Undo
        self._fixed_view = None  # what Undo Fix replaced, for Redo Fix
        self._applied: list = []  # corrections used on the text on screen
        if self.settings.data.collecting and not self.corrections.path.exists():
            self._learn_from_samples()
        self._tidy_ocr_data()
        self._relink_captures()
        self._prune_corrections()
        self._retrying = False

        # single instance server
        QLocalServer.removeServer(_INSTANCE_NAME)
        self.server = QLocalServer()
        self.server.listen(_INSTANCE_NAME)
        self.server.newConnection.connect(self._on_instance_message)

        # The main window holds a Qt WebEngine view (~590 MB committed), so it is created on
        # first use rather than at startup; the app idles in the tray much lighter.
        self._window: MainWindow | None = None

        self.ocr = OcrService()
        self.ocr.finished.connect(self._on_ocr_finished)
        self.ocr.failed.connect(self._on_ocr_failed)
        self.ocr.engine_ready.connect(
            lambda name, s: log.info("engine %s ready (%.1fs)", name, s))
        self.ocr.engine_failed.connect(self._on_engine_failed)
        self._check_word_splitting()
        self._preload()

        # Translation (DeepL): the key in Credential Manager, a local DeepL cache
        from jisho_lens.core.translation import DeepLCache, TranslationService, default_store

        tr = self.settings.translation
        from jisho_lens.core.translation.terms import TermStore

        self.translation = TranslationService(default_store(), DeepLCache(max_mb=tr.cache_mb),
                                              tr.target,
                                              terms=TermStore(contributor=self.ocr_data.contributor))
        self.translation.finished.connect(self._on_translated)
        # your corrected translations and ✓ ones (separate from OCR data)
        from jisho_lens.core.translation import TranslationStore

        self.tl_records = TranslationStore(contributor=self.ocr_data.contributor)
        self._tl_kind: str | None = None  # what is shown: "deepl" | "edited" | "confirmed"
        self._tl_undone = False  # Undo Fix on the translation (DeepL's shown, not saved)
        self._translation_job: int | None = None  # the request for the text on screen
        self._translation_failed = False
        QTimer.singleShot(1500, self._ask_for_key_once)

        self._build_tray()

        self.hotkeys = HotkeyManager(app)
        self.hotkeys.pressed.connect(self.start_capture)
        self.hotkeys.triggered.connect(self._on_hotkey)
        self.hotkey_ok, message = self.hotkeys.register(self.settings.capture.hotkey)
        self.show_hotkey_ok, show_message = self.hotkeys.register(
            self.settings.capture.show_hotkey, "show")
        show_note = ""
        if not self.show_hotkey_ok:
            log.warning("show-window hotkey not set: %s", show_message)
            show_note = f"\nShow/hide hotkey not set: {show_message}. Change it in Settings."
        if self.hotkey_ok:
            self.tray.showMessage("Jisho Lens", f"Running. Press {message} to capture text."
                                  + show_note, app_icon(), 6000 if show_note else 4000)
        else:
            self.tray.showMessage("Jisho Lens", f"Hotkey not set: {message}. Open Settings."
                                  + show_note, app_icon(), 6000)
        self._update_tray_tooltip()

    @property
    def window(self) -> MainWindow:
        if self._window is None:
            ws = self.settings.window
            w = MainWindow(ws.font_size, ws.show_furigana, ws.show_romaji)
            w.setWindowIcon(app_icon())
            w.text_edited.connect(self._on_text_edited)
            w.display_changed.connect(self._on_display_changed)
            w.restore_geometry(self.settings.window.geometry)
            w.restore_split(self.settings.window.text_split)
            w.split_changed.connect(self._save_split)
            w.set_engine_preset(self.settings.ocr.engine, self.settings.ocr.preset)
            w.recapture_requested.connect(self.start_capture)
            w.retry_requested.connect(self._retry)
            w.settings_requested.connect(self.open_settings)
            w.confirm_requested.connect(self._on_confirm)
            w.history_requested.connect(self.open_history)
            w.undo_corrections_requested.connect(self._undo_corrections)
            w.redo_corrections_requested.connect(self._redo_corrections)
            w.favorite_toggled.connect(self._on_favorite)
            w.translate_requested.connect(self._translate_clicked)
            w.translation_edited.connect(self._on_translation_edited)
            w.translation_confirm_requested.connect(self._on_translation_confirm)
            w.translation_undo_requested.connect(self._undo_translation)
            w.translation_redo_requested.connect(self._redo_translation)
            w.term_requested.connect(self._add_to_glossary)
            w.retranslate_requested.connect(self._retranslate)
            w.geometry_changed.connect(self._save_geometry)
            self._window = w
            self._update_data_label()
            self._update_translate_button()
            # windows opened from the tray before the text window existed
            for child in (self._settings_window, self._history_window,
                          getattr(self, "_about", None)):
                if child is not None:
                    self._own(child)
        return self._window

    def _own(self, child) -> None:
        """Make `child` belong to the text window (stacking rules in _ChildrenOnTop, closing
        on a new capture). The text window is created on first use (Qt WebEngine is heavy),
        so a window opened from the tray before that is adopted when it is created."""
        if self._window is None or child.parent() is self._window:
            return
        visible, geometry = child.isVisible(), child.geometry()
        child.setParent(self._window, child.windowFlags() | Qt.WindowType.Window)
        if visible:
            child.setGeometry(geometry)
            child.show()

    def show_window(self) -> None:
        self.window.present()

    # ---------- tray ----------
    def _build_tray(self) -> None:
        self.tray = QSystemTrayIcon(app_icon(), self.app)
        menu = QMenu()
        menu.addAction("Capture text", self.start_capture)
        menu.addAction("Show window", self.show_window)
        menu.addAction("History…", self.open_history)
        menu.addAction("Manage OCR data…", self.open_data_manager)
        menu.addAction("Manage translation data…", self.open_translation_manager)
        menu.addSeparator()
        menu.addAction("Settings…", self.open_settings)
        menu.addAction("About…", self.open_about)
        menu.addSeparator()
        menu.addAction("Quit", self.quit)
        self.tray.setContextMenu(menu)
        self._tray_menu = menu
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def open_about(self) -> None:
        from jisho_lens.ui.about import AboutWindow

        self._about = AboutWindow()
        self._about.setWindowIcon(app_icon())
        self._about.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._about.destroyed.connect(lambda: setattr(self, "_about", None))
        self._own(self._about)
        self._about.show()

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                      QSystemTrayIcon.ActivationReason.DoubleClick):
            if self._window is not None and self._window.isVisible():
                self._window.hide()
            else:
                self.show_window()

    def _update_tray_tooltip(self) -> None:
        hk = self.hotkeys.current or "no hotkey"
        show = self.hotkeys.current_for("show")
        self.tray.setToolTip(f"Jisho Lens {__version__} — capture {hk}"
                             + (f", show/hide {show}" if show else ""))

    def _on_instance_message(self) -> None:
        conn = self.server.nextPendingConnection()
        conn.waitForReadyRead(300)
        if bytes(conn.readAll()) == b"show":
            self.show_window()
        conn.disconnectFromServer()

    # ---------- capture ----------
    def start_capture(self) -> None:
        if self._overlay is not None or self._starting:
            return  # already selecting (or about to)
        if self._delay_timer is not None:  # a capture still waiting: replaced by this one
            self._delay_timer.stop()
            self._delay_timer = None
            self._exclude_children(False)
            self._arm_cancel(False)
            self.window.end_busy("Previous capture replaced")
        self._starting = True
        if self.settings.window.on_capture == "close":
            changed = self._close_children()
        else:  # keep them open, but leave them out of the screenshot
            changed = self._exclude_children(True)
        if changed:
            # let Windows update the screen before the screenshot
            QTimer.singleShot(150, self._grab_and_select)
        else:
            self._grab_and_select()

    def _exclude_children(self, exclude: bool) -> bool:
        """Leave the open child windows out of screenshots (they stay on screen) while a
        capture is being taken. Returns True if any is open."""
        children = self._children() if exclude else self._excluded
        self._excluded = children if exclude else []
        for w in children:
            try:
                winapi.exclude_from_capture(int(w.winId()), exclude)
            except RuntimeError:  # closed in the meantime
                pass
        return bool(children)

    def _child_handles(self) -> list[int]:
        out = []
        for w in self._children():
            try:
                out.append(int(w.winId()))
            except RuntimeError:  # closed in the meantime
                pass
        return out

    def _focus_moved(self) -> None:
        """A child window lost focus. If focus went outside them (the text window, another
        app), they all go behind it; between them (History -> Settings) nothing changes."""
        children = self._child_handles()
        foreground = winapi.foreground()
        if not children or foreground in children:
            return
        self._send_behind(children, foreground)

    def _send_behind(self, children: list[int], foreground: int = 0) -> None:
        """No longer always on top: behind the text window and every always-on-top window,
        and behind `foreground` when that is a normal app window."""
        below = foreground if foreground and not winapi.is_topmost(foreground) else 0
        for hwnd in reversed(children):
            winapi.set_topmost(hwnd, False)
            if below:
                winapi.place_below(hwnd, below)

    def _text_window_in_front(self) -> None:
        """On-capture option "in front": the open windows go behind the new text window."""
        self._settle_until = time.monotonic() + 0.8  # see _ChildrenOnTop (overlay closing)
        self._send_behind(self._child_handles())
        winapi.set_topmost(int(self.window.winId()))

    def _children_in_front(self) -> None:
        """On-capture option "behind": the open windows stay in front of the text window."""
        self._settle_until = time.monotonic() + 0.8
        for hwnd in self._child_handles():
            winapi.set_topmost(hwnd)

    def _children(self) -> list[QWidget]:
        """Visible windows that belong to the text window: History, Settings, About, and
        the dialogs and message boxes opened from them or from the text window."""
        known = [self._settings_window, self._history_window, getattr(self, "_about", None)]
        out = [w for w in known if w is not None and w.isVisible()]
        if self._window is not None:
            for w in QApplication.topLevelWidgets():
                if w.isVisible() and w not in out and _descends_from(w, self._window):
                    out.append(w)
        return out

    def _close_children(self) -> bool:
        """A new capture closes every child window. Returns True if any was open."""
        children = self._children()
        # innermost first, so modal dialogs and message boxes end before their parents
        children.sort(key=lambda w: -_depth(w))
        for w in children:
            w.setProperty("dismissed", True)  # e.g. the consent question stays unanswered
            if w is self._settings_window and self._settings_window.components.busy:
                w.hide()  # a component is installing: keep it running; Settings reopens it
            elif isinstance(w, QDialog):
                w.reject()
            else:
                w.close()
        return bool(children)

    def _grab_and_select(self) -> None:
        self._starting = False
        if self._overlay is not None:
            return
        try:
            shot = grab_desktop()  # main window is excluded from captures
        except Exception:  # noqa: BLE001
            log.exception("screenshot failed")
            self.tray.showMessage("Jisho Lens", "Screenshot failed.", app_icon(), 3000)
            return
        finally:
            self._exclude_children(False)
        self._overlay = CaptureOverlay(shot, lambda rect: self._on_selected(shot, rect))
        self._overlay.show()

    def _on_selected(self, shot, rect: Rect | None) -> None:
        self._overlay = None
        if rect is None:
            return
        delay = self.settings.capture.delay_seconds
        self.window.present()
        if self.settings.window.on_capture == "above":
            self._text_window_in_front()
        elif self.settings.window.on_capture == "behind":
            self._children_in_front()
        if delay > 0:
            self.window.show_busy(f"Waiting {delay:g} s…")
            if self.settings.window.on_capture != "close":
                self._exclude_children(True)  # open windows may cover the area meanwhile
            self._delay_timer = QTimer(singleShot=True)
            self._delay_timer.timeout.connect(lambda: self._delayed_grab(rect))
            self._delay_timer.start(int(delay * 1000))
            if self._arm_cancel(True):
                self.window.show_busy(f"Waiting {delay:g} s… (Esc cancels)")
        else:
            self._read(shot.crop(rect))

    # ---------- Esc cancels a capture ----------
    def _arm_cancel(self, on: bool) -> bool:
        """While a capture waits or is being read, Esc cancels it. Esc is a global hotkey
        only for those seconds (the game keeps the focus), then it's released again.
        Returns True when Esc is available (another program may hold it)."""
        if on:
            ok, message = self.hotkeys.register_key(ESC, "cancel")
            if not ok:
                log.info("Esc to cancel unavailable: %s", message)
            return ok
        self.hotkeys.unregister("cancel")
        return False

    def cancel_capture(self) -> None:
        """Esc while waiting or reading: drop the capture; the previous text stays."""
        busy = self._pending_job is not None or self._delay_timer is not None
        self._arm_cancel(False)
        if not busy:
            return
        if self._delay_timer is not None:
            self._delay_timer.stop()
            self._delay_timer = None
            self._exclude_children(False)
        self._pending_job = None  # its result is ignored when it arrives
        self.tray.setIcon(app_icon())
        self.window.end_busy("Capture cancelled")
        log.info("capture cancelled")

    def _on_hotkey(self, name: str) -> None:
        if name == "show":
            self._on_tray_activated(QSystemTrayIcon.ActivationReason.Trigger)  # show / hide
        elif name == "cancel":
            self.cancel_capture()

    def _delayed_grab(self, rect: Rect) -> None:
        self._delay_timer = None
        try:
            image = grab_rect(rect)
        finally:
            self._exclude_children(False)
        self._read(image)

    def _read(self, image: Image.Image, engine: str | None = None,
              preset: str | None = None, retry: bool = False) -> None:
        self._last_image = image
        self._retrying = retry
        engine = engine or self.settings.ocr.engine
        preset = preset or self.settings.ocr.preset
        self.window.set_engine_preset(engine, preset)
        self.window.show_busy(f"Reading… ({engine})")
        self._undone = False
        self._fixed_view = None
        self.window.set_corrections(0)
        self._applied = []
        self.tray.setIcon(app_icon(busy=True))
        if self._arm_cancel(True):
            self.window.show_busy(f"Reading… ({engine}) · Esc cancels")
        self._pending_job = self.ocr.submit(
            image, engine, preset,
            remove_key_icons=self.settings.capture.remove_key_icons,
            detect_speaker=self.settings.capture.detect_speaker,
            splitting=self.settings.analysis.word_splitting,
            dictionary=self.settings.analysis.dictionary_active,
        )

    def _retry(self, engine: str, preset: str) -> None:
        if self._last_image is None:
            self.start_capture()
            return
        self._read(self._last_image, engine, preset, retry=True)

    def _on_ocr_finished(self, outcome: OcrOutcome) -> None:
        if outcome.job.job_id != self._pending_job:
            return  # an older or cancelled job finished
        self._pending_job = None
        self._arm_cancel(False)
        self.tray.setIcon(app_icon())
        status = f"{outcome.job.engine} · {outcome.job.preset} · {outcome.seconds:.1f} s"
        lines, analysis = outcome.cleaned.lines, outcome.analysis
        self._ocr_lines, self._applied = list(lines), []
        speaker = self._ocr_speaker = outcome.cleaned.speaker
        known = self._known_fix(outcome) if self.settings.data.collecting else None
        if known:
            # a sentence you already fixed: show your fix (Undo shows what OCR read)
            lines, speaker = known
            a = self.settings.analysis
            analysis = analyze_text(lines, a.word_splitting, a.dictionary_active)
            status += " · Your fix from earlier"
        elif self.settings.data.collecting:
            self._prune_corrections()  # only corrections whose fix still exists
            try:
                result = self.corrections.apply(lines)
            except Exception:  # noqa: BLE001
                log.exception("applying corrections failed")
                result = None
            if result and result.used:
                self._applied = result.used
                lines = result.lines
                a = self.settings.analysis
                analysis = analyze_text(lines, a.word_splitting, a.dictionary_active)
                n = len(result.used)
                status += f" · Applied {n} of your earlier correction{'s' if n > 1 else ''}"
        self._show_analysis(lines, analysis, speaker, status)
        self.window.set_corrections(len(self._applied) or (1 if known else 0))
        self._record(outcome, lines, speaker)
        self._translate_shown(auto=True)  # auto translate: each capture as soon as read

    def _known_fix(self, outcome: OcrOutcome) -> tuple[list[str], str | None] | None:
        """Your fix of this exact sentence: (lines, speaker's name) to show, or None (see
        OcrDataStore.known_fix_sample)."""
        try:
            sample = self.ocr_data.known_fix_sample(outcome.raw.text)
        except Exception:  # noqa: BLE001
            log.exception("looking up an earlier fix failed")
            return None
        if sample is None:
            return None
        lines = sample.answer_lines() or list(outcome.cleaned.lines)
        speaker = sample.shown_speaker if sample.speaker_fix is not None \
            else outcome.cleaned.speaker
        if lines == list(outcome.cleaned.lines) and speaker == outcome.cleaned.speaker:
            return None
        return lines, speaker

    def _record(self, outcome: OcrOutcome, lines: list[str], speaker: str | None) -> None:
        """Save the capture to History and, if the user agreed, keep it as an OCR sample."""
        data = self.settings.data
        if data.collect == "ask":
            from jisho_lens.ui.consent import ask_consent

            answer = ask_consent(self._window)
            if answer is not None:  # None: closed by a new capture, ask again next time
                data.collect = "yes" if answer else "no"
                self.settings.save()
            log.info("OCR data collection: %s", data.collect)
        job, raw = outcome.job, outcome.raw.text  # raw OCR (with speaker line) for OCR data
        read_speaker = outcome.cleaned.speaker  # as OCR read it (kept in OCR data)
        # `speaker`: as shown (your fixed name, or None if you removed it)
        shown = "\n".join(lines)  # History keeps the text as shown
        self._sample_id = None
        png = png_bytes(job.image)
        same_file = None  # the sample's PNG when it is exactly this image (shared with History)
        if data.collecting:
            try:
                self._sample_id = self.ocr_data.add_capture(
                    job.image, raw, engine=job.engine, preset=job.preset,
                    seconds=round(outcome.seconds, 3), speaker=read_speaker,
                    screen=_screen_info(), png=png, shown=shown)
                if self._sample_id == sample_id(png):
                    same_file = self.ocr_data.png_path(self._sample_id)
            except Exception:  # noqa: BLE001
                log.exception("keeping the OCR sample failed")
        if self.settings.history.enabled:
            try:
                if self._retrying and self._capture_id is not None:
                    self.history.update_ocr(self._capture_id, shown, speaker, job.engine,
                                            job.preset, outcome.seconds, self._sample_id)
                else:
                    self._capture_id = self.history.add(
                        job.image, shown, speaker=speaker, engine=job.engine, preset=job.preset,
                        seconds=outcome.seconds, sample_id=self._sample_id, png=png,
                        same_file=same_file)
                    self.history.enforce_retention(self.settings.history.keep_last)
            except Exception:  # noqa: BLE001
                log.exception("saving to History failed")
        if data.collecting:
            try:
                keep = self.history.favorite_sample_ids() | {self._sample_id or ""}
                trimmed = self.ocr_data.enforce_limit(data.max_mb * 1024 * 1024, keep)
                if trimmed:
                    log.info("OCR data over %d MB: removed %d oldest unchecked samples",
                             data.max_mb, trimmed)
            except Exception:  # noqa: BLE001
                log.exception("trimming OCR data failed")
        if self._history_window is not None:
            self._history_window.refresh()
        self._update_confirm()
        self._update_favorite()
        self._update_data_label()

    def _update_favorite(self) -> None:
        c = self.history.get(self._capture_id) if self._capture_id is not None else None
        self.window.set_favorite(c is not None, bool(c and c.favorite))

    def _on_favorite(self, favorite: bool) -> None:
        if self._capture_id is None:
            return
        self.history.set_favorite(self._capture_id, favorite)
        if favorite:  # the star protects the sample with this capture's text
            try:
                from jisho_lens.core.storage import relink_captures

                relink_captures(self.history, self.ocr_data, {self._capture_id})
                self._sample_id = self.history.get(self._capture_id).sample_id
            except Exception:  # noqa: BLE001
                log.exception("relinking the favorite failed")
        self.window.status_label.setText(
            "Added to favorites ★" if favorite else "Removed from favorites")
        if self._history_window is not None:
            self._history_window.refresh()

    def _update_confirm(self) -> None:
        """✓ Saved only when what the window shows (text and name) is the saved answer."""
        sample = self.ocr_data.get(self._sample_id) if self._sample_id else None
        saved = bool(sample and sample.checked
                     and sample.answer_lines() == list(self.window._lines)
                     and (sample.shown_speaker or None) == (self.window._speaker or None))
        self.window.set_collecting(sample is not None, confirmed=saved,
                                   undone=self._undone)

    def _on_confirm(self) -> None:
        """✓ Correct / Save Undo: what the window shows (text and name) is the right
        answer. History and later captures follow; corrections from a replaced fix go."""
        if not self._sample_id:
            return
        undone = self._undone
        fixed_english = self._fixed_view[6] if undone and self._fixed_view else None
        fixed_lines = list(self._fixed_view[0]) if undone and self._fixed_view else []
        text, speaker = self.window.text(), self.window._speaker or None
        sample = self.ocr_data.get(self._sample_id)
        self.ocr_data.set_truth(self._sample_id, text, "confirmed")
        if sample is not None and speaker != (sample.shown_speaker or None):
            self.ocr_data.set_speaker(self._sample_id, speaker)
        if self._capture_id is not None:
            self.history.set_edited(self._capture_id, text)
            self.history.set_speaker(self._capture_id, speaker)
        self.history.sync_text(self._sample_id, text, except_id=self._capture_id)
        self.history.sync_speaker(self._sample_id, speaker, except_id=self._capture_id)
        if self._applied:  # kept the OCR text after Undo: those corrections were wrong
            self.corrections.forget(self._applied, self.window._lines)
            self._applied = []
        self._undone = False
        self._fixed_view = None  # the fix is replaced: nothing to redo
        self.window.set_corrections(0)
        self._prune_corrections()  # a replaced fix: its learned corrections go
        self.window.status_label.setText("Undo saved ✓" if undone else "Saved as correct ✓")
        if undone and fixed_english and self.window.english is None:
            # the Japanese saved is not the one that was translated: ask (Phase 5)
            self._after_japanese_change(fixed_lines, True, None)
        self._update_confirm()
        self._update_data_label()
        if self._history_window is not None:
            self._history_window.refresh()

    def open_history(self) -> None:
        from jisho_lens.ui.history_window import HistoryWindow

        if self._history_window is None:
            self._history_window = HistoryWindow(self.history, self.ocr_data, self.settings,
                                                 self.corrections, self.tl_records,
                                                 self.translation.cached)
            self._history_window.changed.connect(self._on_history_changed)
            self._history_window.manage_requested.connect(self.open_data_manager)
            self._history_window.manage_translations_requested.connect(
                self.open_translation_manager)
            self._history_window.setWindowIcon(app_icon())
            self._history_window.open_requested.connect(self.open_capture)
            self._own(self._history_window)
        self._history_window.refresh()
        self._history_window.show()
        self._history_window.raise_()
        self._history_window.activateWindow()

    def open_data_manager(self) -> None:
        from jisho_lens.ui.data_manager import DataManagerWindow

        if getattr(self, "_data_manager", None) is not None:
            self._data_manager.reload()
            self._data_manager.show()
            self._data_manager.raise_()
            return
        parent = self._history_window if self._history_window is not None else None
        dlg = DataManagerWindow(self.ocr_data, self.history.sample_usage, parent,
                                on_answer=self._on_answer_managed,
                                settings_of=lambda: self.settings)
        dlg.setWindowIcon(app_icon())
        dlg.changed.connect(self._on_data_managed)
        dlg.finished.connect(lambda _=0: setattr(self, "_data_manager", None))
        if parent is None:
            self._own(dlg)
        self._data_manager = dlg
        dlg.show()

    def _on_answer_managed(self, sample_id: str, text: str, speaker=None) -> None:
        """An answer changed in Manage OCR data: its History captures show it (text and
        speaker's name), and (while collecting) the fix is learned like an Edit. A changed
        Japanese text with a corrected translation asks whether to keep it for the new text."""
        self._carry_translation(self._capture_text_of(sample_id), text, sample_id)
        self.history.sync_text(sample_id, text)
        self.history.sync_speaker(sample_id, speaker)
        if not self.settings.data.collecting:
            return
        sample = self.ocr_data.get(sample_id)
        if sample is not None:
            try:
                self.corrections.learn(sample.ocr_lines(), sample.answer_lines(),
                                       sample_id=sample_id)
            except Exception:  # noqa: BLE001
                log.exception("learning from a Manage edit failed")

    def _prune_corrections(self) -> None:
        """Learned corrections whose sample was deleted or whose fix changed are forgotten
        (they are never applied once their fix is gone). Runs before every capture uses
        them, whatever changed the data; skipped unless a fix-related change happened
        since last time (OcrDataStore.fix_version: not new captures, not categories)."""
        version = (id(self.ocr_data), self.ocr_data.fix_version,
                   len(self.corrections.all()))
        if version == getattr(self, "_pruned_at", None):
            return
        try:
            gone = self.corrections.prune(self.ocr_data.all())
            self._pruned_at = (id(self.ocr_data), self.ocr_data.fix_version,
                               len(self.corrections.all()))
            if gone:
                log.info("forgot %d learned corrections without their fix", gone)
        except Exception:  # noqa: BLE001
            log.exception("checking learned corrections failed")

    def _capture_text_of(self, sample_id: str) -> str | None:
        """The Japanese a capture of this sample shows now (before an edit is synced)."""
        for cid, _created, _fav in self.history.sample_usage().get(sample_id, []):
            capture = self.history.get(cid)
            if capture is not None:
                return "\n".join(capture.lines)
        return None

    def _carry_translation(self, old_text: str | None, new_text: str,
                           sample_id: str | None = None) -> None:
        """Manage OCR data changed a Japanese text: if the old text has a corrected
        translation and the new one none, ask to keep it for the new text (otherwise DeepL
        translates the new text when it is shown). The old text keeps its own."""
        from jisho_lens.core.translation import text_key

        if not old_text or text_key(old_text) == text_key(new_text) or not text_key(new_text):
            return
        old = self.tl_records.get(old_text)
        if old is None or not old.is_fix or self.tl_records.get(new_text) is not None:
            return
        parent = getattr(self, "_data_manager", None) or self._window
        if ask_keep_translation(parent, old.en) == "keep":
            sample = self.ocr_data.get(sample_id) if sample_id else None
            self.tl_records.save_correction(new_text, old.en, old.speaker,
                                            _reading_of(sample), self._original_of(old_text))
            self._on_translations_managed()

    def open_translation_manager(self) -> None:
        from jisho_lens.core.translation.records import history_usage
        from jisho_lens.ui.translation_manager import TranslationManagerWindow

        if getattr(self, "_tl_manager", None) is not None:
            self._tl_manager.reload()
            self._tl_manager.show()
            self._tl_manager.raise_()
            return
        parent = self._history_window if self._history_window is not None else None
        dlg = TranslationManagerWindow(self.tl_records, self.translation.cached,
                                       lambda: history_usage(self.history), parent,
                                       settings_of=lambda: self.settings)
        dlg.setWindowIcon(app_icon())
        dlg.changed.connect(self._on_translations_managed)
        dlg.finished.connect(lambda _=0: setattr(self, "_tl_manager", None))
        if parent is None:
            self._own(dlg)
        self._tl_manager = dlg
        dlg.show()

    def _on_translations_managed(self) -> None:
        """Translations were edited, labelled or deleted (Manage, Clear all, Settings): the
        text window shows what is saved now for its text, if it shows a translation."""
        if self._window is not None and self.window.english is not None \
                and not self._tl_undone:
            self._tl_kind = None
            if not self._show_known():
                self.window.set_translation(None, "")
            self._update_translate_button()
        self._update_data_label()
        if self._history_window is not None:
            self._history_window.refresh()
        if getattr(self, "_tl_manager", None) is not None:
            self._tl_manager.reload()

    def _on_data_managed(self) -> None:
        self._prune_corrections()
        if self._history_window is not None:
            self._history_window.refresh()
        self._on_history_changed()

    def _on_history_changed(self) -> None:
        """Captures or collected data were deleted in the History window."""
        self._prune_corrections()
        if self._window is not None and self.window.english is not None:
            self._on_translations_managed()  # Clear all / Settings may have removed some
        if self._capture_id is not None and self.history.get(self._capture_id) is None:
            self._capture_id = None
        if self._sample_id and self.ocr_data.get(self._sample_id) is None:
            self._sample_id = None
        if self._window is not None:
            self._update_confirm()
            self._update_favorite()
            self._update_data_label()

    def _update_data_label(self) -> None:
        """'OCR data: KaiOCR v4 (partial) + own data' in the text window."""
        if self._window is None:
            return
        try:
            label, _uses, _own = self.ocr_data.using()
            details = self.ocr_data.using_details()
        except Exception:  # noqa: BLE001
            log.exception("reading the OCR data label failed")
            return
        if not self.settings.data.collecting:
            details += "\n\nCollection is off (Settings → OCR data)."
        fixes, good = self.tl_records.counts()
        tl = "own data" if fixes or good else "none"
        tl_details = (f"Translation data: {fixes} corrected, {good} marked ✓ (own data)"
                      if fixes or good else "Translation data: no corrected translations yet")
        self._window.set_data_labels(label, plain_tooltip(details), tl,
                                     plain_tooltip(tl_details))

    def open_capture(self, capture_id: int) -> None:
        capture = self.history.get(capture_id)
        if capture is None:
            return
        self._capture_id, self._sample_id = capture.id, capture.sample_id
        self._undone = False
        self._fixed_view = None
        self._ocr_lines, self._applied = None, []
        self.window.set_corrections(0)
        if self._sample_id and self.ocr_data.get(self._sample_id) is None:
            self._sample_id = None  # collected data was deleted
        try:
            self._last_image = capture.image()
        except OSError:
            self._last_image = None
        a = self.settings.analysis
        analysis = analyze_text(capture.lines, a.word_splitting, a.dictionary_active)
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(capture.created_at))
        self.window.present()
        self._show_analysis(capture.lines, analysis, capture.speaker, f"History · {when}")
        self._update_confirm()
        self._update_favorite()
        self._translate_shown(auto=False)  # reopening isn't a capture: cached or on demand

    def _show_analysis(self, lines, analysis, speaker, status) -> None:
        if analysis.warning:
            status = f"{status} · {analysis.warning}"
        self.window.show_text(lines, analysis.tokens, speaker, status, analysis.dictionary)

    def _on_text_edited(self, lines: list[str], speaker: str | None = None) -> None:
        self._undone = False
        self._fixed_view = None
        before = list(self.window._lines)  # the text as shown before this edit
        old_speaker = self.window._speaker or None
        had_translation = self._has_translation()
        old_english = self.window.english
        a = self.settings.analysis
        analysis = analyze_text(lines, a.word_splitting, a.dictionary_active)
        self._show_analysis(lines, analysis, speaker, "Edited")
        self._after_japanese_change(before, had_translation, old_english)
        self.window.set_corrections(0)
        text = "\n".join(lines)
        if self._capture_id is not None:
            self.history.set_edited(self._capture_id, text)
            if speaker != old_speaker:
                self.history.set_speaker(self._capture_id, speaker)
        if self._sample_id:
            self.ocr_data.set_truth(self._sample_id, text, "edited")
            if speaker != old_speaker:
                self.ocr_data.set_speaker(self._sample_id, speaker)
                self.history.sync_speaker(self._sample_id, speaker,
                                          except_id=self._capture_id)
            # other captures of the same sentence show the corrected text too
            self.history.sync_text(self._sample_id, text, except_id=self._capture_id)
            status = "Edited · correction saved"
            sample = self.ocr_data.get(self._sample_id)
            if self.settings.data.collecting and lines != before and sample is not None:
                # learn from what OCR read -> your answer (not from what was shown: going
                # back to the OCR text is no fix and must not teach a reverse correction)
                try:
                    learned = self.corrections.learn(
                        sample.ocr_lines(), sample.answer_lines() if sample.is_fix else
                        sample.ocr_lines(), self._applied, sample_id=self._sample_id)
                except Exception:  # noqa: BLE001
                    log.exception("learning corrections failed")
                    learned = 0
                if learned and sample.is_fix:
                    status += " · will be fixed in later captures"
                elif not sample.is_fix:
                    status = "Edited · same as OCR read (no fix)"
            elif self.settings.data.collecting and self._applied:
                # unchanged from what was shown, e.g. Save Edit after Undo Fix: corrections whose
                # OCR mistake is kept were wrong, like Save Undo
                try:
                    self.corrections.forget(self._applied, lines)
                except Exception:  # noqa: BLE001
                    log.exception("forgetting corrections failed")
            if sample is not None and not sample.is_fix:
                status = "Edited · same as OCR read (no fix)"
            self._applied = []
            self._prune_corrections()  # corrections whose fix this edit undid go
            self.window.status_label.setText(status)
        self._update_confirm()
        self._update_data_label()  # editing a pack's sample makes that pack partial
        if self._history_window is not None:
            self._history_window.refresh()

    def _tidy_ocr_data(self) -> None:
        """Once: merge duplicate samples kept before duplicates were detected, and share
        identical images between History and OCR data."""
        marker = self.ocr_data.folder / "tidy-1.done"
        if marker.exists() or not self.ocr_data.samples_dir.exists():
            return
        try:
            from jisho_lens.core.storage import share_identical_images

            mapping = self.ocr_data.remove_duplicates(self.history.favorite_sample_ids())
            self.history.remap_samples(mapping)
            shared = share_identical_images(self.history, self.ocr_data)
            log.info("OCR data tidy: merged %d duplicate samples, shared %d images",
                     len(mapping), shared)
            marker.write_text("ok", encoding="utf-8")
        except Exception:  # noqa: BLE001
            log.exception("tidying OCR data failed")

    def _relink_captures(self) -> None:
        """Once: captures linked to a sample with a different answer than they show get the
        right sample (see storage.relink_captures)."""
        marker = self.ocr_data.folder / "relink-1.done"
        if marker.exists() or not self.ocr_data.samples_dir.exists():
            return
        try:
            from jisho_lens.core.storage import relink_captures

            relinked, created = relink_captures(self.history, self.ocr_data)
            log.info("OCR data: relinked %d captures (%d kept as their own samples)",
                     relinked, created)
            marker.write_text("ok", encoding="utf-8")
        except Exception:  # noqa: BLE001
            log.exception("relinking captures failed")

    def _learn_from_samples(self) -> None:
        """Learn from corrections saved before this feature existed (runs once)."""
        try:
            n = self.corrections.learn_from_samples(self.ocr_data.all())
            log.info("learned %d corrections from saved samples", n)
        except Exception:  # noqa: BLE001
            log.exception("learning from saved samples failed")

    def _undo_corrections(self) -> None:
        """Undo Fix: show the text and name as OCR read them (nothing is saved). Redo Fix
        shows the fix again; Save Undo keeps what OCR read."""
        if self._ocr_lines is None:
            return
        w = self.window
        self._fixed_view = (list(w._lines), w._tokens, w._speaker, w.status_label.text(),
                            w._dictionary, list(self._applied), w.english)
        a = self.settings.analysis
        analysis = analyze_text(self._ocr_lines, a.word_splitting, a.dictionary_active)
        self._show_analysis(self._ocr_lines, analysis, self._ocr_speaker,
                            "As OCR read it · Redo Fix shows your fix, Save Undo keeps this")
        self._undone = True
        self.window.set_corrections(0, redo=True)
        self._update_confirm()
        self._translate_shown(auto=False)  # only looking: the cached translation, if any

    def _redo_corrections(self) -> None:
        """Redo Fix: show the fix again, exactly as before Undo Fix."""
        if self._fixed_view is None:
            return
        lines, tokens, speaker, status, dictionary, applied, english = self._fixed_view
        self._fixed_view = None
        self.window.show_text(lines, tokens, speaker, status, dictionary)
        self._applied = applied
        self._undone = False
        self.window.set_corrections(max(1, len(applied)))
        self._update_confirm()
        self._translate_shown(auto=False)  # your translation / the cache (auto on)
        if self.window.english is None and english and self.settings.translation.auto:
            self._show_english(english, "deepl")

    def _check_word_splitting(self) -> bool:
        """Fall back to plain text when the selected UniDic isn't installed. True if changed."""
        a = self.settings.analysis
        mode = a.word_splitting
        ok = mode == "none" or (mode in SPLITTING_MODES and components.is_installed(
            {"lite": "unidic-lite", "full": "unidic-full"}.get(mode, "")))
        if not ok:
            a.word_splitting = "none"
            self.settings.save()
        return not ok

    def _on_components_changed(self, changed: list) -> None:
        log.info("components changed: %s; installed now: %s", changed, components.installed())
        if self._check_word_splitting():
            self.tray.showMessage("Jisho Lens", "Word splitting is off: its UniDic was removed.",
                                  app_icon(), 5000)
        self._preload()

    def _preload(self) -> None:
        a = self.settings.analysis
        self.ocr.preload(self.settings.ocr.engine, a.word_splitting, a.dictionary_active)

    def _on_display_changed(self, furigana: bool, romaji: bool) -> None:
        self.settings.window.show_furigana = furigana
        self.settings.window.show_romaji = romaji
        self.settings.save()

    def _on_ocr_failed(self, job_id: int, message: str) -> None:
        if job_id != self._pending_job:
            return
        self._pending_job = None
        self._arm_cancel(False)
        self.tray.setIcon(app_icon())
        self.window.show_message(f"OCR failed: {message}", error=True)

    def _on_engine_failed(self, name: str, message: str) -> None:
        what = {"splitting": "Word splitting", "jmdict": "Dictionary (meanings)"}.get(
            name, f"OCR engine {name}")
        self.tray.showMessage("Jisho Lens", f"{what} unavailable: {message}", app_icon(), 8000)

    # ---------- settings ----------
    def open_settings(self) -> None:
        if self._settings_window is not None:
            self._settings_window.show()  # may have been hidden by a capture
            self._settings_window.raise_()
            self._settings_window.activateWindow()
            return
        self._settings_window = SettingsWindow(self.settings, self.hotkey_ok, self.corrections,
                                              self.ocr_data, self.history, self.translation,
                                              self.tl_records)
        self._settings_window.setWindowIcon(app_icon())
        self._settings_window.applied.connect(self._apply_settings)
        self._settings_window.components_changed.connect(self._on_components_changed)
        self._settings_window.data_changed.connect(self._on_history_changed)
        self._settings_window.finished.connect(self._settings_closed)
        self._own(self._settings_window)
        self._settings_window.show()

    def _settings_closed(self, _result: int) -> None:
        if self._settings_window is not None:
            self._settings_window.deleteLater()  # owned by the text window: free it
        self._settings_window = None

    def _apply_settings(self, new: Settings) -> None:
        old = self.settings
        new.window.geometry = old.window.geometry
        new.window.show_furigana = old.window.show_furigana
        new.window.show_romaji = old.window.show_romaji
        new.window.answer_split = old.window.answer_split  # dragged while Settings was open
        new.window.translation_split = old.window.translation_split
        new.window.text_split = old.window.text_split
        self.settings = new
        if new.capture.hotkey != old.capture.hotkey or not self.hotkey_ok:
            self.hotkey_ok, message = self.hotkeys.register(new.capture.hotkey)
            if not self.hotkey_ok:
                self.tray.showMessage("Jisho Lens", f"Hotkey not set: {message}", app_icon(),
                                      6000)
                new.capture.hotkey = self.hotkeys.current or old.capture.hotkey
        if new.capture.show_hotkey != old.capture.show_hotkey or not self.show_hotkey_ok:
            self.show_hotkey_ok, message = self.hotkeys.register(new.capture.show_hotkey, "show")
            if not self.show_hotkey_ok:
                self.tray.showMessage("Jisho Lens", f"Show-window hotkey not set: {message}",
                                      app_icon(), 6000)
                new.capture.show_hotkey = self.hotkeys.current_for("show") or ""
        if (new.ocr.engine != old.ocr.engine
                or new.analysis.word_splitting != old.analysis.word_splitting
                or new.analysis.dictionary_active != old.analysis.dictionary_active):
            self._preload()
        if self._window is not None:
            self._window.set_engine_preset(new.ocr.engine, new.ocr.preset)
            self._window.set_font_size(new.window.font_size)
        if new.translation.cache_mb != old.translation.cache_mb:
            self.translation.cache.set_limit(new.translation.cache_mb)
        if self._window is not None and self._window.english:  # auto / show Japanese
            self._show_english(self._window.english, self._tl_kind or "deepl")
        self._update_translate_button()
        self.settings.save()
        self._update_tray_tooltip()
        self._update_data_label()

    def _save_split(self, sizes: list[int]) -> None:
        self.settings.window.text_split = [int(s) for s in sizes]
        self.settings.save()

    def _save_geometry(self, geometry: list[int]) -> None:
        self.settings.window.geometry = geometry
        self.settings.save()

    # ---------- translation ----------
    def _translate_shown(self, auto: bool) -> None:
        """The translation of the text on screen, with auto translate on: your corrected
        (or ✓) translation first, then the DeepL cache, then DeepL when `auto` (a new
        capture). With auto translate off nothing is shown until you press Translate."""
        self._translation_job, self._translation_failed = None, False
        self._tl_undone, self._tl_kind = False, None
        text = self.window.text()
        if not text.strip() or not self.settings.translation.auto:
            self._update_translate_button()
            return
        if not self._show_known() and auto and self.translation.has_key():
            self._request_translation()
        self._update_translate_button()

    def _show_known(self) -> bool:
        """Show a translation we already have for the text on screen, without DeepL: your
        corrected (or ✓) one, else DeepL's cached one. True when one is shown."""
        text = self.window.text()
        record = self.tl_records.get(text) if text.strip() else None
        if record is not None:
            self._show_english(record.en, record.source)
            return True
        hit = self.translation.cached(text) if text.strip() else None
        if hit is not None:
            self._show_english(hit, "deepl")
            return True
        return False

    def _request_translation(self, fresh: bool = False) -> None:
        text = self.window.text()
        if not text.strip():
            return
        self._translation_failed = False
        self.window.set_translation(None, "Translating…")
        self._translation_job = self.translation.request(text, fresh=fresh)
        self._update_translate_button()

    def _retranslate(self) -> None:
        """Retranslate: ask DeepL again (not the cache), with the current glossary. Your own
        translation (corrected or ✓) stays: DeepL's new one is shown like Undo Fix (Redo Fix
        brings yours back, Save Undo keeps the new one)."""
        from jisho_lens.core.translation import REASONS

        if not self.window.text().strip():
            return
        if not self.translation.has_key():
            self.window.set_translation(None, REASONS["no_key"])
            self._update_translate_button()
            return
        if self._tl_kind in ("edited", "confirmed") or self._tl_undone:
            self._tl_undone = True  # yours is kept; the new one is only shown
        self._request_translation(fresh=True)

    def _on_translated(self, outcome) -> None:
        from jisho_lens.core.translation import text_key

        if outcome.job != self._translation_job or self._window is None:
            return  # an older request, or the window never showed this text
        if text_key(outcome.text) != text_key(self.window.text()):
            return  # the text changed meanwhile
        self._translation_job = None
        if outcome.english is not None:
            self._show_english(outcome.english, "deepl")
        else:
            self._translation_failed = True
            self.window.set_translation(None, outcome.error.reason)
        self._update_translate_button()

    def _show_english(self, english: str, kind: str = "deepl") -> None:
        tr = self.settings.translation
        self._tl_kind = kind
        mark = {"edited": "Corrected translation", "confirmed": "✓ Good translation"}.get(
            kind, "")
        if self._tl_undone:
            mark = "DeepL's translation · Redo Fix shows yours, Save Undo keeps this"
        self.window.set_translation(english, hide_japanese=tr.auto and not tr.show_japanese,
                                    en_speaker=self.tl_records.name(self.window._speaker),
                                    mark=mark)
        self._update_translate_button()

    def _has_translation(self) -> bool:
        """A translation is shown or on its way for the text on screen."""
        return self._window is not None and (self.window.english is not None
                                             or self._translation_job is not None)

    def _after_japanese_change(self, before: list[str], had_translation: bool,
                               old_english: str | None) -> None:
        """The Japanese was edited (the OCR data record is updated in place). Then:
        the same text keeps its translation; a new text with a corrected translation shows
        it; otherwise, with a corrected translation of the old text: keep it for the new
        text, or ask DeepL; otherwise: ask whether DeepL should translate it (No: no
        translation). Nothing is saved for the new text unless you choose it, and the old
        text keeps its corrected translation."""
        from jisho_lens.core.translation import text_key

        old_text, new_text = "\n".join(before), self.window.text()
        old_record = self.tl_records.get(old_text) if text_key(old_text) else None
        if text_key(old_text) == text_key(new_text):
            # only the name or spacing changed: the translation shown stays
            self._translation_job, self._tl_undone, self._tl_kind = None, False, None
            if had_translation and not self._show_known() and old_english:
                self._show_english(old_english, "deepl")
            self._update_translate_button()
            return
        self._translation_job, self._translation_failed = None, False
        self._tl_undone, self._tl_kind = False, None
        if not new_text.strip():
            self._update_translate_button()
            return
        if not had_translation and not self.settings.translation.auto:
            self._update_translate_button()  # nothing was shown: nothing to ask
            return
        record = self.tl_records.get(new_text)
        if record is not None:  # this text already has its own: no question
            self._show_english(record.en, record.source)
            return
        if old_record is not None and old_record.is_fix:
            choice = ask_keep_translation(self.window, old_record.en)
            if choice == "keep":
                saved = self.tl_records.save_correction(
                    new_text, old_record.en, self.window._speaker,
                    reading=self._original_reading(True),
                    original=self._original_of(old_text))  # the old text's DeepL
                self._show_english(saved.en, saved.source)
                self._update_data_label()
            elif choice == "deepl":
                self._deepl_for_shown()
        elif had_translation:
            from PySide6.QtWidgets import QMessageBox

            if QMessageBox.question(
                    self.window, "Translation",
                    "The Japanese changed. Ask DeepL to translate the corrected Japanese?",
                    defaultButton=QMessageBox.StandardButton.Yes) \
                    == QMessageBox.StandardButton.Yes:
                self._deepl_for_shown()
        self._update_translate_button()

    def _deepl_for_shown(self) -> None:
        """DeepL's translation of the text on screen: the cache, or ask DeepL."""
        from jisho_lens.core.translation import REASONS

        hit = self.translation.cached(self.window.text())
        if hit is not None:
            self._show_english(hit, "deepl")
        elif self.translation.has_key():
            self._request_translation()
        else:
            self.window.set_translation(None, REASONS["no_key"])

    # ---- your translations: Edit translation, ✓, Undo Fix / Redo Fix / Save Undo
    def _on_translation_edited(self, english: str, en_name: str | None) -> None:
        text, speaker = self.window.text(), self.window._speaker
        if not text.strip():
            return
        undone = self._tl_undone
        if speaker:
            self.tl_records.set_name(speaker, en_name)
        record = self.tl_records.get(text)
        deepl = self._original_of(text)  # what your correction is measured against
        english = english.strip()
        self._tl_undone = False
        if english == (self.window.english or "").strip() and not undone:
            status = "Name saved"  # only the English name changed
            kind = self._tl_kind or "deepl"
        elif not english:  # emptied: your correction goes, DeepL's (if any) is shown
            if record is not None:
                self.tl_records.remove(text)
            status, kind = "Translation correction removed", "deepl"
            if deepl is None:
                self.window.set_translation(None, "No translation: Translate asks DeepL")
                self._tl_kind = None
                self.window.status_label.setText(status)
                self._update_translate_button()
                self._update_data_label()
                return
            english = deepl
        elif deepl is not None and english == deepl.strip():
            if record is not None and record.is_fix:
                self.tl_records.remove(text)  # back to DeepL's: no correction
            if undone:  # Save Edit after Undo Fix keeps DeepL's (like Save Undo)
                self.tl_records.confirm(text, english, speaker, self._original_reading(),
                                        original=english)
                status, kind = "Undo saved ✓", "confirmed"
            else:
                status, kind = "Edited · same as DeepL (no fix)", "deepl"
        else:
            self.tl_records.save_correction(text, english, speaker, self._original_reading(),
                                            original=deepl)
            status, kind = "Translation corrected", "edited"
        self._show_english(english, kind)
        self.window.status_label.setText(status)
        self._update_data_label()

    def _on_translation_confirm(self) -> None:
        """✓ Good translation (DeepL's is right) / Save Undo (keep DeepL's, drop yours)."""
        text, english = self.window.text(), self.window.english
        if not text.strip() or not english:
            return
        undone = self._tl_undone
        self.tl_records.confirm(text, english, self.window._speaker, self._original_reading(),
                                original=english if undone or self._tl_kind == "deepl"
                                else None)
        self._tl_undone = False
        self._show_english(english, "confirmed")
        self.window.status_label.setText("Undo saved ✓" if undone else
                                         "Saved as a good translation ✓")
        self._update_data_label()

    def _undo_translation(self) -> None:
        """Undo Fix: DeepL's translation instead of your correction (nothing saved)."""
        if self._tl_kind != "edited" or self.window.english is None:
            return
        self._tl_undone = True
        record = self.tl_records.get(self.window.text())
        if record is not None and record.deepl:  # the original it was corrected from
            self._show_english(record.deepl, "deepl")
        else:
            self._deepl_for_shown()
        self._update_translate_button()

    def _redo_translation(self) -> None:
        if not self._tl_undone:
            return
        self._tl_undone = False
        self._translation_job = None
        record = self.tl_records.get(self.window.text())
        if record is not None:
            self._show_english(record.en, record.source)
        self._update_translate_button()

    def _original_reading(self, from_capture: bool = False) -> tuple[str, str | None] | None:
        """What OCR first read for the capture on screen, when its Japanese was corrected
        (text or name): from its OCR data sample. With `from_capture` (a corrected
        translation kept after editing the Japanese) also from this capture's OCR result
        when there is no OCR data."""
        sample = self.ocr_data.get(self._sample_id) if self._sample_id else None
        reading = _reading_of(sample)
        if reading is not None or not from_capture:
            return reading
        if self._ocr_lines is None:
            return None
        from jisho_lens.core.translation import text_key

        ocr_text, shown = "\n".join(self._ocr_lines), self.window.text()
        if text_key(ocr_text) != text_key(shown) \
                or (self._ocr_speaker or None) != (self.window._speaker or None):
            return ocr_text, self._ocr_speaker
        return None

    def _original_of(self, text: str) -> str | None:
        """The DeepL translation a correction of `text` is measured against: the one its
        record stored, else DeepL's cached translation of the text."""
        record = self.tl_records.get(text) if text and text.strip() else None
        if record is not None and record.deepl:
            return record.deepl
        return self.translation.cached(text) if text and text.strip() else None

    def _add_to_glossary(self) -> None:
        """Add to glossary…: a term of the text on screen (text selected in the Japanese /
        translation areas is filled in; the category you used last is suggested)."""
        from jisho_lens.ui.terms_dialog import TermForm

        text = self.window.text()
        if not text.strip():
            return
        w = self.window
        form = TermForm(self.translation.terms, ja=w.view.selectedText(),
                        en=w.tl_view.textCursor().selectedText(),
                        category=getattr(self, "_last_term_category", ""),
                        japanese_text=text, parent=w)
        if form.exec() != QDialog.DialogCode.Accepted:
            return
        ja, en, category = form.values()
        self.translation.terms.add(ja, en, category)
        self._last_term_category = category
        w.status_label.setText(f"Added to glossary: {ja} → {en}")

    def _update_translate_button(self) -> None:
        if self._window is None:
            return
        w = self.window
        busy = self._translation_job is not None
        if not w.text().strip() or w.english is not None or busy:
            w.set_translate_button(None)
        elif not self.translation.has_key():
            w.set_translate_button("add_key")
        else:
            w.set_translate_button("again" if self._translation_failed else "translate")
        record = self.tl_records.get(w.text()) if w.text().strip() else None
        saved = (record is not None and w.english is not None and not self._tl_undone
                 and record.en.strip() == w.english.strip())
        w.set_translation_controls(w.english is not None, corrected=self._tl_kind == "edited",
                                   saved=saved, undone=self._tl_undone)

    def _translate_clicked(self) -> None:
        """Translate: your corrected translation, else DeepL's cached one (both at once, no
        quota), else ask DeepL."""
        self._translation_failed = False
        if self._show_known():
            return
        if not self.translation.has_key():
            if not self.open_key_dialog():
                return
        self._request_translation()

    def open_key_dialog(self, first: bool = False) -> bool:
        """Enter the DeepL key; True when one was saved."""
        from jisho_lens.ui.deepl_key import DeepLKeyDialog

        parent = self._window if self._window is not None and self._window.isVisible() \
            else None
        dlg = DeepLKeyDialog(self.translation.keys, parent, first=first)
        dlg.setWindowIcon(app_icon())
        dlg.exec()
        self._update_translate_button()
        return dlg.saved

    def _ask_for_key_once(self) -> None:
        """First launch: ask for the DeepL key once (skippable)."""
        tr = self.settings.translation
        if tr.key_asked:
            return
        tr.key_asked = True
        self.settings.save()
        if not self.translation.has_key():
            self.open_key_dialog(first=True)

    # ---------- quit ----------
    def quit(self) -> None:
        try:
            self.translation.cache.flush()
        except OSError:
            log.exception("saving the DeepL cache failed")
        self.history.close()
        self.hotkeys.unregister()
        self.ocr.shutdown()
        self.tray.hide()
        self.server.close()
        self.app.quit()


def _reading_of(sample) -> tuple[str, str | None] | None:
    """(text, speaker) as OCR read them, when the sample's Japanese or name was corrected."""
    if sample is None or sample.truth is None:
        return None
    if sample.same_as_ocr and not sample.speaker_fixed:
        return None
    return "\n".join(sample.ocr_lines()), sample.speaker


def ask_keep_translation(parent, english: str) -> str | None:
    """The Japanese changed and its old text had a corrected translation: "keep" it for
    the new text, ask "deepl", or None (closed: no translation shown)."""
    from PySide6.QtWidgets import QMessageBox

    box = QMessageBox(parent)
    box.setWindowTitle("Translation")
    box.setText("The Japanese changed. Keep your corrected translation for the new text, or "
                "ask DeepL to translate it?")
    box.setInformativeText(english[:300])
    keep = box.addButton("Keep this corrected translation", QMessageBox.ButtonRole.AcceptRole)
    deepl = box.addButton("Ask DeepL", QMessageBox.ButtonRole.ActionRole)
    box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(keep)
    box.exec()
    clicked = box.clickedButton()
    return "keep" if clicked is keep else "deepl" if clicked is deepl else None


def _keep_text_view_drawing() -> None:
    """The text window never takes focus (the game keeps it). Chromium (Qt WebEngine) can
    then decide the window is covered and stop drawing the text area until it is clicked,
    leaving it blank after an edit or a settings change; turn that check off. Must run
    before QApplication is created."""
    flag = "--disable-features=CalculateNativeWinOcclusion"
    current = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
    if "CalculateNativeWinOcclusion" not in current:
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = f"{current} {flag}".strip()


def main() -> int:
    enable_per_monitor_dpi_awareness()
    setup_logging()
    _keep_text_view_drawing()
    app = QApplication(sys.argv)
    app.setApplicationName("Jisho Lens")
    app.setQuitOnLastWindowClosed(False)
    if _another_instance_running():
        log.info("already running; asked the running app to show its window")
        return 0
    log.info("Jisho Lens %s starting\n%s", __version__, describe_displays())
    if not QSystemTrayIcon.isSystemTrayAvailable():
        log.error("no system tray available")
    _lens = JishoLens(app)  # noqa: F841 (keep a reference for the app's lifetime)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
