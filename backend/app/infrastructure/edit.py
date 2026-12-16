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
    lid, epoch = library["id"], library["epoch"]
    version = conn.scalar(select(heads.c.authorization_version).where(heads.c.library_id == lid))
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


def note_proof(db, conn, library, row):
    from app.modules.catalog.schema import note_tags
    from app.modules.properties import NOTE_FIELDS

    tags = list(
        conn.scalars(
            select(note_tags.c.tag_id)
            .where(note_tags.c.library_id == library["id"], note_tags.c.note_id == row["id"])
            .order_by(note_tags.c.tag_id)
        )
    )
    state = {
        k: row[k]
        for k in (
            *NOTE_FIELDS,
            "content_hash",
            "folder_id",
            "state",
            "is_favorite",
            "is_pinned",
            "archived_at",
            "manual_folder",
            "trash_group_id",
            "trashed_at",
        )
    }
    return {
        **proof(db, conn, library, "note", row, {**state, "tag_ids": tags}),
        "property_fields": NOTE_FIELDS,
        "content_hash": row["content_hash"],
    }


def task_proof(db, conn, library, row):
    from app.modules.tasks.schema import task_links
    from app.modules.tasks.service import public
    from app.modules.catalog.schema import closure, folders
    from app.modules.notes.schema import notes

    blocked = (
        select(closure.c.descendant_id)
        .join(folders, folders.c.id == closure.c.ancestor_id)
        .where(closure.c.library_id == library["id"], folders.c.state != "active")
    )
    available = select(notes.c.id).where(
        notes.c.library_id == library["id"],
        notes.c.state == "active",
        notes.c.folder_id.not_in(blocked),
    )
    links = list(
        conn.execute(
            select(
                task_links.c.note_id, task_links.c.is_broken, task_links.c.note_id.in_(available)
            )
            .where(task_links.c.task_id == row["id"])
            .order_by(task_links.c.note_id)
        )
    )
    state = public(row)
    state["links"] = [list(r) for r in links]
    return {**proof(db, conn, library, "task", row, state), "note_ids": [r[0] for r in links]}
