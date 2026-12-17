"""显式许可已验真的安装版套件。调用方持有启动器、实例和写锁。"""

import hashlib
import re
from uuid import UUID

from app import __version__
from app.core.types import digest
from app.infrastructure.runtime_gate import atomic_json
from app.supervisor.cutover import read
from app.supervisor.inventory import HEAD, valid
from .build_identity import fingerprint, trial_identity
from .retrieval import retrieve
from . import trial


def release(config, db, identity, confirmation, request_path):
    gate = db.gate
    valid(str(UUID(identity)) == identity and not gate.intent.exists(), "Pending maintenance")
    valid(trial.disconnected(), "Disconnect network adapters before release")
    record = read(gate.journal)
    target = gate.read_active()
    directory = config.library / "backups" / identity
    journal = directory / "journal.json"
    slot = config.bundle.parent
    valid(record["id"] == identity == target.get("cutover")
          and gate.original == target == record["new"]
          and target["build"] == slot.name and directory.resolve() == directory,
          "Activation changed")
    receipt = dict(id=identity, phase="released", new=target)
    if record["phase"] == "released":
        # 只读回执，即使已有首写也不重写许可或基线。
        valid(confirmation and digest(confirmation) == record.get("release_receipt")
              and read(journal) == record, "No matching release receipt")
        db.verify()
        return receipt

    # 取回预检核对活动库首写、水位、基线、原套、保全包和试恢复，不执行导出。
    checked = retrieve(db, identity, None)
    before = read(directory / "preview.json")
    request = read(request_path)
    report = request["preview"]
    valid(request["candidate"] == target["db_schema"] and request["trial"] == record["trial"]
          and before == {k: v for k, v in report.items() if k not in ("free_bytes", "required_bytes")}
          and before["confirmation"] == digest({k: v for k, v in before.items() if k != "confirmation"}),
          "Original preview changed")
    if before["package"]:
        package = directory / "input.zip"
        valid(package.resolve() == package
              and hashlib.sha256(package.read_bytes()).hexdigest() == before["package"], "Input changed")
    if record["mode"] == "rollback":
        valid(digest(read(directory / "delta.json")) == record["delta"] == digest(before["delta"]),
              "Delta changed")
    values = config.values
    source = record["source_build"]
    name = values.get("active_build", values["active_version"])
    valid(values["active_version"] == source["version"]
          and re.fullmatch(re.escape(source["version"]) + r"(-b[0-9a-f]{32})?", name)
          and read(config.path) == values, "Original slot changed")
    payload = config.bundle / "payload-manifest.json"
    target_build = fingerprint(slot)
    manifest = hashlib.sha256(payload.read_bytes()).hexdigest()
    valid(target_build["version"] == __version__ and target_build["schema"] == HEAD
          and slot.name == __version__ + "-b" + target_build["cli"][:16] + manifest[:16]
          and before["target_build"] == slot.name, "Target build changed")
    previous = slot.parent / name
    actual, approved = trial_identity(previous, read(payload).get("trial_builds", []))
    valid((approved or previous == slot) and actual == source == before["source_build"]
          and record["trial_readback"] == record["source"], "Original build or trial changed")
    preview = dict(id=identity, phase="verified", mode=record["mode"], new=target,
                   source_build=actual, target_build=target_build, protected=record["protected"],
                   baseline=record["baseline"])
    token = digest(["release", preview, checked["confirmation"], request, values])
    if confirmation is None:
        return {**preview, "confirmation": token}
    valid(confirmation == token and read(gate.journal) == record and gate.read_active() == target
          and read(journal) == {**record, "phase": "switching"}
          and read(request_path) == request and read(config.path) == values
          and not gate.intent.exists() and trial.disconnected(), "Refresh the release preview")
    # 先记意图，沿用切换恢复入口。运行日志先落盘，副本落盘后才清除停写标记。
    atomic_json(gate.intent, {"operation": "release", "id": identity})
    issued = {**record, "phase": "released", "release_receipt": digest(token)}
    atomic_json(gate.journal, issued)
    atomic_json(journal, issued)
    gate.intent.unlink()
    return receipt
