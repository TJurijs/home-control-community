"""Portable private storage; Windows DPAPI is retained without re-encryption.

Linux encrypted records use an explicitly provisioned key outside application
configuration. This module never generates a deployment key implicitly.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import stat
import sys
import tempfile

MAGIC = b'HOME-FERNET-1\n'


class StorageError(ValueError):
    """A fixed, credential-free error safe for application error handling."""


def data_root() -> Path:
    configured = os.environ.get('HOME_DATA_DIR')
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            raise StorageError('HOME_DATA_DIR must be an absolute path')
        return path
    if sys.platform == 'win32':
        return Path.home() / '.home-control'
    return Path('/var/lib/home-dashboard')


def _key(key_file: Path | None = None):
    from cryptography.fernet import Fernet
    configured = key_file or os.environ.get('HOME_MASTER_KEY_FILE')
    if not configured:
        raise StorageError('Configure HOME_MASTER_KEY_FILE before using encrypted storage')
    path = Path(configured)
    if not path.is_absolute() or path.is_symlink():
        raise StorageError('The storage key must be an absolute regular file')
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
            raise StorageError('Invalid storage key file')
        if os.name != 'nt' and (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077):
            raise StorageError('Storage key must be owned by this account with mode 0600 or stricter')
        return Fernet(path.read_bytes().strip())
    except (OSError, ValueError):
        raise StorageError('Cannot load the protected storage key') from None


def protect(data: bytes, *, key_file: Path | None = None) -> bytes:
    if not isinstance(data, bytes):
        raise StorageError('Encrypted storage accepts bytes only')
    if key_file is not None or sys.platform != 'win32':
        return MAGIC + _key(key_file).encrypt(data)
    return _dpapi(data, encrypt=True)


def unprotect(data: bytes, *, key_file: Path | None = None) -> bytes:
    if data.startswith(MAGIC):
        from cryptography.fernet import InvalidToken
        try:
            return _key(key_file).decrypt(data[len(MAGIC):])
        except InvalidToken:
            raise StorageError('Cannot decrypt protected storage with this key') from None
    if sys.platform != 'win32':
        raise StorageError('Legacy DPAPI records require the owning Windows account; re-enroll credentials on Linux')
    return _dpapi(data, encrypt=False)


def validate_backend() -> str:
    """Fail startup closed before accepting credentials on an unprovisioned host."""
    if sys.platform != 'win32':
        _key()
    else:
        # The current account must be able to use both DPAPI operations.
        fixture = b'home-storage-backend-check'
        if unprotect(protect(fixture)) != fixture:
            raise StorageError('Windows protected storage is unavailable')
    return 'windows-dpapi' if sys.platform == 'win32' else 'fernet-file'


def _dpapi(data: bytes, *, encrypt: bool) -> bytes:
    class Blob(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_byte))]

    crypt = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
    output = Blob()
    try:
        if encrypt:
            fn = crypt.CryptProtectData
            fn.argtypes = [ctypes.POINTER(Blob), wintypes.LPCWSTR, ctypes.c_void_p,
                           ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
            fn.restype = wintypes.BOOL
            ok = fn(ctypes.byref(source), 'Local network login', None, None, None, 1, ctypes.byref(output))
        else:
            fn = crypt.CryptUnprotectData
            fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                           ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
            fn.restype = wintypes.BOOL
            ok = fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output))
        if not ok:
            raise StorageError('Cannot protect or decrypt storage under this Windows account')
        return ctypes.string_at(output.data, output.size)
    finally:
        ctypes.memset(buffer, 0, len(buffer))
        if output.data:
            ctypes.memset(output.data, 0, output.size)
            kernel.LocalFree(output.data)


def private_directory(path: Path):
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink():
        raise StorageError('Private data directory must not be a symbolic link')
    if os.name != 'nt':
        info = path.stat()
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise StorageError('Private data directory must be owned by this account with mode 0700')


def atomic_write(path: Path, data: bytes):
    """Owner-private tempfile, file fsync, atomic replacement, directory fsync."""
    path = Path(path)
    private_directory(path.parent)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.home-write-', delete=False) as stream:
            temporary = Path(stream.name)
            if os.name != 'nt':
                os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
        if os.name != 'nt':
            descriptor = os.open(path.parent, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
