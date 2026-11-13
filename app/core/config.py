from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

# Base directory: LabTrack project root
BASE_DIR = Path(__file__).resolve().parent.parent.parent
SESSION_COOKIE_NAME = "labtrack_session"
SESSION_MAX_AGE_SECONDS = 8 * 60 * 60

_SECRET_KEY_PLACEHOLDERS = {
    "secret",
    "changeme",
    "change-me",
    "your-secret-key",
    "your-secret-key-here",
    "replace-me",
    "dev-insecure-secret-key-change-in-production-labtrack-ffui",
}


class Settings(BaseSettings):
    PROJECT_NAME: str = "LabTrack"
    PROJECT_TITLE: str = "Laboratory Equipment & Reagent Management System"
    FACULTY_NAME: str = "Faculty of Pharmacy, Universitas Indonesia"
    ENVIRONMENT: str = "development"
    DEBUG: bool = True
    DEMO_LOGIN_ENABLED: bool = False
    DEMO_RESET_ENABLED: bool = False

    SECRET_KEY: str | None = None
    LOCAL_HTTP_DEVELOPMENT: bool = False

    # Database: SQLite relative URL
    DATABASE_URL: str = "sqlite:///./labtrack.db"

    # Server binding
    HOST: str = "127.0.0.1"
    PORT: int = 8000

    @property
    def demo_environment(self) -> bool:
        return self.ENVIRONMENT.strip().casefold() in {"development", "demo"}

    @property
    def demo_login_permitted(self) -> bool:
        return self.DEMO_LOGIN_ENABLED and self.demo_environment

    @property
    def demo_reset_flag_permitted(self) -> bool:
        """Configuration gate only; the database target is checked separately."""
        return self.DEMO_RESET_ENABLED and self.demo_environment

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings(_env_file=None)


def validate_secret_key(secret_key: str | None) -> str:
    """Validate a signing key before it is passed to the session middleware."""
    if not isinstance(secret_key, str) or not secret_key.strip():
        raise ValueError("SECRET_KEY must be configured before the application starts.")

    normalized_key = secret_key.strip()
    try:
        key_bytes = normalized_key.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("SECRET_KEY must be valid UTF-8.") from exc

    if len(key_bytes) < 32:
        raise ValueError("SECRET_KEY must be at least 32 UTF-8 bytes; use a random key.")

    lowered_key = normalized_key.casefold()
    if (
        lowered_key in _SECRET_KEY_PLACEHOLDERS
        or "change-in-production" in lowered_key
        or len(set(key_bytes)) < 8
    ):
        raise ValueError("SECRET_KEY must not be a placeholder or low-variation value.")

    return normalized_key

