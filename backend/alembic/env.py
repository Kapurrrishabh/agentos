import os
from logging.config import fileConfig

from sqlalchemy import create_engine, pool
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from alembic import context
from app.database.models import Base

DEFAULT_DATABASE_URL = "sqlite:///./agentos.db"

config = context.config
if config.config_file_name:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def resolve_database_url(alembic_config) -> str:
    """Resolve the authoritative Alembic database URL without exposing credentials.

    Precedence:
      1. `AGENTOS_DATABASE_URL` environment variable (authoritative runtime override).
      2. Configured `sqlalchemy.url` option from `alembic.ini` / programmatic `Config`.
      3. Default fallback `sqlite:///./agentos.db`.
    """
    env_url = os.environ.get("AGENTOS_DATABASE_URL", "").strip()
    if env_url:
        raw_url = env_url
        source = "AGENTOS_DATABASE_URL"
    else:
        configured = (alembic_config.get_main_option("sqlalchemy.url") or "").strip()
        if configured:
            raw_url = configured
            source = "sqlalchemy.url"
        else:
            raw_url = DEFAULT_DATABASE_URL
            source = "default"

    try:
        make_url(raw_url)
    except ArgumentError as exc:
        raise ValueError(
            f"Invalid SQLAlchemy database URL supplied via {source}."
        ) from exc.__class__("Invalid database URL")

    return raw_url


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
