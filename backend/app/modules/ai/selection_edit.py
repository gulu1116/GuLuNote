"""Apply one previewed selection using ordinary saves, history and conditional undo."""

import re
from sqlalchemy import select, update
from app.core.types import uid, now
from app.core.errors import require
from app.infrastructure.schema import jobs
from app.modules.notes import service as notes
from app.modules.notes.routes import Save
from app.modules.notes.schema import versions
from . import actions
from .schema import knowledge_cards as cards
from .knowledge_cards import get


def save_text(tx, n, body, operation):
    vid = uid()
    tx.conn.execute(
        versions.insert().values(
            id=vid,
            note_id=n["id"],
            library_id=tx.lid,
            title=n["title"],
            markdown=n["markdown"],
            content_hash=n["content_hash"],
            operation_id=operation,
            created_at=now(),
        )
    )
    for hook in notes.version_hooks:
        hook(tx, n, vid)
    notes.prune(tx, n["id"], notes.setting(tx.conn, tx.lid, "version_limit", 20))
    return notes.save(
        tx,
        n["id"],
        Save(
            operation_id=operation,
            library_epoch=tx.epoch,
            writer_id=operation,
            client_seq="1",
            base_revision=str(n["revision"]),
            save_kind="auto",
            title=n["title"],
            markdown=body,
        ),
    )


def apply(tx, cmd):
    existing = tx.conn.scalar(
        select(cards.c.id).where(
            cards.c.library_id == tx.lid,
            cards.c.epoch == tx.epoch,
            cards.c.request_id == cmd.request_id,
            cards.c.slot == "rewrite",
        )
    )
    if existing:
        return {"id": existing, "already_applied": True}
    r, evidence = actions.request_sources(tx, cmd.request_id)
    payload = tx.conn.scalar(select(jobs.c.payload_json).where(jobs.c.id == r["job_id"])) or {}
    s = payload.get("selection")
    require(
        payload.get("workflow") == "rewrite" and s, "INVALID_INPUT", "不是可应用的选段建议", 422
    )
    n = notes.get(tx.conn, tx.lid, s["note_id"])
    require(
        str(n["revision"]) == cmd.expected_revision == str(s["source_revision"])
        and n["markdown"][s["start"] : s["end"]] == s["quote"],
        "REVISION_CONFLICT",
        "正文或选区已变化，请重新选择",
    )
    replacement = r["result_json"]["replacement"] if cmd.replacement is None else cmd.replacement
    references = lambda text: sorted(re.findall(r"(?:asset|note):[a-zA-Z0-9-]+", text))
    require(
        references(replacement) == references(s["quote"]),
        "INVALID_INPUT",
        "建议改变了附件或内部引用，请保留原有引用",
        422,
    )
    start = s["start"] if cmd.action == "replace" else s["end"]
    end = s["end"]
    inserted = replacement if cmd.action == "replace" else "\n\n" + replacement
    body = n["markdown"][:start] + inserted + n["markdown"][end:]
    result = save_text(tx, n, body, cmd.operation_id)
    current = notes.get(tx.conn, tx.lid, n["id"])
    id = uid()
    tx.conn.execute(
        cards.insert().values(
            id=id,
            library_id=tx.lid,
            epoch=tx.epoch,
            kind="rewrite",
            title="选段整理记录",
            body="",
            request_id=r["id"],
            slot="rewrite",
            note_id=n["id"],
            sources_json=[],
            scope_json=r["scope_json"],
            payload_json={
                "before": s["quote"] if cmd.action == "replace" else "",
                "start": start,
                "end": start + len(inserted),
                "after_hash": current["content_hash"],
                "after_revision": current["revision"],
                "undone": False,
            },
            revision=1,
            created_at=now(),
            updated_at=now(),
        )
    )
    return {"id": id, "note_id": n["id"], "revision": result["revision"]}


def undo(tx, id, cmd):
    row = get(tx, id)
    p = row["payload_json"]
    require(
        row["kind"] == "rewrite" and row["epoch"] == tx.epoch and not p.get("undone"),
        "INVALID_INPUT",
        "此选段操作不能撤销",
        422,
    )
    n = notes.get(tx.conn, tx.lid, row["note_id"])
    require(
        n["content_hash"] == p.get("after_hash") and n["revision"] == p.get("after_revision"),
        "REVISION_CONFLICT",
        "之后已有其他编辑，请使用版本历史核对，不能直接覆盖",
    )
    result = save_text(
        tx,
        n,
        n["markdown"][: p["start"]] + p["before"] + n["markdown"][p["end"] :],
        cmd.operation_id,
    )
    tx.conn.execute(
        update(cards)
        .where(cards.c.id == id)
        .values(payload_json={**p, "undone": True}, revision=row["revision"] + 1, updated_at=now())
    )
    return result
