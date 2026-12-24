from contextvars import ContextVar
from datetime import timezone
from zoneinfo import ZoneInfo
from dataclasses import dataclass
from sqlalchemy import select, update
from app.core.errors import require
from app.core.types import digest, now, uid
from . import lan_scope
from .schema import heads, receipts, changes, events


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
    return Tx(conn, current, head)


def _check_restore_result(tx, parts):
    # The receipt refers to the restored object, not a current trash entry.
    match parts:
        case ["", "trash", "note", note_id, "restore"]:
            from app.modules.notes.service import get

            get(tx.conn, tx.lid, note_id)
        case ["", "trash", "task", task_id, "restore"]:
            from app.modules.tasks.service import find

            find(tx.conn, tx.lid, task_id)
        case ["", "trash", "folder", folder_id, "restore"]:
            from app.modules.catalog.service import folder

            folder(tx.conn, tx.lid, folder_id)


def _receipt_path(route):
    # HTTP 回执持久化方法和绝对路径。无路径的内部标识仅供进程内同号同载重放。
    if route.isidentifier():
        return None
    method, _, path = route.partition(" ")
    path = path.removeprefix("/api/v1")
    require(method and path.startswith("/"), "INVALID_ROUTE", "Expected a method and path")
    return path


def lookup(tx, operation_id):
    row = (
        tx.conn.execute(
            select(receipts).where(
                receipts.c.library_id == tx.lid,
                receipts.c.epoch == tx.epoch,
                receipts.c.operation_id == operation_id,
            )
        )
        .mappings()
        .first()
    )
    if row and row["local_only"]:
        require(access.get() and access.get()[2], "LOCAL_ONLY", "Use the management endpoint", 403)
    if row and not row["route"] and access.get() and access.get()[3].startswith("GET "):
        # 旧回执没有对象路由，单凭操作号无法核实当前可读性。只能按原命令核对。
        return None
    if row and row["route"]:
        path = _receipt_path(row["route"])
        if path is None:
            session = access.get()
            if session and session[3].startswith("GET "):
                return None
            require(not session, "IDEMPOTENCY_PAYLOAD_MISMATCH", "Internal operation ID")
            return row
        parts = path.split("/")
        if row["route"].startswith("POST "):
            _check_restore_result(tx, parts)
        if parts[1] in ("captures", "day-records", "conversions"):
            from app.modules.captures.access import check_receipt
            check_receipt(tx, path, row["response_json"])
        if path == "/notes":
            from app.modules.notes.service import get

            get(tx.conn, tx.lid, row["response_json"]["id"])
        if parts[1] == "tasks":
            from app.modules.tasks.schema import tasks

            task_id = parts[2] if len(parts) > 2 else row["response_json"]["id"]
            require(
                tx.conn.scalar(
                    select(tasks.c.id).where(tasks.c.id == task_id, tasks.c.library_id == tx.lid)
                ),
                "NOT_FOUND",
                "Task unavailable",
                404,
            )
        if (
            len(parts) == 4
            and parts[1] == "notes"
            and parts[3] in {"content", "restore", "restore-preview", "metadata", "archive", "move", "tags", "favorite", "pin", "title"}
        ):
            from app.modules.notes.service import get

            get(tx.conn, tx.lid, parts[2])
        if len(parts) == 5 and parts[1] == "notes" and parts[3:] == ["structure", "undo"]:
            from app.modules.notes.service import get

            get(tx.conn, tx.lid, parts[2])
        if path == "/uploads" or (
            len(parts) == 4 and parts[1] == "uploads" and parts[3] in {"complete", "cancel"}
        ):
            from app.modules.assets.service import get_upload

            get_upload(tx, row["response_json"]["upload_id"] if path == "/uploads" else parts[2])
    return row


class Tx:
    def __init__(self, conn, library, head):
        self.conn, self.library = conn, dict(library)
        self.head = dict(head)
        self.lid, self.epoch = library["id"], library["epoch"]

        self.operation_id = uid()
        self.source = "worker"

    def event(self, kind, id, action, before, after, *, item=0, delta=None, due_date=None, at=None):
        event_id = uid()
        at = at or now()
        day = at.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(self.library["timezone"])).date()
        self.conn.execute(
            events.insert().values(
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
        )

        return event_id

    def change(self, kind, id, revision, action="upsert"):
        self.head["last_change_seq"] += 1
        self.conn.execute(
            changes.insert().values(
                library_id=self.lid,
                seq=self.head["last_change_seq"],
                entity_type=kind,
                entity_id=id,
                action=action,
                revision=revision,
                created_at=now(),
            )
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


@dataclass
class Ack:
    data: dict
    epoch: str
    status: int = 200
    replayed: bool = False


def transact(db, command, route, action, *, status=200, guard=None, read_guard=None):
    payload = (
        command.model_dump(mode="json", exclude_unset=True)
        if hasattr(command, "model_dump")
        else command
    )
    session = access.get()
    actual = session[3] if session else route
    if not session:
        _receipt_path(actual)
    request_hash = digest({"route": actual, "payload": payload})
    with db.gate.shared(), db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        tx.operation_id = payload["operation_id"]
        tx.source = "api"
        require(
            payload["library_epoch"] == tx.epoch and payload.get("library_id", tx.lid) == tx.lid,
            "LIBRARY_EPOCH_CHANGED",
            "Export the draft before reconnecting",
        )
        if read_guard:
            read_guard(tx)
        row = lookup(tx, tx.operation_id)
        if row:
            if row["route"] is None:
                # 旧摘要合并了缺省值，无法证明原意时拒绝。
                old = command.model_dump(
                    mode="json",
                    exclude={
                        "library_id",
                        "authorization_version",
                        "edit_token",
                        "base_content_hash",
                    },
                )
                require(old == payload, "IDEMPOTENCY_PAYLOAD_MISMATCH", "Check the saved result")
                request_hash = digest({"route": route, "payload": old})
            require(
                row["request_hash"] == request_hash,
                "IDEMPOTENCY_PAYLOAD_MISMATCH",
                "Use a new operation ID for changed input",
            )
            if row["route"] is None and route.startswith("POST /trash/"):
                # Only a matching legacy digest establishes the original route.
                _check_restore_result(tx, route.split(" ", 1)[1].split("/"))
            return Ack(row["response_json"], tx.epoch, row["http_status"], True)
        if "authorization_version" in payload:
            require(
                payload["authorization_version"] == str(tx.head["authorization_version"]),
                "AUTHORIZATION_CHANGED",
                "Refresh permissions and confirm again",
                403,
            )
        if guard:
            guard(tx)
        result = action(tx)
        tx.flush_head()
        conn.execute(
            receipts.insert().values(
                library_id=tx.lid,
                epoch=tx.epoch,
                operation_id=tx.operation_id,
                request_hash=request_hash,
                route=actual,
                local_only=bool(session and session[4]),
                http_status=status,
                response_json=result,
            )
        )
        return Ack(result, tx.epoch, status)


def internal(db, epoch, action):
    with db.gate.shared(), db.engine.begin() as conn:
        tx = locked_tx(db, conn)
        require(tx.epoch == epoch, "LIBRARY_EPOCH_CHANGED", "Job library changed")
        result = action(tx)
        tx.flush_head()
        return result
