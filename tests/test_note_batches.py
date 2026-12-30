from concurrent.futures import ThreadPoolExecutor
from sqlalchemy import select, update
from app.core.types import uid
from app.modules.catalog.schema import closure, note_tags
from app.modules.notes.schema import notes
from api_client import post
from trash_commands import recycle, restore_group


def test_batches(client, db, sql_calls):
    boot = client.get("/api/v1/bootstrap").json()["data"]
    client.headers["x-csrf-token"] = boot["csrf_token"]

    def post(path, **fields):
        return client.post("/api/v1/"+path, json=dict(
            operation_id=uid(), library_id=boot["library_id"], library_epoch=boot["library_epoch"], **fields))

    root = next(s["root_folder_id"] for s in boot["sections"] if s["code"] == "work")
    a, b = [post("folders", parent_id=root, name=uid()).json()["data"]["id"] for _ in range(2)]
    tree = client.get("/api/v1/bootstrap").json()["data"]["tree_revision"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(post, f"folders/{x}/move", expected_revision="1",
                            expected_tree_revision=tree, target_parent_id=y) for x, y in [(a,b),(b,a)]]
        assert sorted(job.result().status_code for job in jobs) == [200,409]
    with db.engine.connect() as conn:
        assert set(conn.scalars(select(closure.c.descendant_id).where(closure.c.ancestor_id==root))) >= {a,b}
    rows = [post("notes", folder_id=a, title=str(i)).json()["data"] for i in range(51)]
    selection = {r["id"]: r["revision"] for r in rows[:50]}
    for row in rows[:2]:
        assert client.put(f"/api/v1/notes/{row['id']}/pin", json=dict(
            operation_id=uid(), library_id=row["library_id"], library_epoch=row["library_epoch"],
            expected_revision="1", edit_token=row["edit_token"], value=True)).status_code == 200
    preview = post("notes/batch-preview", selected=selection, action="add", target="batch").json()["data"]
    assert len(preview["ready"]) == 48 and set(preview["conflicts"]) == set(list(selection)[:2])
    for attempt in range(2):
        sql_calls.clear()
        result = post("notes/batch", batch_id=preview["batch_id"], note_ids=preview["ready"]).json()["data"]
        assert set(result["items"].values()) == {"success"}
        assert not any("notes.markdown" in sql for sql in sql_calls)
        assert sum(sql.startswith("SELECT") for sql in sql_calls) <= 12
        assert sum(sql.startswith("UPDATE note_batch_items ") for sql in sql_calls) == (1 if attempt == 0 else 0)
    with db.engine.connect() as conn:
        assert set(conn.scalars(select(note_tags.c.note_id).where(
            note_tags.c.note_id.in_(list(selection))))) == set(preview["ready"])
        assert conn.scalar(select(notes.c.revision).where(notes.c.id == rows[-1]["id"])) == 1
        assert all(r == 2 for r in conn.scalars(select(notes.c.revision).where(notes.c.id.in_(list(selection)))))
    print("folders 200 + 409, batch 48 + 2, outside revision 1")
    token = post("recycle-previews", target_type="folder", target_id=a).json()["data"]
    added = post("notes", folder_id=a).json()["data"]["id"]
    assert post(f"folders/{a}/trash", expected_revision=token["expected_revision"],
                preview_token=token["preview_token"]).status_code == 409
    with db.engine.connect() as conn:
        assert set(conn.scalars(select(notes.c.state).where(notes.c.folder_id==a))) == {"active"}
    token = post("recycle-previews", target_type="note", target_id=added).json()["data"]
    source = post("notes", markdown=f"`[fake](note:{added})` [real](note:{added})").json()["data"]
    assert post(f"notes/{added}/trash", expected_revision="1", preview_token=token["preview_token"]).status_code==409
    assert client.get(f"/api/v1/notes/{added}/backlinks").json()["data"]["items"][0]["id"]==source["id"]


def test_archived_identity(client, db):
    from app.modules.ai.schema import legacy_archives
    from app.core.types import now
    old, ordinary = [post(client, "/notes", title="same").json()["data"] for _ in range(2)]
    with db.engine.begin() as c:
        stamp = now()
        c.execute(legacy_archives.insert().values(id=old["id"], library_id=old["library_id"],
                                                folder_id=old["folder_id"], archived_at=stamp))
        assert all(value is None for value in c.scalars(select(notes.c.archived_at).where(
            notes.c.id.in_([old["id"], ordinary["id"]]))))
        # 仅模拟 01 已核对无冲突项的候选主列回填，实际迁移单独验。
        c.execute(update(notes).where(notes.c.id==old["id"]).values(archived_at=stamp))
    rows = client.get("/api/v1/notes?archived_only=true").json()["data"]["items"]
    assert [r["id"] for r in rows] == [old["id"]]
    url = "/api/v1/notes/"+old["id"]
    current = client.get(url).json()["data"]
    assert client.put(url+"/archive",json=dict(
        library_id=current["library_id"], library_epoch=current["library_epoch"],
        edit_token=current["edit_token"], operation_id=uid(), expected_revision="1", value=False)).status_code==200
    assert not client.get("/api/v1/notes?archived_only=true").json()["data"]["items"]
    assert client.get(url).json()["data"]["folder_id"]==old["folder_id"]
    with db.engine.connect() as c:
        source = c.execute(select(legacy_archives).where(legacy_archives.c.id == old["id"])).one()
        assert source.folder_id == old["folder_id"] and source.archived_at == stamp


