from pathlib import Path
import shutil
import sys

from alembic.script import ScriptDirectory
import pytest

from app.desktop import roles
from app.supervisor.inventory import HEAD


def test_migration_resources_follow_the_loaded_program(tmp_path, monkeypatch):
    backend = Path(roles.__file__).resolve().parents[2]
    monkeypatch.chdir(tmp_path)
    assert Path(roles.alembic_config().get_main_option("script_location")) == backend / "migrations"
    bundle = tmp_path / "bundle"
    staged = bundle / "backend" / "migrations"
    shutil.copytree(backend / "migrations", staged)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    scripts = ScriptDirectory.from_config(roles.alembic_config())
    assert Path(scripts.dir) == staged and scripts.get_heads() == [HEAD]
    Path(scripts.get_revision(HEAD).path).unlink()
    with pytest.raises(RuntimeError, match="Migration head"):
        roles.migrate(initialize_empty=True)
    (staged / "env.py").unlink()
    with pytest.raises(RuntimeError, match="Missing migration resources"):
        roles.migrate()


def test_trial_schema_sees_all_tables_without_importing_api(db):
    """The installed CLI loads Alembic in a fresh process before any API imports."""
    import subprocess
    from app.supervisor.inventory import schema

    with db.engine.connect() as conn:
        assert schema(conn) == HEAD
    subprocess.run(
        [
            sys.executable, "-c",
            "from app.core.config import Config; "
            "from app.infrastructure.db import Database; "
            "from app.supervisor.candidate import upgrade; "
            "from app.supervisor.inventory import HEAD; "
            "upgrade(Database(Config.load()).engine, HEAD)",
        ],
        check=True,
        timeout=60,
    )
