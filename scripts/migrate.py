from alembic.config import Config as AlembicConfig
from alembic import command
from app.core.config import Config
from app.infrastructure.db import Database
import importlib.util
import importlib
from app.platform import locks
from app.supervisor.backup import recover_maintenance

cfg = Config.load()
cfg.prepare()
# Compose runs migrations before the supervisor. Recover a failed offline restore
# here too, while holding the same instance lock, before any initializer writes.
with open(cfg.root / "runtime/instance.lock", "a") as lock:
    try:
        locks.flock(lock, locks.LOCK_EX | locks.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("请先停止应用，再执行迁移")
    recover_maintenance(cfg)
    db = Database(cfg)
    try:
        command.upgrade(AlembicConfig("alembic.ini"), "head")
        db.initialize()
        try:
            spec = importlib.util.find_spec("app.modules.catalog.service")
        except ModuleNotFoundError:
            spec = None
        if spec:
            importlib.import_module("app.modules.catalog.service").initialize(db)
    finally:
        db.engine.dispose()
print("迁移和幂等初始化完成")
