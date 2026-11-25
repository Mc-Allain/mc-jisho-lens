"""Glossary packs: share your glossary terms (Japanese term → English, with a category) as a
`.zip` with `manifest.json` + `glossary.json`, like OCR data packs: your pack name with a
version that goes up only when the contents changed, a history log, a review window before
anything is exported, imported or merged. Nothing else is in them (no translations, no
DeepL cache)."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from jisho_lens import __version__
from jisho_lens.core.ocr_data.packs import (
    ALL_ANSWERS,
    DIFFERS,
    KEEP_MINE,
    NEW,
    REMOVED,
    SAME,
    USE_THEIRS,
    Answer,
    PackError,
    ReviewRow,
    merge_contributions,
    merge_sources,
    order_packs,
)
from jisho_lens.core.ocr_data.provenance import (
    LogEntry,
    PackInfo,
    clean_name,
    merge_logs,
)
from jisho_lens.core.translation.terms import TermStore, clean, clean_category, term_id

PACK_FORMAT = "jisho-lens-glossary-pack"
OCR_PACK_FORMAT = "jisho-lens-ocr-pack"
FORMAT = 1
MAX_FILE = 5 * 1024 * 1024  # glossary.json, uncompressed
MAX_TERMS = 50_000
NAMES = {"manifest.json", "glossary.json"}


@dataclass
class PackTerm:
    """A term in a pack (the review rows' `sample`)."""

    ja: str
    en: str
    category: str = ""
    contributor: str = ""
    source_label: str = "own data"  # where your term came from (export review)

    @property
    def id(self) -> str:
        return term_id(self.category, self.ja)


@dataclass
class GlossaryPack:
    path: Path
    manifest: dict
    samples: dict[str, PackTerm]  # by term id (named like OCR packs' for shared helpers)
    info: PackInfo | None = None
    stamp: tuple = ()
    skipped: int = 0
    sizes: dict = field(default_factory=dict)

    @property
    def label(self) -> str:
        return self.info.label if self.info else self.path.stem

    @property
    def name(self) -> str:
        return self.path.name

    def check_unchanged(self) -> None:
        try:
            st = self.path.stat()
        except OSError as exc:
            raise PackError(f"{self.path.name} is gone") from exc
        if self.stamp and (st.st_size, st.st_mtime_ns) != self.stamp:
            raise PackError(f"{self.path.name} changed since it was checked: add it again")


class LocalGlossary:
    """Your glossary seen as a pack (export review)."""

    info = None
    skipped = 0
    sizes: dict = {}

    def __init__(self) -> None:
        self.name = self.label = "your glossary"


# ---------------------------------------------------------------- reading
def read_glossary_pack(path: Path) -> GlossaryPack:
    """Check a glossary pack (only the expected files, sizes, JSON shape). Raises
    PackError, with a clear message for an OCR data pack."""
    path = Path(path)
    try:
        st = path.stat()
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
            names = {i.filename for i in infos}
            ocr = "OCR data pack: import it in History → OCR data"
            if any(n.startswith("samples/") for n in names):
                raise PackError(f"this is an {ocr}")
            if "manifest.json" in names:  # say what it is, whatever else is in it
                try:
                    kind = json.loads(zf.read("manifest.json").decode("utf-8")).get("format")
                except (ValueError, UnicodeDecodeError, AttributeError):
                    kind = None
                if kind == OCR_PACK_FORMAT:
                    raise PackError(f"this is an {ocr}")
            if names - NAMES or "manifest.json" not in names or "glossary.json" not in names:
                raise PackError("not a glossary pack (unexpected files)")
            for i in infos:
                if i.file_size > MAX_FILE:
                    raise PackError(f"{i.filename} is too big")
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            data = json.loads(zf.read("glossary.json").decode("utf-8"))
    except PackError:
        raise
    except (OSError, zipfile.BadZipFile, UnicodeDecodeError, ValueError, KeyError) as exc:
        raise PackError(f"damaged or not a glossary pack: {exc}") from exc
    if not isinstance(manifest, dict):
        raise PackError("not a glossary pack (no manifest)")
    if manifest.get("format") == OCR_PACK_FORMAT:
        raise PackError("this is an OCR data pack: import it in History → OCR data")
    if manifest.get("format") != PACK_FORMAT:
        raise PackError("not a glossary pack")
    if not isinstance(manifest.get("version"), int) or manifest["version"] > FORMAT:
        raise PackError("made by a newer Jisho Lens: update the app to read it")
    raw = data.get("terms") if isinstance(data, dict) else None
    if not isinstance(raw, list) or len(raw) > MAX_TERMS:
        raise PackError("the glossary in the pack can't be read")
    terms: dict[str, PackTerm] = {}
    for d in raw:
        if not isinstance(d, dict):
            continue
        ja, en = clean(str(d.get("ja", ""))), clean(str(d.get("en", "")))
        if not ja or not en:
            continue
        t = PackTerm(ja, en, clean_category(str(d.get("category", ""))),
                     str(d.get("contributor", ""))[:32])
        terms[t.id] = t
    info = PackInfo.from_manifest(manifest, path.name, list(terms))
    return GlossaryPack(path, manifest, terms, info, (st.st_size, st.st_mtime_ns))


# ---------------------------------------------------------------- writing
def _content(terms) -> dict[str, str]:
    return {t.id: hashlib.sha256(t.en.encode("utf-8")).hexdigest()[:16] for t in terms}


def _changes(old: dict | None, new: dict) -> tuple[str, bool]:
    if old is None:
        return "", False
    added = len(new.keys() - old.keys())
    removed = len(old.keys() - new.keys())
    changed = sum(old[k] != new[k] for k in new.keys() & old.keys())
    parts = [f"{n} {w}" for n, w in ((added, "new"), (changed, "changed"),
                                      (removed, "removed")) if n]
    return ", ".join(parts), not parts


def release_entry(store: TermStore, name: str, action: str, sources: str, terms
                  ) -> tuple[LogEntry, bool, dict, str]:
    """The history-log line of a release of your glossary pack `name`: the next version,
    or the same version again when nothing changed. (entry, unchanged?, content, pack ID)"""
    from jisho_lens.core.categories import category_summary

    name = clean_name(name)
    last, old, last_id = store.provenance.last_release(name)
    content = _content(terms)
    changes, unchanged = _changes(old, content) if last else ("first release", False)
    version = last if unchanged else last + 1
    entry = LogEntry(name=name, version=version, date=time.strftime("%Y-%m-%dT%H:%M:%S"),
                     contributor=store.contributor(), action=action, sources=sources,
                     samples=len(content),
                     categories=category_summary(t.category for t in terms),
                     changes=changes)
    return entry, unchanged, content, (last_id if unchanged and last_id else uuid.uuid4().hex)


def release_preview(store: TermStore, name: str, terms) -> tuple[int, str, bool]:
    """(the version this release gets, what changed, unchanged?) before writing it."""
    entry, unchanged, _c, _p = release_entry(store, name, "exported", "", terms)
    return entry.version, entry.changes, unchanged


def write_pack(store: TermStore, path: Path, terms, release, log) -> int:
    entry, unchanged, content, pack_id = release
    manifest = {
        "format": PACK_FORMAT, "version": FORMAT, "app_version": __version__,
        "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "contributor": store.contributor(),
        "terms": len(terms), "pack_id": pack_id, "name": entry.name,
        "series_version": entry.version, "sources": entry.sources,
        "log": [e.__dict__ for e in log],
    }
    data = {"terms": [{"ja": t.ja, "en": t.en, "category": t.category,
                       "contributor": t.contributor} for t in terms]}
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, indent=1))
            zf.writestr("glossary.json", json.dumps(data, ensure_ascii=False, indent=1))
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    if not unchanged:
        store.provenance.record_release(entry, content, pack_id)
    return len(terms)


