"""以库头锁保护的选择快照限制确认范围。"""

from collections import defaultdict
from datetime import timedelta
from itertools import batched
from types import SimpleNamespace
from typing import Literal

from fastapi import Request
from pydantic import Field, StrictBool
from sqlalchemy import select, update

from app.core.errors import Problem, require
from app.core.types import Command, Counter, Input, uid, now, iso, name_parts
from app.modules.catalog.queries import blocked_descendants, linked_tags, location, require_folder
from app.http import write_command
from app.modules.catalog.schema import folders, note_tags, sections, tags
from . import editing, impact, lifecycle, tag_changes
from .schema import batches, batch_items, notes


class Selection(Input):
    section_id: str | None = None
    folder_id: str | None = None
    tag_id: str | None = None
    favorite: bool = False
    archived: bool = False


class Preview(Command):
    action: Literal["select", "move", "add", "remove", "favorite", "archive", "trash", "export"]
    target: str | None = None
    value: StrictBool | None = None
    selected: dict[str, Counter] | None = None
    selection_id: str | None = None
    matching: Selection | None = None


class Confirm(Command):
    batch_id: str
    note_ids: list[str] = Field(min_length=1)


def batch_parameters(tx, bid, *, selection=False):
    params = tx.conn.scalar(select(batches.c.parameters).where(
        batches.c.id == bid, batches.c.library_id == tx.lid, batches.c.epoch == tx.epoch,
        batches.c.expires_at > now()))
    require(params and (not selection or params["action"] == "select") and
            params["authorization"] == str(tx.head["authorization_version"]),
            "PREVIEW_CHANGED", "请重新选择匹配项" if selection else "Recheck the selection")
    return params


def check_selection(tx, cmd):
    require((cmd.selected is None) != (cmd.matching is None), "INVALID_INPUT", "Choose one scope", 422)
    if not cmd.selection_id:
        return
    fixed = batch_parameters(tx, cmd.selection_id, selection=True)
    selected = cmd.selected or {}
    c = batch_items.c
    original = select(c.note_id, c.revision).where(c.batch_id == cmd.selection_id)
    if len(selected) != fixed.get("total"):
        # IDs are ASCII. Invalid keys must fail the exact comparison, not the SQL conversion.
        original = original.where(c.note_id.in_(filter(str.isascii, selected)))
    require(selected and {nid: str(rev) for nid, rev in tx.conn.execute(original)} == selected,
            "PREVIEW_CHANGED", "选择范围或修订发生变化")


def matching_notes(tx, q, scope):
    q = q.where(notes.c.archived_at.is_not(None) if scope.archived else notes.c.archived_at.is_(None))
    if scope.section_id:
        q = q.where(folders.c.section_id == scope.section_id)
    if scope.folder_id:
        q = q.where(notes.c.folder_id == scope.folder_id)
    if scope.favorite:
        q = q.where(notes.c.is_favorite.is_(True))
    if scope.tag_id:
        require(tx.conn.scalar(select(tags.c.id).where(
            tags.c.id == scope.tag_id, tags.c.library_id == tx.lid)),
            "INVALID_INPUT", "标签已变化", 422)
        q = q.where(notes.c.id.in_(select(note_tags.c.note_id).where(
            note_tags.c.library_id == tx.lid, note_tags.c.tag_id == scope.tag_id)))
    return q


def snapshot(tx, action, selected, *, preview=None):
    """Freeze a filter once, or keep only rows at their requested revisions."""
    if selected == {}:
        return selected, {}
    fields = {
        "favorite": (notes.c.is_favorite, sections.c.code),
        "archive": (notes.c.archived_at, notes.c.folder_id),
        "move": (notes.c.folder_id, notes.c.manual_folder, notes.c.is_favorite),
    }.get(action, ())
    if preview is None or action == "trash":
        fields += (folders.c.library_id.label("folder_owner"),
                   folders.c.id.in_(blocked_descendants()).label("blocked"))
    q = (select(notes.c.id, notes.c.revision, *fields)
         .join(folders, folders.c.id == notes.c.folder_id)
         .where(notes.c.library_id == tx.lid, notes.c.state == "active", folders.c.state == "active"))
    if preview and preview.matching:
        # Freeze all matches, including notes whose section is missing. They count as conflicts.
        q = matching_notes(tx, q, preview.matching).outerjoin(sections, sections.c.id == folders.c.section_id)
        selected, current = {}, {}
        for row in tx.conn.execute(q.add_columns(sections.c.id.label("section"))):
            selected[row.id] = str(row.revision)
            if row.section is not None:
                current[row.id] = row
    else:
        q = q.join(sections, sections.c.id == folders.c.section_id).where(notes.c.id.in_(selected))
        current = {r.id: r for r in tx.conn.execute(q) if str(r.revision) == str(selected.get(r.id))}
    return selected, current


