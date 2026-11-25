"""The glossary: Japanese terms and the English you want for them (キボ → Kibo), each with
a category (e.g. Azur Promilia JP; "" = no category). Your own data, kept until you delete
it. Categories can be turned off and are ranked: when the same Japanese term is in two
categories that are on, the higher-ranked category's English is used. The terms of the
categories that are on are sent to DeepL as a glossary."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from jisho_lens.core.translation.cache import default_folder

log = logging.getLogger(__name__)

FORMAT = 2
MAX_TERM = 100  # characters

# The starting list: added once to a glossary (deleted terms don't come back; a term you
# already have in that category keeps your English). Only names whose official English is
# confirmed (2026-11: Azur Promilia's English beta is in 2027; most terms aren't announced).
STARTER_CATEGORY = "Azur Promilia JP"
STARTER_VERSION = 1
STARTER = [
    ("アズールプロミリア", "Azur Promilia"),  # the game's title
    ("プロミリア", "Promilia"),  # its world
    ("キボ", "Kibo"),  # the creature companions (Manjuu's "Kibo Safari")
]


def clean(term: str) -> str:
    """One line, single spaces; glossary entries can't hold tabs or line breaks."""
    return " ".join((term or "").replace("\t", " ").split())[:MAX_TERM]


def clean_category(name: str) -> str:
    from jisho_lens.core.categories import clean_category as clean_cat

    return clean_cat(name or "")


@dataclass
class Term:
    ja: str
    en: str
    category: str = ""
    created: str = ""
    contributor: str = ""  # anonymous ID of who added it ("" = unknown)
    source_pack: str = ""  # the glossary pack it came from ("" = your own)
    source_pack_id: str = ""

    @property
    def key(self) -> tuple[str, str]:
        return (self.category, self.ja)

    @property
    def id(self) -> str:
        """Stable ID in packs and import records: category and Japanese term."""
        return term_id(self.category, self.ja)

    @property
    def source_label(self) -> str:
        return self.source_pack if self.source_pack_id else "own data"


def term_id(category: str, ja: str) -> str:
    return f"{category}\x1f{ja}"


