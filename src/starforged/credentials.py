"""Optional Windows CurrentUser protection. No plaintext file fallback."""

import ctypes
from ctypes import wintypes
from hashlib import sha256
import json
import os
from pathlib import Path

from .user_data import atomic_write


class CredentialError(ValueError):
    pass


def available() -> bool:
    return os.name == "nt"


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _protect(data: bytes, entropy: bytes, *, decrypt: bool = False) -> bytes:
    if not available():
        raise CredentialError("Remembering API keys is available on Windows only")
    source, extra = ctypes.create_string_buffer(data), ctypes.create_string_buffer(entropy)
    def blob(buffer, size):
        return _Blob(size, ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    result = _Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    operation = getattr(crypt, "CryptUnprotectData" if decrypt else "CryptProtectData")
    operation.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob),
                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    operation.restype = wintypes.BOOL
    free = ctypes.WinDLL("kernel32").LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    try:
        if not operation(ctypes.byref(blob(source, len(data))), None, ctypes.byref(blob(extra, len(entropy))),
                         None, None, 1, ctypes.byref(result)):
            raise CredentialError("Windows could not protect or unlock the API key. Enter it again.")
        return ctypes.string_at(result.data, result.size)
    finally:
        if result.data:
            if decrypt:
                ctypes.memset(result.data, 0, result.size)
            free(result.data)
        ctypes.memset(source, 0, len(source))


class CredentialVault:
    def __init__(self, path: Path):
        self.path = path

    @staticmethod
    def _scope(scope: tuple) -> bytes:
        return sha256(json.dumps(scope, separators=(",", ":")).encode()).hexdigest().encode("ascii")

    def snapshot(self, *, validate: bool = True) -> bytes | None:
        try:
            with self.path.open("rb") as file:
                data = file.read(65537)
            if len(data) > 65536 or (validate and not self.valid(data)):
                raise CredentialError("The saved credential record is invalid")
            return data
        except FileNotFoundError:
            return None
        except OSError:
            raise CredentialError("The saved credential could not be read") from None

    @staticmethod
    def valid(data: bytes) -> bool:
        return len(data) > 65 and data[64:65] == b"\n" and all(
            byte in b"0123456789abcdef" for byte in data[:64]
        )

    def is_remembered(self, scope: tuple | None, data: bytes | None) -> bool:
        return bool(scope and data and data.startswith(self._scope(scope) + b"\n"))

    def encode(self, scope: tuple, key: str) -> bytes:
        marker = self._scope(scope)
        return marker + b"\n" + _protect(key.encode("ascii"), marker)

    def read(self, scope: tuple, data: bytes) -> str:
        marker = self._scope(scope)
        try:
            return _protect(data[65:], marker, decrypt=True).decode("ascii")
        except UnicodeError:
            raise CredentialError("The protected credential is invalid. Enter the API key again.") from None

    def replace(self, data: bytes | None) -> None:
        try:
            if data is None:
                self.path.unlink(missing_ok=True)
            else:
                atomic_write(self.path, data)
        except OSError:
            raise CredentialError("The saved credential could not be changed") from None