def test_tag_changes_compare_the_stored_id_and_never_merge_a_tag_into_itself(client):
    row = post(client, "/notes", title="标签保护", markdown="原文").json()["data"]
    note = "/api/v1/notes/" + row["id"]
    before = client.patch(note + "/metadata", json=dict(
        operation_id=uid(), library_id=row["library_id"], library_epoch=client.epoch,
        expected_revision="1", edit_token=row["edit_token"], new_tag_names=["Notes"],
    )).json()["data"]
    tid, = before["tag_ids"]
    fields = dict(action="merge", target="notes", expected_revision="1")
    for suffix in ("", "%20%20"):
        path = f"/tags/{tid}{suffix}/changes"
        for extra in ({}, {"confirmation": "stale"}):
            rejected = post(client, path, **fields, **extra)
            assert rejected.status_code == 422 and rejected.json()["error"]["code"] == "INVALID_INPUT"
    assert client.get(note).json()["data"] == before

    path = f"/tags/{tid}%20/changes"
    fields.update(action="rename")
    preview = post(client, path, **fields).json()["data"]
    assert preview["notes"] == 1 and preview["name"] == "Notes"
    fields.update(operation_id=uid(), confirmation=preview["confirmation"])
    assert post(client, path, **fields).json()["data"] == {"notes": 1}
    assert post(client, path, **fields).headers["x-operation-replayed"] == "true"
    after = client.get(note).json()["data"]
    assert after["tags"] == ["notes"] and after["tag_ids"] == [tid]
    assert after["revision"] == "3" and after["markdown"] == before["markdown"]


def test_tag_merge_freezes_membership_and_batches_ordered_events(client, db, sql_calls, monkeypatch):
    from app.core.errors import Problem
    from app.infrastructure.uow import Tx
    from library_state import snapshot
    from app.core.types import digest
    from app.infrastructure.schema import changes, events, heads

    note = post(client, "/notes", title="保留正文", markdown="原文").json()["data"]
    lid = note["library_id"]
    src, dest = [post(client, "/tags", name=name).json()["data"]["id"] for name in ("源", "Target")]
    members = sorted(uid() for _ in range(257))
    existing = members[::2] + [note["id"]]
    with db.engine.begin() as conn:
        row = conn.execute(select(notes).where(notes.c.id == note["id"])).mappings().one()
        conn.execute(notes.insert(), [
            dict(row, id=nid, revision=i + 1, state="trashed" if i == 1 else "active",
                 archived_at=row["created_at"] if i == 2 else None)
            for i, nid in enumerate(members)])
        conn.execute(note_tags.insert(), [dict(library_id=lid, note_id=nid, tag_id=tid)
                                          for tid, ids in ((src, members), (dest, existing)) for nid in ids])
        head = conn.execute(select(heads)).one()
    path = "/tags/" + src + "/changes"
    args = dict(action="merge", target="target", expected_revision="1")
    impact = post(client, path, **args).json()["data"]
    token = digest([lid, client.epoch, src, "merge", "target", "1", [dest, 1],
                    [[nid, i + 1] for i, nid in enumerate(members)]])
    assert impact == {"notes": len(members), "name": "源", "confirmation": token}
    with db.engine.begin() as conn:
        conn.execute(update(notes).where(notes.c.id == members[-1]).values(revision=500))
    stale = post(client, path, **args, confirmation=token)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "PREVIEW_CHANGED"
    refresh = post(client, path, **args).json()["data"]
    args.update(confirmation=refresh["confirmation"], operation_id=uid())
    before, event = snapshot(db), Tx.event

    def reject_last(tx, kind, nid, *args, **kwargs):
        if nid == members[-1]:
            raise Problem("REVISION_CONFLICT", "last event rejected")
        return event(tx, kind, nid, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Tx, "event", reject_last)
        assert post(client, path, **args).status_code == 409
    assert snapshot(db) == before

    sql_calls.clear()
    result = post(client, path, **args)
    assert result.json()["data"] == {"notes": len(members)}
    updates = sum(stmt.startswith("UPDATE notes SET") for stmt in sql_calls)
    assert post(client, path, **args).headers["x-operation-replayed"] == "true"
    with db.engine.connect() as conn:
        assert set(conn.execute(select(note_tags.c.note_id, note_tags.c.tag_id))) == {
            (nid, dest) for nid in [*members, note["id"]]}
        assert conn.scalar(select(heads.c.search_revision)) == head.search_revision + 1
        stream = conn.execute(select(changes).where(changes.c.seq > head.last_change_seq)
                              .order_by(changes.c.seq)).all()
        assert [(r.entity_id, r.action) for r in stream] == [(src, "delete")] + [
            (nid, "upsert") for nid in members]
        audit = conn.execute(select(events).where(events.c.operation_id == args["operation_id"])).all()
        assert len(audit) == len(members)
        revisions = {nid: i + 2 for i, nid in enumerate(members)}
        revisions[members[-1]] = 501
        assert dict(conn.execute(select(notes.c.id, notes.c.revision)).all()) == revisions | {note["id"]: 1}
        assert {r.entity_id: r.revision for r in stream[1:]} == revisions
        assert {r.entity_id: r.after_revision for r in audit} == revisions
        assert all(r.before_revision + 1 == r.after_revision and r.action == "tags" and
                   r.delta == {"action": "merge", "previous": "源", "target": "target"} for r in audit)
    assert updates == 2


