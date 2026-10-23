"""Read-only storage estimate; never substitute zero for an unreadable directory."""

import os
from pathlib import Path
from sqlalchemy import text


def usage(db):
    files = attachments = 0

    def failed(error):
        raise error

    for directory, _, names in os.walk(db.config.root, onerror=failed, followlinks=False):
        for name in names:
            path = Path(directory) / name
            if path.is_symlink():
                continue
            try:
                size = path.stat().st_size
            except FileNotFoundError:  # A concurrent cleanup may remove a temporary file.
                continue
            files += size
            if path.is_relative_to(db.asset_root):
                attachments += size
    with db.engine.connect() as connection:
        database = int(
            connection.scalar(
                text(
                    "SELECT COALESCE(SUM(DATA_LENGTH + INDEX_LENGTH), 0) "
                    "FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE()"
                )
            )
        )
    return {
        "state": "ready",
        "attachment_bytes": attachments,
        "other_file_bytes": files - attachments,
        "database_estimated_bytes": database,
        "total_estimated_bytes": files + database,
    }
