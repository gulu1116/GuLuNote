"""部署机离线迁移。确认绑定静止点，候选只在独立空间构建。"""

from contextlib import ExitStack
import json
import shutil
from uuid import UUID

from app import __version__
from app.core.errors import require
from app.core.types import uid, digest, now
from app.infrastructure.db import Database
from app.infrastructure.runtime_gate import atomic_json
from app.platform.files import durable_write, file_sha256
from app.modules import models
from .maintenance import maintenance, publish_backup
from .candidate import build, isolated, load, collection_hits
from .inventory import (
    HEAD,
    OLD,
    archive_report,
    capture_active,
    convert,
    difference,
    inventory,
    read_package,
    readback,
)
from .validation import valid


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def current(db, *, retain_files=True):
    models()
    with db.snapshot() as conn:
        valid(
            conn.exec_driver_sql("SELECT DATABASE()").scalar_one() == db.engine.url.database,
            "Database resolution mismatch",
        )
        return capture_active(conn, db, retain_files=retain_files)


def describe(db, snapshot, mode, source, preview_id):
    revision, tables, files = snapshot
    lib = tables["libraries"][0]
    head = tables["library_heads"][0]
    before = inventory(tables, files)
    manifest = digest(before)
    selected, expected = snapshot, before
    package = None
    if source:
        valid(source.is_file() and not source.is_symlink(), "Missing or linked package")
        package = file_sha256(source)
        selected = read_package(source, retain_files=False)
        valid(file_sha256(source) == package, "Package changed")
        expected = inventory(*selected[1:])
    conversions = {}
    if selected[0] != HEAD:
        conversions = difference(expected, inventory(convert(*selected[:2]), selected[2]))
    with db.engine.connect() as conn:
        server = conn.exec_driver_sql("SELECT @@server_uuid").scalar_one()
    result = dict(
        server_uuid=server,
        asset_device=str(db.asset_root.stat().st_dev),
        asset_root=str(db.asset_root.relative_to(db.config.root)),
        target_program=__version__,
        preview_id=preview_id,
        mode=mode,
        package=package,
        schema=revision,
        program="0.4.1" if revision == OLD else __version__,
        target_revision=HEAD,
        library_id=lib["id"],
        epoch=lib["epoch"],
        timezone=lib["timezone"],
        database=db.engine.url.database,
        active=db.gate.read_active(),
        write_seq=head.get("write_seq", head["last_change_seq"]),
        manifest=manifest,
        target_manifest=digest(expected) if source else manifest,
        counts={name: len(items) for name, items in expected.items()},
        archives=archive_report(selected[1]),
        impact=difference(before, expected) if source else {},
        conversions=conversions,
        invalidates=["sessions", "receipts", "execution grants", "old jobs"],
        warning="Sync or export all browser drafts. Record unreachable devices before continuing.",
        recovery="backups/" + preview_id + "/before.zip",
    )
    program = getattr(db, "trial_program", None)
    if program:
        result.update(program=program.identity["version"], source_build=program.identity,
                      target_build=program.target)
    if mode == "rollback":
        old = read(db.config.root / "runtime/restore-journal.json")
        valid(
            old["phase"] == "released"
            and old["new"] == result["active"]
            and old["protected"] == package,
            "No verified rollback source",
        )
        baseline = db.config.root / "backups" / old["id"] / "baseline.json"
        original = read(baseline)
        valid(digest(original) == old["baseline"], "Damaged baseline")
        result["delta"] = difference(original, before)
        result["unrepresentable"] = [
            "business_events",
            "library_history_epochs",
            "authorization_version",
            "first_write_seq",
            "write_seq",
        ]
    result["confirmation"] = digest(result)
    return result


def preview(db, mode, source=None):
    valid(
        mode in ("upgrade", "restore", "rollback") and bool(source) == (mode != "upgrade"),
        "Choose upgrade, restore or rollback",
    )
    db.gate.check()
    preview_id = uid()
    snapshot = current(db, retain_files=False)
    report = describe(db, snapshot, mode, source, preview_id)
    report["free_bytes"] = shutil.disk_usage(db.config.root).free
    report["required_bytes"] = space(snapshot, source)
    return report


def space(snapshot, source):
    size = len(json.dumps(snapshot[1], ensure_ascii=False).encode())
    # capture() verified each ready size even if we kept just the fingerprints.
    size += sum(a["bytes"] for a in snapshot[1]["assets"] if a["state"] == "ready")
    return 8 * size + (source.stat().st_size * 4 if source else 0)


def probe(config, target, baseline=None):
    with Database(config) as db:
        valid(db.gate.read_active() == target, "Unexpected active suite")
        db.verify()
        if baseline:
            report = inventory(*current(db, retain_files=False)[1:])
            valid(digest(report) == baseline, "Cutover baseline mismatch")


