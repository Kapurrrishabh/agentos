from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.paths import resolve_database_url


def _default_database_url() -> str:
    url, _path = resolve_database_url()
    return url


class Settings(BaseSettings):
    # No env_file: a .env in the folder where AgentOS is started belongs to that project and
    # must not be able to redirect AgentOS to another database.
    model_config = SettingsConfigDict(env_prefix="AGENTOS_", extra="ignore")

    host: str = "127.0.0.1"
    port: int = 8000
    database_url: str = Field(default_factory=_default_database_url)
    local_token: str = ""
    max_global_concurrency: int = 2
    max_retries: int = 3
    # One turn of a coding agent on a real task often takes several minutes.
    execution_timeout_seconds: int = 900


@lru_cache
def get_settings() -> Settings:
    return Settings()
