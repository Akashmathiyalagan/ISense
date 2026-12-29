"""Account security primitives for ISense."""
from __future__ import annotations
import base64, hashlib, hmac, os, secrets, struct, time
from typing import Iterable, Optional
from cryptography.fernet import Fernet, InvalidToken

def _fernet() -> Fernet:
    raw = (os.getenv("ISENSE_MFA_ENCRYPTION_KEY") or "").strip()
    if not raw:
        raise RuntimeError("ISENSE_MFA_ENCRYPTION_KEY is not configured.")
    try:
        return Fernet(raw.encode("ascii"))
    except Exception as exc:
        raise RuntimeError("ISENSE_MFA_ENCRYPTION_KEY must be a valid Fernet key.") from exc

def encrypt_totp_secret(secret: str) -> str:
    return _fernet().encrypt(secret.encode("ascii")).decode("ascii")

def decrypt_totp_secret(ciphertext: str) -> str:
    try:
        return _fernet().decrypt(ciphertext.encode("ascii")).decode("ascii")
    except (InvalidToken, UnicodeError, ValueError) as exc:
        raise RuntimeError("Stored authenticator secret could not be decrypted.") from exc

def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")

def _hotp(secret: str, counter: int, digits: int = 6) -> str:
    padded = secret.upper() + ("=" * ((8 - len(secret) % 8) % 8))
    key = base64.b32decode(padded, casefold=True)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(binary % (10 ** digits)).zfill(digits)

def verify_totp(secret: str, code: str, *, at_time: Optional[int] = None, window: int = 1) -> bool:
    candidate = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(candidate) != 6:
        return False
    counter = int(time.time() if at_time is None else at_time) // 30
    return any(hmac.compare_digest(_hotp(secret, counter + offset), candidate) for offset in range(-window, window + 1))

def totp_uri(secret: str, account: str, issuer: str = "ISense") -> str:
    from urllib.parse import quote
    label = quote(f"{issuer}:{account}", safe="")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits=6&period=30"

def generate_recovery_codes(count: int = 10) -> list[str]:
    return [secrets.token_hex(5).upper() for _ in range(count)]

def hash_recovery_code(code: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", code.strip().upper().encode("utf-8"), bytes.fromhex(salt), 150_000).hex()
    return f"{salt}\u0024{digest}"

def consume_recovery_code(code: str, hashes: Iterable[str]) -> tuple[bool, list[str]]:
    candidate = (code or "").strip().upper()
    if len(candidate) != 10:
        return False, list(hashes)
    remaining, matched = [], False
    for item in hashes:
        try:
            salt, expected = item.split("$", 1)
            actual = hashlib.pbkdf2_hmac("sha256", candidate.encode("utf-8"), bytes.fromhex(salt), 150_000).hex()
            is_match = hmac.compare_digest(actual, expected)
        except (ValueError, TypeError):
            is_match = False
        if is_match and not matched:
            matched = True
        else:
            remaining.append(item)
    return matched, remaining
