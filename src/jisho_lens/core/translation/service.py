"""Translation service: the DeepL cache first, DeepL in a background thread otherwise, so
the window never waits on the network. Results come back as `finished(TranslationOutcome)`
in the window's thread; a newer request makes older results stale (the app checks `job`)."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal

from jisho_lens.core.translation.base import NO_KEY, TranslationError
from jisho_lens.core.translation.cache import DeepLCache
from jisho_lens.core.translation.deepl import DeepLProvider

log = logging.getLogger(__name__)


@dataclass
class TranslationOutcome:
    job: int
    text: str  # the Japanese that was translated
    english: str | None  # None when it failed
    error: TranslationError | None = None
    cached: bool = False


class TranslationService(QObject):
    finished = Signal(object)  # TranslationOutcome

    def __init__(self, key_store, cache: DeepLCache, target: str = "EN-US",
                 http=None) -> None:
        super().__init__()
        self.keys, self.cache, self.target = key_store, cache, target
        self._http = http  # tests replace DeepL's HTTP
        self._job = 0
        self._lock = threading.Lock()

    # ---- the key
    def key(self) -> str:
        try:
            return self.keys.get()
        except OSError as exc:
            log.warning("reading the DeepL key failed: %s", exc)
            return ""

    def has_key(self) -> bool:
        return bool(self.key().strip())

    def provider(self, key: str | None = None) -> DeepLProvider:
        return DeepLProvider(self.key() if key is None else key, self.target, self._http)

    # ---- translating
    def cached(self, text: str) -> str | None:
        return self.cache.get(text, self.target)

    def request(self, text: str) -> int:
        """Translate `text`: from the cache at once (still through `finished`), otherwise
        DeepL in the background. Returns the job id."""
        with self._lock:
            self._job += 1
            job = self._job
        hit = self.cached(text)
        if hit is not None:
            outcome = TranslationOutcome(job, text, hit, cached=True)
            self.finished.emit(outcome)
            return job
        key = self.key()
        if not key.strip():
            self.finished.emit(TranslationOutcome(job, text, None, TranslationError(NO_KEY)))
            return job
        threading.Thread(target=self._run, args=(job, text, key), daemon=True,
                         name=f"translate-{job}").start()
        return job

    def _run(self, job: int, text: str, key: str) -> None:
        try:
            english = self.provider(key).translate(text)
        except TranslationError as exc:
            self.finished.emit(TranslationOutcome(job, text, None, exc))
            return
        except Exception as exc:  # noqa: BLE001 — never leave the window waiting
            log.exception("translation failed")
            self.finished.emit(TranslationOutcome(job, text, None, TranslationError(
                "failed", str(exc))))
            return
        try:
            self.cache.put(text, english, self.target)
        except OSError as exc:
            log.warning("saving to the DeepL cache failed: %s", exc)
        self.finished.emit(TranslationOutcome(job, text, english))

    @property
    def current_job(self) -> int:
        return self._job
