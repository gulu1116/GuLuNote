from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Column, bindparam, create_engine, select
from sqlalchemy.exc import NoResultFound
from app import __version__
from app.core.types import uid, now
from app.core.errors import require
from .schema import heads, libraries, row_dicts
from .runtime_gate import RuntimeGate


_LIBRARY = select(libraries)
_IDENTITY = select(libraries.c.id, libraries.c.epoch)
READ_HEAD = select(
    heads.c.library_id, heads.c.tree_revision, heads.c.authorization_version,
    heads.c.last_change_seq, heads.c.search_revision,
)
_counters = READ_HEAD.subquery()
_VERSIONED = select(libraries, _counters).outerjoin(_counters, _counters.c.library_id == libraries.c.id)


def require_head(head):
    """A pageable read requires its counters even when it returns no items."""
    if head["library_id"] is None:
        raise NoResultFound("Missing library head")


@lru_cache(maxsize=64)
def _row_query(table, columns):
    return select(*(columns or (table,))).where(
        table.c.id == bindparam("_lookup_id"), table.c.library_id == bindparam("_lookup_lid")
    )


def library_row(conn, lid, table, id, *filters, columns=()):
    """Load the requested fields by ID, always within the caller's library."""
    # Keep request values, filters and computed expressions out of the statement cache.
    fields = tuple(columns or ())
    if all(c is table or isinstance(c, Column) and c.table is table for c in fields):
        query = _row_query(table, fields)
    else:
        query = _row_query(table, ()).with_only_columns(*fields)
    if filters:
        query = query.where(*filters)
    return conn.execute(query, {"_lookup_id": id, "_lookup_lid": lid}).mappings().first()


def library_rows(conn, lid, table, *filters):
    """Materialize a single library table in database order, keeping native types for callers."""
    rows = conn.execute(select(table).where(table.c.library_id == lid, *filters))
    return list(row_dicts(rows))


class Database:
    program_version = __version__

    def __init__(self, config):
        self.config = config
        config.prepare()
        self.gate = RuntimeGate(config.root)
        active = self.gate.original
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

        require(
            self.asset_root.resolve() == self.asset_root
            and self.asset_root.is_relative_to(config.root),
            "MAINTENANCE",
            "Unsafe original root",
            423,
        )

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.engine.dispose()

    def snapshot(self):
        """Keep related reads on a single committed version until the connection closes."""
        return self.engine.connect().execution_options(isolation_level="REPEATABLE READ")

    @contextmanager
    def read_library(self, *, snapshot=False):
        """Verify the active library on the connection used for the entire read."""
        with (self.snapshot() if snapshot else self.engine.connect()) as conn:
            yield conn, self.identity(conn)

    @contextmanager
    def versioned_library(self):
        """Never hide an invalid identity. The caller checks the head at the original decision point."""
        with self.snapshot() as conn:
            library = dict(conn.execute(_VERSIONED).mappings().one())
            head = {key: library.pop(key) for key in _counters.c.keys()}
            self.verify_identity(conn, library)
            yield conn, library, head

    def current_library(self):
        with self.read_library() as (_, library):
            return library

    def verify(self):
        from app.supervisor.inventory import HEAD, schema
        from app.modules import models

        models()
        with self.engine.connect() as conn:
            require(
                schema(conn) == HEAD,
                "MAINTENANCE",
                "Use an isolated candidate for this revision",
                423,
            )
            self.identity(conn)
            require(
                conn.exec_driver_sql("SELECT DATABASE()").scalar_one() == self.engine.url.database
                and self.asset_root.is_dir(),
                "MAINTENANCE",
                "Invalid active suite",
                423,
            )

    def initialize(self):
        # Installer holds the instance lock; normal API startup never creates tables.
        with self.engine.begin() as conn:
            lib = conn.execute(_LIBRARY).mappings().first()
            if not lib:
                lid, epoch = uid(), uid()
                conn.execute(
                    libraries.insert().values(
                        id=lid, epoch=epoch, action_defaults=True, timezone="Asia/Shanghai", created_at=now()
                    )
                )
                conn.execute(
                    heads.insert().values(
                        library_id=lid, last_change_seq=0, tree_revision=0, search_revision=0
                    )
                )

    def identity(self, conn, *, identity_only=False):
        # 离线维护读取的旧库可能还没有新版业务列。
        lib = conn.execute(_IDENTITY if identity_only else _LIBRARY).mappings().one()
        self.verify_identity(conn, lib)
        return lib

    def verify_identity(self, conn, lib):
        """Verify an identity read in this transaction against the installed suite."""
        target = self.gate.original
        if target:
            require(
                target.get("library_id", lib["id"]) == lib["id"]
                and target.get("epoch", lib["epoch"]) == lib["epoch"],
                "MAINTENANCE",
                "Active library identity changed",
                423,
            )
        if target.get("cutover"):
            schema, server, revision = conn.exec_driver_sql(
                "SELECT DATABASE(), @@server_uuid, version_num FROM alembic_version"
            ).one()
            require(
                schema == target["db_schema"]
                and server == target["server_uuid"]
                and revision == target["revision"]
                and target["version"] == self.program_version
                and self.asset_root.resolve() == self.asset_root
                and str(self.asset_root.stat().st_dev) == target["asset_device"],
                "MAINTENANCE",
                "Active suite mismatch",
                423,
            )