def test_legacy_tag_delete_only_publishes_the_tag(client, db):
    from app.infrastructure.schema import changes, events, heads

    note = post(client, "/notes", title="原样保留").json()["data"]
    tid = post(client, "/tags", name="待删除").json()["data"]["id"]
    path = "/tags/" + tid + "/delete"
    with db.engine.begin() as conn:
        conn.execute(note_tags.insert().values(library_id=note["library_id"], note_id=note["id"], tag_id=tid))
        head = conn.execute(select(heads)).one()
    assert post(client, path, expected_revision="2").status_code == 409
    args = dict(expected_revision="1", operation_id=uid())
    assert post(client, path, **args).json()["data"] == {"id": tid}
    assert post(client, path, **args).headers["x-operation-replayed"] == "true"
    assert post(client, path, expected_revision="1").status_code == 404
    with db.engine.connect() as conn:
        assert conn.scalar(select(heads.c.search_revision)) == head.search_revision + 1
        assert conn.scalar(select(notes.c.revision).where(notes.c.id == note["id"])) == 2
        assert not conn.scalar(select(note_tags.c.note_id))
        change = conn.execute(select(changes).where(changes.c.seq > head.last_change_seq)).one()
        assert (change.entity_id, change.action) == (tid, "delete")
        assert not conn.scalar(select(events.c.id).where(events.c.operation_id == args["operation_id"]))


def test_tag_names_resolve_once_by_normalized_key_in_input_order(client, db, sql_calls):
    from api_client import command, data
    from app.infrastructure.schema import changes, heads
    from app.modules.catalog.schema import tags
    from library_state import snapshot

    row = data(post(client, "/notes", title="星图"))
    path = "/api/v1/notes/" + row["id"] + "/metadata"
    keep = data(post(client, "/tags", name="月球"))["id"]
    assert post(client, "/tags", name=" 月球 ").json()["error"]["code"] == "NAME_CONFLICT"
    before = snapshot(db)
    for names in [["有效", " "], ["有效", "x" * 129]]:
        invalid = client.patch(path, json=command(row, new_tag_names=names))
        assert invalid.status_code == 422 and invalid.json()["error"]["code"] == "INVALID_INPUT"
    assert snapshot(db) == before
    with db.engine.connect() as conn:
        start = conn.scalar(select(heads.c.last_change_seq))
    names = [f"采样{i}" for i in range(257)]
    payload = command(row, new_tag_names=[" 月球 ", "星图 A", "星图 a", "E\u0301", "é", *names, "星图 a", names[0]])
    sql_calls.clear()
    updated = data(client.patch(path, json=payload))
    reads = [q for q in sql_calls if "FROM tags" in q and "tags.name_key_hash" in q]
    inserts = [q for q in sql_calls if q.startswith("INSERT INTO tags ")]
    assert updated == data(client.get(path.removesuffix("/metadata")))
    assert updated["revision"] == "2" and keep in updated["tag_ids"]
    assert client.patch(path, json=payload).headers["x-operation-replayed"] == "true"
    with db.engine.connect() as conn:
        stream = conn.execute(select(changes).where(changes.c.seq > start).order_by(changes.c.seq)).all()
        ids = dict(conn.execute(select(tags.c.id, tags.c.name)).all())
        assert stream[-1].entity_id == row["id"]
        assert [ids[r.entity_id] for r in stream[:-1]] == ["星图 A", "É", *names]
        assert updated["tag_ids"] == sorted(ids)
        assert updated["tags"] == [ids[k] for k in sorted(ids)]
    conflict = client.patch(path, json=command(updated, new_tag_names=["新建", "月球"], remove_tag_ids=[keep]))
    assert conflict.status_code == 422 and conflict.json()["error"]["code"] == "INVALID_INPUT"
    assert updated == data(client.get(path.removesuffix("/metadata")))
    with db.engine.connect() as conn:
        assert dict(conn.execute(select(tags.c.id, tags.c.name)).all()) == ids
    assert len(reads) == len(inserts) == 2


