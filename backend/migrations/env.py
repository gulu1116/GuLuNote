from alembic import context
from app.core.config import Config
from app.infrastructure.db import Database
from app.infrastructure.schema import metadata
import importlib
import importlib.util

for module in ["catalog", "notes", "assets", "search", "tasks", "projects", "resources", "templates", "reminders", "captures", "ai", "transfer"]:
    try:
        spec = importlib.util.find_spec(f"app.modules.{module}.schema")
    except ModuleNotFoundError:
        spec = None
    if spec:
        importlib.import_module(f"app.modules.{module}.schema")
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
