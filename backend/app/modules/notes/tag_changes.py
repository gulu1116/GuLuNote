"""标签变更固定全库影响范围，不改写笔记正文。"""
from itertools import batched
from typing import Literal

from sqlalchemy import delete, literal, select, update

from app.core.errors import Problem, require
from app.core.types import Expected, digest, name_parts, uid
from app.modules.catalog.queries import tagged_notes
from app.modules.catalog.schema import tags, note_tags
from .schema import notes


class TagChange(Expected):
    action: Literal["merge", "rename", "delete"]
    target: str = ""
    confirmation: str | None = None


def create_missing(tx, parts):
    """Insert normalized names in first-use order after checking absence under the head lock."""
    rows = [dict(id=uid(), library_id=tx.lid, name=name, name_key=key, name_key_hash=hashed, revision=1)
            for name, key, hashed in parts]
    tx.conn.execute(tags.insert(), rows)
    with tx.batch_log():
        for row in rows:
            tx.change("tag", row["id"], 1)
    return {row["name_key_hash"]: row["id"] for row in rows}


class TagNames:
    """Name lookups under a library head lock. Publish new IDs only after the item succeeds."""

    def __init__(self, tx):
        self.tx = tx
        self.parts = {}
        self.ids = {}

    def _read(self, hashes):
        c = tags.c
        for group in batched(hashes, 256):
            match = c.name_key_hash == group[0] if len(group) == 1 else c.name_key_hash.in_(group)
            query = select(c.name_key_hash, c.id).where(c.library_id == self.tx.lid, match)
            self.ids.update(dict.fromkeys(group))
            self.ids.update(self.tx.conn.execute(query).all())

    def prepare(self, names):
        hashes = set()
        for raw in names:
            if raw not in self.parts:
                try:
                    self.parts[raw] = name_parts(raw, 128)
                except Problem:
                    continue  # Report invalid names in their original savepoint.
            hashes.add(self.parts[raw][2])
        self._read(hashes - self.ids.keys())

    def resolve(self, names, *, create_only=False):
        result = {}
        for group in batched(dict.fromkeys(names), 256):
            parts = {}
            for raw in group:
                part = self.parts.get(raw) or name_parts(raw, 128)
                if part[2] not in result:
                    parts.setdefault(part[2], part)
            self._read(parts.keys() - self.ids.keys())
            result.update((k, self.ids[k]) for k in parts if self.ids[k] is not None)
            require(not create_only or not result, "NAME_CONFLICT", "标签已存在")
            missing = [part for k, part in parts.items() if k not in result]
            # Consume the absence check. After rollback, look up these names afresh.
            for _, _, key in missing:
                del self.ids[key]
            if missing:
                result.update(create_missing(self.tx, missing))
        return result


def validate(tx, ids, message):
    if ids:
        found = tx.conn.scalars(select(tags.c.id).where(tags.c.library_id == tx.lid, tags.c.id.in_(ids)))
        require(set(found) == ids, "INVALID_INPUT", message, 422)


def update_links(tx, ids, add, remove):
    if remove:
        tx.conn.execute(delete(note_tags).where(
            note_tags.c.note_id.in_(ids), note_tags.c.tag_id.in_(remove)))
    if add:
        ordered = sorted(add)
        tx.conn.execute(note_tags.insert(), [
            dict(note_id=nid, tag_id=tid, library_id=tx.lid) for nid in ids for tid in ordered])


def _tag(tx, tid):
    return tx.conn.execute(select(tags.c.id, tags.c.name, tags.c.revision).where(
        tags.c.library_id == tx.lid, tags.c.id == tid)).first()


def _remove(tx, tid):
    tx.conn.execute(delete(note_tags).where(note_tags.c.library_id == tx.lid, note_tags.c.tag_id == tid))
    tx.conn.execute(delete(tags).where(tags.c.id == tid))
    tx.change("tag", tid, 0, "delete")


def delete_tag(tx, tid, cmd):
    """The legacy endpoint publishes only the tag deletion."""
    tag = _tag(tx, tid)
    require(tag, "NOT_FOUND", "标签不存在", 404)
    require(tag.revision == int(cmd.expected_revision), "REVISION_CONFLICT", "标签已变化")
    tx.conn.execute(update(notes).where(
        notes.c.library_id == tx.lid, notes.c.id.in_(tagged_notes(tid))
    ).values(revision=notes.c.revision + 1))
    _remove(tx, tid)
    tx.head["search_revision"] += 1
    return {"id": tid}


def apply(tx, tid, cmd):
    tag = _tag(tx, tid)
    require(tag and str(tag.revision) == cmd.expected_revision, "REVISION_CONFLICT", "Refresh the tag list")
    target = None
    if cmd.action != "delete":
        name, key, hashed = name_parts(cmd.target, 128)
        target = tx.conn.execute(select(tags.c.id, tags.c.revision).where(
            tags.c.library_id == tx.lid, tags.c.name_key_hash == hashed)).first()
        same = target and target.id == tag.id
        if cmd.action == "merge":
            require(target and not same, "INVALID_INPUT", "Choose another existing tag", 422)
        else:
            require(not target or same, "NAME_CONFLICT", "Choose merge to combine tags")
    linked = select(notes.c.id, notes.c.revision).join(
        note_tags, note_tags.c.note_id == notes.c.id).where(
        note_tags.c.tag_id == tid, notes.c.library_id == tx.lid).order_by(notes.c.id)
    rows = [tuple(r) for r in tx.conn.execute(linked)]
    token = digest([tx.lid, tx.epoch, tid, cmd.action, cmd.target, cmd.expected_revision,
                    tuple(target) if target else None, rows])
    if not cmd.confirmation:
        return {"confirmation": token, "notes": len(rows), "name": tag.name}
    require(token == cmd.confirmation, "PREVIEW_CHANGED", "Recheck affected notes")
    if cmd.action == "rename":
        tx.conn.execute(update(tags).where(tags.c.id == tid).values(
            name=name, name_key=key, name_key_hash=hashed, revision=tag.revision + 1))
        tx.change("tag", tid, tag.revision + 1)
    else:
        if cmd.action == "merge" and rows:
            existing = note_tags.alias()
            additions = linked.outerjoin(existing, (existing.c.note_id == notes.c.id) &
                                         (existing.c.tag_id == target.id)).where(existing.c.note_id.is_(None))
            tx.conn.execute(note_tags.insert().from_select(
                ["library_id", "note_id", "tag_id"],
                additions.with_only_columns(notes.c.library_id, notes.c.id, literal(target.id))))
        _remove(tx, tid)
    for batch in batched(rows, 256):
        ids = [nid for nid, _ in batch]
        tx.conn.execute(update(notes).where(notes.c.id.in_(ids)).values(revision=notes.c.revision + 1))
    # Buffer fewer events than IDs. Each event carries its timestamps and revision pair.
    delta = {"action": cmd.action, "previous": tag.name, "target": cmd.target}
    for batch in batched(rows, 32):
        with tx.batch_log():
            for nid, revision in batch:
                tx.change("note", nid, revision + 1)
                tx.event("note", nid, "tags", revision, revision + 1, delta=delta)
    tx.head["search_revision"] += 1
    return {"notes": len(rows)}
