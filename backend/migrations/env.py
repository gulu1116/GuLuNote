from alembic import context
from app.core.config import Config
from app.infrastructure.db import Database
from app.infrastructure.schema import metadata
from app.supervisor.backup import models


# The installed trial-schema CLI starts in a fresh process, without the API.
models()


def migrate(conn):
    context.configure(connection=conn, target_metadata=metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


if connection := context.config.attributes.get("connection"):
    migrate(connection)
else:
    db = Database(Config.load())
    with db.engine.connect() as conn:
        migrate(conn)
