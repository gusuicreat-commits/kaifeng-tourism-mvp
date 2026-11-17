from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from bianliang.config import Settings


class Base(DeclarativeBase):
    pass


engine = create_engine(
    Settings().database_url,
    pool_pre_ping=True,
    connect_args={"connect_timeout": 3, "options": "-c timezone=Asia/Shanghai"},
)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


def get_session() -> Iterator[Session]:
    with SessionLocal() as session:
        yield session
