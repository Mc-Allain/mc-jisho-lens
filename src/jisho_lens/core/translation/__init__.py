"""Translation (Phase 5): provider interface, DeepL, the key, the DeepL cache."""

from jisho_lens.core.translation.base import (
    REASONS,
    Provider,
    TranslationError,
    text_key,
)
from jisho_lens.core.translation.cache import DeepLCache
from jisho_lens.core.translation.deepl import DeepLProvider, is_free_key
from jisho_lens.core.translation.keystore import (
    CredentialKeyStore,
    MemoryKeyStore,
    default_store,
)
from jisho_lens.core.translation.records import (
    CONFIRMED,
    EDITED,
    TranslationRecord,
    TranslationStore,
)
from jisho_lens.core.translation.service import TranslationOutcome, TranslationService

__all__ = ["CONFIRMED", "EDITED", "REASONS", "CredentialKeyStore", "DeepLCache",
           "DeepLProvider", "MemoryKeyStore", "TranslationRecord", "TranslationStore",
           "Provider", "TranslationError", "TranslationOutcome", "TranslationService",
           "default_store", "is_free_key", "text_key"]
