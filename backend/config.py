"""Masking Application settings — read from apps/masking_gateway/.env (MG_*)."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_APP_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MG_", env_file=str(_APP_DIR / ".env"), extra="ignore",
    )

    # Main application: its API (server-to-server) and its web UI (browser).
    MAIN_API_URL: str = "http://127.0.0.1:8000"
    MAIN_APP_URL: str = "http://localhost:5173"
    # Shared secret — must equal MASKING_APP_SECRET in the main app's .env.
    APP_KEY: str = ""

    # Where originals / masked PDFs / the SQLite DB live (hospital server only).
    DATA_DIR: str = str(_APP_DIR / "data")
    # Originals + masked copies are deleted this many days after upload.
    RETENTION_DAYS: int = 30
    # Re-check the session with the main app at most this often (seconds).
    SESSION_CHECK_SECONDS: int = 60
    # Mark the session cookie Secure (set True behind HTTPS in production).
    COOKIE_SECURE: bool = False
    MAX_UPLOAD_MB: int = 40

    # Test mode: no main portal, no login, nothing is ever sent. For a hospital
    # to try the masking on its own PDFs (download the masked copy to review).
    TEST_MODE: bool = False
    # Test mode only: extra label wordings, JSON {field: [labels]}, e.g.
    # {"name": ["NAMA PESAKIT"]}. (Normally these come from the main portal.)
    EXTRA_PII_LABELS: str = ""
    # Pre-downloaded OCR models (the Docker image sets this); empty = RapidOCR default.
    OCR_MODEL_DIR: str = ""

    def extra_pii_labels(self) -> dict:
        import json
        try:
            value = json.loads(self.EXTRA_PII_LABELS or "{}")
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    @property
    def data_path(self) -> Path:
        p = Path(self.DATA_DIR)
        p.mkdir(parents=True, exist_ok=True)
        return p


@lru_cache
def get_settings() -> Settings:
    return Settings()
