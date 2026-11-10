import bcrypt


_BCRYPT_MAX_PASSWORD_BYTES = 72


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