from collections.abc import Iterator

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from bianliang.config import Settings


class Base(DeclarativeBase):
    pass


def make_engine(url, **options) -> Engine:
    # hide_parameters keeps travellers' values out of database error text, which request and worker logs print.
    return create_engine(url, hide_parameters=True, **options)


engine = make_engine(
    Settings().database_url,
    pool_pre_ping=True,
    connect_args={"connect_timeout": 3, "options": "-c timezone=Asia/Shanghai"},
)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


def get_session() -> Iterator[Session]:
    with SessionLocal() as session:
        yield session
