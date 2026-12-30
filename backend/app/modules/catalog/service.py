from collections import Counter, defaultdict
from functools import cache, cached_property

from sqlalchemy import bindparam, delete, func, literal, select, true, update
from app.core.types import uid, name_parts
from app.core.errors import require
from app.infrastructure.schema import heads, id_key
from app.infrastructure.uow import internal
from .queries import blocked_descendants, descendants
from .schema import sections, folders, closure


def _new_folder(lid, section, parent, parts):
    name, key, digest = parts
    return dict(
        id=uid(), library_id=lid, parent_id=parent, section_id=section,
        name=name, name_key=key, name_key_hash=digest,
        is_root=parent is None, state="active", revision=1,
    )


def initialize(db):
    with db.engine.connect() as c:
        epoch = db.identity(c)["epoch"]

    def action(tx):
        existing = set(tx.conn.scalars(select(sections.c.code).where(sections.c.library_id == tx.lid)))
        missing, roots, paths = [], [], []
        for code, name in [
            ("work", "工作"),
            ("study", "学习"),
            ("life", "生活"),
            ("inbox", "待整理"),
        ]:
            if code in existing:
                continue
            sid = uid()
            root = _new_folder(tx.lid, sid, None, name_parts(name))
            fid = root["id"]
            missing.append(dict(id=sid, library_id=tx.lid, code=code, root_folder_id=fid))
            roots.append(root)
            paths.append(dict(library_id=tx.lid, ancestor_id=fid, descendant_id=fid, depth=0))
        if missing:
            tx.conn.execute(sections.insert(), missing)
            tx.conn.execute(folders.insert(), roots)
            tx.conn.execute(closure.insert(), paths)

    internal(db, epoch, action)


def require_folder(found, blocked):
    require(found, "NOT_FOUND", "目录不存在", 404)
    require(not blocked, "NOTE_DELETED", "目录在回收站或正在删除，请先恢复目录", 410)


def _folder_query(lid, *columns):
    return select(*columns, folders.c.id.in_(blocked_descendants()).label("blocked")).where(
        folders.c.library_id == lid
    )


def _visible(row):
    require_folder(row, row and row.blocked)
    return row


def folder(c, lid, id, *columns):
    """With no requested fields, only check visibility."""
    query = _folder_query(lid, *columns).where(folders.c.id == id)
    return _visible(c.execute(query).first())._mapping


@cache
def _tree_query(impact: bool):
    lid, fid = bindparam("lid"), bindparam("fid")
    query = _folder_query(lid, heads.c.tree_revision).outerjoin(
        heads, heads.c.library_id == folders.c.library_id
    ).where(folders.c.id == fid)
    if not impact:
        return query
    from app.modules.notes.schema import notes

    ids = descendants(lid, fid)
    return query.add_columns(
        ids.with_only_columns(func.count()).label("folders"),
        select(func.count()).where(notes.c.folder_id.in_(ids)).label("notes"),
    )


def tree_status(c, lid, id, *, impact=False):
    return _visible(c.execute(_tree_query(impact), {"lid": lid, "fid": id}).first())


class NoteDestinations:
    """Cache folder paths for one creation, import or suggestion under the library lock."""

    def __init__(self, tx, *, root=None):
        self.tx = tx
        self.sections = {root.id: root.section_id} if root else {}
        self.children = {}

    @cached_property
    def inbox(self):
        return self.tx.conn.scalar(select(sections.c.root_folder_id).where(
            sections.c.library_id == self.tx.lid, sections.c.code == "inbox"
        ))

    def resolve(self, id):
        fid = id or self.inbox
        if fid not in self.sections:
            self.sections[fid] = folder(self.tx.conn, self.tx.lid, fid, folders.c.section_id)["section_id"]
        return fid

    def descend(self, parent, names, *, created=None):
        for name in names:
            parts = name_parts(name)
            key = parent, parts[2]
            if key not in self.children:
                found = _child(self.tx, *key)
                if found and found.state == "active":
                    self.children[key] = found.id
                else:
                    section = self.sections[self.resolve(parent)]
                    child = _add_folder(self.tx, parent, section, parts, found)
                    if created is not None:
                        created.append(child)
                    self.sections[child] = section
                    self.children[key] = child
            parent = self.children[key]
        return parent


def _locations(lid, *fields):
    return _folder_query(lid, folders.c.id, folders.c.section_id, sections.c.code, *fields).outerjoin(
        sections, sections.c.id == folders.c.section_id
    )


