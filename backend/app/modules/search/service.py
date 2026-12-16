import unicodedata
import shlex
import re
from sqlalchemy import select, delete, or_, func, case, and_
from app.core.errors import require
from app.modules.notes import service as notes
from app.modules.notes.schema import notes as nt
from app.modules.notes.document_parser import parse
from app.modules.catalog.schema import folders, closure, note_tags, tags, sections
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
    *, after=None, limit=None, title_only=False,
):
    try:
        # Preserve quoted phrases while treating apostrophes inside words
        # and separators in a path as literal text.
        marker = "\uE000"
        while marker in query:
            marker += "\uE001"
        phrase = re.sub(r"(?<=\w)'(?=\w)", marker + "a", query)
        phrase = re.sub(r"""\\(?!["'\s])""", marker + "b", phrase)
        words = [norm(w.replace(marker + "a", "'").replace(marker + "b", "\\"))
                 for w in shlex.split(phrase)]
    except ValueError:
        require(False, "INVALID_INPUT", "搜索引号未闭合", 422)
    q = scope_query(c, lid, scope)
    if updated_since is not None:
        q = q.where(nt.c.updated_at >= updated_since)
    if created_since is not None:
        q = q.where(nt.c.created_at >= created_since)
    if favorite is not None:
        q = q.where(nt.c.is_favorite == favorite)
    if scope.get("kind") == "section":
        require(c.scalar(select(sections.c.id).where(
            sections.c.library_id == lid, sections.c.id == scope["section_id"])),
            "INVALID_INPUT", "所选分区已变化，请重新选择", 422)
    if tag_ids:
        found = set(c.scalars(select(tags.c.id).where(
            tags.c.library_id == lid, tags.c.id.in_(tag_ids))))
        require(found == set(tag_ids), "INVALID_INPUT", "标签已变化，请重新选择", 422)
    for tid in tag_ids or []:
        q = q.where(nt.c.id.in_(select(note_tags.c.note_id).where(note_tags.c.tag_id == tid)))
    blocked = select(closure.c.descendant_id).join(
        folders, closure.c.ancestor_id == folders.c.id
    ).where(closure.c.library_id == lid, folders.c.state != "active")
    q = q.where(nt.c.folder_id.not_in(blocked))
    if not title_only:
        q = q.outerjoin(documents, documents.c.note_id == nt.c.id)
        missing = q.where(or_(documents.c.note_id.is_(None),
                              documents.c.content_hash != nt.c.content_hash))
        require(not c.scalar(missing.with_only_columns(nt.c.id).limit(1)),
                "INDEX_INCOMPLETE", "索引尚未就绪，可选择只查标题", 503)
    title = func.lower(nt.c.title) if title_only else documents.c.title_search
    linked = select(assets.c.owner_note_id, assets.c.id, assets.c.original_name).where(
        assets.c.library_id == lid, assets.c.state == "ready",
        assets.c.id.in_(select(refs.c.asset_id).where(
            refs.c.ref_kind.in_(["current", "explicit", "pending_insert"]))))
    titles, texts, filenames = [], [], []
    for word in words:
        escaped = "%" + word.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        titles.append(title.like(escaped, escape="!"))
        if title_only:
            q = q.where(titles[-1])
            continue
        texts.append(documents.c.body_search.like(escaped, escape="!"))
        filenames.append(func.lower(assets.c.original_name).like(escaped, escape="!"))
        q = q.where(or_(titles[-1], texts[-1], linked.where(
            assets.c.owner_note_id == nt.c.id, filenames[-1]).exists()))
    rank = None
    if words and sort == "relevance":
        rank = case((title == norm(query), 0), (and_(*titles), 1),
                    (and_(*(texts or titles)), 2), else_=3)
        q = q.add_columns(rank.label("rank")).order_by(rank)
    if after:
        previous, stamp, nid = after
        later = or_(nt.c.updated_at < stamp,
                    and_(nt.c.updated_at == stamp, nt.c.id > nid))
        if rank is not None:
            require(previous is not None, "INVALID_CURSOR", "相关度位置无效", 422)
            later = or_(rank > previous, and_(rank == previous, later))
        q = q.where(later)
    q = q.order_by(nt.c.updated_at.desc(), nt.c.id)
    if limit is not None:
        q = q.limit(limit)
    rows = list(c.execute(q).mappings())
    note_ids = [n["id"] for n in rows]
    folder_ids = {n["folder_id"] for n in rows}
    paths = {fid: [] for fid in folder_ids}
    if len(folder_ids) == 1:
        fid = next(iter(folder_ids))
        paths[fid] = [f["name"] for f in path(c, lid, fid)]
    elif paths:
        for fid, name in c.execute(select(closure.c.descendant_id, folders.c.name)
                .join(folders, folders.c.id == closure.c.ancestor_id)
                .where(closure.c.library_id == lid, closure.c.descendant_id.in_(folder_ids))
                .order_by(closure.c.depth.desc())):
            paths[fid].append(name)
    matches = {nid: [] for nid in note_ids}
    labels = {nid: [] for nid in note_ids}
    if filenames and note_ids:
        for nid, aid, name in c.execute(linked.where(
                assets.c.owner_note_id.in_(note_ids), or_(*filenames)).order_by(assets.c.id)):
            matches[nid].append({"asset_id": aid, "name": name})
    if note_ids:
        for nid, name in c.execute(select(note_tags.c.note_id, tags.c.name)
                .join(tags, tags.c.id == note_tags.c.tag_id)
                .where(note_tags.c.note_id.in_(note_ids)).order_by(tags.c.name)):
            labels[nid].append(name)
    out = []
    for n in rows:
        text = n["markdown"]
        title_text, body = norm(n["title"]), norm(text)
        hit = next((w for w in words if w in body), None)
        position = body.index(hit) if hit else 0
        files = matches[n["id"]]
        reason = ("filter" if not words else "title" if all(w in title_text for w in words)
                  else "attachment" if files and not all(w in body for w in words) else "body")
        excerpt = files[0]["name"] if reason == "attachment" else text[max(0, position-60):position+300]
        out.append({
            **notes.public(n, False), "kind": "note", "note_id": n["id"],
            "path": paths[n["folder_id"]], "tags": labels[n["id"]], "reason": reason,
            "position": position if hit else None, "highlight": hit,
            "attachments": files, "snippets": [{"segments": [{"text": excerpt}]}],
        })
    return out
