"""Offline same-build rehearsal on a seeded, isolated test stack. Never activate it."""

import argparse
import json
from pathlib import Path
import re
import subprocess
from uuid import UUID, uuid4


def rehearse(trial, preview_id=None, confirm=None):
    from sqlalchemy import inspect
    from app import __version__
    from app.core.config import Config
    from app.core.types import digest
    from app.infrastructure.db import Database
    from app.modules.transfer.archive import unpack, verify
    from app.supervisor.backup import backup, maintenance
    from app.supervisor.candidate import isolated, load
    from app.supervisor.cutover import current, describe, preview
    from app.supervisor.inventory import HEAD, capture, inventory, read_package, strip_authority
    from app.supervisor.validation import valid
    from sqlalchemy.engine import make_url

    config = Config.load()
    source = make_url(config.db_url).database or ""
    valid(config.mode == "test" and "test" in config.root.parts, "Use an isolated test root")
    valid(source.startswith("gulunote_test_") and trial != source, "Unexpected source")
    valid(re.fullmatch(r"gulunote_test_[a-z0-9_]{1,50}", trial), "Unexpected trial name")
    valid(bool(confirm) == bool(preview_id), "Supply both preview ID and confirmation")
    if preview_id:
        valid(str(UUID(preview_id)) == preview_id, "Invalid preview ID")
    db = Database(config)
    try:
        db.gate.check()
        db.verify()
        active = db.gate.read_active()
        with isolated(db, trial) as engine:
            valid(not inspect(engine).get_table_names(), "Trial must be empty")
        directory = config.root / "backups"
        package = directory / (trial + ".zip")
        if not preview_id:
            valid(not package.exists(), "Choose a fresh trial name")
            backup(db, package)
            report = preview(db, "restore", package)
        else:
            valid(package.is_file() and not package.is_symlink(), "Missing preservation copy")
            report = describe(db, current(db), "restore", package, preview_id)
            valid(report["confirmation"] == confirm, "Source or confirmation changed")

        manifest = verify(unpack(package), "gulunote-backup")
        valid(manifest["app_version"] == __version__, "Use the matching source program")
        revision, tables, files = snapshot = read_package(package)
        valid(revision == HEAD == report["schema"], "Expected the current schema")
        valid(tables["notes"] and tables["tasks"] and files, "Seed notes, tasks and originals")
        expected = inventory(tables, files)
        valid(digest(expected) == report["target_manifest"], "Backup changed")
        work = directory / report["preview_id"]
        # Keep the signed cutover plan intact. Rehearsal uses its own preservation copy.
        locations = dict(
            source_database=db.engine.url.database,
            source_originals=db.asset_root.relative_to(config.root).as_posix(),
            preservation_path=package.relative_to(config.root).as_posix(),
            sha256=report["package"],
            trial_originals=(work / "originals").relative_to(config.root).as_posix(),
            planned_cutover_recovery=report["recovery"],
        )
        if not preview_id:
            return dict(phase="preview", trial=trial, report=report, **locations)

        valid(work.resolve() == work and not work.exists(), "Choose a fresh preview")
        with maintenance(db, "backup"):
            before = current(db)
            valid(describe(db, before, "restore", package, preview_id) == report, "Stale preview")
            strip_authority(before[1])
            valid(inventory(*before[1:]) == expected, "Preservation mismatch")
            with isolated(db, trial) as engine:
                load(engine, snapshot, work / "originals", work / "checkpoints")
                with engine.connect() as conn:
                    actual, rows, originals = capture(conn, work / "originals")
                valid(actual == revision and inventory(rows, originals) == expected,
                      "Trial IDs, content or originals differ")
            valid(db.gate.read_active() == active, "Active pointer changed")
            valid(describe(db, current(db), "restore", package, preview_id) == report,
                  "Source changed during rehearsal")
        return dict(phase="trial_verified", trial=trial, preview_id=preview_id,
                    version=__version__, schema=revision, **locations,
                    manifest=digest(expected), counts=report["counts"], pointer_unchanged=True)
    finally:
        db.engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("env-file", "override", "project", "evidence", "trial"):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--preview-id")
    parser.add_argument("--confirm")
    args = parser.parse_args()
    if not args.project.startswith("gulunote-") or "acceptance" not in args.project:
        parser.error("Use a dedicated acceptance project")
    if bool(args.preview_id) != bool(args.confirm):
        parser.error("Pass --preview-id and --confirm together")
    out = Path(args.evidence)
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    dc = ["docker", "compose", "--env-file", args.env_file, "-p", args.project,
          "-f", "deploy/compose.yaml", "-f", args.override]
    # The operator stops writers first. Do not start dependencies, change grants or restart.
    code = ("import json,sys; from scripts.compose_backup_acceptance import rehearse; "
            "print(json.dumps(rehearse(*json.load(sys.stdin))))")
    result = subprocess.run(
        [*dc, "run", "--rm", "--no-deps", "--pull", "never", "-T", "app", "python", "-c", code],
        input=json.dumps([args.trial, args.preview_id, args.confirm]),
        text=True, stdout=subprocess.PIPE, check=True,
    )
    data = json.loads(result.stdout)
    path = out / (data["phase"] + "-" + str(uuid4()) + ".json")
    with path.open("x") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
    print(path)


if __name__ == "__main__":
    main()
