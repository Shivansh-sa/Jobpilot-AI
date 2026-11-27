from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    APP_ENV: str = "development"
    APP_NAME: str = "JobPilot AI"
    APP_VERSION: str = "0.1.0"

    DATABASE_URL: str = "sqlite:///./jobpilot.db"

    GEMINI_API_KEY: str = ""
    OPENROUTER_API_KEY: str = ""

    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD: str = "admin"

    JWT_SECRET_KEY: str = "change-me-in-production-jobpilot-ai-jwt-secret"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60

    ENCRYPTION_KEY: str = "ZRjbVPNz8K4ew66tjhEsquQT831JWUQ_smQtvs-ZSNY="

    CORS_ORIGINS: str = "*"

    CRON_SECRET: str = ""

    GMAIL_CLIENT_ID: str = ""
    GMAIL_CLIENT_SECRET: str = ""
    GMAIL_REFRESH_TOKEN: str = ""
    GMAIL_TOKEN_URI: str = "https://oauth2.googleapis.com/token"
    GMAIL_QUERY: str = "label:JobPilot-Alerts is:unread"

    MASTER_PROFILE_PATH: str = str(BACKEND_DIR / "data" / "master.md")
    COMPANY_BOARDS_PATH: str = str(BACKEND_DIR / "data" / "company_boards.json")

    DISCOVERY_HTTP_TIMEOUT_SECONDS: float = 20.0
    DISCOVERY_USER_AGENT: str = "JobPilotAI/0.1"

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    @property
    def cors_origins(self) -> list[str]:
        origins = [origin.strip() for origin in self.CORS_ORIGINS.split(",")]
        return [origin for origin in origins if origin]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
