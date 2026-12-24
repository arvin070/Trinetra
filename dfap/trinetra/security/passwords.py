"""Password hashing, password policy and TOTP multi-factor codes (program Module 15, M15.03). Standard library.

* Passwords: scrypt (N=2^15, r=8, p=1, 16-byte salt, 32-byte key), stored as
  ``scrypt$<N>$<r>$<p>$<salt b64>$<hash b64>`` and compared in constant time; hashes with weaker parameters
  are flagged for rehash at the next successful login.
* Policy: minimum length (default 12), at most 256 characters, not a common password, not containing the
  username, at least 3 character classes for passwords shorter than 20.
* TOTP (RFC 6238): HMAC-SHA1, 30 s steps, 6 digits, a ±1 step window; the caller stores the last accepted
  step so a code cannot be replayed.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

N, R, P, DKLEN = 2 ** 15, 8, 1, 32
COMMON = {"password", "password1", "password123", "123456789012", "qwertyuiop", "letmein123", "administrator",
          "welcome12345", "iloveyou1234", "trustno1", "changeme1234", "p@ssw0rd1234", "admin1234567",
          "qwerty123456", "000000000000", "111111111111", "abc123456789", "trinetra1234"}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P, dklen=DKLEN, maxmem=64 * 1024 * 1024)
    return f"scrypt${N}${R}${P}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> tuple[bool, bool]:
    """Returns (valid, needs_rehash)."""
    try:
        algo, n, r, p, salt, expected = stored.split("$")
        if algo != "scrypt":
            return False, False
        n, r, p = int(n), int(r), int(p)
        dk = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=n, r=r, p=p,
                            dklen=len(base64.b64decode(expected)), maxmem=128 * 1024 * 1024)
    except (ValueError, TypeError):
        return False, False
    ok = hmac.compare_digest(dk, base64.b64decode(expected))
    return ok, ok and (n, r, p) != (N, R, P)


_DUMMY = None


def burn_time(password: str) -> None:
    """Spend the cost of one verification, so unknown usernames and locked accounts take the same time."""
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = hash_password(secrets.token_urlsafe(16))
    verify_password(password or "x", _DUMMY)


def password_problems(password: str, username: str = "", min_length: int = 12) -> list[str]:
    out = []
    if not isinstance(password, str):
        return ["PASSWORD_REQUIRED"]
    if len(password) < min_length:
        out.append(f"PASSWORD_SHORTER_THAN_{min_length}")
    if len(password) > 256:
        out.append("PASSWORD_TOO_LONG")
    low = password.lower()
    if low in COMMON or low.rstrip("!0123456789") in {c.rstrip("0123456789") for c in COMMON}:
        out.append("PASSWORD_TOO_COMMON")
    if username and len(username) >= 3 and username.lower() in low:
        out.append("PASSWORD_CONTAINS_USERNAME")
    classes = sum(any(f(c) for c in password) for f in (str.islower, str.isupper, str.isdigit,
                                                         lambda c: not c.isalnum()))
    if len(password) < 20 and classes < 3:
        out.append("PASSWORD_NEEDS_3_CHARACTER_CLASSES")
    return out


# ---------------------------------------------------------------------- TOTP
def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _key(secret: str) -> bytes:
    pad = "=" * (-len(secret) % 8)
    return base64.b32decode(secret.upper() + pad)


def totp(secret: str, step: int) -> str:
    digest = hmac.new(_key(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def current_step(now: float | None = None) -> int:
    return int((now if now is not None else time.time()) // 30)


def verify_totp(secret: str, code: str, *, last_step: int | None = None, now: float | None = None) -> int | None:
    """The matched step (store it as last_step) or None. Rejects reuse of a step at or before last_step."""
    if not isinstance(code, str) or not code.isdigit() or len(code) != 6:
        return None
    step = current_step(now)
    for s in (step - 1, step, step + 1):
        if hmac.compare_digest(totp(secret, s), code) and (last_step is None or s > last_step):
            return s
    return None


def provisioning_uri(secret: str, username: str, issuer: str = "TRINETRA") -> str:
    return (f"otpauth://totp/{quote(issuer)}:{quote(username)}?secret={secret}&issuer={quote(issuer)}"
            "&algorithm=SHA1&digits=6&period=30")


__all__ = ["hash_password", "verify_password", "burn_time", "password_problems", "new_totp_secret", "totp",
           "verify_totp", "current_step", "provisioning_uri"]
