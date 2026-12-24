"""Small allowlisted entry point, also used by the frozen console executable."""

import os
import runpy
import sys
from pathlib import Path

from app.platform.processes import MODULES, resource_root


def alembic_config():
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from app.supervisor.inventory import HEAD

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


def migrate(*, initialize_empty=False, cfg=None):
    from sqlalchemy import inspect
    from app.supervisor.candidate import upgrade
    from app.supervisor.inventory import HEAD, valid, schema
    from app.supervisor.backup import models
    from app.core.config import Config
    from app.infrastructure.db import Database
    from app.modules.catalog.service import initialize
    from app.platform import locks
    from app.supervisor.backup import recover_maintenance

    alembic_config()  # Fail before creating directories or recovering maintenance.
    cfg = cfg or Config.load()
    cfg.prepare()
    with open(cfg.root / "runtime/instance.lock", "a") as lock:
        try:
            locks.flock(lock, locks.LOCK_EX | locks.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("请先停止应用，再核验迁移状态") from None
        recover_maintenance(cfg)
        models()
        db = Database(cfg)
        try:
            db.gate.check()
            if not inspect(db.engine).get_table_names():
                valid(initialize_empty and not db.gate.original and not db.gate.journal.exists()
                      and not any(db.asset_root.iterdir()), "Explicit empty initialization required")
                upgrade(db.engine, HEAD)
                db.initialize()
                initialize(db)
            with db.engine.connect() as connection:
                valid(schema(connection) == HEAD, "Use an offline upgrade preview")
            db.verify()
        finally:
            db.engine.dispose()


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        raise ValueError("Runtime role required")
    role, *values = args
    sys.argv = [role, *values]
    if role in {"api-admin", "api-lan"}:
        import uvicorn
        import threading
        import time

        config = uvicorn.Config(
            "app.main:admin" if role == "api-admin" else "app.main:lan",
            factory=True, access_log=False,
            host=os.getenv("GULUNOTE_BIND", "127.0.0.1") if role == "api-admin" else os.environ["GULUNOTE_LAN_BIND"],
            port=int(os.getenv("GULUNOTE_PORT", "8000") if role == "api-admin" else os.getenv("GULUNOTE_LAN_PORT", os.getenv("GULUNOTE_PORT", "8000"))),
            proxy_headers=False,

        )
        server = uvicorn.Server(config)
        stop = Path(os.environ["GULUNOTE_DATA_ROOT"]) / "runtime/api-stop.json"

        def watch():
            while not server.should_exit:
                if stop.exists():
                    server.should_exit = True
                    return
                time.sleep(0.2)

        threading.Thread(target=watch, daemon=True).start()
        server.run()
    elif role == "trial-schema" and not values:
        from sqlalchemy import inspect
        from app.core.config import Config
        from app.infrastructure.db import Database
        from app.supervisor.candidate import upgrade
        from app.supervisor.inventory import HEAD, valid

        db = Database(Config.load())
        try:
            valid(db.engine.url.username.startswith("gltrial")
                  and db.engine.url.host in ("localhost", "127.0.0.1")
                  and db.engine.url.database.startswith("gulunote") and not db.gate.original
                  and not db.gate.journal.exists() and not db.gate.intent.exists()
                  and not inspect(db.engine).get_table_names(), "Trial requires a fresh database")
            upgrade(db.engine, HEAD)
        finally:
            db.engine.dispose()
    elif role == "migrate":
        migrate(initialize_empty=values == ["--initialize-empty"])
    elif role == "alembic":
        if values != ["upgrade", "head"]:
            raise ValueError("Unsupported migration command")
        migrate()
    elif role in MODULES:
        runpy.run_module(MODULES[role], run_name="__main__")
    else:
        raise ValueError("Unknown runtime role")


if __name__ == "__main__":
    main()
