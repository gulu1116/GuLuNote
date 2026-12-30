import pytest
from sqlalchemy import delete, event
from sqlalchemy.engine import make_url
from app.core.config import Config
from app.infrastructure.db import Database
from app.infrastructure.schema import metadata
from app.main import create_app
from fastapi.testclient import TestClient

pytest.register_assert_rewrite(
    "api_client", "ai_commands", "asset_commands", "capture_commands", "library_state",
    "note_commands", "pdf_commands", "project_commands", "settings_commands", "time_commands",
    "trash_commands",
)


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
def created_schemas(db):
    """Drop only schemas successfully allocated for this test's offline operation."""
    assert db.config.mode == "test" and "test" in db.config.root.parts
    assert db.engine.url.database.startswith("gulunote_test_")
    assert not db.gate.read_active()
    created = []
    try:
        yield created
    finally:
        with db.engine.begin() as conn:
            for name in created:
                conn.exec_driver_sql(f"DROP DATABASE `{name}`")


@pytest.fixture
def mysql_account(db):
    """Temporary identity with no access until a test grants it specific schemas."""
    import secrets

    assert db.config.mode == "test" and "test" in db.config.root.parts
    assert db.engine.url.database.startswith("gulunote_test_")
    user, password = "trial_" + secrets.token_hex(10), secrets.token_hex(24)
    with db.engine.begin() as conn:
        conn.exec_driver_sql("CREATE USER %s@'%%' IDENTIFIED BY %s", (user, password))
    try:
        yield db.engine.url.set(username=user, password=password)
    finally:
        with db.engine.begin() as conn:
            conn.exec_driver_sql("DROP USER %s@'%%'", (user,))


@pytest.fixture
def trial_restore(request, db, tmp_path, created_schemas):
    """Use an explicitly supplied offline pair, or reserve a new pair solely for this test."""
    import os
    from functools import partial
    from acceptance_environment import create_schema
    from restore_trial import restore_trial

    if url := os.getenv("GULUNOTE_TEST_TRIAL_BASE_URL"):
        base = make_url(url)
        trial = base.database + "_trial"
    else:
        account = request.getfixturevalue("mysql_account")
        with db.engine.begin() as conn:
            scratch = create_schema(conn, created=created_schemas, account=account.username)
            trial = create_schema(conn, created=created_schemas, account=account.username)
        base = account.set(database=scratch)
    return partial(restore_trial, db, tmp_path, base, trial)


@pytest.fixture
def restore_copy(db, created_schemas):
    from functools import partial
    from acceptance_environment import restore_test_copy

    try:
        yield partial(restore_test_copy, db, created=created_schemas)
    finally:
        db.gate.active.unlink(missing_ok=True)
        db.gate.journal.unlink(missing_ok=True)


@pytest.fixture
def offline_copy(db, created_schemas, tmp_path):
    """Give cutovers a private source directory, database and empty trial/candidate pairs."""
    from contextlib import contextmanager
    from dataclasses import replace
    from acceptance_environment import create_schema
    from app.supervisor.candidate import isolated, load
    from app.supervisor.inventory import HEAD, capture, columns

    @contextmanager
    def copy(revision=HEAD, *, pairs=0):
        with db.snapshot() as conn:
            _, tables, files = capture(conn, db.asset_root)
        if revision != HEAD:
            tables = {name: [{c.name: row[c.name] for c in fields} for row in tables[name]]
                      for name, fields in columns(revision).items()}
        snapshot = revision, tables, files
        with db.engine.begin() as conn:
            names = [create_schema(conn, created=created_schemas) for _ in range(1 + pairs * 2)]
        source, *schemas = names
        root = tmp_path / "test" / source
        with isolated(db, source) as engine:
            load(engine, snapshot, root / "attachments", root / "checks")
            url = engine.url.render_as_string(hide_password=False)
        original = Database(replace(db.config, db_url=url, root=root))
        try:
            yield original, schemas, snapshot
        finally:
            original.engine.dispose()

    return copy


@pytest.fixture
def clock(client, monkeypatch):
    from datetime import datetime, timedelta
    from app.modules.routines import focus, routes
    from app.modules.tasks import dates
    from api_client import bootstrap
    from settings_commands import batch, preview

    boot = bootstrap(client)
    flags = {
        key: True
        for key in ("focus_enabled", "habits_enabled", "period_enabled")
        if not boot["capabilities"][key]
    }
    if flags:
        batch(client, preview(client, flags))

    def set_time(at):
        stamp = datetime.fromisoformat(at) - timedelta(hours=8)
        for module in (routes, focus, dates):
            monkeypatch.setattr(module, "now", lambda: stamp)

    set_time("2026-11-24T12:00")
    return set_time
