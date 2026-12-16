"""历史映射只供读取，执行命令仍须核对当前世代。"""

from sqlalchemy import select
from app.infrastructure.schema import history_epochs, jobs
from .schema import requests, sessions, knowledge_cards, operations, analyses


def readable(table, library):
    known = select(history_epochs.c.epoch).where(history_epochs.c.library_id == library["id"])
    origin = (table.c.library_id == library["id"]) & (
        (table.c.epoch == library["epoch"]) | table.c.epoch.in_(known)
    )
    if table is requests:
        job = jobs.alias()
        # 同名服务、同一会话标题都不是归属依据。只关联原请求的历史作业。
        owner = select(job.c.id).where(
            job.c.id == table.c.job_id, job.c.library_id == table.c.library_id,
            job.c.epoch == table.c.epoch,
            job.c.payload_json["request_id"].as_string() == table.c.id,
        ).correlate(table).exists()
        foreign = select(sessions.c.id).where(
            sessions.c.id == table.c.session_id, ~readable(sessions, library)
        ).correlate(table).exists()
        return origin & owner & ~foreign
    if table in (knowledge_cards, operations):
        parent = select(requests.c.id).where(
            readable(requests, library), requests.c.id == table.c.request_id
        )
        if table is operations:
            parent = parent.join(analyses, analyses.c.id == requests.c.id).where(
                requests.c.epoch == table.c.epoch, analyses.c.note_id == table.c.note_id)
        return origin & parent.correlate(table).exists()
    return origin
