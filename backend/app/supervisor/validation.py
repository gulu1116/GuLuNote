"""Validate durable relationships before a backup can become the active library."""

from app.core.errors import require
from app.core.types import content_hash
from app.modules.notes.document_parser import parse


def validate_relationships(tables):
    notes = {n["id"]: n for n in tables["notes"]}
    versions = {v["id"]: v for v in tables["note_versions"]}
    assets = {a["id"]: a for a in tables["assets"]}
    tags = {t["id"] for t in tables["tags"]}
    tasks = {t["id"] for t in tables["tasks"]}
    transfers = {t["id"] for t in tables["transfer_requests"]}
    refs = {(r["asset_id"], r["ref_kind"], r["ref_owner_id"]) for r in tables["asset_refs"]}

    def valid(condition, message):
        require(condition, "INVALID_BACKUP", message, 422)

    batches = {b["id"] for b in tables["note_batches"]}
    for item in tables["note_batch_items"]:
        valid(item["batch_id"] in batches, "Missing note batch")
    for v in versions.values():
        valid(v.get("kind") in ("manual", "protected", "before_restore"), "Invalid version kind")
        valid(
            v["note_id"] in notes and content_hash(v["title"], v["markdown"]) == v["content_hash"],
            "历史版本所属笔记或正文校验不一致",
        )
    for row in tables["note_tags"]:
        valid(row["note_id"] in notes and row["tag_id"] in tags, "笔记标签关联不完整")
    for row in tables["task_note_links"]:
        valid(row["task_id"] in tasks, "待办关联所属事项缺失")
        # Older backups can contain links left behind by a deleted note.
        if row["note_id"] not in notes or notes[row["note_id"]]["state"] != "active":
            row["is_broken"] = True
    for aid, kind, owner in refs:
        a = assets.get(aid)
        valid(a is not None, "资源引用指向不存在的附件")
        if kind in {"current", "explicit", "pending_insert"}:
            valid(owner in notes and owner == a["owner_note_id"], "资源引用所属笔记不一致")
        elif kind == "draft":
            valid(a["owner_note_id"] in notes, "Missing draft owner")
        elif kind == "version":
            valid(
                owner in versions and versions[owner]["note_id"] == a["owner_note_id"],
                "历史资源引用不一致",
            )
        elif kind == "export":
            valid(owner in transfers, "导出资源保护记录不完整")
        else:
            valid(False, "未知资源引用类型")
    for n in notes.values():
        if n["state"] != "active":
            continue
        documents = [("current", n["id"], n["markdown"])] + [
            ("version", v["id"], v["markdown"])
            for v in versions.values()
            if v["note_id"] == n["id"]
        ]
        for kind, owner, body in documents:
            for aid in parse(body)[1]:
                a = assets.get(aid)
                valid(
                    a is not None
                    and a["owner_note_id"] == n["id"]
                    and a["state"] == "ready"
                    and (aid, kind, owner) in refs,
                    "正文或历史所需的附件关联不完整",
                )
