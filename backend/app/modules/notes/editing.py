"""原读取、属性差量和覆盖前保护。所有写入在库头锁内执行。"""

from sqlalchemy import delete, select, update

from app.platform.files import file_sha256
from app.core.errors import require
from app.core.types import content_hash, digest, iso, name_parts, now, uid
from app.infrastructure.edit import check
from app.infrastructure.schema import events, heads
from app.modules.assets.schema import assets
from app.modules.assets.references import write_links
from app.modules.catalog.schema import note_tags, tags
from app.modules.catalog.service import location
from app.modules.search.indexing import index
from app.modules.properties import NOTE_FIELDS
from . import service
from .document_parser import linked_assets, parse
from .previews import issue, matches
from .proofs import note_proof, note_signer
from .schema import notes, versions


def detail(db, conn, library, nid):
    return describe(db, conn, library, service.get(conn, library["id"], nid))


def describe(db, conn, library, note):
    nid, row = note["id"], service.public(note)
    proof = note_proof(db, conn, library, row)
    event_id = conn.scalar(select(events.c.id).where(
        events.c.library_id == library["id"], events.c.epoch == library["epoch"],
        events.c.entity_type == "note", events.c.entity_id == nid,
        events.c.after_revision == int(row["revision"])))
    tree = conn.scalar(select(heads.c.tree_revision).where(heads.c.library_id == library["id"]))
    return with_details(conn, row, proof, event_id, tree)


def with_details(conn, row, proof, event_id, tree_revision):
    nid = row["id"]
    return {
        **row, **proof, "event_id": event_id, **labels(conn, row["library_id"], [nid])[nid],
        "tree_revision": str(tree_revision),
    }


def labels(conn, lid, ids):
    """Return visible tags, independently of the raw links covered by the edit proof."""
    result = {nid: {"tags": [], "tag_ids": []} for nid in ids}
    if result:
        for nid, tid, name in conn.execute(
            select(note_tags.c.note_id, tags.c.id, tags.c.name).join(tags, note_tags.c.tag_id == tags.c.id)
            .where(note_tags.c.note_id.in_(result), tags.c.library_id == lid)
            .order_by(tags.c.id)
        ):
            result[nid]["tags"].append(name)
            result[nid]["tag_ids"].append(tid)
    return result


def tag_id(tx, name, *, create_only=False):
    name, key, hashed = name_parts(name, 128)
    existing = tx.conn.scalar(select(tags.c.id).where(
        tags.c.library_id == tx.lid, tags.c.name_key_hash == hashed))
    if existing:
        require(not create_only, "NAME_CONFLICT", "标签已存在")
        return existing
    tid = uid()
    tx.conn.execute(tags.insert().values(
        id=tid, library_id=tx.lid, name=name, name_key=key, name_key_hash=hashed, revision=1))
    tx.change("tag", tid, 1)
    return tid


def check_tree(tx, revision):
    require(revision == str(tx.head["tree_revision"]), "TREE_CHANGED", "Recheck the destination")


def move_values(target, *, manual=True, undo=None, conflict="FIELD_CHANGED"):
    values = {"folder_id": target.id, "manual_folder": manual}
    if target.code == "inbox":
        if undo is not None:
            require(not undo["is_favorite"], conflict, "移动会清除收藏，请先处理收藏")
        values["is_favorite"] = False
    return values


def revise_many(tx, ids, values):
    tx.conn.execute(update(notes).where(notes.c.id.in_(ids)).values(**values, revision=notes.c.revision + 1))
    tx.head["search_revision"] += len(ids)


def revise(tx, note, values):
    nid, revision = note["id"], int(note["revision"]) + 1
    revise_many(tx, [nid], values)
    tx.change("note", nid, revision)
    return {**note, **values, "revision": revision}


def flag(tx, note, field, value):
    if field == "is_favorite" and value:
        require(location(tx, note["folder_id"]).code != "inbox",
                "INVALID_INPUT", "待整理区不支持收藏", 422)
    return revise(tx, note, {field: value})


def validate_tags(tx, ids, message):
    if ids:
        found = tx.conn.scalars(select(tags.c.id).where(tags.c.library_id == tx.lid, tags.c.id.in_(ids)))
        require(set(found) == ids, "INVALID_INPUT", message, 422)


def apply_tags(tx, ids, add, remove):
    if remove:
        tx.conn.execute(delete(note_tags).where(
            note_tags.c.note_id.in_(ids), note_tags.c.tag_id.in_(remove)))
    if add:
        ordered = sorted(add)
        tx.conn.execute(note_tags.insert(), [
            dict(note_id=nid, tag_id=tid, library_id=tx.lid) for nid in ids for tid in ordered])