def location(tx, id, *fields):
    """Return a verified folder and its section in the same read."""
    query = _locations(tx.lid, *fields).where(folders.c.id == id)
    return _visible(tx.conn.execute(query).first())


def location_lookup(tx, ids):
    """Read existing targets once, checking visibility in caller order."""
    query = _locations(tx.lid).where(folders.c.id.in_(ids))
    rows = {row.id: row for row in tx.conn.execute(query)} if ids else {}

    return lambda fid: _visible(rows.get(id_key(fid)))


def _blocked(c, lid, ids):
    query = _folder_query(lid, folders.c.id).where(folders.c.id.in_(ids))
    return dict(c.execute(query).all())


def visible_paths(c, lid, ids):
    """Return paths for just the requested, accessible folders in this snapshot."""
    requested = dict.fromkeys(ids)
    blocked = _blocked(c, lid, requested) if requested else {}
    return paths_for(c, lid, (fid for fid in requested if not blocked.get(id_key(fid), True)))


def paths_for(c, lid, ids, *, verify=False):
    """Verify in caller order when the folders were not checked in this snapshot."""
    requested = dict.fromkeys(ids)
    paths = defaultdict(list)
    if requested:
        if verify:
            blocked = _blocked(c, lid, requested)
            for fid in requested:
                key = id_key(fid)
                require_folder(key in blocked, blocked.get(key))
        for fid, id, name in c.execute(
            select(closure.c.descendant_id, folders.c.id, folders.c.name)
            .join(closure, closure.c.ancestor_id == folders.c.id)
            .where(closure.c.library_id == lid, closure.c.descendant_id.in_(requested))
            .order_by(closure.c.depth.desc())
        ):
            paths[fid].append(dict(id=id, name=name))
    return {fid: paths[id_key(fid)] for fid in requested}


def path(c, lid, id):
    return paths_for(c, lid, [id], verify=True)[id]


def _child(tx, parent, name_hash, *, exclude=None):
    query = select(folders.c.id, folders.c.state).where(
        folders.c.library_id == tx.lid, folders.c.parent_id == parent,
        folders.c.name_key_hash == name_hash,
    )
    if exclude is not None:
        query = query.where(folders.c.id != exclude)
    return tx.conn.execute(query).first()


def create(tx, parent_id, name):
    p = folder(tx.conn, tx.lid, parent_id, folders.c.section_id)
    parts = name_parts(name)
    found = _child(tx, parent_id, parts[2])
    id = _add_folder(tx, parent_id, p["section_id"], parts, found)
    return {"id": id, "revision": "1"}


_PATH_COLUMNS = ("library_id", "ancestor_id", "descendant_id", "depth")


def _add_folder(tx, parent_id, section_id, parts, existing):
    require(not existing, "NAME_CONFLICT", "同一目录下已有同名目录")
    row = _new_folder(tx.lid, section_id, parent_id, parts)
    tx.conn.execute(folders.insert(), row)
    id = row["id"]
    paths = select(
        literal(tx.lid), closure.c.ancestor_id, literal(id), closure.c.depth + 1
    ).where(closure.c.library_id == tx.lid, closure.c.descendant_id == parent_id)
    self_path = select(literal(tx.lid), literal(id), literal(id), literal(0))
    tx.conn.execute(closure.insert().from_select(_PATH_COLUMNS, paths.union_all(self_path)))
    tx.bump_tree()
    tx.change("folder", id, 1)
    return id


def delete_folders(tx, ids):
    if ids:
        tx.conn.execute(delete(closure).where(closure.c.descendant_id.in_(ids)))
        tx.conn.execute(delete(folders).where(folders.c.id.in_(ids)))


def undo_created(tx, created):
    """Prune only untouched, empty folders. Count children removed earlier in reverse order."""
    if not created:
        return
    from app.modules.notes.schema import notes

    child = folders.alias()
    size = select(func.count()).where(child.c.parent_id == folders.c.id).scalar_subquery()
    query = select(folders.c.id, folders.c.parent_id, size.label("children")).where(
        folders.c.id.in_(created), folders.c.state == "active", folders.c.revision == 1,
        ~select(notes.c.id).where(notes.c.folder_id == folders.c.id).exists(),
    )
    candidates = {r.id: r for r in tx.conn.execute(query)}
    removed = Counter()
    empty = []
    for fid in reversed(created):
        row = candidates.get(id_key(fid))
        if row and row.children == removed[row.id]:
            empty.append(fid)
            removed[row.parent_id] += 1
            del candidates[row.id]
    delete_folders(tx, empty)
    with tx.batch_log():
        for fid in empty:
            tx.change("folder", fid, 0, "delete")
            tx.bump_tree()


