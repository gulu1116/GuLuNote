import unicodedata
import shlex
from sqlalchemy import select, delete, or_, func
from app.core.errors import require, Problem
from app.modules.notes import service as notes
from app.modules.notes.schema import notes as nt
from app.modules.notes.document_parser import parse
from app.modules.catalog.schema import folders, closure, note_tags
from app.modules.catalog.service import path, folder
from app.modules.assets.schema import assets, refs
from .schema import documents, blocks


def norm(s):
    return unicodedata.normalize("NFC", s).casefold()


def index(tx, n):
    tx.conn.execute(delete(documents).where(documents.c.note_id == n["id"]))
    tx.conn.execute(
        documents.insert().values(
            note_id=n["id"],
            library_id=tx.lid,
            title_search=norm(n["title"]),
            body_search=norm(n["markdown"]),
            source_revision=n["revision"],
            content_hash=n["content_hash"],
            parser_version="1",
        )
    )
    tx.conn.execute(delete(blocks).where(blocks.c.note_id == n["id"]))
    rows = [dict(note_id=n["id"], block_no=i, **b) for i, b in enumerate(parse(n["markdown"])[2])]
    if rows:
        tx.conn.execute(blocks.insert(), rows)


def remove(tx, id):
    tx.conn.execute(delete(documents).where(documents.c.note_id == id))
    tx.conn.execute(delete(blocks).where(blocks.c.note_id == id))


notes.save_hooks.append(index)
notes.delete_hooks.append(remove)


def scope_query(c, lid, scope):
    require(isinstance(scope, dict), "INVALID_INPUT", "检索范围无效", 422)
    q = select(nt).where(nt.c.library_id == lid, nt.c.state == "active")
    kind = scope.get("kind", "all")
    require(
        isinstance(kind, str) and kind in {"all", "section", "folder", "selected_notes"},
        "INVALID_INPUT",
        "检索范围无效",
        422,
    )
    allowed = {
        "all": {"kind"},
        "section": {"kind", "section_id"},
        "folder": {"kind", "folder_id"},
        "selected_notes": {"kind", "note_ids"},
    }[kind]
    require(
        set(scope) - {"include_archived"} == allowed, "INVALID_INPUT", "检索范围字段不匹配", 422
    )
    require(type(scope.get("include_archived", True)) is bool, "INVALID_INPUT", "归档筛选无效", 422)
    if not scope.get("include_archived", True):
        q = q.where(nt.c.archived_at.is_(None))
    if kind in {"folder", "section"}:
        require(isinstance(scope.get(kind + "_id"), str), "INVALID_INPUT", "范围身份无效", 422)
    if kind == "folder":
        fid = scope.get("folder_id")
        folder(c, lid, fid)
        q = q.where(
            nt.c.folder_id.in_(
                select(closure.c.descendant_id).where(
                    closure.c.library_id == lid, closure.c.ancestor_id == fid
                )
            )
        )
    if kind == "section":
        q = q.where(
            nt.c.folder_id.in_(
                select(folders.c.id).where(
                    folders.c.library_id == lid, folders.c.section_id == scope.get("section_id")
                )
            )
        )
    if kind == "selected_notes":
        ids = scope.get("note_ids", [])
        require(
            isinstance(ids, list) and ids and all(isinstance(id, str) for id in ids),
            "INVALID_INPUT",
            "请选择有效笔记",
            422,
        )
        for id in ids:
            notes.get(c, lid, id)
        q = q.where(nt.c.id.in_(ids))
    return q


def search(
    c,
    lid,
    query,
    scope,
    tag_ids=None,
    favorite=None,
    sort="relevance",
    updated_since=None,
    created_since=None,
):
    try:
        words = [norm(w) for w in shlex.split(query)]
    except ValueError:
        require(False, "INVALID_INPUT", "搜索引号未闭合", 422)
    q = scope_query(c, lid, scope)
    if updated_since is not None:
        q = q.where(nt.c.updated_at >= updated_since)
    if created_since is not None:
        q = q.where(nt.c.created_at >= created_since)
    if favorite is not None:
        q = q.where(nt.c.is_favorite == favorite)
    for tid in tag_ids or []:
        q = q.where(nt.c.id.in_(select(note_tags.c.note_id).where(note_tags.c.tag_id == tid)))
    # Exact scope-wide branch protects punctuation, one-character and old documents.
    q = q.join(documents, documents.c.note_id == nt.c.id)
    for word in words:
        escaped = "%" + word.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        q = q.where(
            or_(
                documents.c.title_search.like(escaped, escape="!"),
                documents.c.body_search.like(escaped, escape="!"),
                select(assets.c.id)
                .where(
                    assets.c.owner_note_id == nt.c.id,
                    assets.c.library_id == lid,
                    assets.c.state == "ready",
                    func.lower(assets.c.original_name).like(escaped, escape="!"),
                    assets.c.id.in_(
                        select(refs.c.asset_id).where(
                            refs.c.ref_kind.in_(["current", "explicit", "pending_insert"])
                        )
                    ),
                )
                .exists(),
            )
        )
    rows = list(c.execute(q.order_by(nt.c.updated_at.desc(), nt.c.id)).mappings())
    if sort == "relevance":
        rows.sort(
            key=lambda n: 0
            if norm(n["title"]) == norm(query)
            else 1
            if all(w in norm(n["title"]) for w in words)
            else 2
        )
    out = []
    paths = {}
    for n in rows:
        try:
            fid = n["folder_id"]
            if fid not in paths:
                paths[fid] = path(c, lid, fid)
            p = paths[fid]
        except Problem as exc:
            if exc.status in {404, 410}:
                continue
            raise
        text = n["markdown"]
        position = next((norm(text).find(w) for w in words if w in norm(text)), 0)
        excerpt = text[max(0, position - 60) : position + 300]
        out.append(
            {
                **notes.public(n, False),
                "kind": "note",
                "note_id": n["id"],
                "path": [f["name"] for f in p],
                "snippets": [{"segments": [{"text": excerpt}]}],
            }
        )
    return out
