"""Encryption at rest for evidence originals, held uploads, MFA secrets and backups (program Module 15, M15.06).

Algorithm: AES-256-GCM (``cryptography``), a fresh 96-bit random nonce per seal, and associated data that
binds the ciphertext to its place (e.g. ``evidence|<case>|<evidence_id>|<sha256>``), so a sealed blob copied
to another row, case or purpose fails authentication.

Sealed format (bytes): ``b"TRNENC1" | key_id (8 ASCII bytes) | nonce (12) | ciphertext+tag``.

Keys come only from the environment or a key file the operator controls, never from code or the database:

* ``TRINETRA_EVIDENCE_KEYS``      ``id1:<base64 32 bytes>,id2:<…>`` - the first key encrypts, all decrypt
                                  (rotation: put the new key first, keep old keys until data is re-sealed);
* ``TRINETRA_EVIDENCE_KEY_FILE``  a file with the same format, which must not be readable by group/others.

Key ids must be 1-8 characters [A-Za-z0-9_-]. Keys are held in memory only and never logged or returned.
Unsealed (legacy, plaintext) blobs remain readable, so enabling encryption needs no migration of old rows.
"""
from __future__ import annotations

import base64
import os
import re
import secrets
import stat
from pathlib import Path

from dfap.trinetra.errors import ConfigurationError, EvidenceIntegrityError

MAGIC = b"TRNENC1"
_KEY_ID = re.compile(r"[A-Za-z0-9_-]{1,8}\Z")


def _aesgcm():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:   # pragma: no cover - the dependency is declared in requirements.txt
        raise ConfigurationError("Encryption at rest requires the 'cryptography' package") from exc
    return AESGCM


def parse_keyring(text: str) -> dict[str, bytes]:
    keys: dict[str, bytes] = {}
    for part in (text or "").replace("\n", ",").split(","):
        part = part.strip()
        if not part or part.startswith("#"):
            continue
        if ":" not in part:
            raise ConfigurationError("Evidence keys must be written as <id>:<base64 key>")
        kid, b64 = part.split(":", 1)
        kid = kid.strip()
        if not _KEY_ID.fullmatch(kid):
            raise ConfigurationError("Evidence key ids are 1-8 characters of letters, digits, '_' or '-'")
        try:
            raw = base64.b64decode(b64.strip(), validate=True)
        except ValueError:
            raise ConfigurationError("Evidence keys must be base64") from None
        if len(raw) != 32:
            raise ConfigurationError("Evidence keys must be 32 bytes (AES-256)")
        if kid in keys:
            raise ConfigurationError("Duplicate evidence key id")
        keys[kid] = raw
    return keys


def check_private_file(path: Path) -> None:
    """A key file must be a regular file without group/other permissions (POSIX)."""
    st = path.stat()
    if not stat.S_ISREG(st.st_mode):
        raise ConfigurationError("Key file must be a regular file")
    if os.name == "posix" and st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise ConfigurationError(f"Key file {path.name} must not be accessible by group or others (chmod 600)")


def generate_key() -> str:
    return base64.b64encode(secrets.token_bytes(32)).decode()


class Cipher:
    """AES-256-GCM sealing with a keyring (first key encrypts)."""

    def __init__(self, keys: dict[str, bytes]):
        if not keys:
            raise ConfigurationError("At least one key is required")
        self._keys = dict(keys)
        self.primary = next(iter(keys))
        self._impl = _aesgcm()

    @classmethod
    def from_settings(cls, settings) -> "Cipher | None":
        return cls.from_values(getattr(settings, "evidence_keys", None), getattr(settings, "evidence_key_file", None))

    @classmethod
    def from_values(cls, text, path) -> "Cipher | None":
        if path:
            p = Path(path)
            check_private_file(p)
            text = ((text or "") + "," + p.read_text()).strip(",")
        return cls(parse_keyring(text)) if text else None

    @property
    def key_ids(self) -> list[str]:
        return list(self._keys)

    def __repr__(self):   # never show key material
        return f"Cipher(primary={self.primary!r}, keys={len(self._keys)})"

    def mac(self, label: str, data: bytes, key_id: str | None = None) -> str:
        """HMAC-SHA256 under a key derived from the named (default: primary) key - for signing manifests."""
        import hashlib
        import hmac
        key = self._keys.get(key_id or self.primary)
        if key is None:
            raise EvidenceIntegrityError(f"Key '{key_id}' is not configured")
        sub = hmac.new(key, f"trinetra-mac|{label}".encode(), hashlib.sha256).digest()
        return hmac.new(sub, data, hashlib.sha256).hexdigest()

    def seal(self, data: bytes, aad: str) -> bytes:
        nonce = secrets.token_bytes(12)
        ct = self._impl(self._keys[self.primary]).encrypt(nonce, bytes(data), aad.encode())
        return MAGIC + self.primary.ljust(8).encode() + nonce + ct

    def open(self, blob: bytes, aad: str) -> bytes:
        blob = bytes(blob)
        if not is_sealed(blob):
            return blob
        kid = blob[7:15].decode(errors="replace").strip()
        key = self._keys.get(kid)
        if key is None:
            raise EvidenceIntegrityError(f"Sealed data uses key '{kid}', which is not configured")
        try:
            return self._impl(key).decrypt(blob[15:27], blob[27:], aad.encode())
        except Exception:   # InvalidTag: wrong key, wrong place or tampered
            raise EvidenceIntegrityError("Sealed data failed authentication") from None


_REGISTRY = None


def register(repository, cipher: "Cipher | None") -> None:
    """Associate a repository with its evidence cipher, for readers that only hold the repository."""
    global _REGISTRY
    import weakref
    if _REGISTRY is None:
        _REGISTRY = weakref.WeakKeyDictionary()
    try:
        _REGISTRY[repository] = cipher
    except TypeError:   # repository not weak-referenceable
        pass


def cipher_for(repository) -> "Cipher | None":
    return _REGISTRY.get(repository) if _REGISTRY is not None else None


def is_sealed(blob) -> bool:
    return bytes(blob[:7]) == MAGIC if blob is not None else False


def seal(cipher: Cipher | None, data: bytes, aad: str) -> bytes:
    return cipher.seal(data, aad) if cipher is not None else bytes(data)


def open_blob(cipher: Cipher | None, blob, aad: str) -> bytes:
    blob = bytes(blob)
    if is_sealed(blob):
        if cipher is None:
            raise EvidenceIntegrityError("Evidence is encrypted but no evidence key is configured")
        return cipher.open(blob, aad)
    return blob


def evidence_aad(case_id: str, evidence_id: str, sha256: str) -> str:
    return f"evidence|{case_id}|{evidence_id}|{sha256}"


__all__ = ["Cipher", "register", "cipher_for", "seal", "open_blob", "is_sealed", "evidence_aad", "parse_keyring", "generate_key",
           "check_private_file", "MAGIC"]