def test_tag_impact(client):
    row = post(client, "/notes", title="tags").json()["data"]
    payload = dict(library_id=row["library_id"], library_epoch=client.epoch, edit_token=row["edit_token"],
                   expected_revision="1", operation_id=uid(), new_tag_names=["left","right"])
    row = client.patch("/api/v1/notes/"+row["id"]+"/metadata",json=payload).json()["data"]
    path = "/tags/"+row["tag_ids"][row["tags"].index("left")]+"/changes"
    args = dict(action="merge",target="right",expected_revision="1")
    preview = post(client,path,**args).json()["data"]
    assert preview["notes"]==1
    assert post(client,path,**args,confirmation=preview["confirmation"]).status_code==200
    assert client.get("/api/v1/notes/"+row["id"]).json()["data"]["tags"]==["right"]


def test_matching_freezes_conflicts_and_checks_only_selected_revisions(client, db, sql_calls):
    from app.modules.catalog.schema import folders
    from app.modules.notes.schema import batches

    boot = client.get("/api/v1/bootstrap").json()["data"]
    root = next(r["root_folder_id"] for r in boot["sections"] if r["code"] == "work")
    folder = post(client, "/folders", parent_id=root, name=uid()).json()["data"]["id"]
    a, b = [post(client, "/notes", folder_id=root).json()["data"]["id"] for _ in range(2)]
    orphan = post(client, "/notes", folder_id=folder).json()["data"]["id"]
    with db.engine.begin() as conn:
        conn.execute(update(folders).where(folders.c.id == folder).values(section_id=uid()))
    url = "/notes/batch-preview"
    lid = boot["library_id"]
    sql_calls.clear()
    frozen = post(client, url, library_id=lid, action="select", matching={}).json()["data"]
    assert frozen["revisions"] == {a: "1", b: "1", orphan: "1"}
    assert frozen["conflicts"] == [orphan] and frozen["reasons"] == {orphan: "REVISION_CONFLICT"}
    assert set(frozen["ready"]) == {a, b}
    assert sum("FROM notes " in stmt for stmt in sql_calls) == 1

    def plan(selection):
        return post(client, url, action="archive", value=True, library_id=lid,
                    selected=selection, selection_id=frozen["batch_id"])

    for invalid in ({}, {a: "1", uid(): "1", b: "1"}, {a: "2"}, {a + " ": "1"}, {"非编号": "1"}):
        assert plan(invalid).json()["error"]["code"] == "PREVIEW_CHANGED"
    sql_calls.clear()
    assert plan({a: "1"}).json()["data"]["ready"] == [a]
    assert any("note_batch_items.note_id IN" in q for q in sql_calls if q.startswith("SELECT"))
    sql_calls.clear()
    assert plan(frozen["revisions"]).json()["data"]["conflicts"] == [orphan]
    assert not any("note_batch_items.note_id IN" in q for q in sql_calls if q.startswith("SELECT"))

    with db.engine.begin() as conn:
        batch = batches.c.id == frozen["batch_id"]
        params = conn.scalar(select(batches.c.parameters).where(batch))
        assert params["matching"]["favorite"] is False
        params.pop("total")
        conn.execute(update(batches).where(batch).values(parameters=params))
    assert plan({b: "1"}).json()["data"]["ready"] == [b]
    assert plan(frozen["revisions"]).json()["data"]["conflicts"] == [orphan]


def test_matching_never_changes_a_note_hidden_by_the_tag_link_owner(client, db):
    boot = client.get("/api/v1/bootstrap").json()["data"]
    client.headers["x-csrf-token"] = boot["csrf_token"]
    lid = boot["library_id"]

    def save(suffix="", **body):
        response = client.post("/api/v1/notes" + suffix, json=dict(
            operation_id=uid(), library_id=lid, library_epoch=boot["library_epoch"], **body))
        assert response.status_code < 300
        return response.json()["data"]

    def confirm(plan):
        return save("/batch", batch_id=plan["batch_id"], note_ids=plan["ready"])["items"]

    a, b = [save(markdown=body)["id"] for body in ("shown", "hidden")]
    confirm(save("/batch-preview", selected={a: "1", b: "1"}, action="add", target="tag"))
    with db.engine.begin() as conn:
        link = note_tags.c.note_id == b
        tid = conn.scalar(select(note_tags.c.tag_id).where(link))
        conn.execute(update(note_tags).where(link).values(library_id=uid()))
    listing = client.get("/api/v1/notes", params={"tag_id": tid}).json()["data"]
    assert [row["id"] for row in listing["items"]] == [a]
    selected = save("/batch-preview", matching={"tag_id": tid}, action="select")
    result = confirm(save("/batch-preview", selected=selected["revisions"],
                          selection_id=selected["batch_id"], action="trash"))
    with db.engine.connect() as conn:
        row = conn.execute(select(notes.c.markdown, notes.c.state, notes.c.revision).where(notes.c.id == b)).one()
    assert tuple(row) == ("hidden", "active", 2)
    assert selected["revisions"] == {a: "2"} and result == {a: "success"}


