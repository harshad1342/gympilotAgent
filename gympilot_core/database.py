"""SQLAlchemy engine, declarative base, and session helpers."""

import datetime as dt
import os

from sqlalchemy import String, create_engine
from sqlalchemy.orm import DeclarativeBase, mapped_column, sessionmaker


def now():
    return dt.datetime.utcnow()


class Base(DeclarativeBase):
    pass


def col(*args, **kwargs):
    if not args:
        args = (String,)
    return mapped_column(*args, **kwargs)


database_url = os.getenv("DATABASE_URL", "sqlite:///gympilot.db")
if database_url.startswith("postgres://"):
    database_url = database_url.replace("postgres://", "postgresql+psycopg2://", 1)
elif database_url.startswith("postgresql://"):
    database_url = database_url.replace("postgresql://", "postgresql+psycopg2://", 1)

engine = create_engine(database_url, pool_pre_ping=True, pool_recycle=300)
SL = sessionmaker(engine, expire_on_commit=False)


def get_db():
    with SL() as session:
        yield session


def ensure_columns(bind=None):
    """Add columns that newer models define but an older database lacks.

    `create_all` never alters existing tables, so upgrading a database created by an
    earlier version would fail with "no such column". This is a safe, additive-only
    upgrade used when AUTO_CREATE=1. Production deployments should prefer Alembic.
    """
    from sqlalchemy import inspect, text

    bind = bind or engine
    inspector = inspect(bind)
    added = []
    for table in Base.metadata.sorted_tables:
        if not inspector.has_table(table.name):
            continue
        existing = {c["name"] for c in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name in existing or column.primary_key:
                continue
            ddl = column.type.compile(dialect=bind.dialect)
            clause = ""
            if column.server_default is not None:
                clause = f" DEFAULT {column.server_default.arg!r}" if isinstance(
                    column.server_default.arg, str
                ) else ""
                if column.server_default.arg in ("1", "0") and ddl.upper().startswith("BOOL"):
                    clause = " DEFAULT TRUE" if column.server_default.arg == "1" else " DEFAULT FALSE"
            elif not column.nullable:
                clause = " DEFAULT ''" if ddl.upper().startswith(("VARCHAR", "TEXT")) else " DEFAULT 0"
            nullability = "" if column.nullable else " NOT NULL"
            with bind.begin() as connection:
                connection.execute(
                    text(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {ddl}{clause}{nullability}')
                )
            added.append(f"{table.name}.{column.name}")
    return added
