"""Create a new, isolated test schema, migrate it and run a selected acceptance script."""

import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url


def create_schema(conn):
    name = "gulunote_test_" + uuid4().hex
    conn.exec_driver_sql(f"CREATE DATABASE `{name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin")
    return name


def restore_test_copy(db, source, *, created=None, account=None):
    """Follow the offline restore protocol with two new, isolated schemas."""
    from app.infrastructure.db import Database
    from app.supervisor.backup import restore
    from app.supervisor.cutover import preview, release

    if (
        db.config.mode != "test"
        or "test" not in db.config.root.parts
        or not db.engine.url.database.startswith("gulunote_test_")
        or db.gate.read_active()
    ):
        raise ValueError("A fresh test library is required")
    report = preview(db, "restore", source)
    with db.engine.begin() as conn:

        def fresh_schema():
            name = create_schema(conn)
            if created is not None:
                created.append(name)
            if account:
                conn.exec_driver_sql(f"GRANT ALL ON `{name}`.* TO %s@'%%'", (account,))
            return name

        candidate, trial = fresh_schema(), fresh_schema()
    active = restore(
        db, source, report["confirmation"], report=report, candidate=candidate, trial=trial
    )
    fresh = Database(db.config)
    try:
        release(fresh, active["id"])
    finally:
        fresh.engine.dispose()
    return active["new"]


def main():
    url = make_url(os.environ["GULUNOTE_DB_URL"])
    if os.environ.get("GULUNOTE_MODE") != "test" or not (url.database or "").startswith(
        "gulunote_test"
    ):
        raise SystemExit("Run acceptance only against a test server")
    script = sys.argv[1]
    engine = create_engine(url)
    with engine.begin() as conn:
        schema = create_schema(conn)
    engine.dispose()
    env = {
        **os.environ,
        "GULUNOTE_DB_URL": url.set(database=schema).render_as_string(hide_password=False),
        "GULUNOTE_DATA_ROOT": str(Path("data/test") / schema),
    }
    # Test database intentionally retained for repeatable inspection; no automatic DROP.
    subprocess.run(
        [sys.executable, "scripts/migrate.py", "--initialize-empty"], check=True, env=env
    )
    subprocess.run([sys.executable, script], check=True, env=env)
    print("Isolated acceptance schema:", schema)


if __name__ == "__main__":
    main()
