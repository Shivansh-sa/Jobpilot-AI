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
    GEMINI_MODEL: str = "gemini-3.1-flash-lite"
    OPENROUTER_API_KEY: str = ""
    OPENROUTER_MODEL: str = "openrouter/free"

    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD: str = "admin"

    JWT_SECRET_KEY: str = "change-me-in-production-jobpilot-ai-jwt-secret"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60

    ENCRYPTION_KEY: str = "ZRjbVPNz8K4ew66tjhEsquQT831JWUQ_smQtvs-ZSNY="

    CORS_ORIGINS: str = ""
    FRONTEND_ORIGIN: str = ""

    CRON_SECRET: str = ""

    GMAIL_TOKEN_JSON: str = ""
    GMAIL_CLIENT_ID: str = ""
    GMAIL_CLIENT_SECRET: str = ""
    GMAIL_REFRESH_TOKEN: str = ""
    GMAIL_TOKEN_URI: str = "https://oauth2.googleapis.com/token"
    GMAIL_QUERY: str = "label:JobPilot-Alerts is:unread"

    MASTER_PROFILE_PATH: str = str(BACKEND_DIR / "data" / "master.md")
    COMPANY_BOARDS_PATH: str = str(BACKEND_DIR / "data" / "company_boards.json")

    DISCOVERY_HTTP_TIMEOUT_SECONDS: float = 20.0
    DISCOVERY_USER_AGENT: str = "JobPilotAI/0.1"

    AUTO_ANALYZE_ENABLED: bool = True
    AUTO_ANALYZE_INTERVAL_SECONDS: float = 120.0
    AUTO_ANALYZE_BATCH_SIZE: int = 1
    AUTO_ANALYZE_CONCURRENCY: int = 2
    MANUAL_ANALYZE_CONCURRENCY: int = 5

    AUTO_APPLY_ENABLED: bool = False
    AUTO_APPLY_MIN_SCORE: int = 75
    PLAYWRIGHT_HEADLESS: bool = False
    PLAYWRIGHT_AUTO_SUBMIT: bool = True
    PLAYWRIGHT_CDP_URL: str = "http://127.0.0.1:9222"
    PLAYWRIGHT_PREFER_EXISTING_CHROME: bool = True

    APPLICATION_FROM_EMAIL: str = ""
    APPLICATION_EMAIL_TO: str = ""
    REPORT_RECIPIENT_EMAIL: str = "srivastavashivansh8922@gmail.com"
    GOOGLE_SHEET_WEBHOOK_URL: str | None = None
    COLD_EMAIL_DAILY_LIMIT: int = 25
    RESEND_API_KEY: str = ""
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_USE_TLS: bool = True
    SMTP_TIMEOUT_SECONDS: float = 30.0

    APPLIED_LOG_TIMEZONE: str = "Asia/Kolkata"

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    @property
    def cors_origins(self) -> list[str]:
        origins = ["http://localhost:5173", "http://127.0.0.1:5173"]
        configured = (self.FRONTEND_ORIGIN, self.CORS_ORIGINS)
        for value in configured:
            for origin in value.split(","):
                cleaned = origin.strip().rstrip("/")
                if cleaned and cleaned != "*" and cleaned not in origins:
                    origins.append(cleaned)
        return origins


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
