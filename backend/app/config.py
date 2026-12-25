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
    # Rules for free models, learned from what seniors corrected in the same project.
    lessons: bool = True
    # Coding agents at work at the same time, each in a window of its own. The owner raised it
    # from one to three on 25 December. Short memory still allows only one.
    coding_agents: int = Field(default=3, ge=1, le=3)
    # Seniors plan and judge, free models carry out (the owner's rule of 25 December). A senior
    # names what is wrong, and writes only what no free model could. Off: it dictates corrections.
    seniors_only_review: bool = True
    # Ask seniors to leave sentences alone that were traced back to a fact. An experiment (E-15):
    # off until real runs show that it saves quota and that no text gets worse.
    keep_right_sentences: bool = False
    # E-20: several texts in one request become one part each, without a plan of a senior.
    several_results: bool = False
    # E-17: ask whether a shortened or translated text still says all that the old one said.
    find_lost_rules: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()
