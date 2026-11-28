from alembic import context
from sqlalchemy import create_engine, pool

from bianliang.config import Settings
from bianliang.arrange import models as arrange_models
from bianliang.accounts import models as account_models
from bianliang.content import models  # noqa: F401
from bianliang.content.maintenance import models as maintenance_models  # noqa: F401
from bianliang.db import Base
from bianliang.workflow import models as workflow_models  # noqa: F401
from bianliang.expenses import models as expense_models  # noqa: F401
from bianliang.jobs import models as job_models  # noqa: F401
from bianliang.itinerary import models as itinerary_models  # noqa: F401
from bianliang.planning import models as planning_models  # noqa: F401
from bianliang.providers import models as provider_models  # noqa: F401
from bianliang.requirements import models as requirement_models  # noqa: F401
from bianliang.workspace import models as workspace_models  # noqa: F401
from bianliang.workspace import lodging_models  # noqa: F401
from bianliang.workspace import coverage_models  # noqa: F401


def run_migrations_offline() -> None:
    context.configure(
        url=Settings().database_url,
        target_metadata=Base.metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(Settings().database_url, poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=Base.metadata)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
