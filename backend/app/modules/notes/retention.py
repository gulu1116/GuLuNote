"""Optional trash expiry. Never remove a subtree containing newer or restored material."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from sqlalchemy import select
from app.core.types import uid
from app.modules.catalog.schema import folders, closure
from .schema import notes
from . import service, lifecycle


def expire(tx, at):
    days = service.setting(tx.conn, tx.lid, "trash_retention_days", 0)
    if type(days) is not int or days not in {30, 90, 365}:
        return 0
    cutoff = datetime.fromtimestamp(at, timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    groups = []
    covered = set()
    members = set()
    for table, kind in [(folders, "folder"), (notes, "note")]:
        roots = list(
            tx.conn.execute(
                select(table.c.id)
                .where(
                    table.c.library_id == tx.lid,
                    table.c.state == "trashed",
                    table.c.trash_group_id == table.c.id,
                    table.c.trashed_at < cutoff,
                )
                .order_by(table.c.trashed_at)
            ).scalars()
        )
        for id in roots:
            if id in covered or len(groups) >= 20:
                continue
            current = tx.conn.execute(select(table).where(table.c.id == id)).mappings().first()
            if not current or current["state"] != "trashed":
                continue
            if kind == "folder":
                ids = list(
                    tx.conn.execute(
                        select(closure.c.descendant_id).where(
                            closure.c.library_id == tx.lid, closure.c.ancestor_id == id
                        )
                    ).scalars()
                )
                contents = list(
                    tx.conn.execute(
                        select(notes.c.state, notes.c.trashed_at).where(notes.c.folder_id.in_(ids))
                    )
                )
                contents += list(
                    tx.conn.execute(
                        select(folders.c.state, folders.c.trashed_at).where(folders.c.id.in_(ids))
                    )
                )
                if any(
                    state != "trashed" or not trashed_at or trashed_at >= cutoff
                    for state, trashed_at in contents
                ):
                    continue
                if covered.intersection(ids):
                    continue
                covered.update(ids)
                members.update(tx.conn.scalars(select(notes.c.id).where(notes.c.folder_id.in_(ids))))
            elif id in members:
                continue
            else:
                members.add(id)
            groups.append(("trash_" + kind, id))
    if groups:
        with lifecycle.availability(tx, members, False):
            for kind, target in groups:
                preview = service.preview(tx, SimpleNamespace(target_type=kind, target_id=target))
                service.delete_confirm(
                    tx, SimpleNamespace(preview_token=preview["preview_token"], operation_id=uid())
                )
    return len(groups)
