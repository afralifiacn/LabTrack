import bcrypt
import re
import secrets
from typing import MutableMapping, Any


_BCRYPT_MAX_PASSWORD_BYTES = 72
CSRF_SESSION_KEY = "csrf_token"
CSRF_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}\Z")


def hash_password(password: str) -> str:
    """Hash a UTF-8 password using bcrypt; never return the plaintext."""
    password_bytes = password.encode("utf-8")
    if not password_bytes:
        raise ValueError("Password must not be empty")
    if len(password_bytes) > _BCRYPT_MAX_PASSWORD_BYTES:
        raise ValueError("Password must be at most 72 UTF-8 bytes for bcrypt")

    return bcrypt.hashpw(password_bytes, bcrypt.gensalt()).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    """Return whether a plaintext password matches a bcrypt hash."""
    try:
        password_bytes = password.encode("utf-8")
        if not password_bytes or len(password_bytes) > _BCRYPT_MAX_PASSWORD_BYTES:
            return False
        return bcrypt.checkpw(password_bytes, password_hash.encode("ascii"))
    except (AttributeError, UnicodeEncodeError, ValueError):
        return False


def generate_csrf_token(session: MutableMapping[str, Any]) -> str:
    """Generate and store a fresh unpredictable token in the current session."""
    token = secrets.token_urlsafe(32)
    session[CSRF_SESSION_KEY] = token
    return token


def get_or_create_csrf_token(session: MutableMapping[str, Any]) -> str:
    """Return the session token, creating one if it is missing or malformed."""
    token = session.get(CSRF_SESSION_KEY)
    if isinstance(token, str) and CSRF_TOKEN_PATTERN.fullmatch(token) is not None:
        return token
    return generate_csrf_token(session)


def validate_csrf_token(
    session: MutableMapping[str, Any], submitted_token: object
) -> bool:
    """Safely validate a submitted token against the token in the session."""
    expected_token = session.get(CSRF_SESSION_KEY)
    if (
        not isinstance(expected_token, str)
        or not isinstance(submitted_token, str)
        or CSRF_TOKEN_PATTERN.fullmatch(expected_token) is None
        or CSRF_TOKEN_PATTERN.fullmatch(submitted_token) is None
    ):
        return False
    return secrets.compare_digest(expected_token, submitted_token)