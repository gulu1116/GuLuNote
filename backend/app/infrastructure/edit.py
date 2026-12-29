"""同一读快照签发原行凭据，首次提交在库头锁内重算。"""

import hmac
from sqlalchemy import select
from app.core.errors import Problem, require
from app.core.types import canonical, digest
from . import lan_scope
from .schema import heads


def proof(db, conn, library, kind, row, state):
    return proof_factory(db, conn, library)(kind, row, state)


def proof_factory(db, conn, library):
    """只在当前读事务内复用授权版本。单项写入仍在锁内重新创建。"""
    version = conn.scalar(select(heads.c.authorization_version).where(heads.c.library_id == library["id"]))
    return _signer(db, conn, library, version)


def library_proof(db, conn, library, kind, state, head=None):
    """目录页从同一行取得授权与修订。写入入口传入刚锁定的库头。"""
    if head is None:
        head = conn.execute(
            select(heads.c.last_change_seq, heads.c.authorization_version)
            .where(heads.c.library_id == library["id"])
        ).mappings().first()
    require(head is not None, "LIBRARY_EPOCH_CHANGED", "Refresh the library")
    sign = _signer(db, conn, library, head["authorization_version"])
    return sign(kind, dict(id=library["id"], revision=head["last_change_seq"]), state)


def _signer(db, conn, library, version):
    lid, epoch = library["id"], library["epoch"]
    require(version is not None, "LIBRARY_EPOCH_CHANGED", "Refresh the library")
    transaction = conn.get_transaction()

    def sign(kind, row, state):
        require(
            transaction is not None
            and transaction.is_active
            and conn.get_transaction() is transaction
            and (library["id"], library["epoch"]) == (lid, epoch),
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


def check(command, current, revision):
    if revision != current["revision"]:
        raise Problem(
            "REVISION_CONFLICT",
            "Keep your input and compare the current revision",
            details={"current_revision": current["revision"], "recovery": "compare"},
        )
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