def prepare(db, report, confirmation, *, candidate, trial, source=None, resume=False):
    preview_id = report["preview_id"]
    valid(
        str(UUID(preview_id)) == preview_id and candidate.casefold() != trial.casefold(),
        "Invalid target",
    )
    db.gate.check()
    valid(confirmation == report["confirmation"], "Explicit preview confirmation required")
    valid(
        report["mode"] in ("upgrade", "restore", "rollback")
        and bool(source) == (report["mode"] != "upgrade"),
        "Operation mismatch",
    )
    directory = db.config.root / "backups" / preview_id
    valid(directory.exists() == resume and directory.resolve() == directory, "Preview already used")
    with maintenance(db, "cutover", {"id": preview_id, "old": db.gate.original}):
        valid(
            db.gate.read_active() == db.gate.original and directory.exists() == resume,
            "Stale runtime",
        )
        snapshot = current(db, retain_files=not resume)
        valid(
            shutil.disk_usage(db.config.root).free >= space(snapshot, source), "Insufficient space"
        )
        if not resume:
            directory.mkdir(mode=0o700)
        staged = directory / "input.zip" if source else None
        if source:
            valid(not source.is_symlink(), "Linked input")
            if not resume:
                durable_write(staged, source.read_bytes())
                staged.chmod(0o400)
            valid(file_sha256(source) == report["package"], "Source package replaced")
        bound = describe(db, snapshot, report["mode"], staged, preview_id)
        valid(bound["confirmation"] == confirmation, "Refresh the maintenance preview")
        protection = directory / "before.zip"
        if resume:
            record = read(directory / "journal.json")
            valid(
                record["phase"] == "building"
                and record["trial"] == trial
                and record["new"]["db_schema"] == candidate
                and record["old"] == db.gate.original
                and record["source"] == bound["manifest"]
                and read(directory / "preview.json") == bound
                and record["protected"] == file_sha256(protection)
                and (directory / "interrupted.json").is_file(),
                "Cannot resume this candidate",
            )
        else:
            atomic_json(directory / "preview.json", bound)
            record = dict(
                id=preview_id,
                phase="protecting",
                old=db.gate.original,
                source=bound["manifest"],
                revision=snapshot[0],
                program=bound["program"],
                mode=bound["mode"],
            )
            atomic_json(directory / "journal.json", record)
            publish_backup(snapshot, protection, program=bound["program"])
            record.update(protected=file_sha256(protection), trial=trial)
        del snapshot
        protected = read_package(protection)
        with isolated(db, trial) as engine:
            trial_root = directory / "trial-originals"
            program = getattr(db, "trial_program", None)
            load(engine, protected, trial_root, directory / "trial", resume=resume, program=program)
            if program:
                record.update(source_build=program.identity,
                              trial_readback=program.compare(engine, protected, directory))
            at = now()
            with engine.connect() as conn:
                expected_hits = collection_hits(conn, protected[1], at)
        selected = read_package(staged) if staged else protected
        del protected
        if resume:
            target = record["new"]
        else:
            target = dict(
                generation=uid(),
                db_schema=candidate,
                library_id=selected[1]["libraries"][0]["id"],
                epoch=uid(),
                revision=HEAD,
                version=__version__,
                cutover=preview_id,
            )
            if program:
                target["build"] = program.target
            target["asset_root"] = "stores/" + target["generation"] + "/attachments"
            record.update(phase="building", new=target)
            atomic_json(directory / "journal.json", record)
        baseline, hits = build(db, selected, target, directory, at=at, resume=resume)
        valid(target["server_uuid"] == bound["server_uuid"], "Unexpected candidate server")
        if not staged:
            valid(hits == expected_hits, "Saved collection membership changed")
        atomic_json(directory / "baseline.json", baseline)
        atomic_json(
            directory / "transformations.json", difference(inventory(*selected[1:]), baseline)
        )
        valid(bound["manifest"] == digest(inventory(*current(db, retain_files=False)[1:])), "Source changed")
        if source:
            valid(file_sha256(source) == bound["package"], "Source package replaced")
        record.update(baseline=digest(baseline))
        if bound["mode"] == "rollback":
            atomic_json(directory / "delta.json", bound["delta"])
            record.update(phase="preserved", delta=digest(bound["delta"]), package=bound["package"])
            atomic_json(directory / "journal.json", record)
            return {**record, "preservation_confirmation": digest(record)}
        return switch(db, record, directory)


def package_inventory(path):
    return inventory(*read_package(path, retain_files=False)[1:])


def switch(db, record, directory):
    program = getattr(db, "trial_program", None)
    if program:
        program.verify()
        valid(record.get("source_build") == program.identity
              and record["new"].get("build") == program.target
              and record.get("trial_readback") == digest(package_inventory(directory / "before.zip")),
              "Unverified original build or trial")
    record["phase"] = "switching"
    atomic_json(directory / "journal.json", record)
    atomic_json(db.gate.journal, record)
    atomic_json(db.gate.active, record["new"])
    probe(db.config, record["new"], record["baseline"])
    record["phase"] = "verified"
    atomic_json(db.gate.journal, record)
    return record