# ---------------------------------------------------------------- export
def review_export(store: TermStore) -> list[ReviewRow]:
    """One row per term of your glossary (all included): Japanese, its English."""
    pack = LocalGlossary()
    rows = []
    for t in store.all():
        pt = PackTerm(t.ja, t.en, t.category, t.contributor, t.source_label)
        rows.append(ReviewRow(t.id, NEW, t.ja, None, [Answer(t.en, t.contributor, pack.name)],
                              pt, pack))
    return rows


def apply_export(store: TermStore, rows: list[ReviewRow], path: Path, name: str) -> int:
    terms = [r.sample for r in rows if r.include]
    if not terms:
        raise PackError("nothing to export: no terms are ticked")
    label, _uses, _own = store.using()
    release = release_entry(store, name, "exported", label, terms)
    entry, unchanged = release[0], release[1]
    log = merge_logs([] if unchanged else [entry], store.provenance.series_log(entry.name),
                     store.provenance.used_logs(store.by_id()))
    return write_pack(store, path, terms, release, log)


# ---------------------------------------------------------------- import
def review_import(store: TermStore, pack: GlossaryPack) -> list[ReviewRow]:
    """One row per term of the pack: New (you don't have it in that category), Different
    answer (you have another English: Keep mine by default), Same (nothing to do)."""
    mine = store.by_id()
    rows = []
    for tid, t in pack.samples.items():
        answers = [Answer(t.en, t.contributor, pack.name, pack)]
        have = mine.get(tid)
        if have is None:
            rows.append(ReviewRow(tid, NEW, t.ja, None, answers, t, pack))
        elif have.en == t.en:
            rows.append(ReviewRow(tid, SAME, t.ja, have.en, answers, t, pack, include=False))
        else:
            rows.append(ReviewRow(tid, DIFFERS, t.ja, have.en, answers, t, pack,
                                  choice=KEEP_MINE))
    return rows


