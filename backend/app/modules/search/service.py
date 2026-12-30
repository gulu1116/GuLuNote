import shlex
import re
from sqlalchemy import select, or_, func, case, and_
from app.core.errors import require
from app.modules.notes import service as notes
from app.modules.notes.schema import notes as nt
from app.modules.notes.scope import scope_query
from app.modules.catalog.queries import tag_names
from app.modules.catalog.schema import note_tags, tags, sections
from app.modules.catalog.service import paths_for, folder
from app.modules.assets.queries import linked_note_asset
from app.modules.assets.schema import assets
from .indexing import norm
from .schema import documents


def search(
    c, lid, query, scope, tag_ids, favorite, sort, updated_since, created_since,
    *, after, limit, title_only,
):
    try:
        # Preserve quoted phrases while treating apostrophes inside words
        # and separators in a path as literal text.
        marker = "\uE000"
        while marker in query:
            marker += "\uE001"
        phrase = re.sub(r"(?<=\w)'(?=\w)", marker + "a", query)
        phrase = re.sub(r"""\\(?!["'\s])""", marker + "b", phrase)
        words = dict.fromkeys(norm(w.replace(marker + "a", "'").replace(marker + "b", "\\"))
                              for w in shlex.split(phrase))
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
    for tid in tag_ids:
        q = q.where(nt.c.id.in_(select(note_tags.c.note_id).where(note_tags.c.tag_id == tid)))
    if not title_only:
        indexed = q.outerjoin(documents, documents.c.note_id == nt.c.id)
        missing = indexed.where(or_(documents.c.note_id.is_(None),
                                    documents.c.content_hash != nt.c.content_hash))
        require(not c.scalar(missing.with_only_columns(nt.c.id).limit(1)),
                "INDEX_INCOMPLETE", "索引尚未就绪，可选择只查标题", 503)
        if words:
            q = indexed
    if not words:
        # A filter-only page needs the first 300 characters, never the whole document.
        q = q.with_only_columns(*notes.HEADER_COLUMNS, func.left(nt.c.markdown, 300).label("markdown"))
    title = func.lower(nt.c.title) if title_only else documents.c.title_search
    if words and not title_only:
        linked = select(assets.c.owner_note_id, assets.c.id, assets.c.original_name).where(
            assets.c.library_id == lid, linked_note_asset()
        )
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
    q = q.order_by(nt.c.updated_at.desc(), nt.c.id).limit(limit + 1)
    rows = list(c.execute(q).mappings())
    folder_ids = {n["folder_id"] for n in rows}
    if len(folder_ids) == 1 and scope["kind"] != "selected_notes":
        fid = next(iter(folder_ids))
        if fid != scope.get("folder_id"):
            folder(c, lid, fid)
    more = len(rows) > limit
    if more:
        rows.pop()
    note_ids = [n["id"] for n in rows]
    paths = {fid: [f["name"] for f in parts] for fid, parts in paths_for(c, lid, folder_ids).items()}
    matches = {nid: [] for nid in note_ids}
    if filenames and note_ids:
        for nid, aid, name in c.execute(linked.where(
                assets.c.owner_note_id.in_(note_ids), or_(*filenames)).order_by(assets.c.id)):
            matches[nid].append({"asset_id": aid, "name": name})
    labels = tag_names(c, note_ids, link_library=None)
    out = []
    for n in rows:
        text = n["markdown"]
        title_text, body = (norm(n["title"]), norm(text)) if words else ("", "")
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
    return out, more
