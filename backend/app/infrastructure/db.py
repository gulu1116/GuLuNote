from sqlalchemy import create_engine, select
from app.core.types import uid, now
from .schema import libraries, heads
from .runtime_gate import RuntimeGate


class Database:
    def __init__(self, config):
        self.config = config
        config.prepare()
        self.gate = RuntimeGate(config.root)
        active = self.gate.read_active()
        url = config.db_url
        if active.get("db_schema"):
            from sqlalchemy.engine import make_url

            url = make_url(url).set(database=active["db_schema"])
        self.engine = create_engine(
            url,
            pool_pre_ping=True,
            pool_recycle=1800,
            isolation_level="READ COMMITTED",
            connect_args={"init_command": "SET time_zone='+00:00'", "connect_timeout": 5},
        )
        self.asset_root = config.root / active.get("asset_root", "attachments")

    def initialize(self):
        # Installer holds the instance lock; normal API startup never creates tables.
        with self.engine.begin() as conn:
            lib = conn.execute(select(libraries)).mappings().first()
            if not lib:
                lid, epoch = uid(), uid()
                conn.execute(
                    libraries.insert().values(
                        id=lid, epoch=epoch, timezone="Asia/Shanghai", created_at=now()
                    )
                )
                conn.execute(
                    heads.insert().values(
                        library_id=lid, last_change_seq=0, tree_revision=0, search_revision=0
                    )
                )

    def identity(self, conn):
        return conn.execute(select(libraries)).mappings().one()
