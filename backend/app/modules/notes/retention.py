"""Optional trash expiry. Never remove a subtree containing newer or restored material."""

from datetime import datetime, timedelta, timezone
from itertools import chain
from sqlalchemy import select
from app.core.types import uid
from app.modules import features
from app.modules.catalog.schema import folders, closure
from .schema import notes
from . import impact, lifecycle


def expire(tx, at):
    days = features.setting(tx.conn, tx.library, "trash_retention_days")
    if type(days) is not int or days not in {30, 90, 365}:
        return 0
    cutoff = datetime.fromtimestamp(at, timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    groups = []
    covered = set()
    members = set()
    for table, kind in [(folders, "folder"), (notes, "note")]:
        if len(groups) == 20:
            break
        roots = tx.conn.execute(
            select(table.c.id, table.c.revision).where(
                table.c.library_id == tx.lid, table.c.state == "trashed",
                table.c.trash_group_id == table.c.id, table.c.trashed_at < cutoff,
            ).order_by(table.c.trashed_at)
        )
        for id, revision in roots:
            if len(groups) == 20:
                break
            if id in covered:
                continue
            if kind == "folder":
                subtree = tx.conn.execute(select(closure.c.descendant_id.label("id"), folders.c.state,
                                                 folders.c.trashed_at)
                    .outerjoin(folders, closure.c.descendant_id == folders.c.id)
                    .where(closure.c.library_id == tx.lid, closure.c.ancestor_id == id)).all()
                ids = {r.id for r in subtree}
                if covered.intersection(ids):
                    continue
                contents = tx.conn.execute(select(notes.c.id, notes.c.state, notes.c.trashed_at)
                                           .where(notes.c.folder_id.in_(ids))).all()
                if any(row.state != "trashed" or not row.trashed_at or row.trashed_at >= cutoff
                       for row in chain(subtree, contents)):
                    continue
                covered.update(ids)
                members.update(row.id for row in contents)
                groups.append(impact.load(tx, "trash_folder", id))
            elif id not in members:
                members.add(id)
                groups.append(impact.Scope.note(id, revision, "trash_note"))
    if groups:
        # These disjoint groups were selected under the same library lock. There is no client round trip.
        with lifecycle.availability(tx, members, False):
            for scope in groups:
                lifecycle.mark_deleting(tx, scope, uid())
    return len(groups)
