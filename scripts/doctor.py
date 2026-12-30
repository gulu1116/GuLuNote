import json
import platform
from sqlalchemy import text
from app.core.config import Config
from app.infrastructure.db import Database
from app.infrastructure.schema import alembic_version

cfg = Config.load()
db = Database(cfg)
with db.engine.connect() as c:
    info = {
        "python": platform.python_version(),
        "mysql": c.scalar(text("SELECT VERSION()")),
        "migration": c.scalar(alembic_version.select()),
        "ngram_token_size": c.scalar(text("SELECT @@ngram_token_size")),
        "data_exists": cfg.root.is_dir(),
        "frontend_built": (cfg.front / "index.html").is_file(),
        "maintenance": db.gate.intent.exists(),
    }
print(json.dumps(info, ensure_ascii=False, indent=2))
