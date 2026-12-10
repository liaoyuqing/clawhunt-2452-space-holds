import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str
    schema: str = "public"
    hold_limit: int = 5
    max_hold_days: int = 7
    max_extension_days: int = 7
    expire_batch_size: int = 200

    @classmethod
    def from_env(cls) -> "Settings":
        # every secret and connection string is read from the environment only
        url = os.environ.get("DATABASE_URL")
        if not url:
            raise RuntimeError("DATABASE_URL is not set; export it from .env.example first")
        return cls(
            database_url=url,
            schema=os.environ.get("DB_SCHEMA", "public"),
            hold_limit=int(os.environ.get("SPACE_HOLD_LIMIT_PER_ADVISOR", "5")),
            max_hold_days=int(os.environ.get("SPACE_HOLD_MAX_DAYS", "7")),
            max_extension_days=int(os.environ.get("SPACE_HOLD_MAX_EXTENSION_DAYS", "7")),
            expire_batch_size=int(os.environ.get("SPACE_HOLD_EXPIRE_BATCH", "200")),
        )


_settings: Settings | None = None


def settings_provider() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings.from_env()
    return _settings


def set_settings(settings: Settings) -> None:
    global _settings
    _settings = settings
