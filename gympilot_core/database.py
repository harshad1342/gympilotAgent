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
