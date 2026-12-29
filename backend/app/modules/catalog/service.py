from collections import Counter, defaultdict
from functools import cached_property

from sqlalchemy import delete, func, literal, select, true, update
from app.core.types import uid, name_parts
from app.core.errors import require
from app.infrastructure.schema import heads, id_key
from app.infrastructure.uow import internal
from .queries import blocked_descendants
from .schema import sections, folders, closure


def initialize(db):
    with db.engine.connect() as c:
        epoch = db.identity(c)["epoch"]

    def action(tx):
        for code, name in [
            ("work", "工作"),
            ("study", "学习"),
            ("life", "生活"),
            ("inbox", "待整理"),
        ]:
            if tx.conn.scalar(
                select(sections.c.id).where(
                    sections.c.library_id == tx.lid, sections.c.code == code
                )
            ):
                continue
            sid, fid = uid(), uid()
            n, k, h = name_parts(name)
            tx.conn.execute(
                sections.insert().values(id=sid, library_id=tx.lid, code=code, root_folder_id=fid)
            )
            tx.conn.execute(
                folders.insert().values(
                    id=fid,
                    library_id=tx.lid,
                    parent_id=None,
                    section_id=sid,
                    name=n,
                    name_key=k,
                    name_key_hash=h,
                    is_root=True,
                    state="active",
                    revision=1,
                )
            )
            tx.conn.execute(
                closure.insert().values(
                    library_id=tx.lid, ancestor_id=fid, descendant_id=fid, depth=0
                )
            )

    internal(db, epoch, action)


def require_folder(found, blocked):
    require(found, "NOT_FOUND", "目录不存在", 404)
    require(not blocked, "NOTE_DELETED", "目录在回收站或正在删除，请先恢复目录", 410)


def _folder_query(lid, *columns):
    return select(*columns, folders.c.id.in_(blocked_descendants()).label("blocked")).where(
        folders.c.library_id == lid
    )


def _visible(c, query, id):
    row = c.execute(query.where(folders.c.id == id)).first()
    require_folder(row, row and row.blocked)
    return row


def folder(c, lid, id, *columns):
    """With no requested fields, only check visibility."""
    return _visible(c, _folder_query(lid, *columns), id)._mapping


def tree_revision(c, lid, id):
    query = _folder_query(lid, heads.c.tree_revision).outerjoin(
        heads, heads.c.library_id == folders.c.library_id
    )
    return str(_visible(c, query, id).tree_revision)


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


def location(tx, id):
    """Return a verified folder and its section in the same read."""
    query = _folder_query(tx.lid, folders.c.id, folders.c.section_id, sections.c.code).outerjoin(
        sections, sections.c.id == folders.c.section_id
    )
    return _visible(tx.conn, query, id)


def paths_for(c, lid, ids, *, verify=False):
    """Verify in caller order when the folders were not checked in this snapshot."""
    requested = dict.fromkeys(ids)
    paths = defaultdict(list)
    if requested:
        if verify:
            query = _folder_query(lid, folders.c.id).where(folders.c.id.in_(requested))
            blocked = dict(c.execute(query).all())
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
    n, k, h = parts
    id = uid()
    tx.conn.execute(
        folders.insert().values(
            id=id,
            library_id=tx.lid,
            parent_id=parent_id,
            section_id=section_id,
            name=n,
            name_key=k,
            name_key_hash=h,
            is_root=False,
            state="active",
            revision=1,
        )
    )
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


def modify(tx, id, cmd, moving=False, *, recovering=False):
    fields = folders.c.is_root, folders.c.revision, folders.c.parent_id, folders.c.name
    f = (tx.conn.execute(select(*fields).where(
        folders.c.library_id == tx.lid, folders.c.id == id, folders.c.state == "active"
    )).mappings().one() if recovering else folder(tx.conn, tx.lid, id, *fields))
    require(not f["is_root"], "ROOT_PROTECTED", "系统根目录不可修改")
    require(f["revision"] == int(cmd.expected_revision), "REVISION_CONFLICT", "目录已改变，请刷新")
    parent = cmd.target_parent_id if moving else f["parent_id"]
    if moving:
        target = location(tx, parent)
        require(
            int(cmd.expected_tree_revision) == tx.head["tree_revision"],
            "TREE_CHANGED",
            "目录结构已变化",
        )
        require(
            # A depth-zero match is the folder itself, including MySQL CHAR padding.
            tx.conn.scalar(select(closure.c.depth).where(
                closure.c.ancestor_id == id, closure.c.descendant_id == parent
            )) is None and id != parent,
            "FOLDER_CYCLE",
            "不能移到自身或下级目录",
        )
    else:
        folder(tx.conn, tx.lid, parent)
    n, k, h = name_parts(f["name"] if moving else cmd.name)
    require(not _child(tx, parent, h, exclude=id), "NAME_CONFLICT", "目标已有同名目录")
    if moving:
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
            closure.c.library_id == tx.lid, closure.c.descendant_id == parent, branch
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
    tx.conn.execute(
        update(folders)
        .where(folders.c.id == id)
        .values(name=n, name_key=k, name_key_hash=h, parent_id=parent, revision=f["revision"] + 1)
    )
    tx.bump_tree()
    tx.change("folder", id, f["revision"] + 1, "scope_invalidated")
    return {
        "id": id,
        "revision": str(f["revision"] + 1),
        "tree_revision": str(tx.head["tree_revision"]),
    }
