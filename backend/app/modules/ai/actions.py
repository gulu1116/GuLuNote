"""Create user-confirmed outputs once, keeping source links and normal write checks."""

import re
from datetime import date
from sqlalchemy import select
from app.core.types import uid, now, digest, iso
from app.core.errors import require
from app.modules.notes import service as notes
from app.modules.notes.commands import NoteDraft
from app.modules.tasks.commands import TaskDraft
from app.modules.tasks import service as tasks
from .sources import confirmed
from .history import readable
from .knowledge_cards import watch_summary
from .schema import requests, citations, artifacts


def validate_items(result, evidence):
    items = result.get("action_items", [])
    require(isinstance(items, list) and len(items) <= 20, "PROVIDER_FORMAT", "行动项格式无效", 422)
    text = "\n".join(e["excerpt"] for e in evidence)
    cleaned = []
    for item in items:
        require(
            isinstance(item, dict)
            and isinstance(item.get("title"), str)
            and 0 < len(item["title"].strip()) <= 512
            and isinstance(item.get("quote"), str)
            and 0 < len(item["quote"]) <= 2000
            and item["quote"] in text,
            "PROVIDER_FORMAT",
            "行动项必须提供真实原文依据",
            422,
        )
        due = item.get("due_date")
        if due:
            try:
                due = date.fromisoformat(due).isoformat()
            except (ValueError, TypeError):
                due = None
            if due and (
                due not in item["quote"]
                or not any(
                    w in item["quote"].casefold()
                    for w in ["截止", "最晚", "到期", "deadline", "due"]
                )
            ):
                due = None
        cleaned.append({"title": item["title"].strip(), "quote": item["quote"], "due_date": due})
    result["action_items"] = cleaned


def fingerprints(evidence):
    return sorted((e.get("source_kind", "note"), e.get("source_id") or e["note_id"] or "", e["content_hash"])
                  for e in evidence)


def task_key(item, refs):
    return digest(["task", refs, item["quote"].strip(), "".join(item["title"].casefold().split())])


def listing(conn, library, id):
    row = conn.execute(select(requests.c.result_json).where(
        requests.c.id == id, readable(requests, library))).first()
    require(row, "NOT_FOUND", "结果不存在", 404)
    items = (row.result_json or {}).get("action_items", [])
    task_keys = {}
    if items:
        refs = fingerprints(conn.execute(select(
            citations.c.source_kind, citations.c.source_id, citations.c.note_id, citations.c.content_hash
        ).where(citations.c.request_id == id)).mappings())
        task_keys = {task_key(item, refs): i for i, item in enumerate(items)}
    rows = conn.execute(select(artifacts).where(
        (artifacts.c.request_id == id) | artifacts.c.action_key.in_(task_keys),
        readable(artifacts, library))).mappings()
    return [dict(r, created_at=iso(r["created_at"]), item_index=task_keys.get(r["action_key"], 0)) for r in rows]


def create(tx, id, cmd):
    r, evidence = confirmed(tx, id)
    if cmd.kind == "task":
        items = r["result_json"].get("action_items", [])
        require(0 <= cmd.item_index < len(items), "INVALID_INPUT", "请选择有效的行动项", 422)
        item = items[cmd.item_index]
        key = task_key(item, fingerprints(evidence))
    else:
        key = digest([cmd.kind, cmd.item_index])
    existing = (
        tx.conn.execute(
            select(artifacts.c.entity_id, artifacts.c.entity_kind).where(
                artifacts.c.library_id == tx.lid,
                artifacts.c.epoch == tx.epoch,
                *([] if cmd.kind == "task" else [artifacts.c.request_id == id]),
                artifacts.c.action_key == key,
            )
        )
        .mappings()
        .first()
    )
    if existing:
        return {
            "id": existing["entity_id"],
            "kind": existing["entity_kind"],
            "already_created": True,
            "item_index": cmd.item_index,
        }
    source_ids = sorted({e["note_id"] for e in evidence if e["note_id"]})
    if cmd.kind == "task":
        created = tasks.save(
            tx,
            TaskDraft(
                title=cmd.title or item["title"],
                description="来自笔记分析\n原文：" + item["quote"],
                plan_kind="day" if cmd.plan_date else "none",
                plan_start=cmd.plan_date,
                due_date=cmd.due_date,
                note_ids=source_ids,
            ),
        )
    else:
        require(cmd.item_index == 0, "INVALID_INPUT", "保存笔记的序号无效", 422)
        text = (
            cmd.body
            if cmd.body is not None
            else r["result_json"].get("answer", r["result_json"].get("summary", ""))
        )
        references = {}
        for e in evidence:
            label = re.sub(r"[\[\]\\\n\r]", " ", e["title"])
            kind = e.get("source_kind", "note")
            target = (
                f"/planner?task={e['source_id']}"
                if kind == "task"
                else f"/projects/{e['source_id']}"
                if kind == "project"
                else f"/api/v1/assets/{e['source_id']}/pdf#page={e['anchor']}"
                if kind == "pdf"
                else f"note:{e['note_id']}"
            )
            reference = f"[{label}]({target})" if e["note_id"] or kind in {"task", "project"} else label
            references[f"- {reference}（来源版本 {e['source_revision']}）"] = None
        body = (
            "> AI 整理内容，请结合原始资料核对。\n\n"
            + text
            + "\n\n## 原始资料\n\n"
            + "\n".join(references)
        )
        created = notes.create(
            tx,
            NoteDraft(
                folder_id=cmd.folder_id,
                title=cmd.title or "资料总结",
                markdown=body,
            ),
        )
        watch_summary(tx, r, evidence, created["id"], cmd.title or "资料总结")
    tx.conn.execute(
        artifacts.insert().values(
            id=uid(),
            library_id=tx.lid,
            epoch=tx.epoch,
            request_id=id,
            action_key=key,
            entity_kind=cmd.kind,
            entity_id=created["id"],
            source_note_ids=source_ids,
            created_at=now(),
        )
    )
    return {
        "id": created["id"],
        "kind": cmd.kind,
        "item_index": cmd.item_index,
        "already_created": False,
    }
