"""同一读快照签发原行凭据，首次提交在库头锁内重算。"""

import hmac
from sqlalchemy import select
from app.core.errors import Problem, require
from app.core.types import canonical, digest
from . import lan_scope
from .schema import heads


def library_proof(db, conn, library, kind, state, head=None):
    """目录页从同一行取得授权与修订。写入入口传入刚锁定的库头。"""
    if head is None:
        head = conn.execute(
            select(heads.c.library_id, heads.c.last_change_seq, heads.c.authorization_version)
            .where(heads.c.library_id == library["id"])
        ).mappings().first()
    require(head is not None, "LIBRARY_EPOCH_CHANGED", "Refresh the library")
    sign = proof_factory(db, conn, library, head=head)
    return sign(kind, dict(id=library["id"], revision=head["last_change_seq"]), state)


def proof_factory(db, conn, library, *, head=None):
    """Bind only the current transaction's authorization, never its signing key or LAN scope."""
    lid, epoch = library["id"], library["epoch"]
    if head is None:
        version = conn.scalar(select(heads.c.authorization_version).where(heads.c.library_id == lid))
    else:
        version = head["authorization_version"]
    require(version is not None, "LIBRARY_EPOCH_CHANGED", "Refresh the library")
    transaction = conn.get_transaction()

    def sign(kind, row, state):
        require(
            transaction is not None
            and transaction.is_active
            and conn.get_transaction() is transaction
            and (library["id"], library["epoch"]) == (lid, epoch)
            and (head is None or (head["library_id"], head["authorization_version"]) == (lid, version)),
            "LIBRARY_EPOCH_CHANGED",
            "Refresh the library",
        )
        fields = {
            "library_id": library["id"],
            "library_epoch": library["epoch"],
            "authorization_version": str(version),
            "revision": str(row["revision"]),
            "id": row["id"],
            "state_hash": digest(state),
        }
        key = (db.config.root / "secrets/session.key").read_bytes()
        require(len(key) == 32, "MAINTENANCE", "Invalid signing key", 423)
        key = lan_scope.scoped(key, lan_scope.opening.get())
        payload = canonical(["gulunote/edit/v1", kind, fields]).encode()
        return {**fields, "edit_token": "v1." + hmac.digest(key, payload, "sha256").hex()}

    return sign


def check_preview(tx, cmd, message="Check permissions"):
    """Read-only previews run outside the receipt-aware write guard."""
    require((cmd.library_id, cmd.library_epoch) == (tx.lid, tx.epoch),
            "LIBRARY_EPOCH_CHANGED", "Reconnect to the library")
    require(cmd.authorization_version == str(tx.head["authorization_version"]),
            "AUTHORIZATION_CHANGED", message, 403)


def check(command, current, revision):
    if revision != current["revision"]:
        raise Problem(
            "REVISION_CONFLICT",
            "Keep your input and compare the current revision",
            details={"current_revision": current["revision"], "recovery": "compare"},
        )
    check_token(command, current)


def check_token(command, current):
    if (
        not command.library_id
        or not command.edit_token
        or not hmac.compare_digest(command.edit_token.encode(), current["edit_token"].encode())
    ):
        raise Problem(
            "EDIT_TOKEN_INVALID",
            "Export your input and reopen the item",
            details={"recovery": "export"},
        )