def test_batch_filters_move_and_archive_only_the_frozen_members(client, db):
    boot = client.get("/api/v1/bootstrap").json()["data"]
    work = next(s for s in boot["sections"] if s["code"] == "work")
    inbox = next(s["root_folder_id"] for s in boot["sections"] if s["code"] == "inbox")
    lid, root = boot["library_id"], work["root_folder_id"]

    def preview(action, **args):
        return post(client, "/notes/batch-preview", library_id=lid, action=action, **args).json()["data"]

    def confirm(plan, expected):
        for _ in range(2):
            response = post(client, "/notes/batch", library_id=lid,
                            batch_id=plan["batch_id"], note_ids=plan["ready"])
            assert response.json()["data"]["items"] == expected

    def listed(**filters):
        data = client.get("/api/v1/notes", params=dict(filters, count=True)).json()["data"]
        assert data["total"] == len(data["items"])
        return {r["id"]: r["revision"] for r in data["items"]}

    a, b, c = [post(client, "/notes", folder_id=root, markdown=x).json()["data"]["id"] for x in "abc"]
    confirm(preview("favorite", selected={a: "1", b: "1"}, value=True), {a: "success", b: "success"})
    confirm(preview("add", selected={a: "2", c: "1"}, target="X"), {a: "success", c: "success"})
    tag, = client.get("/api/v1/notes/" + a).json()["data"]["tag_ids"]
    scope = dict(section_id=work["id"], folder_id=root, favorite=True, tag_id=tag)
    assert listed(**scope) == {a: "3"}
    plan = preview("archive", value=True, matching=scope)
    assert plan["revisions"] == {a: "3"}
    confirm(preview("favorite", selected={c: "2"}, value=True), {c: "success"})
    confirm(plan, {a: "success"})
    assert listed(**scope) == {c: "3"}
    assert listed(**scope, include_archived=True) == {a: "4", c: "3"}
    archived = listed(**scope, archived_only=True, include_archived=True)
    assert archived == {a: "4"}
    restore = preview("archive", value=False, matching=dict(scope, archived=True))
    assert restore["revisions"] == archived
    confirm(restore, {a: "success"})
    stale = preview("move", target=inbox, matching=scope)
    assert stale["revisions"] == listed(**scope) == {a: "5", c: "3"}
    post(client, "/folders", parent_id=root, name=uid())
    confirm(stale, {a: "TREE_CHANGED", c: "TREE_CHANGED"})
    confirm(preview("move", target=inbox, matching=scope), {a: "success", c: "success"})
    assert listed(folder_id=inbox) == {a: "6", c: "4"}
    assert listed(favorite=True) == {b: "2"}
    missing = post(client, "/notes/batch-preview", library_id=lid, action="select", matching={"tag_id": uid()})
    assert missing.status_code == 422 and missing.json()["error"]["message"] == "标签已变化"
    with db.engine.connect() as conn:
        rows = conn.execute(select(notes.c.id, notes.c.markdown, notes.c.archived_at, notes.c.manual_folder))
        assert {n.id: (n.markdown, n.archived_at, n.manual_folder) for n in rows} == {
            a: ("a", None, True), b: ("b", None, True), c: ("c", None, True)}


def test_fixed_selection(client):
    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    folder = post(client, "/folders", parent_id=root, name=uid()).json()["data"]["id"]
    a, b = [post(client, "/notes", folder_id=folder).json()["data"] for _ in range(2)]
    url = "/notes/batch-preview"
    lid = a["library_id"]
    selected = post(client, url, library_id=lid, action="select",
                    matching=dict(folder_id=folder)).json()["data"]
    assert selected["revisions"] == {a["id"]: "1", b["id"]: "1"}
    assert post(client, "/notes/batch", library_id=lid, batch_id=selected["batch_id"],
                note_ids=[a["id"]]).status_code == 422
    extra = post(client, "/notes", folder_id=folder).json()["data"]
    assert client.put("/api/v1/notes/"+a["id"]+"/pin", json=dict(
        operation_id=uid(), library_epoch=client.epoch, library_id=lid,
        expected_revision="1", edit_token=a["edit_token"], value=True)).status_code == 200
    args = dict(library_id=lid, action="add", target="T", selection_id=selected["batch_id"])
    assert post(client, url, **args, selected={extra["id"]:"1"}).status_code == 409
    assert post(client, url, **args, selected={a["id"]:"2"}).status_code == 409
    preview = post(client, url, **args, selected=selected["revisions"]).json()["data"]
    assert preview["ready"] == [b["id"]] and preview["conflicts"] == [a["id"]]


def test_restore_outside_trashed_parent(client):
    root = client.get("/api/v1/sections").json()["data"]["items"][0]["root_folder_id"]
    parent = post(client, "/folders", parent_id=root, name=uid()).json()["data"]["id"]
    nid = post(client, "/notes", folder_id=parent).json()["data"]["id"]
    assert recycle(client, "note", nid, "1").status_code == 200
    assert recycle(client, "folder", parent, "1").status_code == 200
    assert restore_group(client, "note", nid, "2").status_code == 410
    assert restore_group(client, "note", nid, "2", target_folder_id=root).status_code == 200
    row = client.get("/api/v1/notes/"+nid).json()["data"]
    assert row["folder_id"] == root and row["revision"] == "3"


