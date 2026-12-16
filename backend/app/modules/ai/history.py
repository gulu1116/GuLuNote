"""历史映射只供读取，执行命令仍须核对当前世代。"""

from sqlalchemy import select
from app.infrastructure.schema import history_epochs


def readable(table, library):
    known = select(history_epochs.c.epoch).where(history_epochs.c.library_id == library["id"])
    return (table.c.library_id == library["id"]) & (
        (table.c.epoch == library["epoch"]) | table.c.epoch.in_(known)
    )
