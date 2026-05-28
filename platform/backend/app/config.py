"""Application settings, loaded from environment / .env file."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Database. SQLite by default for easy local dev; docker-compose sets a
    # postgres URL, e.g. postgresql+psycopg2://user:pass@db:5432/itasset
    database_url: str = "sqlite:///./itasset.db"

    # Shared secret the PowerShell collector sends (replaces the Apps Script
    # SECRET_TOKEN). The client must send the same value.
    api_token: str = "CHANGE_ME_TO_A_LONG_RANDOM_STRING_AT_LEAST_32_CHARS"

    # Web dashboard login (single shared IT account for now).
    admin_username: str = "admin"
    admin_password: str = "admin"
    session_secret: str = "dev-session-secret-change-me"

    # Ticket code prefix -> RT-2026-0001
    ticket_prefix: str = "RT"

    # Telegram bot token (used in Phase 3).
    telegram_bot_token: str = ""

    app_name: str = "IT Asset & Repair Platform"


@lru_cache
def get_settings() -> Settings:
    return Settings()
