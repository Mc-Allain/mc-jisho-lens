"""Translation core: DeepL over HTTPS (a fake HTTP layer; nothing is sent to DeepL), the
key in Credential Manager, the DeepL cache, the background service."""

import json
import time
import uuid

import pytest
from PySide6.QtCore import QCoreApplication

from jisho_lens.core.translation import (
    DeepLCache,
    DeepLProvider,
    MemoryKeyStore,
    TranslationError,
    TranslationService,
    is_free_key,
    text_key,
)
from jisho_lens.core.translation.base import BAD_KEY, BUSY, FAILED, NO_KEY, OFFLINE, QUOTA


class FakeDeepL:
    """Answers like DeepL; records what was asked."""

    def __init__(self, status=200, english="Let's stop by the chief's house!", raw=None,
                 error=None):
        self.status, self.english, self.raw, self.error = status, english, raw, error
        self.calls = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, json.loads(body) if body else None))
        if self.error:
            raise self.error
        if self.raw is not None:
            return self.status, self.raw
        if url.endswith("/v2/usage"):
            return self.status, json.dumps({"character_count": 1200,
                                            "character_limit": 500000}).encode()
        if "/v2/glossaries" in url:  # remembered terms
            status = getattr(self, "glossary_status", 201 if method == "POST" else 204)
            if status not in (200, 201):
                return status, b""
            self.glossaries = getattr(self, "glossaries", 0) + 1
            return status, json.dumps({"glossary_id": f"g{self.glossaries}"}).encode()
        return self.status, json.dumps({"translations": [{"text": self.english}]}).encode()

    def glossary_calls(self):
        return [(m, url.rsplit("/v2/", 1)[1], body) for m, url, _h, body in self.calls
                if "/v2/glossaries" in url]

    def translate_calls(self):
        return [body for m, url, _h, body in self.calls if url.endswith("/v2/translate")]


KEY_FREE = "00000000-0000-0000-0000-000000000000:fx"
KEY_PRO = "00000000-0000-0000-0000-000000000000"


# ---------- DeepL provider
def test_free_and_pro_keys_use_their_own_address():
    assert is_free_key(KEY_FREE) and not is_free_key(KEY_PRO)
    assert is_free_key("  " + KEY_FREE + "\n")  # pasted with spaces
    http = FakeDeepL()
    DeepLProvider(KEY_FREE, http=http).translate("村長の家に寄るぞ！")
    DeepLProvider(KEY_PRO, http=http).translate("村長の家に寄るぞ！")
    assert http.calls[0][1] == "https://api-free.deepl.com/v2/translate"
    assert http.calls[1][1] == "https://api.deepl.com/v2/translate"
    assert DeepLProvider(KEY_FREE).plan == "Free" and DeepLProvider(KEY_PRO).plan == "Pro"


def test_request_shape():
    http = FakeDeepL()
    assert DeepLProvider(KEY_FREE, http=http).translate("寄るぞ！\n行こう。") == \
        "Let's stop by the chief's house!"
    method, _url, headers, body = http.calls[0]
    assert method == "POST" and headers["Authorization"] == f"DeepL-Auth-Key {KEY_FREE}"
    assert body == {"text": ["寄るぞ！\n行こう。"], "source_lang": "JA", "target_lang": "EN-US",
                    "preserve_formatting": True}
    assert "mail" not in json.dumps(headers).lower()  # no personal details sent


def test_empty_text_asks_nothing():
    http = FakeDeepL()
    assert DeepLProvider(KEY_FREE, http=http).translate("  \n ") == ""
    assert http.calls == []


@pytest.mark.parametrize("status,kind", [(403, BAD_KEY), (401, BAD_KEY), (456, QUOTA),
                                         (429, BUSY), (503, BUSY), (500, FAILED),
                                         (400, FAILED)])
def test_http_errors_have_reasons(status, kind):
    with pytest.raises(TranslationError) as err:
        DeepLProvider(KEY_FREE, http=FakeDeepL(status=status)).translate("テスト")
    assert err.value.kind == kind and err.value.reason


@pytest.mark.parametrize("raw", [b"not json", b"[]", b'{"translations": []}',
                                 b'{"translations": [{"text": 5}]}', b"\xff\xfe"])
def test_odd_answers_fail_cleanly(raw):
    with pytest.raises(TranslationError) as err:
        DeepLProvider(KEY_FREE, http=FakeDeepL(raw=raw)).translate("テスト")
    assert err.value.kind == FAILED


def test_offline_and_no_key():
    with pytest.raises(TranslationError) as err:
        DeepLProvider(KEY_FREE, http=FakeDeepL(error=OSError("no route"))).translate("テスト")
    assert err.value.kind == OFFLINE
    http = FakeDeepL()
    for key in ("", "   "):
        with pytest.raises(TranslationError) as err:
            DeepLProvider(key, http=http).translate("テスト")
        assert err.value.kind == NO_KEY
    assert http.calls == []


def test_usage_checks_the_key():
    http = FakeDeepL()
    assert DeepLProvider(KEY_FREE, http=http).usage() == (1200, 500000)
    assert http.calls[0][:2] == ("GET", "https://api-free.deepl.com/v2/usage")
    with pytest.raises(TranslationError) as err:
        DeepLProvider(KEY_FREE, http=FakeDeepL(status=403)).usage()
    assert err.value.kind == BAD_KEY


# ---------- the key
def test_memory_key_store():
    store = MemoryKeyStore()
    assert store.get() == ""
    store.set(KEY_FREE)
    assert store.get() == KEY_FREE
    store.delete()
    store.delete()  # twice is fine
    assert store.get() == ""


