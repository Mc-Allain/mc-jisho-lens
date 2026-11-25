"""DeepL over its HTTPS API (no extra package). Free keys end in ":fx" and use
api-free.deepl.com; others use api.deepl.com. The key is sent only to DeepL and never
logged."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable

from jisho_lens.core.translation.base import (
    BAD_KEY,
    BUSY,
    FAILED,
    NO_KEY,
    OFFLINE,
    QUOTA,
    TranslationError,
)

log = logging.getLogger(__name__)

FREE_URL = "https://api-free.deepl.com"
PRO_URL = "https://api.deepl.com"
TIMEOUT = 15  # seconds

# (method, url, headers, body bytes or None) -> (status, body bytes); raises OSError when
# DeepL can't be reached. Replaced in tests: nothing is sent to DeepL from tests.
Http = Callable[[str, str, dict, bytes | None], tuple[int, bytes]]


def _urllib_http(method: str, url: str, headers: dict, body: bytes | None) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read() or b""


def is_free_key(key: str) -> bool:
    return key.strip().endswith(":fx")


def _error_for(status: int) -> TranslationError:
    if status in (401, 403):
        return TranslationError(BAD_KEY)
    if status == 456:
        return TranslationError(QUOTA)
    if status in (429, 503, 529):
        return TranslationError(BUSY)
    return TranslationError(FAILED, f"DeepL answered {status}")


class DeepLProvider:
    name = "DeepL"

    def __init__(self, key: str, target: str = "EN-US", http: Http | None = None) -> None:
        self.key = (key or "").strip()
        self.target = target
        self._http = http or _urllib_http

    @property
    def plan(self) -> str:
        return "Free" if is_free_key(self.key) else "Pro"

    @property
    def base_url(self) -> str:
        return FREE_URL if is_free_key(self.key) else PRO_URL

    def _call(self, method: str, path: str, payload: dict | None = None,
              ok=(200,)) -> dict:
        if not self.key:
            raise TranslationError(NO_KEY)
        headers = {"Authorization": f"DeepL-Auth-Key {self.key}",
                   "User-Agent": "mc-jisho-lens"}
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            status, raw = self._http(method, self.base_url + path, headers, body)
        except OSError as exc:  # no network, DNS, timeout, TLS
            raise TranslationError(OFFLINE, str(exc)) from exc
        if status not in ok:
            log.info("DeepL %s %s -> %s", method, path, status)
            raise _error_for(status)
        if not raw.strip():
            return {}  # e.g. 204 after deleting a glossary
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise TranslationError(FAILED, "DeepL's answer couldn't be read") from exc
        if not isinstance(data, dict):
            raise TranslationError(FAILED, "DeepL's answer couldn't be read")
        return data

    def translate(self, text: str, glossary_id: str | None = None) -> str:
        """`glossary_id`: your remembered terms (DeepL then uses your English for them)."""
        if not text.strip():
            return ""
        payload = {"text": [text], "source_lang": "JA", "target_lang": self.target,
                   "preserve_formatting": True}
        if glossary_id:
            payload["glossary_id"] = glossary_id
        data = self._call("POST", "/v2/translate", payload)
        items = data.get("translations")
        if not (isinstance(items, list) and items and isinstance(items[0], dict)
                and isinstance(items[0].get("text"), str)):
            raise TranslationError(FAILED, "DeepL's answer had no translation")
        return items[0]["text"]

    def create_glossary(self, entries: str) -> str:
        """Upload your remembered terms ("Japanese<TAB>English" lines); returns its id."""
        data = self._call("POST", "/v2/glossaries", {
            "name": "mc-jisho-lens terms", "source_lang": "ja", "target_lang": "en",
            "entries": entries, "entries_format": "tsv"}, ok=(200, 201))
        gid = data.get("glossary_id")
        if not isinstance(gid, str) or not gid:
            raise TranslationError(FAILED, "DeepL didn't return a glossary")
        return gid

    def delete_glossary(self, glossary_id: str) -> None:
        self._call("DELETE", f"/v2/glossaries/{glossary_id}", ok=(200, 204, 404))

    def usage(self) -> tuple[int, int]:
        """(characters used, limit) this billing period; checks the key."""
        data = self._call("GET", "/v2/usage")
        try:
            return int(data.get("character_count", 0)), int(data.get("character_limit", 0))
        except (TypeError, ValueError) as exc:
            raise TranslationError(FAILED, "DeepL's answer couldn't be read") from exc
