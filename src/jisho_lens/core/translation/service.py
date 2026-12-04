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
                 http=None, terms=None) -> None:
        """`terms`: your remembered term fixes (TermStore), sent to DeepL as a glossary."""
        super().__init__()
        self.keys, self.cache, self.target = key_store, cache, target
        self.terms = terms
        self._glossary_lock = threading.Lock()
        self._glossary_refused = ""  # terms DeepL refused: not tried again until they change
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
    def cache_target(self) -> str:
        """The cache keeps translations per set of terms: after a term changes, texts are
        translated again (with the new terms) instead of showing the old translation."""
        terms_hash = self.terms.entries_hash() if self.terms is not None else ""
        return f"{self.target}|terms:{terms_hash}" if terms_hash else self.target

    def cached(self, text: str) -> str | None:
        return self.cache.get(text, self.cache_target())

    def request(self, text: str, fresh: bool = False) -> int:
        """Translate `text`: from the cache at once (still through `finished`), otherwise
        DeepL in the background; `fresh` (Retranslate) always asks DeepL and updates the
        cache. Returns the job id."""
        with self._lock:
            self._job += 1
            job = self._job
        hit = None if fresh else self.cached(text)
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

    def _glossary_id(self, provider) -> str | None:
        """DeepL's glossary for your current terms: uploaded again when they changed (the
        old one is deleted). None without terms, or if DeepL refused it (then the text is
        translated without it)."""
        if self.terms is None:
            return None
        with self._glossary_lock:
            wanted = self.terms.entries_hash()
            current = self.terms.glossary()
            if current.get("hash") == wanted and (current.get("id") or not wanted):
                return current.get("id") or None
            if wanted and wanted == self._glossary_refused:
                return None
            try:
                if current.get("id"):
                    provider.delete_glossary(current["id"])
                gid = provider.create_glossary(self.terms.entries()) if wanted else ""
            except TranslationError as exc:
                log.warning("DeepL glossary not updated (%s); translating without it", exc)
                self._glossary_refused = wanted
                return None
            self.terms.set_glossary(gid, wanted)
            return gid or None

    def _run(self, job: int, text: str, key: str) -> None:
        try:
            provider = self.provider(key)
            target = self.cache_target()
            english = provider.translate(text, self._glossary_id(provider))
        except TranslationError as exc:
            self.finished.emit(TranslationOutcome(job, text, None, exc))
            return
        except Exception as exc:  # noqa: BLE001 — never leave the window waiting
            log.exception("translation failed")
            self.finished.emit(TranslationOutcome(job, text, None, TranslationError(
                "failed", str(exc))))
            return
        try:
            self.cache.put(text, english, target)
        except OSError as exc:
            log.warning("saving to the DeepL cache failed: %s", exc)
        self.finished.emit(TranslationOutcome(job, text, english))

    @property
    def current_job(self) -> int:
        return self._job
