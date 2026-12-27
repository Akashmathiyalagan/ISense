import hashlib
import hmac
import os
import uuid

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import (
    InvalidHashError,
    VerificationError,
    VerifyMismatchError,
)

# Legacy format used by the previous ISense authentication implementation.
LEGACY_SALT = "isense_sec_salt_2025"

# Argon2id password hashing.
_password_hasher = PasswordHasher()

JWT_ALGORITHM = "HS256"
JWT_ISSUER = "isense"


def hash_password(password: str) -> str:
    """Create an Argon2id password hash."""
    if not isinstance(password, str) or not password:
        raise ValueError("Password must not be empty.")

    return _password_hasher.hash(password)


def is_legacy_password_hash(password_hash: Optional[str]) -> bool:
    """Identify hashes created by the previous SHA-256 implementation."""
    if not password_hash:
        return False

    return not password_hash.startswith("$argon2")


def verify_password(password: str, password_hash: Optional[str]) -> bool:
    """Verify Argon2id or the previous legacy SHA-256 password hash."""
    if not isinstance(password, str) or not password or not password_hash:
        return False

    if password_hash.startswith("$argon2"):
        try:
            return _password_hasher.verify(password_hash, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    legacy_hash = hashlib.sha256(
        f"{LEGACY_SALT}_{password}".encode("utf-8")
    ).hexdigest()

    return hmac.compare_digest(legacy_hash, password_hash)


def get_jwt_secret() -> str:
    """Load the signing secret. Never use an insecure fallback."""
    secret = os.getenv("JWT_SECRET_KEY", "")

    if len(secret.encode("utf-8")) < 32:
        raise RuntimeError(
            "JWT_SECRET_KEY is missing or too short. "
            "Configure a random secret of at least 32 bytes."
        )

    return secret


def create_access_token(
    user_id: str,
    expires_minutes: Optional[int] = None,
) -> Tuple[str, str]:
    """Create a signed JWT and return (token, session_id)."""
    if not user_id:
        raise ValueError("User ID is required.")

    if expires_minutes is None:
        expires_minutes = int(
            os.getenv("JWT_ACCESS_TOKEN_EXPIRE_MINUTES", "30")
        )

    if expires_minutes < 1:
        raise ValueError("Token expiry must be at least one minute.")

    now = datetime.now(timezone.utc)
    session_id = uuid.uuid4().hex

    payload = {
        "sub": user_id,
        "jti": session_id,
        "iss": JWT_ISSUER,
        "iat": now,
        "exp": now + timedelta(minutes=expires_minutes),
    }

    token = jwt.encode(
        payload,
        get_jwt_secret(),
        algorithm=JWT_ALGORITHM,
    )

    return token, session_id


def decode_access_token(token: str) -> Optional[Dict[str, Any]]:
    """Validate JWT signature, issuer and expiry."""
    if not token:
        return None

    try:
        payload = jwt.decode(
            token,
            get_jwt_secret(),
            algorithms=[JWT_ALGORITHM],
            issuer=JWT_ISSUER,
            options={
                "require": ["exp", "iat", "sub", "jti", "iss"]
            },
        )

        if not isinstance(payload.get("sub"), str):
            return None

        if not isinstance(payload.get("jti"), str):
            return None

        return payload

    except (jwt.InvalidTokenError, RuntimeError, ValueError):
        return None
