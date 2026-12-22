import os
from logging.config import fileConfig

from sqlalchemy import create_engine, pool

from alembic import context
from app.database.models import Base
from app.paths import DatabaseConfigError, resolve_app_paths, validate_sqlite_database_url

config = context.config
# `agentos db upgrade` reports in its own words; Alembic's log is for developers.
if config.config_file_name and "agentos_database_url" not in config.attributes:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def resolve_database_url(alembic_config) -> str:
    """Resolve the authoritative Alembic SQLite URL without exposing credentials.

    Precedence:
      0. A URL passed by AgentOS itself, which has already chosen and backed up the database.
      1. ``AGENTOS_DATABASE_URL`` environment variable (authoritative runtime override).
      2. Configured ``sqlalchemy.url`` option from ``alembic.ini`` / programmatic ``Config``.
      3. Canonical ``AppPaths.database_path`` (no implicit CWD-relative fallback).
    """
    explicit_url = getattr(alembic_config, "attributes", {}).get("agentos_database_url")
    env_url = os.environ.get("AGENTOS_DATABASE_URL", "").strip()
    if explicit_url:
        raw_url = explicit_url
        source = "agentos db upgrade"
    elif env_url:
        raw_url = env_url
        source = "AGENTOS_DATABASE_URL"
    else:
        configured = (alembic_config.get_main_option("sqlalchemy.url") or "").strip()
        if configured:
            raw_url = configured
            source = "sqlalchemy.url"
        else:
            raw_url = f"sqlite:///{resolve_app_paths().database_path}"
            source = "AppPaths"

    try:
        normalized_url, _path = validate_sqlite_database_url(raw_url, source=source)
    except DatabaseConfigError as exc:
        raise ValueError(f"{exc.reason_code}: {exc}") from None

    return normalized_url


def run_migrations_offline() -> None:
    url = resolve_database_url(config)
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    url = resolve_database_url(config)
    connectable = create_engine(url, poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
