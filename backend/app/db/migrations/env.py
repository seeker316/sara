from alembic import context
from sqlalchemy import pool
from sqlmodel import SQLModel, create_engine

from app.config import get_settings
from app.db import models  # noqa: F401  (registers the tables)

config = context.config

if not config.get_main_option("sqlalchemy.url"):
    settings = get_settings()
    settings.ensure_dirs()
    config.set_main_option("sqlalchemy.url", f"sqlite:///{settings.sara_db_path}")

target_metadata = SQLModel.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(config.get_main_option("sqlalchemy.url"), poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,  # SQLite needs batch mode to alter tables
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
