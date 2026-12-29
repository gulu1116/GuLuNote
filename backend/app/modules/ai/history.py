"""历史映射只供读取，执行命令仍须核对当前世代。"""

from sqlalchemy import select
from app.infrastructure.schema import history_epochs, jobs
from .schema import providers, requests, sessions, knowledge_cards, operations, analyses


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


def summarize_jobs(conn, library, rows):
    prefixes = {"ai_question": "问答：", "ai_analysis": "笔记分析："}
    ids = [r["id"] for r in rows if r["type"] in prefixes]
    provider_ids = {r["provider"].get("provider_id") for r in rows if r["provider"]}
    questions = {}
    if ids:
        for job_id, question, scope in conn.execute(
            select(requests.c.job_id, requests.c.question, requests.c.scope_json).where(
                requests.c.library_id == library["id"], requests.c.epoch == library["epoch"],
                requests.c.job_id.in_(ids),
            )
        ):
            questions.setdefault(job_id, (question, scope))
    names = dict(conn.execute(
        select(providers.c.id, providers.c.display_name).where(
            providers.c.library_id == library["id"], providers.c.id.in_(provider_ids))
    ).all()) if provider_ids else {}
    for row in rows:
        provider = row.pop("provider")
        kind = row["type"]
        if kind in prefixes:
            title, scope = questions.get(row["id"], (None, None))
            row["summary"] = prefixes[kind] + (title or "已失效的资料")[:100]
            if kind == "ai_analysis" and scope and scope.get("note_ids"):
                row["result_url"] = "/notes/" + scope["note_ids"][0] + "?analysis=1"
        elif kind == "provider_test":
            prefix = "知识库能力测试：" if provider.get("agent_test") else "连接测试："
            row["summary"] = prefix + (names.get(provider.get("provider_id")) or "已删除的服务")
