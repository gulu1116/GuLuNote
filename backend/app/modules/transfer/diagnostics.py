"""本机只读统计，返回值不含正文、文件名、路径或对象标识。"""

from sqlalchemy import select, func
from app import __version__
from app.modules.notes.schema import notes
from app.modules.tasks.schema import task_links, tasks
from app.modules.assets.schema import assets, links
from app.modules.captures.schema import period_bindings


def counts(db, conn, lid):
    active = select(notes.c.id).where(notes.c.library_id == lid, notes.c.state == "active")

    def count(table, *where):
        return conn.scalar(select(func.count()).select_from(table).where(*where))

    missing = 0
    paths = conn.execute(
        select(assets.c.storage_key, assets.c.bytes).where(
            assets.c.library_id == lid, assets.c.state == "ready"
        )
    )
    for key, size in paths:
        try:
            file = (db.asset_root / key).resolve()
            if (
                not file.is_relative_to(db.asset_root)
                or not file.is_file()
                or file.stat().st_size != size
            ):
                missing += 1
        except (OSError, RuntimeError, ValueError):
            missing += 1

    return dict(
        version=__version__,
        counts={
            "missing_assets": missing,
            "note_links": count(
                links,
                links.c.library_id == lid,
                links.c.source_id.in_(active),
                links.c.target_id.not_in(active),
            ),
            "task_links": count(
                task_links,
                task_links.c.task_id.in_(
                    select(tasks.c.id).where(
                        tasks.c.library_id == lid, tasks.c.trashed_at.is_(None)
                    )
                ),
                task_links.c.note_id.not_in(active),
            ),
            "periods": count(
                period_bindings,
                period_bindings.c.library_id == lid,
                period_bindings.c.note_id.not_in(active),
            ),
        },
    )
