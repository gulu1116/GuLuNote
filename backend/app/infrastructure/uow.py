from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timezone
from zoneinfo import ZoneInfo
from sqlalchemy import and_, select, update
from app.core.errors import require
from app.core.types import now, uid
from . import lan_scope
from .edit import proof_factory
from .schema import libraries, heads, changes, events


# 中间件在签名会话验证后绑定真实入口，客户端不能指定管理权限。
access = ContextVar("access", default=None)


def locked_tx(db, conn):
    lib = db.identity(conn)
    head = (
        conn.execute(select(heads).where(heads.c.library_id == lib["id"]).with_for_update())
        .mappings()
        .one()
    )
    current = db.identity(conn)
    require(lib == current, "LIBRARY_EPOCH_CHANGED", "Refresh the library")
    if scope := lan_scope.opening.get():
        require(lan_scope.current(db.config.root) == scope, "LAN_DISABLED", "Reconnect to LAN", 403)
    if session := access.get():
        require(
            session[:2] == (lib["id"], lib["epoch"]), "LIBRARY_EPOCH_CHANGED", "Refresh the library"
        )
    return Tx(db, conn, current, head)


class ReadContext:
    """Library identity and connection for read-only operations."""

    def __init__(self, conn, library):
        self.conn, self.library = conn, dict(library)
        self.lid, self.epoch = library["id"], library["epoch"]

    def current_events(self, kind, entity_id):
        return and_(events.c.library_id == self.lid, events.c.epoch == self.epoch,
                    events.c.entity_type == kind, events.c.entity_id == entity_id)

    def event_id(self, kind, row):
        return self.conn.scalar(select(events.c.id).where(
            self.current_events(kind, row["id"]), events.c.after_revision == int(row["revision"])))


_PROOF_HEAD = select(
    heads.c.library_id, heads.c.tree_revision, heads.c.authorization_version, heads.c.last_change_seq,
)
_READ_HEAD = _PROOF_HEAD.subquery()
_SIGNED_LIBRARY = select(libraries, _READ_HEAD).outerjoin(_READ_HEAD, _READ_HEAD.c.library_id == libraries.c.id)


@contextmanager
def read_for_edit(db):
    """Read identity and proof counters together. A missing head still fails at signing time."""
    with db.snapshot() as conn:
        library = dict(conn.execute(_SIGNED_LIBRARY).mappings().one())
        head = {key: library.pop(key) for key in _READ_HEAD.c.keys()}
        db.verify_identity(conn, library)
        yield conn, library, head


class SignedSnapshot(ReadContext):
    """Tree and edit proofs share one read snapshot or the already locked head."""

    def __init__(self, db, conn, library, head=None):
        if head is None:
            head = conn.execute(
                _PROOF_HEAD.where(heads.c.library_id == library["id"])
            ).mappings().first()
            require(head is not None, "LIBRARY_EPOCH_CHANGED", "Refresh the library")
        super().__init__(conn, library)
        self.head = dict(head)
        self.sign = proof_factory(db, conn, self.library, head=self.head)


class Tx(SignedSnapshot):
    def __init__(self, db, conn, library, head):
        super().__init__(db, conn, library, head)
        self.operation_id = uid()
        self.source = "worker"
        self._log = None

    @contextmanager
    def savepoint(self):
        """Roll the locked counters back in place so signers still see the same head."""
        if self._log is not None:
            raise RuntimeError("Flush the log before opening a savepoint")
        before = self.head.copy()
        try:
            with self.conn.begin_nested():
                yield
        except BaseException:
            self.head.update(before)
            raise

    @contextmanager
    def batch_log(self):
        """Group adjacent log writes. Flush before any read, savepoint or subsequent batch."""
        if self._log is not None:
            raise RuntimeError("Cannot nest log batches")
        self._log = {events: [], changes: []}
        try:
            yield
            for table, rows in self._log.items():
                if rows:
                    self.conn.execute(table.insert(), rows)
        finally:
            self._log = None

    def _record(self, table, **values):
        if self._log is None:
            self.conn.execute(table.insert(), values)
        else:
            self._log[table].append(values)

    def event(self, kind, id, action, before, after, *, item=0, delta=None, due_date=None, at=None):
        event_id = uid()
        at = at or now()
        day = at.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(self.library["timezone"])).date()
        self._record(
            events,
            library_id=self.lid,
            epoch=self.epoch,
            id=event_id,
            occurred_at=now(),
            timezone=self.library["timezone"],
            operation_id=self.operation_id,
            entity_type=kind,
            entity_id=id,
            action=action,
            item=item,
            source=self.source,
            before_revision=before,
            after_revision=after,
            delta=delta or {},
            due_date=due_date,
            effective_at=at,
            library_day=day,
        )

        return event_id

    def change(self, kind, id, revision, action="upsert"):
        self.head["last_change_seq"] += 1
        self._record(
            changes,
            library_id=self.lid,
            seq=self.head["last_change_seq"],
            entity_type=kind,
            entity_id=id,
            action=action,
            revision=revision,
            created_at=now(),
        )

    def bump_tree(self):
        self.head["tree_revision"] += 1
        self.head["search_revision"] += 1

    def flush_head(self):
        seq = self.head["write_seq"] + 1
        self.conn.execute(
            update(heads)
            .where(heads.c.library_id == self.lid)
            .values(
                write_seq=seq,
                first_write_seq=self.head["first_write_seq"] or seq,
                authorization_version=self.head["authorization_version"],
                **{
                    k: self.head[k] for k in ["last_change_seq", "tree_revision", "search_revision"]
                },
            )
        )


@contextmanager
def locked_library(db):
    """Keep the runtime gate through commit or rollback. Callers decide when to flush the head."""
    with db.gate.shared(), db.engine.begin() as conn:
        yield locked_tx(db, conn)


@contextmanager
def locked_epoch(db, epoch):
    with locked_library(db) as tx:
        require(tx.epoch == epoch, "LIBRARY_EPOCH_CHANGED", "Job library changed")
        yield tx


def internal(db, epoch, action):
    with locked_epoch(db, epoch) as tx:
        result = action(tx)
        tx.flush_head()
        return result
