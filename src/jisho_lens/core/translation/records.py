"""Translation records: your corrected translations (Edit translation) and DeepL
translations you marked ✓, one per Japanese text (ignoring spaces and line breaks).
Stored on their own, separate from OCR data and History, linked only by the Japanese text.
DeepL's translations are not records (they are in the DeepL cache). English speaker names
are kept per Japanese name."""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from jisho_lens.core.translation.base import text_key
from jisho_lens.core.translation.cache import default_folder

log = logging.getLogger(__name__)

FORMAT = 1
EDITED, CONFIRMED = "edited", "confirmed"
MAX_TEXT = 5000  # characters kept per field (a record is one capture, never this long)


@dataclass
class TranslationRecord:
    ja: str  # the Japanese text as shown
    en: str  # the right translation
    source: str = EDITED  # "edited" (your correction) | "confirmed" (DeepL's, marked ✓)
    speaker: str = ""  # the speaker's Japanese name, if any
    created: str = ""
    updated: str = ""
    contributor: str = ""
    source_pack: str = ""  # label of the pack it came from ("" = your own)
    source_pack_id: str = ""
    category: str = ""

    @property
    def key(self) -> str:
        return text_key(self.ja)

    @property
    def is_fix(self) -> bool:
        """A corrected translation (what packs share)."""
        return self.source == EDITED

    @classmethod
    def from_dict(cls, d: dict) -> TranslationRecord | None:
        if not (isinstance(d, dict) and isinstance(d.get("ja"), str)
                and isinstance(d.get("en"), str) and text_key(d["ja"])):
            return None
        known = {f.name for f in fields(cls)}
        values = {k: v for k, v in d.items() if k in known and isinstance(v, str)}
        if values.get("source") not in (EDITED, CONFIRMED):
            values["source"] = EDITED
        return cls(**values)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


class TranslationStore:
    def __init__(self, folder: Path | None = None, contributor=None) -> None:
        """`contributor`: () -> the anonymous ID of this copy of the app (shared with OCR
        data, so packs of both kinds show the same person)."""
        self.folder = Path(folder) if folder is not None else default_folder()
        self.path = self.folder / "records.json"
        self._contributor = contributor or (lambda: "")
        self._lock = threading.Lock()
        self._records: dict[str, TranslationRecord] | None = None
        self._names: dict[str, str] = {}
        self.version = 0  # goes up with every change

    # ---- reading
    def _load(self) -> dict[str, TranslationRecord]:
        if self._records is None:
            self._records, self._names = {}, {}
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                for d in (data.get("records") or {}).values():
                    rec = TranslationRecord.from_dict(d)
                    if rec is not None:
                        self._records[rec.key] = rec
                for ja, en in (data.get("names") or {}).items():
                    if isinstance(ja, str) and isinstance(en, str) and ja.strip() and en.strip():
                        self._names[ja.strip()] = en.strip()
            except FileNotFoundError:
                pass
            except (OSError, ValueError, AttributeError) as exc:
                log.warning("translation records unreadable (%s); starting empty", exc)
                self._backup_damaged()
        return self._records

    def _backup_damaged(self) -> None:
        """Keep a damaged file aside instead of overwriting it with an empty one."""
        try:
            self.path.replace(self.path.with_suffix(f".damaged-{int(time.time())}.json"))
        except OSError:
            pass

    def get(self, text: str) -> TranslationRecord | None:
        with self._lock:
            return self._load().get(text_key(text))

    def all(self) -> list[TranslationRecord]:
        with self._lock:
            return sorted(self._load().values(), key=lambda r: r.updated or r.created,
                          reverse=True)

    def name(self, ja_name: str | None) -> str | None:
        """The English name you gave this speaker, if any."""
        if not ja_name or not ja_name.strip():
            return None
        with self._lock:
            self._load()
            return self._names.get(ja_name.strip())

    # ---- writing
    def _save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        data = {"format": FORMAT,
                "records": {k: asdict(r) for k, r in self._load().items()},
                "names": dict(self._names)}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)
        self.version += 1

    def _put(self, text: str, en: str, source: str, speaker: str | None) -> TranslationRecord:
        key = text_key(text)
        if not key:
            raise ValueError("no Japanese text")
        with self._lock:
            records = self._load()
            old = records.get(key)
            now = _now()
            rec = TranslationRecord(
                ja=text.strip()[:MAX_TEXT], en=en.strip()[:MAX_TEXT], source=source,
                speaker=(speaker or "").strip(), created=old.created if old else now,
                updated=now, contributor=self._contributor() or (old.contributor if old else ""),
                category=old.category if old else "")
            # a record from a pack that you change becomes your own
            records[key] = rec
            self._save()
            return rec

    def save_correction(self, text: str, en: str, speaker: str | None = None
                        ) -> TranslationRecord:
        """Edit translation: your corrected translation of `text`."""
        return self._put(text, en, EDITED, speaker)

    def confirm(self, text: str, en: str, speaker: str | None = None) -> TranslationRecord:
        """✓ Good translation / Save Undo: DeepL's translation is right (not shared)."""
        return self._put(text, en, CONFIRMED, speaker)

    def remove(self, text: str) -> bool:
        with self._lock:
            records = self._load()
            if records.pop(text_key(text), None) is None:
                return False
            self._save()
            return True

    def set_name(self, ja_name: str | None, en_name: str | None) -> bool:
        """The English name of a speaker ("" / None removes it). True when it changed."""
        if not ja_name or not ja_name.strip():
            return False
        ja = ja_name.strip()
        en = " ".join((en_name or "").split())[:200]
        with self._lock:
            self._load()
            if self._names.get(ja, "") == en:
                return False
            if en:
                self._names[ja] = en
            else:
                self._names.pop(ja, None)
            self._save()
            return True

    def counts(self) -> tuple[int, int]:
        """(corrected, ✓) records."""
        records = self.all()
        fixes = sum(r.is_fix for r in records)
        return fixes, len(records) - fixes
