"""Optional trash expiry. Never remove a subtree containing newer or restored material."""

from datetime import datetime, timedelta, timezone
from itertools import islice
from sqlalchemy import select
from app.core.types import uid
from app.modules import features
from app.modules.catalog.schema import folders, closure
from .schema import notes
from . import impact, lifecycle


def _protected_roots(tx, roots, cutoff):
    def protected(c):
        return (c.state != "trashed") | c.trashed_at.is_(None) | (c.trashed_at >= cutoff)

    # Missing descendants, restored and newer items all keep their entire subtree.
    c, f, n = closure.c, folders.c, notes.c
    query = (select(c.ancestor_id).distinct().select_from(closure)
        .outerjoin(folders, f.id == c.descendant_id)
        .outerjoin(notes, n.folder_id == c.descendant_id)
        .where(c.library_id == tx.lid, c.ancestor_id.in_(roots),
               protected(f) | (n.id.is_not(None) & protected(n))))
    return tx.conn.scalars(query)


def _expired(tx, cutoff, members):
    def roots(c, *fields):
        return tx.conn.execute(select(c.id, c.revision, *fields).where(
            c.library_id == tx.lid, c.state == "trashed",
            c.trash_group_id == c.id, c.trashed_at < cutoff,
        ).order_by(c.trashed_at))

    covered = set()
    for batch in roots(folders.c, folders.c.is_root).mappings().partitions(64):
        pending = {row["id"]: row for row in batch if row["id"] not in covered}
        if not pending:
            continue
        for id in _protected_roots(tx, pending, cutoff):
            del pending[id]
        for id, subtree in impact.subtrees(tx, pending).items():
            if id in covered or any(row.id in covered for row in subtree):
                continue
            scope = impact.folder_scope(tx, "trash_folder", id, pending[id], subtree)
            covered.update(scope.folders)
            members.update(scope.notes)
            yield scope
    for id, revision in roots(notes.c):
        if id not in members and id not in covered:
            members.add(id)
            yield impact.Scope.note(id, revision, "trash_note")


def expire(tx, at):
    days = features.setting(tx.conn, tx.library, "trash_retention_days")
    if type(days) is not int or days not in {30, 90, 365}:
        return 0
    cutoff = datetime.fromtimestamp(at, timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    members = set()
    groups = list(islice(_expired(tx, cutoff, members), 20))
    if groups:
        # These disjoint groups were selected under the same library lock. There is no client round trip.
        with lifecycle.availability(tx, members, False):
            for scope in groups:
                lifecycle.mark_deleting(tx, scope, uid())
    return len(groups)