def test_credential_manager_round_trip():
    """The real Windows store, under a throwaway name (removed afterwards)."""
    from jisho_lens.core.translation.keystore import CredentialKeyStore

    store = CredentialKeyStore(f"mc-jisho-lens/test-{uuid.uuid4().hex}")
    try:
        assert store.get() == ""
        store.set("ключ-キー:fx")  # not only ASCII
        assert store.get() == "ключ-キー:fx"
        store.set(KEY_PRO)  # replaced
        assert store.get() == KEY_PRO
    finally:
        store.delete()
    assert store.get() == ""
    store.delete()  # already gone: fine


# ---------- the DeepL cache
def test_cache_ignores_spaces_and_line_breaks(tmp_path):
    cache = DeepLCache(tmp_path)
    cache.put("村長の家に\n寄るぞ！", "Let's go!")
    assert cache.get("村長の家に寄るぞ！") == "Let's go!"
    assert cache.get(" 村長の家に 寄るぞ！ ") == "Let's go!"
    assert cache.get("村長の家に寄るそ！") is None
    assert text_key("a b\nc") == "abc"


def test_cache_survives_restart_and_keeps_targets_apart(tmp_path):
    DeepLCache(tmp_path).put("寄るぞ", "Stop by", "EN-US")
    DeepLCache(tmp_path).put("寄るぞ", "Call in", "EN-GB")
    cache = DeepLCache(tmp_path)
    assert cache.get("寄るぞ", "EN-US") == "Stop by"
    assert cache.get("寄るぞ", "EN-GB") == "Call in"
    assert len(cache) == 2


def test_cache_empty_text_is_not_kept(tmp_path):
    cache = DeepLCache(tmp_path)
    cache.put("  \n", "nothing")
    assert len(cache) == 0 and cache.get("") is None


def test_cache_limit_drops_least_recently_used(tmp_path):
    cache = DeepLCache(tmp_path, max_mb=0)
    for i in range(50):
        cache.put(f"文{i}", "x" * 200)
        time.sleep(0.001)
    cache.get("文0")  # used again: kept
    size = cache.size_bytes()
    cache.set_limit(size / 2 / 1024 / 1024)
    assert cache.get("文0") == "x" * 200
    assert cache.get("文1") is None  # oldest unused went first
    assert cache.get("文49") is not None
    assert (tmp_path / "deepl-cache.json").stat().st_size <= size / 2 + 50
    cache.set_limit(0)  # no limit: nothing more goes
    assert len(DeepLCache(tmp_path)) == len(cache)


def test_cache_newest_stays_even_if_bigger_than_the_limit(tmp_path):
    cache = DeepLCache(tmp_path, max_mb=0.0001)  # about 100 bytes
    cache.put("長い", "y" * 1000)
    assert cache.get("長い") == "y" * 1000


@pytest.mark.parametrize("content", ["not json", "[]", '{"entries": 5}',
                                     '{"entries": {"EN-US|a": {"en": 3}}}'])
def test_damaged_cache_starts_empty(tmp_path, content):
    (tmp_path / "deepl-cache.json").write_text(content, encoding="utf-8")
    cache = DeepLCache(tmp_path)
    assert cache.get("a") is None
    cache.put("b", "B")
    assert DeepLCache(tmp_path).get("b") == "B"


def test_cache_clear_and_flush(tmp_path):
    cache = DeepLCache(tmp_path)
    cache.put("a", "A")
    cache.get("a")
    cache.flush()
    assert DeepLCache(tmp_path).get("a") == "A"
    cache.clear()
    assert DeepLCache(tmp_path).get("a") is None and len(cache) == 0


# ---------- the service
@pytest.fixture
def qapp():
    return QCoreApplication.instance() or QCoreApplication([])


def wait_for(outcomes, n=1):
    for _ in range(300):
        QCoreApplication.processEvents()
        if len(outcomes) >= n:
            return
        time.sleep(0.01)
    raise AssertionError("no translation came back")


def service(tmp_path, key=KEY_FREE, http=None):
    s = TranslationService(MemoryKeyStore(key), DeepLCache(tmp_path), http=http or FakeDeepL())
    outcomes = []
    s.finished.connect(outcomes.append)
    return s, outcomes


def test_service_asks_deepl_once_then_uses_the_cache(qapp, tmp_path):
    http = FakeDeepL()
    s, outcomes = service(tmp_path, http=http)
    s.request("寄るぞ！")
    wait_for(outcomes)
    assert outcomes[0].english == "Let's stop by the chief's house!" and not outcomes[0].cached
    s.request("寄る ぞ！")  # the same text
    assert outcomes[1].cached and outcomes[1].english == outcomes[0].english  # at once
    assert len(http.calls) == 1


def test_service_without_key_or_with_errors(qapp, tmp_path):
    s, outcomes = service(tmp_path, key="")
    s.request("寄るぞ！")
    assert outcomes[0].english is None and outcomes[0].error.kind == NO_KEY
    s2, outcomes2 = service(tmp_path / "b", http=FakeDeepL(status=456))
    s2.request("寄るぞ！")
    wait_for(outcomes2)
    assert outcomes2[0].error.kind == QUOTA
    assert s2.cached("寄るぞ！") is None  # failures aren't cached


def test_service_job_ids_tell_old_answers_apart(qapp, tmp_path):
    s, outcomes = service(tmp_path)
    first = s.request("一つ目")
    second = s.request("二つ目")
    wait_for(outcomes, 2)
    assert first < second == s.current_job
    assert {o.job for o in outcomes} == {first, second}
