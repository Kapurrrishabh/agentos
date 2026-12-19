from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTOS_", env_file=".env", extra="ignore")

    host: str = "127.0.0.1"
    port: int = 8000
    database_url: str = "sqlite:///./agentos.db"
    local_token: str = ""
    max_global_concurrency: int = 2
    max_retries: int = 3
    execution_timeout_seconds: int = 120


@lru_cache
def get_settings() -> Settings:
    return Settings()
