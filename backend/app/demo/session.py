"""Offline import and guarded rollback, shared by native and installed versions."""

import json
from contextlib import closing
import sys
from uuid import uuid4
from app.infrastructure.db import Database
from app.infrastructure.runtime_gate import atomic_json
from app.platform.locks import try_exclusive


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def snapshot(db):
    result = {}
    with db.cursor() as cur:
        cur.execute(
            "SELECT TABLE_NAME,COLUMN_NAME FROM information_schema.statistics WHERE table_schema=database() AND index_name='PRIMARY' ORDER BY TABLE_NAME,SEQ_IN_INDEX"
        )
        for table, col in cur.fetchall():
            result.setdefault(table, {"keys": [], "rows": {}})["keys"].append(col)
        cur.execute("SHOW TABLES")
        if set(result) != {r[0] for r in cur.fetchall()}:
            raise RuntimeError("存在无主键的表，无法安全清理")
        for table, entry in result.items():
            cur.execute(f"SELECT * FROM `{table}`")
            columns = [d[0] for d in cur.description]
            for row in cur.fetchall():
                item = dict(zip(columns, row))
                key = json.dumps([item[k] for k in entry["keys"]], default=str)
                entry["rows"][key] = item
    return json.loads(json.dumps(result, default=str))


def restore(db, before, current):
    if before.keys() != current.keys():
        raise RuntimeError("表结构已改变")
    for table, entry in before.items():
        live = current[table]
        if entry["keys"] != live["keys"]:
            raise RuntimeError("主键已改变")
        if entry["rows"]:
            with db.cursor() as cur:
                cur.execute(f"SELECT * FROM `{table}` LIMIT 0")
                cols = {d[0] for d in cur.description}
            if any(set(row) != cols for row in entry["rows"].values()):
                raise RuntimeError("字段已改变")
    with db.cursor() as cur:
        for table, entry in before.items():
            rows = current[table]["rows"]
            old = entry["rows"]
            where = " AND ".join(f"`{k}`=%s" for k in entry["keys"])
            extra = rows.keys() - old.keys()
            if extra:
                cur.executemany(
                    f"DELETE FROM `{table}` WHERE {where}", [json.loads(k) for k in extra]
                )
            for key, item in old.items():
                if rows.get(key) != item:
                    cols = ",".join(f"`{col}`" for col in item)
                    values = ",".join(["%s"] * len(item))
                    cur.execute(
                        f"REPLACE INTO `{table}` ({cols}) VALUES ({values})", tuple(item.values())
                    )
    if snapshot(db) != before:
        raise RuntimeError("恢复校验失败，已取消数据库提交")
    db.commit()


def files(app):
    root = app.config.root
    return {
        str(p.relative_to(root))
        for folder in (app.asset_root, root / "thumbnails")
        for p in folder.rglob("*")
        if p.is_file()
    }


def remove_assets(app, paths):
    root = app.config.root
    for rel in paths:
        path = root / rel
        if path.resolve() == path and any(
            path.is_relative_to(folder) for folder in (app.asset_root, root / "thumbnails")
        ):
            path.unlink(missing_ok=True)


def execute(cfg, url, action, work=None, library=None):
    if action not in ("start", "clean"):
        raise ValueError(action)
    with try_exclusive(cfg.root / "runtime/instance.lock") as owned, Database(cfg) as app:
        if not owned:
            raise RuntimeError("请先退出 GuLuNote 服务")
        app.gate.check()
        app.verify()
        lib = app.current_library()
        if library and library != lib["id"]:
            raise RuntimeError("不是指定的知识库")
        folder = work or cfg.root / "runtime/demo"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(app.engine.raw_connection()) as connection:
            return change(app, connection, folder, url, lib, action)


def preserve_changes(app, baseline, expected, current):
    from app.supervisor.inventory import capture_active
    from app.supervisor.maintenance import publish_backup

    # Never undo edits to pre-existing objects or restore missing originals.
    if baseline.keys() != current.keys():
        raise RuntimeError("库结构已改变，保留演示数据")
    for name, table in baseline.items():
        if name == "library_heads":
            continue
        for key in table["rows"]:
            if current[name]["rows"].get(key) != expected[name]["rows"].get(key):
                raise RuntimeError("原有数据已改变，已停止清理，请保留快照")
    if not sys.stdin or not sys.stdin.isatty():
        raise RuntimeError("检测到演示期间的写入，请在交互终端运行清理命令")
    answer = input(
        "演示后有额外写入。清理会撤销导入以来的所有新增与修改，包括新笔记。先保全当前库，再恢复导入前状态。输入 CLEAN 继续，回车取消："
    )
    if answer.strip() != "CLEAN":
        raise RuntimeError("已取消清理")
    target = app.config.root / "backups" / f"demo-{uuid4().hex}.zip"
    with app.snapshot() as conn:
        copy = capture_active(conn, app)
    publish_backup(copy, target)
    print("已保全演示结束时的数据", target, flush=True)


def change(app, db, folder, url, lib, action):
    before = folder / "before.json"
    after = folder / "after.json"
    if before.exists() != after.exists():
        raise RuntimeError("上次操作中断，请保留演示快照并核对")
    if after.exists():
        delta = read(after)
        if delta["library"] != lib["id"] or delta.get("epoch", lib["epoch"]) != lib["epoch"]:
            raise RuntimeError("演示快照与当前库不一致")
        if action == "start":
            return "演示数据已存在"
    elif action == "clean":
        return "没有待清理的演示数据"
    current = snapshot(db)
    db.rollback()
    if action == "clean":
        expected = delta["tables"]
        for key, head in expected["library_heads"]["rows"].items():
            if key in current["library_heads"]["rows"]:
                head["write_seq"] = current["library_heads"]["rows"][key]["write_seq"]
        baseline = read(before)
        if current != expected:
            preserve_changes(app, baseline, expected, current)
        restore(db, baseline, current)
        remove_assets(app, delta["assets"])
        after.unlink()
        before.unlink()
        return "演示数据已清理"
    if any(
        row["state"] in ("pending", "retry_wait", "running")
        for row in current["jobs"]["rows"].values()
    ):
        raise RuntimeError("请先在应用中等待后台任务完成")
    from .populate import inject

    old = files(app)
    atomic_json(before, current)
    try:
        inject(app.config, url, lib["timezone"])
        final = snapshot(db)
        atomic_json(
            after,
            dict(
                library=lib["id"], epoch=lib["epoch"], tables=final, assets=sorted(files(app) - old)
            ),
        )
    except BaseException:
        db.rollback()
        restore(db, current, snapshot(db))
        remove_assets(app, files(app) - old)
        before.unlink()
        raise
    return "演示数据已导入"
