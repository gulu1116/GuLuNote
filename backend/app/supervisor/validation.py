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
        valid(row["note_id"] in notes or row["is_broken"], "Unmarked missing task link")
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


def validate_tree(tables):
    sections = tables["sections"]
    roots = {s["root_folder_id"]: s["id"] for s in sections}
    require(
        len(roots) == len(sections) == 4
        and {s["code"] for s in sections} == {"work", "study", "life", "inbox"},
        "INVALID_BACKUP",
        "Invalid sections",
        422,
    )
    folders = {f["id"]: f for f in tables["folders"]}
    require(set(roots) <= folders.keys(), "INVALID_BACKUP", "Missing section root", 422)
    expected = set()
    for folder in folders.values():
        node, seen = folder, set()
        while True:
            require(
                node and node["id"] not in seen and node["section_id"] == folder["section_id"],
                "INVALID_BACKUP",
                "Invalid folder hierarchy",
                422,
            )
            expected.add((node["id"], folder["id"], len(seen)))
            seen.add(node["id"])
            if node["id"] in roots:
                require(
                    node["is_root"]
                    and node["parent_id"] is None
                    and node["section_id"] == roots[node["id"]],
                    "INVALID_BACKUP",
                    "Bad root",
                    422,
                )
                break
            require(not node["is_root"], "INVALID_BACKUP", "Invalid nested root", 422)
            node = folders.get(node["parent_id"])
    actual = {(r["ancestor_id"], r["descendant_id"], r["depth"]) for r in tables["folder_closure"]}
    require(actual == expected, "INVALID_BACKUP", "Folder closure mismatch", 422)
    for note in tables["notes"]:
        require(
            note["folder_id"] in folders
            and content_hash(note["title"], note["markdown"]) == note["content_hash"],
            "INVALID_BACKUP",
            "Note location or digest mismatch",
            422,
        )


def validate_history(tables):
    lib = tables["libraries"][0]
    epochs = {e["epoch"] for e in tables.get("library_history_epochs", [])}
    require(lib["epoch"] not in epochs, "INVALID_BACKUP", "Ambiguous history", 422)
    epochs.add(lib["epoch"])
    jobs = {j["id"]: j for j in tables["jobs"]}
    requests = {r["id"]: r for r in tables["ai_requests"]}
    for name in (
        "ai_requests",
        "ai_session_metadata",
        "ai_organization_batches",
        "ai_organization_operations",
        "business_events",
    ):
        require(
            all(r["epoch"] in epochs for r in tables.get(name, [])),
            "INVALID_BACKUP",
            "Unknown history origin",
            422,
        )
    for r in requests.values():
        job = jobs.get(r["job_id"])
        require(job and job["epoch"] == r["epoch"], "INVALID_BACKUP", "Missing workflow", 422)
    for batch in tables["ai_organization_batches"]:
        for item in batch["items_json"]:
            r = requests.get(item["request_id"])
            require(r and r["epoch"] == batch["epoch"], "INVALID_BACKUP", "Missing result", 422)
