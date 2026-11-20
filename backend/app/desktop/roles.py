"""Small allowlisted entry point, also used by the frozen console executable."""

import os
import runpy
import sys

from app.platform.processes import MODULES, resource_root


def alembic_config():
    from alembic.config import Config

    config = Config()
    config.set_main_option("script_location", str(resource_root() / "backend/migrations"))
    return config


def migrate():
    from alembic import command
    from app.core.config import Config
    from app.infrastructure.db import Database
    from app.modules.catalog.service import initialize
    from app.platform import locks
    from app.supervisor.backup import recover_maintenance

    cfg = Config.load()
    cfg.prepare()
    with open(cfg.root / "runtime/instance.lock", "a") as lock:
        locks.flock(lock, locks.LOCK_EX | locks.LOCK_NB)
        recover_maintenance(cfg)
        command.upgrade(alembic_config(), "head")
        db = Database(cfg)
        try:
            db.initialize()
            initialize(db)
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
        from pathlib import Path
        import threading
        import time

        config = uvicorn.Config(
            "app.main:admin" if role == "api-admin" else "app.main:api",
            factory=True, access_log=False,
            host=os.getenv("GULUNOTE_BIND", "127.0.0.1") if role == "api-admin" else "0.0.0.0",
            port=int(os.getenv("GULUNOTE_PORT", "8000") if role == "api-admin" else os.getenv("GULUNOTE_LAN_PORT", "8443")),
            ssl_certfile=os.getenv("GULUNOTE_TLS_CERT") if role == "api-lan" else None,
            ssl_keyfile=os.getenv("GULUNOTE_TLS_KEY") if role == "api-lan" else None,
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
    elif role == "migrate":
        migrate()
    elif role == "alembic":
        from alembic import command

        if values != ["upgrade", "head"]:
            raise ValueError("Unsupported migration command")
        command.upgrade(alembic_config(), "head")
    elif role in MODULES:
        runpy.run_module(MODULES[role], run_name="__main__")
    else:
        raise ValueError("Unknown runtime role")


if __name__ == "__main__":
    main()
