"""The DeepL key in Windows Credential Manager (SPEC §3.3: never in plain-text config),
through the Win32 credential functions (no extra package)."""

from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import wintypes

log = logging.getLogger(__name__)

TARGET = "mc-jisho-lens/deepl"
CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
ERROR_NOT_FOUND = 1168


class _CREDENTIAL(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


class KeyStoreError(OSError):
    pass


class CredentialKeyStore:
    """get / set / delete one secret in Credential Manager under `target`."""

    def __init__(self, target: str = TARGET) -> None:
        self.target = target
        if sys.platform != "win32":
            raise KeyStoreError("Credential Manager needs Windows")
        self._api = ctypes.WinDLL("advapi32", use_last_error=True)
        self._api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                        ctypes.POINTER(ctypes.POINTER(_CREDENTIAL))]
        self._api.CredReadW.restype = wintypes.BOOL
        self._api.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIAL), wintypes.DWORD]
        self._api.CredWriteW.restype = wintypes.BOOL
        self._api.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        self._api.CredDeleteW.restype = wintypes.BOOL
        self._api.CredFree.argtypes = [ctypes.c_void_p]
        self._api.CredFree.restype = None

    def get(self) -> str:
        """The stored secret, or "" when there is none."""
        pointer = ctypes.POINTER(_CREDENTIAL)()
        if not self._api.CredReadW(self.target, CRED_TYPE_GENERIC, 0, ctypes.byref(pointer)):
            error = ctypes.get_last_error()
            if error == ERROR_NOT_FOUND:
                return ""
            raise KeyStoreError(f"Credential Manager couldn't read the key (error {error})")
        try:
            cred = pointer.contents
            blob = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
            return blob.decode("utf-16-le")
        finally:
            self._api.CredFree(pointer)

    def set(self, secret: str) -> None:
        data = secret.encode("utf-16-le")
        buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        cred = _CREDENTIAL()
        cred.Type = CRED_TYPE_GENERIC
        cred.TargetName = self.target
        cred.CredentialBlobSize = len(data)
        cred.CredentialBlob = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))
        cred.Persist = CRED_PERSIST_LOCAL_MACHINE
        cred.UserName = "deepl"
        if not self._api.CredWriteW(ctypes.byref(cred), 0):
            raise KeyStoreError("Credential Manager couldn't save the key "
                                f"(error {ctypes.get_last_error()})")

    def delete(self) -> None:
        if not self._api.CredDeleteW(self.target, CRED_TYPE_GENERIC, 0):
            error = ctypes.get_last_error()
            if error != ERROR_NOT_FOUND:
                raise KeyStoreError(f"Credential Manager couldn't remove the key (error {error})")


class MemoryKeyStore:
    """For tests (and if Credential Manager isn't available): kept in memory only."""

    def __init__(self, secret: str = "") -> None:
        self.secret = secret

    def get(self) -> str:
        return self.secret

    def set(self, secret: str) -> None:
        self.secret = secret

    def delete(self) -> None:
        self.secret = ""


def default_store():
    try:
        return CredentialKeyStore()
    except (KeyStoreError, OSError) as exc:  # not Windows: the key lasts this session
        log.warning("Credential Manager unavailable (%s); the DeepL key isn't kept", exc)
        return MemoryKeyStore()
