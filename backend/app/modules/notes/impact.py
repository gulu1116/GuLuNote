"""Deletion and recycling use the same locked membership and dependency signature."""

from dataclasses import dataclass, field

from sqlalchemy import select

from app.core.errors import require
from app.core.types import digest
from app.modules.ai.schema import rules
from app.modules.assets.schema import assets, links, refs, uploads
from app.modules.captures.schema import capture_entries, period_bindings
from app.modules.catalog import service as catalog
from app.modules.catalog.schema import closure, folders
from app.modules.tasks.schema import task_links, tasks
from . import service
from .schema import notes, versions


@dataclass
class Scope:
    kind: str
    id: str
    revision: int
    notes: dict[str, int]
    folders: dict[str, int] = field(default_factory=dict)
    previous: dict[str, int] = field(default_factory=dict)

    @classmethod
    def note(cls, nid, revision, kind="note"):
        return cls(kind, nid, revision, {nid: revision})


def load(tx, kind, target, *, recycling=False):
    directory = kind.removeprefix("trash_") == "folder"
    if kind.startswith("trash_"):
        table = folders if directory else notes
        fields = (folders.c.id, folders.c.revision, folders.c.is_root) if directory else (notes.c.id, notes.c.revision)
        root = tx.conn.execute(select(*fields).where(
            table.c.library_id == tx.lid, table.c.id == target, table.c.state == "trashed"
        )).mappings().first()
        require(root, "NOT_FOUND", "回收站对象不存在", 404)
    elif directory:
        root = catalog.folder(tx.conn, tx.lid, target, folders.c.id, folders.c.revision, folders.c.is_root)
    else:
        root = service.get(tx.conn, tx.lid, target, body=False)
    if not directory:
        return Scope.note(target, root["revision"], kind)

    descendants = subtrees(tx, {root["id"]: root})[root["id"]]
    return folder_scope(tx, kind, target, root, descendants, recycling=recycling)


def subtrees(tx, roots):
    result = {id: [] for id in roots}
    # Never expand a system root. Report the error only when that item is selected.
    if ids := [id for id, root in roots.items() if not root["is_root"]]:
        c, f = closure.c, folders.c
        rows = select(c.ancestor_id, f.id, f.revision, f.state).join_from(
            folders, closure, c.descendant_id == f.id
        ).where(c.ancestor_id.in_(ids), c.library_id == tx.lid, f.library_id == tx.lid)
        for row in tx.conn.execute(rows):
            result[row.ancestor_id].append(row)
    return result


def folder_scope(tx, kind, target, root, descendants, *, recycling=False):
    require(not root["is_root"], "ROOT_PROTECTED", "系统根不可删除")
    members = tx.conn.execute(
        select(notes.c.id, notes.c.revision, notes.c.state).where(
            notes.c.library_id == tx.lid, notes.c.folder_id.in_([r.id for r in descendants]))
    ).all()

    def selected(rows):
        require(all(r.state != "deleting" for r in rows),
                "DELETE_IN_PROGRESS", "子项正在清理，请完成后重新预览")
        return {r.id: r.revision for r in rows if not recycling or r.state == "active"}

    scope = Scope(kind, target, root["revision"], selected(members), selected(descendants))
    if recycling:
        scope.previous = dict(previously_trashed=len(members) - len(scope.notes),
                              previously_trashed_folders=len(descendants) - len(scope.folders))
    return scope


def evaluate(tx, scopes):
    """Read dependencies once for one subtree or a batch of disjoint notes."""
    if not scopes:
        return {}
    owners = {nid: s.id for s in scopes for nid in s.notes}
    deps = {s.id: {} for s in scopes}

    def collect(key, query, *, ordered=False):
        for dep in deps.values():
            dep[key] = []
        if owners:
            for nid, *values in tx.conn.execute(query):
                deps[owners[nid]][key].append(tuple(values))
        if not ordered:
            for dep in deps.values():
                dep[key].sort()

    p, e = period_bindings.c, capture_entries.c
    collect("versions", select(versions.c.note_id, versions.c.id).where(versions.c.note_id.in_(owners)))
    collect("day_records", select(p.note_id, p.note_id, p.block_id, p.revision)
            .where(p.library_id == tx.lid, p.note_id.in_(owners)))
    collect("capture_entries", select(e.note_id, e.note_id, e.capture_id, e.block_id, e.revision)
            .where(e.library_id == tx.lid, e.note_id.in_(owners)))
    for s in scopes:
        deps[s.id]["folders"] = sorted(s.folders.items())
    collect("backlinks", select(links.c.target_id, links.c.source_id, links.c.target_id, notes.c.revision)
            .join(notes, links.c.source_id == notes.c.id).where(links.c.target_id.in_(owners)))
    collect("tasks", select(task_links.c.note_id, task_links.c.task_id, task_links.c.note_id,
                            task_links.c.is_broken, tasks.c.revision)
            .outerjoin(tasks, tasks.c.id == task_links.c.task_id).where(task_links.c.note_id.in_(owners))
            .order_by(task_links.c.task_id, task_links.c.note_id), ordered=True)
    collect("assets", select(assets.c.owner_note_id, assets.c.id, assets.c.sha256, assets.c.state)
            .where(assets.c.owner_note_id.in_(owners)))
    collect("uploads", select(uploads.c.note_id, uploads.c.id, uploads.c.state)
            .where(uploads.c.note_id.in_(owners)))
    collect("references", select(assets.c.owner_note_id, refs.c.asset_id, refs.c.ref_kind, refs.c.ref_owner_id)
            .join(refs, refs.c.asset_id == assets.c.id).where(assets.c.owner_note_id.in_(owners)))

    result = {}
    for s in scopes:
        dep = deps[s.id]
        # Preserve the existing signed format for outstanding previews.
        version_ids = [vid for vid, in dep.pop("versions")]
        originals = [(aid, state) for aid, _, state in dep["assets"]]
        base = digest([tx.head["tree_revision"], sorted(s.notes.items()), version_ids, originals])
        dep["rules"] = sorted(tuple(row) for row in tx.conn.execute(
            select(rules.c.id, rules.c.revision).where(
                rules.c.source_folder_id.in_(s.folders) | rules.c.target_folder_id.in_(s.folders))
        )) if s.folders else []
        counts = {"notes": len(s.notes), **{k: len(v) for k, v in dep.items()}, **s.previous}
        result[s.id] = digest([tx.lid, tx.epoch, s.kind, s.id, base, dep, counts]), counts
    return result