def modify(tx, id, cmd, moving=False):
    f = folder(tx.conn, tx.lid, id, folders.c.is_root, folders.c.revision, folders.c.parent_id, folders.c.name)
    require(not f["is_root"], "ROOT_PROTECTED", "系统根目录不可修改")
    require(f["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "目录已改变，请刷新")
    if moving:
        parent = cmd.target_parent_id
        # The depth-zero path also catches self moves with padded CHAR IDs.
        inside = select(closure.c.depth).where(
            closure.c.ancestor_id == id, closure.c.descendant_id == parent
        ).exists()
        target = location(tx, parent, inside.label("inside"))
        require(
            int(cmd.expected_tree_revision) == tx.head["tree_revision"],
            "TREE_CHANGED",
            "目录结构已变化",
        )
        require(not target.inside and id != parent, "FOLDER_CYCLE", "不能移到自身或下级目录")
        revision = place(tx, id, f, target=target)
    else:
        folder(tx.conn, tx.lid, f["parent_id"])
        revision = place(tx, id, f, name=cmd.name)
    return {
        "id": id,
        "revision": str(revision),
        "tree_revision": str(tx.head["tree_revision"]),
    }


def place(tx, id, source, *, name=None, target=None, recovering=False):
    """Write a checked move or rename. Recoveries already advanced the source by one revision."""
    parent = target.id if target else source["parent_id"]
    n, k, h = name_parts(name if name is not None else source["name"])
    renaming_on_restore = recovering and name is not None
    if renaming_on_restore:
        # The original parent may still be in the trash. Reserve the name at both locations.
        require(not tx.conn.scalar(select(folders.c.id).where(
            folders.c.parent_id.in_([source["parent_id"], parent]), folders.c.id != id,
            folders.c.name_key_hash == h)), "NAME_CONFLICT", "Rename the folder")
        if not target:
            tx.conn.execute(update(folders).where(folders.c.id == id).values(
                name=n, name_key=k, name_key_hash=h))
            return
    if recovering:
        require(not source["is_root"], "ROOT_PROTECTED", "系统根目录不可修改")
    if not renaming_on_restore:
        require(not _child(tx, parent, h, exclude=id), "NAME_CONFLICT", "目标已有同名目录")
    if target:
        _move_subtree(tx, id, target, recovering)
    revision = source["revision"] + (2 if recovering else 1)
    tx.conn.execute(
        update(folders)
        .where(folders.c.id == id)
        .values(name=n, name_key=k, name_key_hash=h, parent_id=parent, revision=revision)
    )
    tx.bump_tree()
    tx.change("folder", id, revision, "scope_invalidated")
    return revision


def _move_subtree(tx, id, target, recovering):
    subtree = closure.alias("subtree")
    branch = (subtree.c.library_id == tx.lid) & (subtree.c.ancestor_id == id)
    # Only ancestors above the moving root have a longer path to the same descendant.
    tx.conn.execute(delete(closure).where(
        closure.c.library_id == tx.lid, branch,
        closure.c.descendant_id == subtree.c.descendant_id, closure.c.depth > subtree.c.depth,
    ))
    # Internal paths survive. Pair them with the new parent's ancestors in MySQL.
    paths = select(
        literal(tx.lid), closure.c.ancestor_id, subtree.c.descendant_id,
        closure.c.depth + 1 + subtree.c.depth,
    ).select_from(closure.join(subtree, true())).where(
        closure.c.library_id == tx.lid, closure.c.descendant_id == target.id, branch
    )
    inserted = tx.conn.execute(closure.insert().from_select(_PATH_COLUMNS, paths))
    if inserted.rowcount == 0:
        raise RuntimeError("Missing folder closure during move")
    ids = select(subtree.c.descendant_id).where(branch)
    tx.conn.execute(
        update(folders).where(folders.c.id.in_(ids)).values(section_id=target.section_id)
    )
    from app.modules.notes.schema import notes

    vals = {"revision": notes.c.revision + 1}
    if target.code == "inbox":
        vals["is_favorite"] = False
    affected = update(notes).where(notes.c.library_id == tx.lid, notes.c.folder_id.in_(ids))
    if recovering:
        # Notes in an independently trashed group keep their revision and flags.
        affected = affected.where(notes.c.state == "active")
    tx.conn.execute(affected.values(**vals))