def eligibility(tx, params, selected, current):
    action, target, value = params["action"], params["target"], params["value"]
    missing, tagged, tag, parts = False, set(), None, None
    if action == "move":
        missing = not tx.conn.scalar(select(folders.c.id).where(
            folders.c.id == target, folders.c.library_id == tx.lid, folders.c.state == "active"))
    if action in {"add", "remove"}:
        parts = name_parts(target, 128) if action == "add" else None
        match = tags.c.name_key_hash == parts[2] if parts else tags.c.id == target
        tag = tx.conn.scalar(select(tags.c.id).where(tags.c.library_id == tx.lid, match))
        missing = not tag and action == "remove"
        if tag:
            tagged = set(tx.conn.scalars(select(note_tags.c.note_id).where(
                note_tags.c.tag_id == tag, note_tags.c.note_id.in_(selected))))

    def reason(nid):
        row = current.get(nid)
        if not row:
            return "REVISION_CONFLICT"
        if missing:
            return "MISSING_TARGET"
        if action == "favorite" and value and row.code == "inbox":
            return "INBOX_FAVORITE"
        if (action == "add" and nid in tagged or action == "remove" and nid not in tagged
                or action == "move" and target == row.folder_id
                or action == "archive" and bool(row.archived_at) == value
                or action == "favorite" and bool(row.is_favorite) == value):
            return "NO_CHANGES"

    return {nid: why for nid in selected if (why := reason(nid))}, (tag, parts)


def preview(tx, cmd):
    require(cmd.library_id == tx.lid, "LIBRARY_EPOCH_CHANGED", "Reopen the list")
    if cmd.action in {"move", "add", "remove"}:
        require(cmd.target, "INVALID_INPUT", "Missing target", 422)
    if cmd.action in {"archive", "favorite"}:
        require(cmd.value is not None, "INVALID_INPUT", "Missing target state", 422)
    check_selection(tx, cmd)
    selected, current = snapshot(tx, cmd.action, cmd.selected, preview=cmd)
    require(selected, "INVALID_INPUT", "No selection", 422)
    params = dict(action=cmd.action, target=cmd.target, value=cmd.value,
                  tree_revision=str(tx.head["tree_revision"]), dependencies={},
                  authorization=str(tx.head["authorization_version"]))
    if cmd.action == "select":
        params["total"] = len(selected)
    if cmd.matching:
        params["matching"] = cmd.matching.model_dump()
    bid, expiry = uid(), now() + timedelta(minutes=5)
    reasons, _ = eligibility(tx, params, selected, current)
    groups = {"ready": [], "conflict": [], "skipped": []}
    rows, scopes = [], []
    for nid, rev in selected.items():
        status = ("skipped" if reasons.get(nid) == "NO_CHANGES" else
                  "conflict" if nid in reasons else "ready")
        if status == "ready" and cmd.action == "trash":
            scopes.append(trash_scope(tx, current[nid]))
        rows.append(dict(batch_id=bid, note_id=nid, revision=int(rev), status=status))
        groups[status].append(nid)
    impacts = {}
    for nid, (signature, counts) in impact.evaluate(tx, scopes).items():
        params["dependencies"][nid] = signature
        impacts[nid] = counts
    tx.conn.execute(batches.insert().values(
        id=bid, library_id=tx.lid, epoch=tx.epoch, parameters=params, expires_at=expiry))
    tx.conn.execute(batch_items.insert(), rows)
    return dict(batch_id=bid, total=len(rows), ready=groups["ready"], conflicts=groups["conflict"],
                skipped=groups["skipped"], reasons=reasons, impacts=impacts,
                revisions=selected, expires_at=iso(expiry))


def first_tag(tx, parts, rows, result, batch_id):
    """Create a tag with the first successful link, never retaining a rolled-back ID."""
    for nid in list(rows):
        row = rows.pop(nid)
        try:
            with tx.savepoint():
                tag, = tag_changes.create_missing(tx, [parts]).values()
                editing.amend(tx, row, {}, {tag}, set(), batch_id=batch_id)
            return tag
        except Problem as exc:
            result[nid] = exc.code


