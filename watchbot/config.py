from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """Read from environment variables (or a local .env file)."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    telegram_token: str
    admin_ids: Annotated[list[int], NoDecode]
    timezone: str = "Asia/Jerusalem"

    # SpareEat account the bot signs in with (enables the spareeat watcher).
    spareeat_email: str = ""
    spareeat_password: str = ""

    # Gemini (free key from aistudio.google.com). Lets users describe what they want in their own
    # words. Only the webhook needs it: the scheduled job never calls Gemini.
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"

    # Webhook (instant replies). WEBHOOK_SECRET: any long random string, also given to Telegram.
    webhook_secret: str = ""
    # Private repo with users.json and state.json ("owner/watchbot-state"), and a token that can
    # write its contents. Only the webhook needs these; the job uses a checkout of the repo.
    state_repo: str = ""
    state_repo_token: str = ""

    @field_validator("admin_ids", mode="before")
    @classmethod
    def _split_ids(cls, value: object) -> object:
        # ADMIN_IDS="111, 222" -> [111, 222]
        if isinstance(value, str):
            return [int(part) for part in value.split(",") if part.strip()]
        return value

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)
