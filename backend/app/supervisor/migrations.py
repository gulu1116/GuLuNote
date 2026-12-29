"""Resolve and verify the migration bundle before upgrading an isolated schema."""

import sys
from pathlib import Path

from app.platform.processes import resource_root


def alembic_config():
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from .inventory import HEAD

    # Wheels and source installs place migrations alongside app. PyInstaller
    # stages the same tree under the bundle's backend directory.
    backend = (
        resource_root() / "backend" if hasattr(sys, "_MEIPASS")
        else Path(__file__).resolve().parents[2]
    )
    migrations = backend / "migrations"
    if not all((migrations / name).is_file() for name in ("env.py", "script.py.mako")):
        raise RuntimeError("Missing migration resources")
    config = Config()
    config.set_main_option("script_location", str(migrations).replace("%", "%%"))
    if ScriptDirectory.from_config(config).get_heads() != [HEAD]:
        raise RuntimeError("Migration head does not match this build")
    return config


def upgrade(engine, version):
    from alembic import command
    from .inventory import schema
    from .validation import valid

    with engine.begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, version)
        valid(schema(conn) == version, "Unexpected migration head")
