"""Create a new, isolated test schema, migrate it and run a selected acceptance script."""

import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

assert os.environ.get("GULUNOTE_MODE") == "test"
url = make_url(os.environ["GULUNOTE_DB_URL"])
assert url.database.startswith("gulunote_test")
schema = "gulunote_test_" + uuid4().hex[:12]
engine = create_engine(url)
with engine.begin() as conn:
    conn.exec_driver_sql(
        f"CREATE DATABASE `{schema}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
    )
env = {
    **os.environ,
    "GULUNOTE_DB_URL": url.set(database=schema).render_as_string(hide_password=False),
    "GULUNOTE_DATA_ROOT": str(Path("data/test") / schema),
}
# Test database intentionally retained for repeatable inspection; no automatic DROP.
subprocess.run([sys.executable, "scripts/migrate.py"], check=True, env=env)
subprocess.run([sys.executable, sys.argv[1]], check=True, env=env)
print("Isolated acceptance schema:", schema)
