"""Password hashing: salted scrypt, from the standard library.

Stored formats
--------------
``scrypt$n$r$p$salt$key``
    The current format: scrypt over the password.
``scrypt-sha256$n$r$p$salt$key``
    A legacy account wrapped in place. Accounts were once stored as an unsalted
    ``sha256:<hex>``. The passwords are not known, so each old digest was put
    through scrypt (``backend/scripts/upgrade_password_hashes.py``); the next
    successful sign-in replaces it with the current format.
``sha256:<hex>``
    The old format. Still verified, so no account is locked out of a database
    that has not been upgraded, and replaced at the next successful sign-in.

What is submitted is always treated as a password. A stored hash typed into the
password box is just a wrong password; it used to be accepted.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

__all__ = ["hash_password", "verify_password", "needs_rehash", "wrap_legacy_hash",
           "is_legacy_hash", "MIN_PASSWORD_LENGTH", "MAX_PASSWORD_LENGTH"]

MIN_PASSWORD_LENGTH = 6
#: Bounds the work one request can ask for.
MAX_PASSWORD_LENGTH = 256

# One of OWASP's recommended scrypt settings (N=2^14, r=8, p=5): about 16 MB of
# memory per attempt, which is what makes guessing at scale expensive.
_N, _R, _P = 2 ** 14, 8, 5
_SALT_BYTES = 16
_KEY_BYTES = 32
_CURRENT = "scrypt"
_WRAPPED = "scrypt-sha256"
_LEGACY_PREFIX = "sha256:"


def _derive(secret: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(secret.encode("utf-8"), salt=salt, n=n, r=r, p=p,
                          dklen=_KEY_BYTES, maxmem=64 * 1024 * 1024)


def _encode(scheme: str, secret: str) -> str:
    salt = secrets.token_bytes(_SALT_BYTES)
    key = _derive(secret, salt, _N, _R, _P)
    return "$".join([scheme, str(_N), str(_R), str(_P),
                     base64.b64encode(salt).decode("ascii"),
                     base64.b64encode(key).decode("ascii")])


def _sha256_hex(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def hash_password(password: str) -> str:
    return _encode(_CURRENT, password)


def is_legacy_hash(stored: str) -> bool:
    digest = (stored or "")[len(_LEGACY_PREFIX):]
    return (stored or "").startswith(_LEGACY_PREFIX) and len(digest) == 64 \
        and all(c in "0123456789abcdef" for c in digest)


def wrap_legacy_hash(stored: str) -> str:
    """Protect an old digest without knowing the password behind it."""
    if not is_legacy_hash(stored):
        raise ValueError("not a legacy sha256 hash")
    return _encode(_WRAPPED, stored[len(_LEGACY_PREFIX):])


def verify_password(password: str, stored: str) -> bool:
    """Whether ``password`` is the one behind ``stored``. Never raises."""
    if not password or not stored or len(password) > MAX_PASSWORD_LENGTH:
        return False
    if is_legacy_hash(stored):
        return hmac.compare_digest(_sha256_hex(password), stored[len(_LEGACY_PREFIX):])
    try:
        scheme, n, r, p, salt, key = stored.split("$")
        if scheme not in (_CURRENT, _WRAPPED):
            return False
        secret = _sha256_hex(password) if scheme == _WRAPPED else password
        derived = _derive(secret, base64.b64decode(salt), int(n), int(r), int(p))
        return hmac.compare_digest(derived, base64.b64decode(key))
    except (ValueError, TypeError, MemoryError, OverflowError):
        return False


def needs_rehash(stored: str) -> bool:
    """True when a verified password should be stored again in the current form."""
    return not (stored or "").startswith(f"{_CURRENT}${_N}${_R}${_P}$")
