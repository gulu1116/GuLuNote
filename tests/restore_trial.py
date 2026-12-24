"""Read a backup in a fresh generation, without switching the application.

The offline runner supplies a different test account, an empty scratch schema
and a fresh, empty <scratch>_trial schema for each case. No admin URL is used.
"""

from contextlib import contextmanager
from dataclasses import replace
import os

import pytest
from sqlalchemy import inspect
from sqlalchemy.engine import make_url

from app.core.types import now, uid
from app.infrastructure.db import Database
from app.modules.transfer.archive import sha
from app.supervisor.backup import maintenance
from app.supervisor.candidate import build, isolated
from app.supervisor.cutover import current, preview
from app.supervisor.inventory import HEAD, inventory, read_package


@contextmanager
def restore_trial(source, package, tmp_path):
    base_url = os.environ.get("GULUNOTE_TEST_TRIAL_BASE_URL")
    if not base_url:
        pytest.skip("Requires a dedicated pair of empty offline test schemas")
    base = make_url(base_url)
    live = source.engine.url
    name = base.database + "_trial"
    assert source.config.mode == "test" and "test" in source.config.root.parts
    assert base.database.startswith("gulunote_test_") and base.username != live.username
    assert base.set(username=live.username, password=live.password, database=live.database) == live
    assert live.database.lower() not in (base.database.lower(), name.lower())
    before = current(source)
    report = preview(source, "restore", package)
    assert report["package"] == sha(package.read_bytes())
    assert report["schema"] == report["target_revision"] == HEAD
    snapshot = read_package(package)
    root = tmp_path / "test" / "scratch"
    root.mkdir(parents=True)
    assert root.resolve() == root
    scratch = Database(replace(source.config, db_url=base_url, root=root))
    try:
        assert not inspect(scratch.engine).get_table_names()
        with isolated(scratch, name) as engine:
            assert not inspect(engine).get_table_names()
        target = dict(db_schema=name, asset_root="trial/attachments", epoch=uid())
        with maintenance(scratch, "backup"):
            expected, _ = build(scratch, snapshot, target, root / "checks", at=now())
    finally:
        scratch.engine.dispose()

    url = base.set(database=name)
    copy = Database(replace(source.config, db_url=url.render_as_string(hide_password=False),
                            root=root / "trial"))
    try:
        copy.verify()
        assert copy.engine.url == url and copy.asset_root != source.asset_root
        assert inventory(*current(copy)[1:]) == expected
        assert target["epoch"] == current(copy)[1]["libraries"][0]["epoch"] != report["epoch"]
        yield copy
    finally:
        copy.engine.dispose()
        assert current(source) == before
        for db in (source, scratch, copy):
            assert not db.gate.active.exists() and not db.gate.intent.exists()
