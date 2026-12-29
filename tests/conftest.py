import pytest
from sqlalchemy import delete, event
from sqlalchemy.engine import make_url
from app.core.config import Config
from app.infrastructure.db import Database
from app.infrastructure.schema import metadata
from app.main import create_app
from fastapi.testclient import TestClient


@pytest.fixture
def db():
    # Targeted runs may not have imported every module's tables yet. Register
    # all schemas before resetting the isolated database, just as migrations do.
    from app.supervisor.backup import models

    models()
    cfg = Config.load()
    assert cfg.mode == "test" and "test" in cfg.root.parts
    assert make_url(cfg.db_url).database.startswith("gulunote_test")
    (cfg.root / "runtime/maintenance.json").unlink(missing_ok=True)
    (cfg.root / "runtime/active.json").unlink(missing_ok=True)
    db = Database(cfg)
    with db.engine.begin() as c:
        for t in reversed(metadata.sorted_tables):
            c.execute(delete(t))
    db.initialize()
    try:
        from app.modules.catalog.service import initialize

        initialize(db)
    except ImportError:
        pass
    yield db
    db.engine.dispose()


@pytest.fixture
def client(db):
    with TestClient(create_app(db.config, management=True)) as c:
        b = c.get("/api/v1/bootstrap").json()["data"]
        c.headers["x-csrf-token"] = b["csrf_token"]
        c.epoch = b["library_epoch"]
        yield c


@pytest.fixture
def sql_calls(client):
    engine = client.app.state.db.engine
    calls = []

    def record(conn, cursor, query, *args):
        calls.append(query)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield calls
    finally:
        event.remove(engine, "before_cursor_execute", record)


@pytest.fixture
def restore_copy(db):
    """Use two fresh disposable schemas, as required by the offline restore flow."""
    from app.core.types import uid
    from app.supervisor.backup import restore
    from app.supervisor.cutover import preview, release

    assert db.config.mode == "test" and "test" in db.config.root.parts
    assert db.engine.url.database.startswith("gulunote_test_")
    assert not db.gate.read_active()
    created = []

    def apply(source, *, account=None):
        report = preview(db, "restore", source)
        with db.engine.begin() as conn:
            for _ in range(2):
                name = "gulunote_test_" + uid().replace("-", "")
                conn.exec_driver_sql(f"CREATE DATABASE `{name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin")
                created.append(name)
                if account:
                    conn.exec_driver_sql(f"GRANT ALL ON `{name}`.* TO %s@'%%'", (account,))
        active = restore(db, source, report["confirmation"], report=report,
                         candidate=created[0], trial=created[1])
        fresh = Database(db.config)
        try:
            release(fresh, active["id"])
        finally:
            fresh.engine.dispose()
        return active["new"]

    try:
        yield apply
    finally:
        # Only the schemas successfully created by this fixture can be removed.
        db.gate.active.unlink(missing_ok=True)
        db.gate.journal.unlink(missing_ok=True)
        with db.engine.begin() as conn:
            for name in created:
                conn.exec_driver_sql(f"DROP DATABASE `{name}`")