def change_fields(tx, params, rows, result, batch_id, target):
    tag, parts = target
    action, value = params["action"], params["value"]
    values, add, remove = {}, set(), set()
    if action == "archive":
        for row in rows.values():
            row["archived_at"] = iso(row["archived_at"])
        return lifecycle.archive_many(tx, rows.values(), value, batch_id=batch_id)
    if action == "favorite":
        values = {"is_favorite": value}
    elif action == "move":
        try:
            editing.check_tree(tx, params["tree_revision"])
            values = editing.move_values(location(tx, params["target"]))
        except Problem as exc:
            result.update(dict.fromkeys(rows, exc.code))
            return
    else:
        for row in rows.values():
            row["tag_ids"] = []
        query = linked_tags(rows, tags.c.id).where(tags.c.library_id == tx.lid).order_by(tags.c.id)
        for nid, tid in tx.conn.execute(query):
            rows[nid]["tag_ids"].append(tid)
        if not tag:
            tag = first_tag(tx, parts, rows, result, batch_id)
            if not rows:
                return
        (add if action == "add" else remove).add(tag)

    for group in batched(rows, 256):
        deltas = {}
        for nid in group:
            row = rows[nid]
            if action == "favorite":
                deltas[nid] = {"is_favorite": value, "previous": row["is_favorite"], "batch_id": batch_id}
            else:
                try:
                    updates = {"tag_ids": editing.updated_tags(row, add, remove)} if tag else values
                    deltas[nid] = editing.metadata_delta(row, updates, batch_id=batch_id)
                except Problem as exc:
                    result[nid] = exc.code
        if not deltas:
            continue
        with tx.batch_log():
            tag_changes.update_links(tx, deltas, add, remove)
            editing.revise_many(tx, deltas, values)
            for nid, delta in deltas.items():
                revision = rows[nid]["revision"]
                tx.change("note", nid, revision + 1)
                tx.event("note", nid, "favorite" if action == "favorite" else "metadata",
                         revision, revision + 1, delta=delta)


def confirm(tx, cmd):
    params = batch_parameters(tx, cmd.batch_id)
    require(params["action"] != "select", "INVALID_INPUT", "请先预览具体操作", 422)
    c = batch_items.c
    result, pending = {}, {}
    for nid, rev, status in tx.conn.execute(select(c.note_id, c.revision, c.status).where(
        c.batch_id == cmd.batch_id, c.note_id.in_(cmd.note_ids)
    )):
        if status == "ready":
            pending[nid] = rev
        elif status not in {"conflict", "skipped"}:
            result[nid] = status
    require(len(result) + len(pending) == len(cmd.note_ids),
            "INVALID_INPUT", "Confirm only available items", 422)
    data = {"items": result, "batch_id": cmd.batch_id}
    if not pending:
        return data
    action = params["action"]
    _, current = snapshot(tx, action, pending)
    reasons, target = eligibility(tx, params, pending, current)
    result.update(reasons)
    ready = (current[nid] for nid in pending if nid not in reasons)
    rows = {}
    if action == "trash":
        trash(tx, params, result, ready)
    else:
        for row in ready:
            nid = row.id
            try:
                require_folder(row.folder_owner == tx.lid, row.blocked)
                rows[nid] = dict(row._mapping)
                result[nid] = "success"
            except Problem as exc:
                result[nid] = exc.code
        if rows and action in {"move", "archive", "favorite", "remove", "add"}:
            change_fields(tx, params, rows, result, cmd.batch_id, target)
    # Publish only newly processed statuses. Earlier confirmations stay immutable.
    statuses = defaultdict(list)
    for nid in pending:
        statuses[result[nid]].append(nid)
    for status, ids in statuses.items():
        tx.conn.execute(update(batch_items).where(
            c.batch_id == cmd.batch_id, c.note_id.in_(ids)).values(status=status))
    if action == "export" and rows:
        from app.modules.transfer.service import create_export
        data.update(create_export(tx, SimpleNamespace(
            kind="note_markdown", target_ids=list(rows), operation_id=tx.operation_id, include_assets=True)))
    return data


def trash_scope(tx, row):
    require_folder(row.folder_owner == tx.lid, row.blocked)
    return impact.Scope.note(row.id, row.revision)


def trash(tx, params, result, items):
    # Verify every dependency before mutating any member. Shared tasks change only once.
    scopes = []
    for row in items:
        try:
            scopes.append(trash_scope(tx, row))
        except Problem as exc:
            result[row.id] = exc.code
    signatures = impact.evaluate(tx, scopes)
    valid = {}
    for scope in scopes:
        if signatures[scope.id][0] != params["dependencies"][scope.id]:
            result[scope.id] = "PREVIEW_CHANGED"
        else:
            valid[scope.id] = scope.revision
    with lifecycle.availability(tx, valid, False):
        lifecycle.trash_members(tx, notes, valid.items())
        tx.head["search_revision"] += len(valid)
        result.update(dict.fromkeys(valid, "success"))


def register(app):

    @app.post("/api/v1/notes/batch-preview")
    def preview_batch(cmd: Preview, request: Request):
        return write_command(request, cmd, lambda tx: preview(tx, cmd))

    @app.post("/api/v1/notes/batch")
    def confirm_batch(cmd: Confirm, request: Request):
        return write_command(request, cmd, lambda tx: confirm(tx, cmd))