def test_mixed_eligibility(client):
    root = next(s["root_folder_id"] for s in client.get("/api/v1/bootstrap").json()["data"]["sections"]
                if s["code"] == "work")
    inbox = post(client, "/notes").json()["data"]
    a, b = [post(client, "/notes", folder_id=root).json()["data"] for _ in range(2)]
    lid = a["library_id"]
    target = "Tag-" + uid()
    a = client.patch("/api/v1/notes/"+a["id"]+"/metadata", json=dict(
        library_id=lid, library_epoch=client.epoch, edit_token=a["edit_token"], expected_revision="1",
        operation_id=uid(), new_tag_names=[target])).json()["data"]
    selected = {r["id"]: r["revision"] for r in [a, b, inbox]}

    def preview(action, **fields):
        return post(client, "/notes/batch-preview", library_id=lid, selected=selected,
                    action=action, **fields).json()["data"]

    fav = preview("favorite", value=True)
    assert fav["conflicts"] == [inbox["id"]] and fav["reasons"][inbox["id"]] == "INBOX_FAVORITE"
    assert len(fav["ready"]) == 2
    assert len(preview("favorite", value=False)["skipped"]) == 3
    assert len(preview("archive", value=False)["skipped"]) == 3
    assert len(preview("move", target=root)["skipped"]) == 2
    assert len(preview("move", target=uid())["conflicts"]) == 3
    tag = preview("add", target=" "+target.upper()+" ")
    assert tag["skipped"] == [a["id"]] and tag["reasons"][a["id"]] == "NO_CHANGES"
    assert preview("remove", target=a["tag_ids"][0])["ready"] == [a["id"]]
    for batch, invalid in [(fav, inbox), (tag, a)]:
        assert post(client, "/notes/batch", library_id=lid, batch_id=batch["batch_id"],
                    note_ids=batch["ready"]+[invalid["id"]]).status_code == 422
    post(client, "/notes", markdown=f"[real](note:{a['id']})")
    trash = preview("trash")
    assert trash["impacts"][a["id"]]["backlinks"] == 1
    assert trash["impacts"][b["id"]]["backlinks"] == 0
    post(client, "/notes", markdown=f"[new](note:{a['id']})")
    assert post(client, "/notes/batch", library_id=lid, batch_id=trash["batch_id"],
                note_ids=[a["id"]]).json()["data"]["items"][a["id"]] == "PREVIEW_CHANGED"
    assert client.put("/api/v1/notes/"+b["id"]+"/pin", json=dict(
        library_id=lid, operation_id=uid(), library_epoch=client.epoch, expected_revision="1",
        edit_token=b["edit_token"], value=True)).status_code == 200
    op = uid()
    for _ in range(2):
        result = post(client, "/notes/batch", operation_id=op, library_id=lid,
                      batch_id=fav["batch_id"], note_ids=fav["ready"]).json()["data"]
        assert result["items"] == {a["id"]: "success", b["id"]: "REVISION_CONFLICT"}
    assert client.get("/api/v1/notes/"+a["id"]).json()["data"]["revision"] == "3"


def test_new_confirmation_only_rechecks_pending_items(client, db, sql_calls):
    from app.modules.notes.schema import batches

    rows = [post(client, "/notes", title=str(i)).json()["data"] for i in range(4)]
    lid = rows[0]["library_id"]
    first, second, stale, other = (row["id"] for row in rows)
    preview = post(client, "/notes/batch-preview", library_id=lid, action="add", target="共同",
                   selected={first: "1", second: "1", stale: "9"}).json()["data"]
    assert preview["conflicts"] == [stale]
    bid = preview["batch_id"]

    def confirm(*ids):
        return post(client, "/notes/batch", library_id=lid, batch_id=bid, note_ids=list(ids))

    assert confirm(first).json()["data"]["items"] == {first: "success"}
    for invalid in [first, stale, other]:
        assert confirm(first, invalid).status_code == 422
    done = confirm(first, second).json()["data"]
    assert done["items"] == {first: "success", second: "success"}
    sql_calls.clear()
    assert confirm(first, second).json()["data"] == done
    assert not any("FROM notes " in q or "FROM tags " in q or "FROM note_tags " in q for q in sql_calls)
    with db.engine.begin() as conn:
        assert dict(conn.execute(select(notes.c.id, notes.c.revision)).all()) == {
            first: 2, second: 2, stale: 1, other: 1,
        }
        conn.execute(update(batches).where(batches.c.id == bid).values(epoch=uid()))
    assert confirm(first, second).json()["error"]["code"] == "PREVIEW_CHANGED"


