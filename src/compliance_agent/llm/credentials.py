"""API keys kept in Windows Credential Manager.

# ported from legacy credentials.py

Credential Manager encrypts the key under the user's Windows login, so it is
never stored in settings.toml, logs, backups, or environment variables.
On non-Windows platforms ``STORE`` is ``None`` and tests inject ``MemoryStore``.
"""

from __future__ import annotations

import sys
from typing import Protocol

PREFIX = "Compliance Agent: "


class CredentialError(Exception):
    """Raised when saving or reading a credential fails validation or OS access."""


class CredentialStore(Protocol):
    """Minimal read/write/delete backend for credential secrets."""

    def read(self, target: str) -> str | None: ...
    def write(self, target: str, secret: str) -> None: ...
    def delete(self, target: str) -> bool: ...


class MemoryStore:
    """In-memory credential store for automated tests."""

    def __init__(self) -> None:
        self.items: dict[str, str] = {}

    def read(self, target: str) -> str | None:
        return self.items.get(target)

    def write(self, target: str, secret: str) -> None:
        self.items[target] = secret

    def delete(self, target: str) -> bool:
        return self.items.pop(target, None) is not None


class WindowsStore:
    """Windows Credential Manager backend via ``advapi32`` (ctypes, zero dependencies)."""

    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2
    ERROR_NOT_FOUND = 1168

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self.ctypes = ctypes

        class CREDENTIAL(ctypes.Structure):
            _fields_ = [
                ("Flags", wintypes.DWORD),
                ("Type", wintypes.DWORD),
                ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR),
                ("LastWritten", wintypes.FILETIME),
                ("CredentialBlobSize", wintypes.DWORD),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_char)),
                ("Persist", wintypes.DWORD),
                ("AttributeCount", wintypes.DWORD),
                ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR),
                ("UserName", wintypes.LPWSTR),
            ]

        self.CREDENTIAL = CREDENTIAL
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        self._read = adv.CredReadW
        self._read.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.POINTER(CREDENTIAL)),
        ]
        self._read.restype = wintypes.BOOL
        self._write = adv.CredWriteW
        self._write.argtypes = [ctypes.POINTER(CREDENTIAL), wintypes.DWORD]
        self._write.restype = wintypes.BOOL
        self._delete = adv.CredDeleteW
        self._delete.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        self._delete.restype = wintypes.BOOL
        self._free = adv.CredFree
        self._free.argtypes = [ctypes.c_void_p]

    def _fail(self, what: str) -> None:
        code = self.ctypes.get_last_error()
        raise CredentialError(f"Windows Credential Manager couldn't {what} (error {code}).")

    def read(self, target: str) -> str | None:
        ctypes = self.ctypes
        ptr = ctypes.POINTER(self.CREDENTIAL)()
        if not self._read(target, self.CRED_TYPE_GENERIC, 0, ctypes.byref(ptr)):
            if ctypes.get_last_error() == self.ERROR_NOT_FOUND:
                return None
            self._fail("read the key")
        try:
            cred = ptr.contents
            blob = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
        finally:
            self._free(ptr)
        return blob.decode("utf-16-le")

    def write(self, target: str, secret: str) -> None:
        ctypes = self.ctypes
        data = secret.encode("utf-16-le")
        buf = ctypes.create_string_buffer(data, len(data))
        cred = self.CREDENTIAL()
        cred.Type = self.CRED_TYPE_GENERIC
        cred.TargetName = target
        cred.Comment = "API key used by Compliance Agent"
        cred.CredentialBlobSize = len(data)
        cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))
        cred.Persist = self.CRED_PERSIST_LOCAL_MACHINE
        cred.UserName = "compliance-agent"
        if not self._write(ctypes.byref(cred), 0):
            self._fail("save the key")

    def delete(self, target: str) -> bool:
        if not self._delete(target, self.CRED_TYPE_GENERIC, 0):
            if self.ctypes.get_last_error() == self.ERROR_NOT_FOUND:
                return False
            self._fail("remove the key")
        return True


def _default_store() -> CredentialStore | None:
    if sys.platform != "win32":
        return None
    try:
        return WindowsStore()
    except Exception:
        return None


STORE: CredentialStore | None = _default_store()


def available() -> bool:
    """True when a credential store is active."""
    return STORE is not None


def get(name: str) -> str | None:
    """Return the saved key for ``name`` (profile's ``api_key_env``), or None."""
    if STORE is None or not name:
        return None
    try:
        return STORE.read(PREFIX + name) or None
    except Exception:
        return None


def save(name: str, secret: str) -> None:
    """Validate and persist ``secret`` under ``PREFIX + name``."""
    cleaned = (secret or "").strip()
    if not cleaned:
        raise CredentialError("The key is empty.")
    if any(ch.isspace() for ch in cleaned):
        raise CredentialError("The key has a space or line break in it – paste only the key itself.")
    if STORE is None:
        raise CredentialError(
            "Saving a key needs Windows (Credential Manager). Set the environment variable instead."
        )
    STORE.write(PREFIX + name, cleaned)


def remove(name: str) -> bool:
    """Delete a saved key; returns True if a stored credential existed."""
    if STORE is None or not name:
        return False
    return STORE.delete(PREFIX + name)


def masked(secret: str | None) -> str:
    """Return a non-sensitive preview like ``'sk-…wxyz'``."""
    if not secret:
        return ""
    return f"{secret[:3]}…{secret[-4:]}" if len(secret) > 10 else "…"
