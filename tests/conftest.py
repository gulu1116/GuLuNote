import pytest
from sqlalchemy import delete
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
