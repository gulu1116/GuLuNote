"""Command idempotency and object access when replaying current and legacy receipts."""

from dataclasses import dataclass

from sqlalchemy import bindparam, select

from app.core.errors import require
from app.core.types import digest
from app.infrastructure import uow
from app.infrastructure.schema import receipts


_RECEIPT = select(*(c for c in receipts.c if not c.primary_key)).where(
    receipts.c.library_id == bindparam("lid"), receipts.c.epoch == bindparam("epoch"),
    receipts.c.operation_id == bindparam("op"),
)


def _parts(route):
    if route.isidentifier():
        return None
    method, _, path = route.partition(" ")
    path = path.removeprefix("/api/v1")
    require(method and path.startswith("/"), "INVALID_ROUTE", "Expected a method and path")
    return path[1:].split("/")


def _note(tx, id):
    from app.modules.notes.read import require_notes

    require_notes(tx.conn, tx.lid, id)


def _restored(tx, parts):
    # Restored objects must still be available, even after subsequent trash operations.
    match parts:
        case ["trash", "note", id, "restore"]:
            _note(tx, id)
        case ["trash", "task", id, "restore"]:
            from app.modules.tasks.read import find

            find(tx.conn, tx.lid, id)
        case ["trash", "folder", id, "restore"]:
            from app.modules.catalog.queries import folder

            folder(tx.conn, tx.lid, id)


def _readable(tx, route, parts, data):
    match parts:
        case ["trash", *_] if route.startswith("POST "):
            _restored(tx, parts)
        case ["captures" | "day-records" | "conversions", *_]:
            from app.modules.captures.access import check_receipt

            check_receipt(tx, parts, data)
        case ["notes"]:
            _note(tx, data["id"])
        case ["notes", id, ("content" | "restore" | "restore-preview" | "metadata" | "archive"
                             | "move" | "tags" | "favorite" | "pin" | "title")] | ["notes", id, "structure", "undo"]:
            _note(tx, id)
        case ["tasks", *rest]:
            from app.modules.tasks.schema import tasks

            id = rest[0] if rest else data["id"]
            require(tx.conn.scalar(select(tasks.c.id).where(
                tasks.c.id == id, tasks.c.library_id == tx.lid
            )), "NOT_FOUND", "Task unavailable", 404)
        case ["uploads"] | ["uploads", _, "complete" | "cancel"]:
            from app.modules.assets.service import get_upload

            get_upload(tx, data["upload_id"] if len(parts) == 1 else parts[1])


def lookup(tx, operation_id, *, checked_route=None):
    key = {"lid": tx.lid, "epoch": tx.epoch, "op": operation_id}
    row = tx.conn.execute(_RECEIPT, key).mappings().first()
    if not row:
        return None
    session = uow.access.get()
    if row["local_only"]:
        require(session and session[2], "LOCAL_ONLY", "Use the management endpoint", 403)
    route = row["route"]
    parts = _parts(route) if route else None
    if parts is None:
        # Neither old digests without a route nor internal commands can be read by ID over HTTP.
        if session and session[3].startswith("GET "):
            return None
        require(not route or not session, "IDEMPOTENCY_PAYLOAD_MISMATCH", "Internal operation ID")
    elif route != checked_route:
        _readable(tx, route, parts, row["response_json"])
    return row


@dataclass
class Ack:
    data: dict
    epoch: str
    status: int = 200
    replayed: bool = False


def transact(db, command, route, action, *, status=200, read_guard=None):
    payload = (
        command.model_dump(mode="json", exclude_unset=True)
        if hasattr(command, "model_dump")
        else command
    )
    session = uow.access.get()
    actual = session[3] if session else route
    if not session:
        _parts(actual)
    request_hash = digest({"route": actual, "payload": payload})
    with uow.locked_library(db) as tx:
        tx.operation_id = payload["operation_id"]
        tx.source = "api"
        require(
            payload["library_epoch"] == tx.epoch and payload.get("library_id", tx.lid) == tx.lid,
            "LIBRARY_EPOCH_CHANGED",
            "Export the draft before reconnecting",
        )
        # Run before receipt lookup, including replays. Only a fresh command consumes the row.
        guarded = read_guard(tx) if read_guard else None
        # A returned note or upload already passed this route's read check under the lock.
        # Reusing an operation ID on any other route must still check the stored object first.
        checked = actual if guarded is not None else None
        row = lookup(tx, tx.operation_id, checked_route=checked)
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
            # Only a matching legacy digest establishes the original route and its object checks.
            if row["route"] is None and route != checked and (parts := _parts(route)) is not None:
                _readable(tx, route, parts, row["response_json"])
            return Ack(row["response_json"], tx.epoch, row["http_status"], True)
        if "authorization_version" in payload:
            require(
                payload["authorization_version"] == str(tx.head["authorization_version"]),
                "AUTHORIZATION_CHANGED",
                "Refresh permissions and confirm again",
                403,
            )
        result = action(tx, guarded) if read_guard else action(tx)
        tx.flush_head()
        tx.conn.execute(receipts.insert(), dict(
            library_id=tx.lid, epoch=tx.epoch, operation_id=tx.operation_id,
            request_hash=request_hash, route=actual, local_only=bool(session and session[4]),
            http_status=status, response_json=result,
        ))
        return Ack(result, tx.epoch, status)
