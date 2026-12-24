"""只读核验未放写套件。导出在私有新目录完成，不改变活动指针或许可。"""

import errno
import hashlib
import os
from uuid import UUID

from app.core.types import digest, uid
from app.modules.transfer.archive import sha
from app.platform.files import durable_replace, durable_write, restrict_private_path
from app.supervisor.candidate import isolated
from app.supervisor.cutover import current, read
from app.supervisor.inventory import capture, inventory, read_package, valid


def retrieve(db, identity, confirmation, *, for_release=False):
    # Caller holds launcher, instance and write locks.
    gate = db.gate
    root = db.config.root
    valid(str(UUID(identity)) == identity and not gate.intent.exists(), "Pending maintenance")
    directory = root / "backups" / identity
    valid(directory.resolve() == directory, "Unsafe recovery path")
    record = read(gate.journal)
    target = gate.read_active()
    valid(
        record["id"] == identity == target.get("cutover")
        and record["phase"] == "verified"
        and record["new"] == target == gate.original
        and read(directory / "journal.json") == {**record, "phase": "switching"},
        "Cannot verify pending activation",
    )
    db.verify()
    _, data, files = current(db)
    head = data["library_heads"][0]
    valid(
        head["first_write_seq"] is None and head["write_seq"] == target["watermark"]
        and digest(inventory(data, files)) == record["baseline"]
        and digest(read(directory / "baseline.json")) == record["baseline"],
        "Uncertain writes after verification",
    )

    before = read(directory / "preview.json")
    originals = root / before["asset_root"]
    valid(
        before["preview_id"] == identity and before["active"] == record["old"]
        and before["mode"] == record["mode"] and before["manifest"] == record["source"]
        and before["server_uuid"] == target["server_uuid"]
        and originals.resolve() == originals and originals.is_relative_to(root)
        and str(originals.stat().st_dev) == before["asset_device"]
        and record["trial"] != before["database"],
        "Unverified original suite",
    )
    with isolated(db, before["database"]) as engine, engine.connect() as conn:
        original = capture(conn, originals)
        valid(digest(inventory(*original[1:])) == record["source"], "Original changed")
    package = directory / "before.zip"
    valid(package.resolve() == package and sha(package.read_bytes()) == record["protected"],
          "Protection package changed")
    protected = read_package(package)
    trial_root = directory / "trial-originals"
    valid(trial_root.resolve() == trial_root, "Unsafe trial originals")
    with isolated(db, record["trial"]) as trial, trial.connect() as conn:
        actual = capture(conn, trial_root)
        valid(actual == protected, "Trial changed")
        if for_release:
            # 原库含有回执等授权信息，试恢复回读应匹配已剥离授权的保全包。
            valid(record["trial_readback"] == digest(inventory(*actual[1:])), "Trial readback changed")
    result = dict(
        id=identity, phase="verified", mode=record["mode"], confirmation=digest(record),
        candidate_notes=[{k: r[k] for k in ("id", "title", "markdown")} for r in data["notes"]],
        protected_notes=[{k: r[k] for k in ("id", "title", "markdown")} for r in protected[1]["notes"]],
        originals={k: sha(v) for k, v in protected[2].items()},
    )
    if confirmation is None:
        return result
    valid(confirmation == result["confirmation"], "Confirm the checked protection package")
    blob = package.read_bytes()
    valid(sha(blob) == record["protected"] and gate.read_active() == target
          and read(gate.journal) == record and not gate.intent.exists(), "Evidence changed")
    destination = publish(directory, result["protected_notes"], protected[2], blob)
    return dict(id=identity, phase="verified", retrieved=str(destination), sha256=record["protected"])


def publish(directory, notes, originals, package):
    # 同一父目录内发布。失败时保留本次现场，不清理其他尝试。
    token = uid()
    pending = directory / ("incomplete-retrieval-" + token)
    destination = directory / ("retrieved-" + token)
    expected = {}

    def write(name, data):
        expected[name] = sha(data)
        durable_write(pending / name, data)

    try:
        pending.mkdir(mode=0o700)
        restrict_private_path(pending)
        for note in notes:
            write(note["id"] + ".md", note["markdown"].encode("utf-8"))
        for name, content in originals.items():
            write(name, content)
        write("before.zip", package)
        for name, checksum in expected.items():
            with (pending / name).open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != checksum:
                    raise OSError(errno.EIO, "Retrieval verification failed")
        if os.path.lexists(destination):
            raise FileExistsError(destination)
        durable_replace(pending, destination)
    except (OSError, KeyboardInterrupt) as error:
        reason = "空间不足" if getattr(error, "errno", None) == errno.ENOSPC else "写入或核验中断"
        # 父目录刷盘失败时，改名可能已经完成。
        location = destination if not pending.exists() and destination.exists() else pending
        raise RuntimeError(f"{reason}，未确认取回完成。请检查 {location}，保留原包后重新取回。") from error
    return destination