def test_confirm_rechecks_ancestors_without_revising_blocked_notes(client, db):
    from app.modules.catalog.schema import folders

    boot = client.get("/api/v1/bootstrap").json()["data"]
    root = next(s["root_folder_id"] for s in boot["sections"] if s["code"] == "work")
    parent = post(client, "/folders", parent_id=root, name="parent").json()["data"]["id"]
    child = post(client, "/folders", parent_id=parent, name="child").json()["data"]["id"]
    ids = [post(client, "/notes", folder_id=fid, title="keep").json()["data"]["id"] for fid in [child, root]]
    preview = post(client, "/notes/batch-preview", action="add", library_id=boot["library_id"],
                   selected=dict.fromkeys(ids, "1"), target="checked").json()["data"]
    assert set(preview["ready"]) == set(ids)
    with db.engine.begin() as conn:
        conn.execute(update(folders).where(folders.c.id == parent).values(state="deleting"))
    for _ in range(2):
        result = post(client, "/notes/batch", library_id=boot["library_id"],
                      batch_id=preview["batch_id"], note_ids=ids).json()["data"]
        assert result["items"] == {ids[0]: "NOTE_DELETED", ids[1]: "success"}
    with db.engine.connect() as conn:
        assert dict(conn.execute(select(notes.c.id, notes.c.revision)).all()) == {ids[0]: 1, ids[1]: 2}
        assert list(conn.scalars(select(note_tags.c.note_id))) == [ids[1]]


def test_tag_created_inside_failed_savepoint_is_not_reused(client, db, monkeypatch, sql_calls):
    from app.core.errors import Problem
    from app.infrastructure.schema import events
    from app.modules.catalog.schema import tags
    from app.modules.notes import editing

    rows = [post(client, "/notes", title=str(i)).json()["data"] for i in range(3)]
    selected = {r["id"]: r["revision"] for r in rows}
    lid = rows[0]["library_id"]
    batch = post(client, "/notes/batch-preview", action="add", library_id=lid,
                 selected=selected, target="共享").json()["data"]
    write = editing.amend
    compute = editing.metadata_delta
    attempts = {}

    def track(row, values, **kwargs):
        delta = compute(row, values, **kwargs)
        attempts[row["id"]], = delta["tag_ids"][1]
        return delta

    def fail_first(tx, row, values, add, remove, **kwargs):
        changed = write(tx, row, values, add, remove, **kwargs)
        if len(attempts) == 1:
            raise Problem("REVISION_CONFLICT", "trigger rollback")
        return changed

    monkeypatch.setattr(editing, "metadata_delta", track)
    monkeypatch.setattr(editing, "amend", fail_first)
    op = uid()
    args = dict(operation_id=op, library_id=lid, batch_id=batch["batch_id"], note_ids=list(selected))
    sql_calls.clear()
    result = post(client, "/notes/batch", **args).json()["data"]
    assert sum("tags.name_key_hash =" in q for q in sql_calls) == 1
    assert post(client, "/notes/batch", **args).json()["data"] == result
    failed, second, third = attempts
    assert result["items"] == {failed: "REVISION_CONFLICT", second: "success", third: "success"}
    assert attempts[failed] != attempts[second] == attempts[third]
    with db.engine.connect() as conn:
        assert list(conn.scalars(select(tags.c.id))) == [attempts[second]]
        assert dict(conn.execute(select(note_tags.c.note_id, note_tags.c.tag_id)).all()) == {
            second: attempts[second], third: attempts[third]}
        audit = conn.execute(select(events.c.entity_id, events.c.delta).where(events.c.operation_id == op))
        assert dict(audit.all()) == {
            nid: {"tag_ids": [[], [attempts[nid]]], "batch_id": batch["batch_id"]}
            for nid in [second, third]}
    assert client.get("/api/v1/notes/" + failed).json()["data"]["revision"] == "1"


def test_trash_checks_current_links_once_for_the_whole_selection(client, db, sql_calls):
    reads = []
    for size in (2, 12):
        rows = [post(client, "/notes", title=str(i), markdown=f"keep-{i}").json()["data"]
                for i in range(size)]
        selected = {r["id"]: r["revision"] for r in rows}
        lid, first = rows[0]["library_id"], rows[0]["id"]
        post(client, "/notes", markdown=f"[already](note:{first})")
        sql_calls.clear()
        batch = post(client, "/notes/batch-preview", action="trash", library_id=lid,
                     selected=selected).json()["data"]
        preview_reads = sum(s.startswith("SELECT") for s in sql_calls)
        assert {k: v["backlinks"] for k, v in batch["impacts"].items()} == {
            nid: int(nid == first) for nid in selected}
        post(client, "/notes", markdown=f"[late](note:{first})")
        args = dict(operation_id=uid(), library_id=lid, batch_id=batch["batch_id"], note_ids=list(selected))
        sql_calls.clear()
        result = post(client, "/notes/batch", **args).json()["data"]
        reads.append((preview_reads, sum(s.startswith("SELECT") for s in sql_calls)))
        assert result["items"] == {nid: "PREVIEW_CHANGED" if nid == first else "success" for nid in selected}
        assert post(client, "/notes/batch", **args).json()["data"] == result
        with db.engine.connect() as conn:
            stored = {n.id: (n.markdown, n.state, n.trash_group_id) for n in conn.execute(
                select(notes).where(notes.c.id.in_(selected)))}
        assert stored == {r["id"]: (r["markdown"], "trashed", r["id"]) if i
                          else (r["markdown"], "active", None) for i, r in enumerate(rows)}
    assert reads[0] == reads[1]


