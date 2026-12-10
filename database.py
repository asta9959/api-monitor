import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, DeclarativeBase

# Starts with a local SQLite file so you can run it with zero setup.
# Later, set DATABASE_URL to switch to PostgreSQL, e.g.
# postgresql://user:password@localhost:5432/apimonitor
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./monitor.db")

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False)


class Base(DeclarativeBase):
    pass


def get_db():
    """Gives each request its own database session, then closes it."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