class TermStore:
    def __init__(self, folder: Path | None = None, starter: bool = True,
                 contributor=None) -> None:
        """`starter`: add the starting list once (tests turn it off). `contributor`: () ->
        the anonymous ID of this copy of the app (shared with OCR and translation data)."""
        from jisho_lens.core.ocr_data.provenance import Provenance

        self.folder = Path(folder) if folder is not None else default_folder()
        self._use_starter = starter
        self.contributor = contributor or (lambda: "")
        # your glossary pack names and versions, and the glossary packs you imported
        self.provenance = Provenance(self.folder / "glossary-packs")
        self.path = self.folder / "terms.json"
        self._lock = threading.Lock()
        self._terms: dict[tuple[str, str], Term] | None = None
        self._categories: list[dict] = []  # ranked: [{"name": "", "on": True}, ...]
        self._glossary: dict = {}  # {"id": DeepL's glossary id, "hash": of its entries}
        self._starter = 0  # which starting list was added

    # ---- reading
    def _load(self) -> dict[tuple[str, str], Term]:
        if self._terms is None:
            self._terms, self._categories, self._glossary = {}, [], {}
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                for d in (data.get("terms") or []):
                    if not isinstance(d, dict):
                        continue
                    ja, en = clean(str(d.get("ja", ""))), clean(str(d.get("en", "")))
                    cat = clean_category(str(d.get("category", "")))  # older: none
                    if ja and en:
                        self._terms[(cat, ja)] = Term(
                            ja, en, cat, str(d.get("created", "")),
                            str(d.get("contributor", ""))[:32],
                            str(d.get("source_pack", ""))[:100],
                            str(d.get("source_pack_id", ""))[:64])
                for c in (data.get("categories") or []):
                    if isinstance(c, dict) and isinstance(c.get("name"), str):
                        name = clean_category(c["name"])
                        if all(x["name"] != name for x in self._categories):
                            self._categories.append({"name": name,
                                                     "on": bool(c.get("on", True))})
                if isinstance(data.get("starter"), int):
                    self._starter = data["starter"]
                g = data.get("glossary")
                if isinstance(g, dict) and isinstance(g.get("id"), str):
                    self._glossary = {"id": g["id"], "hash": str(g.get("hash", ""))}
            except FileNotFoundError:
                pass
            except (OSError, ValueError, AttributeError) as exc:
                log.warning("glossary unreadable (%s); starting empty", exc)
            self._add_starter()
            self._add_missing_categories()
        return self._terms

    def _add_starter(self) -> None:
        """Add the starting list once (see STARTER)."""
        if not self._use_starter or self._starter >= STARTER_VERSION:
            return
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        for ja, en in STARTER:
            self._terms.setdefault((STARTER_CATEGORY, ja), Term(ja, en, STARTER_CATEGORY, now))
        self._starter = STARTER_VERSION
        self._add_missing_categories()
        try:
            self._save()
        except OSError as exc:
            log.warning("saving the glossary failed: %s", exc)

    def _add_missing_categories(self) -> None:
        """Every category in use has a place in the ranking (new ones last, on)."""
        names = {c["name"] for c in self._categories}
        for t in self._terms.values():
            if t.category not in names:
                self._categories.append({"name": t.category, "on": True})
                names.add(t.category)

    def all(self) -> list[Term]:
        with self._lock:
            rank = {c["name"]: i for i, c in enumerate(self._categories_loaded())}
            return sorted(self._load().values(),
                          key=lambda t: (rank.get(t.category, 999), t.ja))

    def _categories_loaded(self) -> list[dict]:
        self._load()
        return self._categories

    def categories(self) -> list[tuple[str, bool]]:
        """(name, on) of the categories with terms, highest rank first; "" is "No
        category". (An emptied category keeps its place and setting for when it's used
        again.)"""
        with self._lock:
            used = {t.category for t in self._load().values()}
            return [(c["name"], c["on"]) for c in self._categories_loaded()
                    if c["name"] in used]

    def category_names(self) -> list[str]:
        return [name for name, _on in self.categories() if name]

    def active(self) -> dict[str, Term]:
        """The term used for each Japanese term: from the highest-ranked category that is
        on (categories that are off aren't used)."""
        with self._lock:
            order = [c["name"] for c in self._categories_loaded() if c["on"]]
            by_ja: dict[str, Term] = {}
            for cat in order:
                for t in self._load().values():
                    if t.category == cat and t.ja not in by_ja:
                        by_ja[t.ja] = t
            return by_ja

    def overridden(self) -> set[tuple[str, str]]:
        """Terms of categories that are on but not used, because a higher-ranked category
        has the same Japanese term (the table warns about these)."""
        used = {t.key for t in self.active().values()}
        on = {name for name, is_on in self.categories() if is_on}
        return {t.key for t in self.all() if t.category in on and t.key not in used}

    def entries(self) -> str:
        """The glossary as DeepL takes it: one "Japanese<TAB>English" line per term used."""
        return "\n".join(f"{t.ja}\t{t.en}" for _ja, t in sorted(self.active().items()))

    def entries_hash(self) -> str:
        """Changes whenever the terms used change ("" without terms)."""
        entries = self.entries()
        return hashlib.sha256(entries.encode("utf-8")).hexdigest()[:12] if entries else ""

    def glossary(self) -> dict:
        with self._lock:
            self._load()
            return dict(self._glossary)

    # ---- writing
    def _save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        data = {"format": FORMAT,
                "terms": [{"ja": t.ja, "en": t.en, "category": t.category,
                           "created": t.created, "contributor": t.contributor,
                           "source_pack": t.source_pack, "source_pack_id": t.source_pack_id}
                          for t in self._load().values()],
                "categories": self._categories,
                "glossary": self._glossary,
                "starter": self._starter}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def add(self, ja: str, en: str, category: str = "", source: tuple[str, str] = ("", ""),
            contributor: str | None = None) -> Term:
        """Add a term, or change the English of the same term in that category. A term you
        add or change is your own (`source` = (pack label, pack id) for imported ones)."""
        ja, en, category = clean(ja), clean(en), clean_category(category)
        if not ja or not en:
            raise ValueError("a term needs its Japanese and its English")
        mine = contributor is None
        if mine:
            contributor = self.contributor()
        with self._lock:
            terms = self._load()
            old = terms.get((category, ja))
            terms[(category, ja)] = Term(ja, en, category, old.created if old else
                                         time.strftime("%Y-%m-%dT%H:%M:%S"),
                                         contributor or "", source[0], source[1])
            self._add_missing_categories()
            self._save()
            return terms[(category, ja)]

    def update(self, old: Term, ja: str, en: str, category: str = "") -> Term:
        """Change a term (its Japanese, English or category)."""
        with self._lock:
            self._load().pop(old.key, None)
        try:
            return self.add(ja, en, category)
        except ValueError:
            self.add(old.ja, old.en, old.category)  # nothing lost on a bad edit
            raise

    def by_id(self) -> dict[str, Term]:
        return {t.id: t for t in self.all()}

    def using(self) -> tuple[str, list, bool]:
        """('KaiGL v2 (partial) + own data', pack uses, own terms?) like OCR data's."""
        from jisho_lens.core.ocr_data.provenance import using_label

        terms = self.by_id()
        uses = self.provenance.uses(terms)
        own = any(not t.source_pack_id for t in terms.values())
        return using_label(uses, own), uses, own

    def remove(self, ja: str, category: str | None = None) -> bool:
        """Delete a term (in `category`, or in every category)."""
        ja = clean(ja)
        with self._lock:
            terms = self._load()
            keys = [k for k in terms if k[1] == ja
                    and (category is None or k[0] == clean_category(category))]
            for k in keys:
                del terms[k]
            if keys:
                self._save()
            return bool(keys)

    def set_on(self, category: str, on: bool) -> None:
        with self._lock:
            for c in self._categories_loaded():
                if c["name"] == category:
                    c["on"] = bool(on)
            self._save()

    def move(self, category: str, step: int) -> None:
        """Rank a category higher (step -1) or lower (+1)."""
        with self._lock:
            cats = self._categories_loaded()
            i = next((n for n, c in enumerate(cats) if c["name"] == category), None)
            if i is None:
                return
            j = max(0, min(len(cats) - 1, i + step))
            cats.insert(j, cats.pop(i))
            self._save()

    def set_glossary(self, glossary_id: str, entries_hash: str) -> None:
        with self._lock:
            self._load()
            self._glossary = {"id": glossary_id, "hash": entries_hash} if glossary_id else {}
            self._save()