def patch(db, tx, original, cmd, *, undo_of=None, manual=True):
    before = set(original["tag_ids"])
    add, remove = set(cmd.add_tag_ids), set(cmd.remove_tag_ids)
    require(remove <= before and not add & remove, "INVALID_INPUT", "Invalid tag delta", 422)
    validate_tags(tx, add, "Missing tags")
    add.update(tag_id(tx, name) for name in cmd.new_tag_names)
    require(not add & remove, "INVALID_INPUT", "Overlapping tags", 422)
    values = {k: getattr(cmd, k) for k in NOTE_FIELDS if k in cmd.model_fields_set}
    if cmd.title is not None:
        values["title"] = cmd.title.strip() or "未命名笔记"
        values["content_hash"] = content_hash(values["title"], original["markdown"])
    if cmd.target_folder_id is not None:
        undo_move = move_values(location(tx, cmd.target_folder_id), manual=manual, undo=original) if undo_of else None
        check_tree(tx, cmd.expected_tree_revision)
        values.update(undo_move or move_values(location(tx, cmd.target_folder_id)))
    changes = amend(tx, original, values, add - before, remove, undo_of=undo_of)
    if not changes:
        return original
    result = {**original, **changes}
    if "tag_ids" in changes:
        result.update(labels(tx.conn, tx.lid, [original["id"]])[original["id"]])
    result.update(note_proof(db, tx.conn, tx.library, result))
    return result


def updated_tags(original, add, remove):
    return sorted((set(original["tag_ids"]) | add) - remove)


def metadata_delta(original, values, *, batch_id=None, undo_of=None):
    fields = [*NOTE_FIELDS, "title", "folder_id", "tag_ids", "is_favorite", "manual_folder"]
    delta = {k: [original[k], values[k]] for k in fields if k in values and original[k] != values[k]}
    require(delta, "NO_CHANGES", "No metadata changed", 422)
    if undo_of:
        delta["undo_of"] = undo_of
    if batch_id:
        delta["batch_id"] = batch_id
    return delta


def amend(tx, original, values, add, remove, *, batch_id=None, undo_of=None):
    """Write a checked delta, preserving event order and binary tag ID ordering."""
    nid = original["id"]
    if not (add or remove or any(original[k] != v for k, v in values.items())):
        return {}
    apply_tags(tx, [nid], add, remove)
    updated = revise(tx, original, values)
    revision = updated["revision"]
    if "title" in values:
        index(tx, updated)
    if add or remove:
        values["tag_ids"] = updated_tags(original, add, remove)
    delta = metadata_delta(original, values, batch_id=batch_id, undo_of=undo_of)
    values["revision"] = str(revision)
    values["event_id"] = tx.event("note", nid, "metadata", revision - 1, revision, delta=delta)
    return values


def recovery(db, tx, note, cmd, confirm=False):
    nid = note["id"]
    sign = note_signer(db, tx.conn, tx.library, [nid])
    current = sign(service.public(note))
    check(cmd, current, cmd.current_revision)
    version = tx.conn.execute(select(versions).where(
        versions.c.note_id == nid, versions.c.id == cmd.version_id,
        versions.c.library_id == tx.lid)).mappings().first()
    require(version and content_hash(version["title"], version["markdown"]) == version["content_hash"],
            "NOT_FOUND", "Invalid history version", 404)
    previous_ids = linked_assets(note["markdown"])
    document = parse(version["markdown"])
    ids = previous_ids | document.asset_ids

    originals = {}
    if ids:
        for aid, key, expected in tx.conn.execute(select(
            assets.c.id, assets.c.storage_key, assets.c.sha256
        ).where(assets.c.owner_note_id == nid, assets.c.library_id == tx.lid,
                assets.c.id.in_(ids), assets.c.state == "ready")):
            try:
                if file_sha256(db.asset_root / key) == expected:
                    originals[aid] = expected
            except OSError:
                continue
    missing = sorted(ids - originals.keys())
    signature = digest([current["edit_token"], version["id"], version["content_hash"], originals])
    if not confirm:
        token, expires = issue(tx, "restore", nid, signature)
        return dict(preview_token=token, expires_at=iso(expires), missing=missing,
                    current_revision=current["revision"], version_id=version["id"],
                    title=version["title"], content_hash=version["content_hash"])
    require(matches(tx, cmd.preview_token, "restore", nid, signature) and not missing,
            "PREVIEW_CHANGED", "Recheck the version and attachments")

    snapshot = service.snapshot_version(tx, note, cmd.operation_id, "before_restore", previous_ids)
    stamp = now()
    values = dict(
        title=version["title"], markdown=version["markdown"], content_hash=version["content_hash"],
        updated_at=stamp, content_updated_at=stamp, content_inferred=False,
    )
    write_links(tx, nid, document)
    restored = revise(tx, note, values)
    index(tx, restored)
    event_id = tx.event("note", nid, "restore", note["revision"], restored["revision"],
                        delta={"version_id": version["id"], "snapshot_id": snapshot})
    row = service.public(restored)
    result = dict(id=nid, revision=row["revision"], snapshot_id=snapshot, event_id=event_id)
    return {**result, **with_details(tx.conn, row, sign(row), event_id, tx.head["tree_revision"])}
