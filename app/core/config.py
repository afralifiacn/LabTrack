from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

# Base directory: LabTrack project root
BASE_DIR = Path(__file__).resolve().parent.parent.parent


class Settings(BaseSettings):
    PROJECT_NAME: str = "LabTrack"
    PROJECT_TITLE: str = "Laboratory Equipment & Reagent Management System"
    FACULTY_NAME: str = "Faculty of Pharmacy, Universitas Indonesia"
    ENVIRONMENT: str = "development"
    DEBUG: bool = True

    # Security: Secret key for session cookie signing
    SECRET_KEY: str = "dev-insecure-secret-key-change-in-production-labtrack-ffui"

    # Database: SQLite relative URL
    DATABASE_URL: str = "sqlite:///./labtrack.db"

    # Server binding
    HOST: str = "127.0.0.1"
    PORT: int = 8000

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()

