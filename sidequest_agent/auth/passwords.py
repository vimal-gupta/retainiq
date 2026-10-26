"""Password hashing and policy. Standard library only (hashlib.scrypt): no external service, no extra dependency.

Stored format: scrypt$<n>$<r>$<p>$<salt b64>$<hash b64>. The parameters travel with the hash, so they can be raised later
and old hashes keep verifying.
"""
import base64
import hashlib
import hmac
import os
import secrets

SCRYPT_N = int(os.environ.get("SCRYPT_N", 2 ** 15))   # ~32 MB, ~80 ms; tests lower it
SCRYPT_R, SCRYPT_P, SALT_BYTES, KEY_BYTES = 8, 1, 16, 32
MIN_LENGTH, MAX_LENGTH = 12, 128
COMMON = {"password1234", "123456789012", "qwertyuiop12", "letmein12345", "welcome12345", "administrator", "password12345",
          "iloveyou1234", "changeme1234", "abcdefghijkl", "111111111111", "000000000000", "retainiq1234", "clinic123456"}


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def _derive(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=KEY_BYTES, maxmem=128 * n * r * 2 + 2 ** 20)


def hash_password(password: str, n: int | None = None) -> str:
    n = n or SCRYPT_N
    salt = secrets.token_bytes(SALT_BYTES)
    return f"scrypt${n}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(_derive(password, salt, n, SCRYPT_R, SCRYPT_P))}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest)
        got = _derive(password, base64.b64decode(salt), int(n), int(r), int(p))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, expected)


_DUMMY: str | None = None


def burn_time(password: str) -> None:
    """Verify against a throwaway hash so an unknown email costs the same as a wrong password (no account enumeration)."""
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = hash_password("not-a-real-password")
    verify_password(password, _DUMMY)


def check_policy(password: str, *, email: str = "") -> str | None:
    """None when acceptable, else a message safe to show the user. Length over composition rules (NIST 800-63B)."""
    if not isinstance(password, str) or len(password) < MIN_LENGTH:
        return f"Use at least {MIN_LENGTH} characters."
    if len(password) > MAX_LENGTH:
        return f"Use at most {MAX_LENGTH} characters."
    low = password.lower()
    if low in COMMON or len(set(low)) < 4:
        return "That password is too easy to guess."
    if email and (low == email.lower() or low == email.split("@")[0].lower()):
        return "The password cannot be your email address."
    return None


def temporary_password() -> str:
    """Shown once to whoever sets it; the user must replace it at first sign-in."""
    alphabet = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no look-alikes
    return "".join(secrets.choice(alphabet) for _ in range(16))
