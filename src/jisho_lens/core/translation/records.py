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
    # what OCR first read, when the Japanese was corrected (shown as the changes in Manage;
    # "" = not corrected, or not known). Kept on this computer only.
    ocr_text: str = ""
    ocr_speaker: str = ""
    # the DeepL translation your correction was made from (for a text whose Japanese was
    # edited and the correction kept: the old text's DeepL translation). Local only.
    deepl: str = ""

    @property
    def japanese_corrected(self) -> bool:
        return bool(self.ocr_text) and text_key(self.ocr_text) != self.key \
            or bool(self.ocr_speaker) and self.ocr_speaker != self.speaker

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


def history_usage(history) -> dict[str, list[tuple[int, float, bool]]]:
    """{text key: [(capture id, time, favorite)]}: the History captures of each text (a
    record is shared by every capture of its text)."""
    usage: dict[str, list[tuple[int, float, bool]]] = {}
    for c in history.list(limit=10**9):
        key = text_key("\n".join(c.lines))
        if key:
            usage.setdefault(key, []).append((c.id, c.created_at, bool(c.favorite)))
    return usage


def favorite_texts(history) -> tuple[set[str], set[str]]:
    """(text keys, Japanese speaker names) of favorite captures: their corrected
    translations and English names are kept until the star is removed."""
    keys, names = set(), set()
    for c in history.list(limit=10**9, show="favorites"):
        if key := text_key("\n".join(c.lines)):
            keys.add(key)
        if c.speaker:
            names.add(c.speaker.strip())
    return keys, names


def _now() -> str:
    """To the microsecond, so "latest first" holds for edits in the same second."""
    from datetime import datetime

    return datetime.now().isoformat(timespec="microseconds")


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

    def _put(self, text: str, en: str, source: str, speaker: str | None,
             reading: tuple[str, str | None] | None = None,
             original: str | None = None) -> TranslationRecord:
        """`reading`: (text, speaker) as OCR first read them, when the Japanese was
        corrected; None keeps what the record had."""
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
                category=old.category if old else "",
                ocr_text=(reading[0] if reading else (old.ocr_text if old else ""))[:MAX_TEXT],
                ocr_speaker=(reading[1] or "") if reading else (old.ocr_speaker if old else ""),
                # the original DeepL translation: set once, kept when saved again
                deepl=((old.deepl if old and old.deepl else original) or "")[:MAX_TEXT])
            # a record from a pack that you change becomes your own
            records[key] = rec
            self._save()
            return rec

    def save_correction(self, text: str, en: str, speaker: str | None = None,
                        reading: tuple[str, str | None] | None = None,
                        original: str | None = None) -> TranslationRecord:
        """Edit translation: your corrected translation of `text`; `original`: the DeepL
        translation it was made from (kept if the record already has one)."""
        return self._put(text, en, EDITED, speaker, reading, original)

    def confirm(self, text: str, en: str, speaker: str | None = None,
                reading: tuple[str, str | None] | None = None,
                original: str | None = None) -> TranslationRecord:
        """✓ Good translation / Save Undo: DeepL's translation is right (not shared)."""
        return self._put(text, en, CONFIRMED, speaker, reading, original)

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

    def set_category(self, text: str, category: str) -> bool:
        from jisho_lens.core.categories import clean_category

        with self._lock:
            rec = self._load().get(text_key(text))
            category = clean_category(category)
            if rec is None or rec.category == category:
                return False
            rec.category = category
            self._save()
            return True

    def categories(self) -> list[str]:
        return sorted({r.category for r in self.all() if r.category}, key=str.lower)

    def fix_count(self, keep: set[str] = frozenset()) -> int:
        """Corrected translations outside `keep` (text keys): what deleting all would lose."""
        return sum(1 for r in self.all() if r.is_fix and r.key not in keep)

    def delete_all(self, keep: set[str] = frozenset(),
                   keep_names: set[str] = frozenset()) -> int:
        """Every record except the text keys in `keep` (favorites), and every English name
        except those of `keep_names` (speakers of favorites). Returns records deleted."""
        with self._lock:
            records = self._load()
            gone = [k for k in records if k not in keep]
            for k in gone:
                del records[k]
            names_gone = [n for n in self._names if n not in keep_names]
            for n in names_gone:
                del self._names[n]
            if gone or names_gone:
                self._save()
            return len(gone)

    def counts(self) -> tuple[int, int]:
        """(corrected, ✓) records."""
        records = self.all()
        fixes = sum(r.is_fix for r in records)
        return fixes, len(records) - fixes
