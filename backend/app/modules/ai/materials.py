"""Evidence for objects without a parent note. Never traverse project links."""

from sqlalchemy import select

from app.core.errors import require
from app.core.types import digest
from app.modules import features
from app.modules.projects.schema import projects

PROJECT_STATES = {
    "Doing": "进行中",
    "Todo": "待开始",
    "Paused": "已暂停",
    "Done": "已完成",
    "Cancelled": "已取消",
}


def object_source(row, kind, section, text, metadata, content_hash):
    return dict(
        note_id=None,
        source_kind=kind,
        source_id=row["id"],
        source_revision=row["revision"],
        content_hash=content_hash,
        title=row["title"],
        path_json=[section],
        metadata_json=metadata,
        anchor="",
        state="active",
        excerpt=text,
    )


def project_query(lid):
    return select(projects).where(projects.c.library_id == lid)


def project_evidence(tx, ids):
    if not ids:
        return []
    require(features.local(tx.conn, tx.library)["projects_enabled"]["value"],
            "FEATURE_DISABLED", "项目已停用，请重新选择资料", 403)
    query = project_query(tx.lid).where(projects.c.id.in_(ids)).order_by(projects.c.id)
    rows = tx.conn.execute(query).mappings().all()
    require(len(rows) == len(ids), "SOURCES_CHANGED", "所选项目已变化，请重新选择")
    return [project_source(row) for row in rows]


def project_source(p):
    text = (
        f"项目：{p['title']}\n状态：{PROJECT_STATES.get(p['status'], p['status'])}"
        f"\n开始：{p['start_date'] or '未安排'}\n截止：{p['end_date'] or '未安排'}"
        f"\n下一步：{p['next_step'] or '未填写'}\n说明：{p['description'][:2000]}"
    )
    return object_source(p, "project", "项目", text, {"partial": len(p["description"]) > 2000},
                         digest([p["id"], str(p["revision"]), text]))