def test_batch_records_sorted_visible_tag_ids_and_preserves_unrelated_links(client, db):
    from app.core.types import name_parts
    from app.infrastructure.schema import events
    from app.modules.catalog.schema import tags

    row = post(client, "/notes", title="原文").json()["data"]
    lid, nid, foreign = row["library_id"], row["id"], uid()
    a, b, c, other, lost = sorted(uid() for _ in range(5))
    with db.engine.begin() as conn:
        for tid, owner in [(a, lid), (b, lid), (c, lid), (other, foreign)]:
            name, key, hashed = name_parts(tid)
            conn.execute(tags.insert().values(id=tid, revision=1, library_id=owner,
                                             name=name, name_key=key, name_key_hash=hashed))
        conn.execute(note_tags.insert(), [dict(library_id=foreign if tid == c else lid, note_id=nid, tag_id=tid)
                                          for tid in (lost, other, c, a, b)])
    preview = post(client, "/notes/batch-preview", library_id=lid, action="remove",
                   selected={nid: "1"}, target=b).json()["data"]
    bid, op = preview["batch_id"], uid()
    assert post(client, "/notes/batch", library_id=lid, batch_id=bid, note_ids=[nid],
                operation_id=op).json()["data"]["items"] == {nid: "success"}
    with db.engine.connect() as conn:
        assert conn.scalar(select(events.c.delta).where(events.c.operation_id == op)) == {
            "tag_ids": [[a, b, c], [a, c]], "batch_id": bid,
        }
        assert dict(conn.execute(select(note_tags.c.tag_id, note_tags.c.library_id)).all()) == {
            a: lid, c: foreign, other: lid, lost: lid,
        }


def test_existing_tag_batch_keeps_rejected_item_unchanged_across_chunks(client, db, monkeypatch, sql_calls):
    from app.core.errors import Problem
    from app.infrastructure.schema import changes, events
    from app.modules.notes import editing

    original = post(client, "/notes", title="keep", markdown="body").json()["data"]
    lid = original["library_id"]
    tagged = client.patch("/api/v1/notes/" + original["id"] + "/metadata", json=dict(
        library_id=lid, library_epoch=client.epoch, edit_token=original["edit_token"],
        expected_revision="1", operation_id=uid(), new_tag_names=["Keep", "Add"])).json()["data"]
    keep, add = tagged["tag_ids"]
    name = tagged["tags"][1]
    ids = [uid() for _ in range(260)]
    with db.engine.begin() as conn:
        row = conn.execute(select(notes).where(notes.c.id == original["id"])).mappings().one()
        conn.execute(notes.insert(), [dict(row, id=nid, revision=1) for nid in ids])
        conn.execute(note_tags.insert(), [dict(note_id=nid, library_id=lid, tag_id=keep) for nid in ids])
    selected = dict.fromkeys(ids, "1")
    selected[original["id"]] = tagged["revision"]
    batch = post(client, "/notes/batch-preview", library_id=lid, selected=selected,
                 action="add", target=" " + name.upper()).json()["data"]
    assert batch["skipped"] == [original["id"]]
    rejected = ids[133]
    compute = editing.metadata_delta

    def check(row, values, **kwargs):
        if row["id"] == rejected:
            raise Problem("REVISION_CONFLICT", "reject this change")
        return compute(row, values, **kwargs)

    monkeypatch.setattr(editing, "metadata_delta", check)
    with db.engine.connect() as conn:
        start = conn.scalar(select(changes.c.seq).order_by(changes.c.seq.desc()).limit(1))
    cmd = dict(library_id=lid, batch_id=batch["batch_id"], note_ids=ids, operation_id=uid())
    sql_calls.clear()
    result = post(client, "/notes/batch", **cmd).json()["data"]
    assert result["items"] == {nid: "REVISION_CONFLICT" if nid == rejected else "success" for nid in ids}
    assert sum(stmt.startswith("UPDATE notes SET") for stmt in sql_calls) == 2
    assert not any("tags.name " in stmt for stmt in sql_calls if "note_tags" in stmt)
    assert post(client, "/notes/batch", **cmd).json()["data"] == result
    assert post(client, "/notes/batch", **dict(cmd, operation_id=uid())).json()["data"] == result

    updated = set(ids) - {rejected}
    with db.engine.connect() as conn:
        assert set(conn.scalars(select(note_tags.c.note_id).where(note_tags.c.tag_id == add))) == (
            updated | {original["id"]})
        assert set(conn.scalars(select(note_tags.c.note_id).where(note_tags.c.tag_id == keep))) == set(selected)
        assert dict(conn.execute(select(notes.c.id, notes.c.revision)).all()) == {
            nid: 1 if nid == rejected else 2 for nid in selected}
        audit = conn.execute(select(events.c.entity_id, events.c.delta).where(events.c.operation_id == cmd["operation_id"]))
        assert dict(audit.all()) == dict.fromkeys(updated, {
            "tag_ids": [[keep], sorted([keep, add])], "batch_id": batch["batch_id"]})
        stream = conn.execute(select(changes).where(changes.c.seq > start).order_by(changes.c.seq)).all()
        assert {item.entity_id for item in stream} == updated
        assert [item.seq for item in stream] == list(range(start + 1, start + len(updated) + 1))