@dataclass
class GlossaryImportResult:
    added: int = 0
    replaced: int = 0
    kept_mine: int = 0
    skipped: int = 0


def apply_import(store: TermStore, rows: list[ReviewRow]) -> GlossaryImportResult:
    result = GlossaryImportResult()
    pack = rows[0].pack if rows else None
    used, declined, same = [], [], []
    for r in rows:
        t = r.sample
        if r.status == SAME:
            same.append(r.sid)
            continue
        if not r.include or (r.status == DIFFERS and r.choice != USE_THEIRS):
            declined.append(r.sid)
            result.kept_mine += r.status == DIFFERS and r.include
            result.skipped += not r.include
            continue
        store.add(t.ja, t.en, t.category, (pack.label, pack.info.pack_id),
                  contributor=t.contributor)
        used.append(term_id(clean_category(t.category), t.ja))
        result.added += r.status == NEW
        result.replaced += r.status == DIFFERS
    if pack is not None and pack.info is not None:
        store.provenance.record_import(pack.info, used, declined, same)
    return result


# ---------------------------------------------------------------- merge
def _newest(packs: list) -> dict[int, object]:
    from jisho_lens.core.ocr_data.packs import series_key

    newest: dict = {}
    for pack in packs:
        key = series_key(pack)
        if key and (key not in newest or pack.info.version > newest[key].info.version):
            newest[key] = pack
    return {id(p): newest.get(series_key(p), p) for p in packs}


def review_merge(packs: list[GlossaryPack]) -> list[ReviewRow]:
    """One row per term across the packs, newest version first among versions of one pack.
    Packs that disagree give a Different answer row (keep all: the first as the English,
    the others are dropped: a term has one English). A term an older version has but the
    newest version in the merge dropped is Removed in <newer> (unticked)."""
    packs = order_packs(packs)
    newest = _newest(packs)
    by_id: dict[str, ReviewRow] = {}
    rows: list[ReviewRow] = []
    removed = []
    for pack in packs:
        for tid, t in pack.samples.items():
            latest = newest[id(pack)]
            if latest is not pack and tid not in latest.samples:
                removed.append((pack, tid, t))
                continue
            answer = Answer(t.en, t.contributor, pack.name, pack)
            row = by_id.get(tid)
            if row is not None:
                if all(answer.truth != a.truth for a in row.answers):
                    row.answers.append(answer)
                    row.status, row.choice = DIFFERS, 0
                continue
            row = ReviewRow(tid, NEW, t.ja, None, [answer], t, pack)
            by_id[tid] = row
            rows.append(row)
    for pack, tid, t in removed:
        if tid in by_id:
            continue
        row = ReviewRow(tid, REMOVED, t.ja, None, [Answer(t.en, t.contributor, pack.name, pack)],
                        t, pack, include=False, removed_in=newest[id(pack)].label)
        by_id[tid] = row
        rows.append(row)
    return rows


def _chosen(row: ReviewRow) -> Answer:
    if isinstance(row.choice, int) and 0 <= row.choice < len(row.answers):
        return row.answers[row.choice]
    return row.answers[0]


def merged_terms(rows: list[ReviewRow]) -> list[PackTerm]:
    return [PackTerm(r.sample.ja, _chosen(r).truth, r.sample.category, _chosen(r).contributor)
            for r in rows if r.include]


def merge_release_preview(store: TermStore, name: str, rows) -> tuple[int, str, bool]:
    return release_preview(store, name, merged_terms(rows))


def apply_merge(store: TermStore, rows: list[ReviewRow], path: Path, name: str) -> int:
    terms = merged_terms(rows)
    if not terms:
        raise PackError("nothing to merge: no terms are ticked")
    for pack in {id(r.pack): r.pack for r in rows if r.include}.values():
        pack.check_unchanged()
    release = release_entry(store, name, "merged", merge_sources(rows), terms)
    entry, unchanged = release[0], release[1]
    counts = merge_contributions(rows)
    pack_logs = {id(p): p.info.log for r in rows
                 for p in [r.pack] + [a.source for a in r.answers if a.source]
                 if getattr(p, "info", None) and counts.get(id(p))}
    log = merge_logs([] if unchanged else [entry], store.provenance.series_log(entry.name),
                     *pack_logs.values())
    return write_pack(store, path, terms, release, log)


__all__ = ["ALL_ANSWERS", "GlossaryImportResult", "GlossaryPack", "PACK_FORMAT", "PackTerm",
           "apply_export", "apply_import", "apply_merge", "merge_release_preview",
           "read_glossary_pack", "release_preview", "review_export", "review_import",
           "review_merge"]
