from alembic.config import Config as AlembicConfig
from alembic import command
from app.core.config import Config
from app.infrastructure.db import Database
import importlib.util
import importlib

cfg = Config.load()
db = Database(cfg)
command.upgrade(AlembicConfig('alembic.ini'), 'head')
db.initialize()
try:
    spec = importlib.util.find_spec('app.modules.catalog.service')
except ModuleNotFoundError:
    spec = None
if spec:
    importlib.import_module('app.modules.catalog.service').initialize(db)
print('迁移和幂等初始化完成')
