"""DeepL cache: every DeepL translation, kept on this computer per Japanese text (ignoring
spaces and line breaks) so the same text again is shown at once without asking DeepL.
A size limit drops the least recently used first. Never put in translation packs."""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

from jisho_lens.core import paths
from jisho_lens.core.translation.base import text_key

log = logging.getLogger(__name__)

FORMAT = 1


def default_folder() -> Path:
    return paths.data_dir() / "translation-data"


class DeepLCache:
    def __init__(self, folder: Path | None = None, max_mb: float = 10) -> None:
        self.folder = Path(folder) if folder is not None else default_folder()
        self.path = self.folder / "deepl-cache.json"
        self.max_bytes = int(max_mb * 1024 * 1024)
        self._lock = threading.Lock()
        self._entries: dict[str, dict] | None = None
        self._dirty = False

    def _key(self, text: str, target: str) -> str:
        return f"{target}|{text_key(text)}"

    def _load(self) -> dict[str, dict]:
        if self._entries is None:
            self._entries = {}
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                for key, e in (data.get("entries") or {}).items():
                    if (isinstance(key, str) and isinstance(e, dict)
                            and isinstance(e.get("en"), str)):
                        self._entries[key] = e
            except FileNotFoundError:
                pass
            except (OSError, ValueError, AttributeError) as exc:
                log.warning("DeepL cache unreadable (%s); starting empty", exc)
        return self._entries

    def get(self, text: str, target: str = "EN-US") -> str | None:
        if not text_key(text):
            return None
        with self._lock:
            entry = self._load().get(self._key(text, target))
            if entry is None:
                return None
            entry["used"] = time.time()  # saved with the next change (or flush)
            self._dirty = True
            return entry["en"]

    def put(self, text: str, english: str, target: str = "EN-US") -> None:
        if not text_key(text):
            return
        with self._lock:
            now = time.time()
            self._load()[self._key(text, target)] = {"ja": text, "en": english,
                                                     "created": now, "used": now}
            self._trim()
            self._save()

    def _size(self, entries: dict) -> int:
        return len(json.dumps({"format": FORMAT, "entries": entries},
                              ensure_ascii=False).encode("utf-8"))

    def _trim(self) -> None:
        """Least recently used first, until the file fits (the newest entry always stays)."""
        entries = self._load()
        if self.max_bytes <= 0:
            return
        total = self._size(entries)
        for key in sorted(entries, key=lambda k: entries[k].get("used", 0)):
            if len(entries) <= 1 or total <= self.max_bytes:
                break
            total -= len(json.dumps({key: entries[key]}, ensure_ascii=False)
                         .encode("utf-8")) - 1  # its part of the file, with a separator
            del entries[key]

    def _save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"format": FORMAT, "entries": self._load()},
                                  ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)
        self._dirty = False

    def flush(self) -> None:
        """Save "last used" times (on exit)."""
        with self._lock:
            if self._dirty:
                self._save()

    def set_limit(self, max_mb: float) -> None:
        with self._lock:
            self.max_bytes = int(max_mb * 1024 * 1024)
            self._trim()
            self._save()

    def clear(self) -> None:
        with self._lock:
            self._entries = {}
            self.path.unlink(missing_ok=True)
            self._dirty = False

    def __len__(self) -> int:
        with self._lock:
            return len(self._load())

    def size_bytes(self) -> int:
        with self._lock:
            return self._size(self._load()) if self._load() else 0
