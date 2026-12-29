from sqlalchemy import select
from .schema import closure, folders


def blocked_descendants():
    """Include the inactive folder itself through its depth-zero closure row."""
    return select(closure.c.descendant_id).join(
        folders, folders.c.id == closure.c.ancestor_id
    ).where(folders.c.state != "active")


def blocked_folders(lid):
    return blocked_descendants().where(closure.c.library_id == lid)
