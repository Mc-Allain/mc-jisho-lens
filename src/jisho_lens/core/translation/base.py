"""Translation provider interface (SPEC §3.3): DeepL now; other providers (offline models)
can be added later as modules."""

from __future__ import annotations

from typing import Protocol

# why a translation failed; the window shows the captured text with this reason
NO_KEY = "no_key"
BAD_KEY = "bad_key"
QUOTA = "quota"
BUSY = "busy"
OFFLINE = "offline"
FAILED = "failed"

REASONS = {
    NO_KEY: "Add a DeepL key in Settings to translate.",
    BAD_KEY: "DeepL didn't accept the key. Check it in Settings.",
    QUOTA: "Your DeepL quota for this month is used up.",
    BUSY: "DeepL is busy right now. Try again in a moment.",
    OFFLINE: "No connection to DeepL. Check your internet connection.",
    FAILED: "DeepL couldn't translate this.",
}


class TranslationError(Exception):
    """A translation that didn't happen; `kind` is one of the reasons above."""

    def __init__(self, kind: str, detail: str = "") -> None:
        super().__init__(detail or REASONS.get(kind, kind))
        self.kind = kind
        self.detail = detail

    @property
    def reason(self) -> str:
        return REASONS.get(self.kind, REASONS[FAILED])


class Provider(Protocol):
    name: str

    def translate(self, text: str) -> str:
        """Japanese -> English. Raises TranslationError."""
        ...


def text_key(text: str) -> str:
    """The same text ignoring spaces and line breaks (the cache and records use this)."""
    return "".join((text or "").split())
