"""原读取、属性差量和覆盖前保护。所有写入在库头锁内执行。"""

from sqlalchemy import select, update

from app.platform.files import file_sha256
from app.core.errors import require
from app.core.types import content_hash, digest, iso, now
from app.infrastructure.edit import check
from app.infrastructure.schema import events
from app.modules.assets.schema import assets
from app.modules.assets.references import write_links
from app.modules.catalog.service import location
from app.modules.search.indexing import index
from app.modules.properties import NOTE_FIELDS
from . import service, tag_changes
from .document_parser import linked_assets, parse
from .previews import issue, matches
from .proofs import edit_view, note_signer
from .schema import notes


def describe(tx, note):
    """Reuse this view for a new revision only while its tag links stay unchanged."""
    view = edit_view(tx, note["id"])
    return view(service.public(note)), view


def _with_event(tx, row):
    row["event_id"] = tx.conn.scalar(select(events.c.id).where(
        events.c.library_id == tx.lid, events.c.epoch == tx.epoch,
        events.c.entity_type == "note", events.c.entity_id == row["id"],
        events.c.after_revision == int(row["revision"])))
    return row


def detail(tx, nid):
    row, _ = describe(tx, service.get(tx.conn, tx.lid, nid))
    return _with_event(tx, row)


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


def patch(tx, original, view, cmd, *, undo_of=None, manual=True):
    before = set(original["tag_ids"])
    add, remove = set(cmd.add_tag_ids), set(cmd.remove_tag_ids)
    require(remove <= before and not add & remove, "INVALID_INPUT", "Invalid tag delta", 422)
    add -= before
    tag_changes.validate(tx, add, "Missing tags")
    if cmd.new_tag_names:
        named = set(tag_changes.resolve(tx, cmd.new_tag_names).values())
        require(not named & remove, "INVALID_INPUT", "Overlapping tags", 422)
        add.update(named - before)
    values = {k: getattr(cmd, k) for k in NOTE_FIELDS if k in cmd.model_fields_set}
    if cmd.title is not None:
        values["title"] = cmd.title.strip() or "未命名笔记"
        values["content_hash"] = content_hash(values["title"], original["markdown"])
    if cmd.target_folder_id is not None:
        undo_move = move_values(location(tx, cmd.target_folder_id), manual=manual, undo=original) if undo_of else None
        check_tree(tx, cmd.expected_tree_revision)
        values.update(undo_move or move_values(location(tx, cmd.target_folder_id)))
    changes = amend(tx, original, values, add, remove, undo_of=undo_of)
    if not changes:
        return _with_event(tx, original)
    if "tag_ids" in changes:
        view = edit_view(tx, original["id"])
    return view({**original, **changes}, changes["event_id"])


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
    tag_changes.update_links(tx, [nid], add, remove)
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
    sign = edit_view(tx, nid) if confirm else note_signer(tx, [nid])
    current = sign(service.public(note))
    check(cmd, current, cmd.current_revision)
    version = service.version_rows(tx.conn, tx.lid, nid, cmd.version_id).mappings().first()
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
    return {**result, **sign(row, event_id)}