def confirm_rollback(db, preview_id, confirmation):
    """保全和试恢复完成后再核部署机确认，期间任何变化均须重新预览。"""
    valid(str(UUID(preview_id)) == preview_id, "Invalid preview")
    directory = db.config.root / "backups" / preview_id
    record = read(directory / "journal.json")
    valid(
        record["id"] == preview_id
        and record["phase"] == "preserved"
        and record["mode"] == "rollback"
        and digest(record) == confirmation,
        "Confirm preserved data and rollback effects",
    )
    db.gate.check()
    with maintenance(db, "cutover", {"id": preview_id, "old": db.gate.original}):
        valid(read(directory / "journal.json") == record, "Rollback confirmation changed")
        valid(db.gate.read_active() == record["old"] == db.gate.original, "Source changed")
        snapshot = current(db, retain_files=False)
        if record["source"] == digest(inventory(*snapshot[1:])):
            return finish_rollback(db, record, directory)
        invalidate_rollback(db, directory, snapshot)
    # 先持久化作废并正常退出维护，再向调用方报告过期。
    valid(False, "Source changed")


def invalidate_rollback(db, directory, snapshot):
    """仅持有实例锁和写锁且原套仍在放写时，作废未切换的保全确认。"""
    path = directory / "journal.json"
    pending = read(path)
    before = read(directory / "preview.json")
    released = read(db.gate.journal)
    active = db.gate.original
    valid(
        pending["mode"] == before["mode"] == "rollback"
        and pending["phase"] in {"preserved", "invalidated"}
        and pending["id"] == before["preview_id"] == directory.name
        and pending["source"] == before["manifest"]
        and pending["old"] == before["active"] == active == db.gate.read_active()
        and released["phase"] == "released"
        and released["new"] == active
        and released["id"] == active["cutover"] != pending["id"]
        and released == read(directory.parent / released["id"] / "journal.json")
        and snapshot[1]["library_heads"][0]["write_seq"] > before["write_seq"],
        "Cannot prove original suite is still active",
    )
    if pending["phase"] == "preserved":
        atomic_json(path, {**pending, "phase": "invalidated", "reason": "source_changed"})


def finish_rollback(db, record, directory):
    valid(digest(read(directory / "delta.json")) == record["delta"], "Delta changed")
    retained = directory / "before.zip"
    valid(
        file_sha256(retained) == record["protected"]
        and file_sha256(directory / "input.zip") == record["package"],
        "Protected package changed",
    )
    with isolated(db, record["trial"]) as trial, trial.connect() as conn:
        actual = readback(conn, directory / "trial-originals")
        valid(actual == package_inventory(retained), "Trial changed")
    target = record["new"]
    with isolated(db, target["db_schema"]) as engine, engine.connect() as conn:
        actual = readback(conn, db.config.root / target["asset_root"])
        valid(digest(actual) == record["baseline"], "Candidate changed")
    return switch(db, record, directory)


def release(db, preview_id):
    # 仅隔离演练，P01 合流验收前不允许开启真实旧库写入。
    require(
        db.config.mode == "test"
        and "test" in db.config.root.parts
        and db.engine.url.database.startswith("gulunote_test_"),
        "MAINTENANCE",
        "Integrated acceptance required before live writes",
        423,
    )
    path = db.config.root / "runtime/restore-journal.json"
    with maintenance(db, "release", {"id": preview_id}):
        record = read(path)
        valid(record["id"] == preview_id and record["phase"] == "verified", "No verified cutover")
        probe(db.config, record["new"], record["baseline"])
        record["phase"] = "released"
        atomic_json(path, record)
        atomic_json(db.config.root / "backups" / preview_id / "journal.json", record)


def recover(config, intent, *, source_factory=None):
    """调用者持有实例锁。未替换指针则核对原套，已替换时绝不自动回切。"""
    valid(intent["operation"] in {"cutover", "release"}, "Inspect legacy restore journal")
    with ExitStack() as connections:
        db = connections.enter_context(Database(config))
        path = config.root / "runtime/restore-journal.json"
        record = read(path) if path.exists() else {}
        if intent["operation"] == "cutover" and db.gate.original == intent["old"]:
            directory = config.root / "backups" / intent["id"]
            if source_factory:
                connections.close()
                db = connections.enter_context(source_factory(config))
            snapshot = current(db, retain_files=False)
            if (directory / "preview.json").exists():
                before = read(directory / "preview.json")
                if digest(inventory(*snapshot[1:])) != before["manifest"]:
                    invalidate_rollback(db, directory, snapshot)
            else:
                valid(not (directory / "journal.json").exists(), "Missing preview")
            if record.get("id") == intent["id"]:
                valid(record["phase"] == "switching", "Unknown write state")
                previous = db.gate.original.get("cutover")
                if previous:
                    atomic_json(path, read(config.root / "backups" / previous / "journal.json"))
                else:
                    atomic_json(path, {**record, "phase": "aborted"})
            atomic_json(directory / "interrupted.json", {"decision": "retain original"})
        else:
            valid(
                record.get("id") == intent["id"]
                and record["phase"] in {"switching", "verified", "released"},
                "Missing activation evidence",
            )
            probe(
                config, record["new"], None if record["phase"] == "released" else record["baseline"]
            )
            if record["phase"] == "switching":
                atomic_json(path, {**record, "phase": "verified"})
            if record["phase"] == "released":
                atomic_json(config.root / "backups" / record["id"] / "journal.json", record)
        db.gate.intent.unlink()
