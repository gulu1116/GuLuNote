"""Installed, keyboard-accessible offline maintenance. Never start business roles."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
from uuid import UUID

from app import __version__
from app.core.errors import Problem
from app.core.types import digest
from app.infrastructure.db import Database
from app.infrastructure.runtime_gate import atomic_json
from app.platform.presence import installed_runtime
from app.supervisor import cutover
from app.supervisor.backup import recover_maintenance
from app.supervisor.inventory import HEAD
from app.supervisor.validation import valid
from .config import DesktopConfig
from .lifecycle import Lifecycle, exclusive
from .resources import verify
from . import initialization
from .trial import SourceDatabase
from .upgrade import check_previous, connection_config, recover


@contextmanager
def offline_owner(runtime, action):
    with exclusive(runtime / "launcher.lock"), installed_runtime():
        marker = runtime / "offline.locked"
        atomic_json(marker, {"action": action})
        try:
            yield
        finally:
            marker.unlink(missing_ok=True)


def request_file(config, identity):
    valid(str(UUID(identity)) == identity, "Invalid preview")
    return config.root / "runtime/maintenance-requests" / (identity + ".json")


def status(config, request):
    report = request["preview"]
    identity = report["preview_id"]
    valid(str(UUID(identity)) == identity, "Invalid preview")
    directory = config.library / "backups" / identity
    runtime = config.library / "runtime"
    journal = directory / "journal.json"
    record = cutover.read(journal) if journal.exists() else {}
    active = runtime / "restore-journal.json"
    if active.exists():
        current = cutover.read(active)
        if current.get("id") == identity:
            record = current
    phase = record.get("phase", "allocated" if "candidate" in request else "preview")
    candidate = directory / "candidate"
    checkpoints = list(candidate.glob("*.json"))
    last = max(checkpoints, key=lambda p: p.stat().st_mtime_ns) if checkpoints else None
    result = dict(
        preview=report, source=request.get("source"), phase=phase,
        protection=str(directory / "before.zip"), protected=record.get("protected"),
        checkpoint=last.name if last else None, checkpoints=len(checkpoints),
        trial=str(directory / "trial-originals"), delta=str(directory / "delta.json"),
        trial_schema=request.get("trial"), candidate_schema=request.get("candidate"),
        suite=record.get("new"),
        can_resume=phase == "building" and (directory / "interrupted.json").is_file()
        and (candidate / "ready.json").exists() and not (candidate / "transforming.json").exists(),
    )
    if phase == "preserved":
        result["preservation_confirmation"] = digest(record)
    return result


def records(config):
    runtime = config.library / "runtime"
    paths = (config.root / "runtime/maintenance-requests").glob("*.json")
    result = {"requests": [status(config, cutover.read(p)) for p in sorted(paths)]}
    creation = initialization.journal(config)
    if creation.exists():
        result["initialization"] = cutover.read(creation)["phase"]
    for name in ("active", "maintenance", "maintenance-error", "restore-journal"):
        path = runtime / (name + ".json")
        if path.exists():
            result[name] = cutover.read(path)
    return result


def perform(config, mysql, db, action, identity, confirmation, source):
    if action in ("upgrade", "restore", "rollback"):
        if action == "rollback":
            released = cutover.read(db.gate.journal)
            previous = released["id"]
            valid(str(UUID(previous)) == previous, "Unknown rollback origin")
            source = config.library / "backups" / previous / "before.zip"
        if source:
            source = Path(source).absolute()
            if os.name == "nt":
                import win32file

                valid(not source.drive.startswith("\\") and win32file.GetDriveType(source.anchor) == 3,
                      "Choose a package on a local fixed drive")
            valid(source.resolve() == source, "Choose a local package without links")
        report = cutover.preview(db, action, source)
        path = request_file(config, report["preview_id"])
        valid(not path.exists(), "Duplicate preview")
        atomic_json(path, dict(preview=report, source=str(source) if source else None))
        return report

    path = request_file(config, identity)
    request = cutover.read(path)
    report = request["preview"]
    valid(report["preview_id"] == identity and report["target_program"] == __version__
          and report["target_revision"] == HEAD, "Preview belongs to another build")
    valid(report["source_build"] == db.trial_program.identity
          and report["target_build"] == db.trial_program.target, "Source or target build changed")
    db.trial_program.verify()
    if action == "confirm-rollback":
        return cutover.confirm_rollback(db, identity, confirmation)
    db.gate.check()
    valid(confirmation == report["confirmation"], "Explicit preview confirmation required")
    package = Path(request["source"]) if request["source"] else None
    # Recheck before allocating or resuming. prepare repeats this under both locks.
    fresh = cutover.describe(db, cutover.current(db, retain_files=False), report["mode"], package, identity)
    valid(fresh["confirmation"] == confirmation, "Refresh the maintenance preview")
    if action == "prepare":
        valid("candidate" not in request, "Preview already used")
        request["candidate"] = mysql.allocate(report["server_uuid"])
        atomic_json(path, request)
        request["trial"] = mysql.allocate(report["server_uuid"])
        atomic_json(path, request)
    else:
        valid(action == "resume" and status(config, request)["can_resume"],
              "Cannot resume. Check recovery and create a new preview.")
    return cutover.prepare(db, report, confirmation, candidate=request["candidate"],
                           trial=request["trial"], source=package, resume=action == "resume")


def execute(action, *, identity=None, confirmation=None, source=None):
    config = DesktopConfig()
    runtime = config.root / "runtime"
    if action == "records":
        # Read-only progress remains visible while the owner copies batches.
        return records(config)
    with offline_owner(runtime, action):
        manifest = verify(config, fresh=action == "release")
        valid(manifest["version"] == __version__ and manifest["schema_revision"] == HEAD,
              "Build and migration version mismatch")
        new = action == "initialize"
        recover(config, initializing=new)
        if new:
            valid(confirmation == "NEW", "Type NEW to create an empty library")
        elif action != "retrieve":
            check_previous(config, __version__)
        owner = Lifecycle(config)
        try:
            creating = new and initialization.begin(config, owner.mysql)
            owner.mysql.start(initialize_empty=creating)
            cfg = connection_config(config)
            if new:
                return initialization.complete(config, cfg, owner.mysql, creating)

            if action in {"demo-import", "demo-clean"}:
                from dataclasses import replace
                from app.demo.session import execute as demo
                from .upgrade import confirm

                confirm(config, version=__version__)
                valid(config.values["active_version"] == __version__, "请先完成安装版升级")
                cfg = replace(cfg, hosts=("127.0.0.1",), origins=(config.url,))
                result = demo(cfg, config.url, "start" if action == "demo-import" else "clean")
                return {"result": result, "url": config.url}

            def original(cfg):
                return SourceDatabase(cfg, config, owner.mysql)

            if action == "recover":
                with exclusive(cfg.root / "runtime/instance.lock"):
                    recover_maintenance(cfg, source_factory=original)
                return records(config)
            if action not in ("retrieve", "release"):
                with original(cfg) as db:
                    return perform(config, owner.mysql, db, action, identity, confirmation, source)
            with Database(cfg) as db:
                from .release import release
                from .retrieval import retrieve

                with (exclusive(cfg.root / "runtime/instance.lock"),
                      exclusive(cfg.root / "runtime/write.lock")):
                    if action == "release":
                        return release(config, db, identity, confirmation, request_file(config, identity))
                    return retrieve(db, identity, confirmation)
        finally:
            try:
                owner.mysql.stop()
            finally:
                owner.processes.close()


def show(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def explain(error):
    if isinstance(error, (Problem, RuntimeError)):
        return str(error)
    return type(error).__name__ + "，请核对路径、安装和维护记录。"


def menu():
    choices = {"1": "initialize", "2": "upgrade", "3": "restore", "4": "rollback",
               "5": "records", "6": "recover", "7": "resume", "8": "confirm-rollback",
               "9": "prepare", "10": "retrieve", "11": "release"}
    print("请退出应用，先同步或导出所有草稿并记录离线设备。未同步草稿不在备份中。")
    print("请断开外部网络。保留原套和保全包。verified 仅表示验真，未确认放写前保持停写。")
    while True:
        print("1 新建空库  2 升级预览  3 恢复预览  4 回退预览  5 记录及保全位置")
        print("6 中断后核验  7 续作  8 回退二次确认  9 重新打开预览并执行  10 只读核对及取回  11 核验并许可写入  0 退出")
        try:
            choice = input("选择编号，留空返回：").strip()
            if choice in ("", "0"):
                return
            action = choices.get(choice)
            if not action:
                continue
            if action == "initialize":
                if input("输入 NEW 确认新建空库或核验并完成上次新建：") == "NEW":
                    show(execute(action, confirmation="NEW"))
                continue
            if action in ("records", "recover"):
                show(execute(action))
                print("中断后先核验，can_resume 为 true 才能续作。其他失败请保留现场并重新预览。")
                continue
            if action in ("retrieve", "release"):
                record = execute("records").get("restore-journal", {})
                valid(record.get("phase") == "verified", "No verified activation")
                identity = record["id"]
                checked = execute(action, identity=identity)
                show(checked)
                confirmation = checked["confirmation"]
                if action == "release":
                    print("确认后允许前台及后台写入。下一次启动可能立即产生增量，回退须先保全。留空保持停写。")
                else:
                    print("确认后另存原套正文、原件及完整保全包。留空返回，保持停写。")
            elif action in ("upgrade", "restore", "rollback"):
                source = input("本机备份 ZIP 完整路径：").strip('" ') if action == "restore" else None
                if action == "restore" and not source:
                    continue
                report = execute(action, source=source)
                identity = report["preview_id"]
                show(report)
                action = "prepare"
                confirmation = report["confirmation"]
            else:
                identity = input("记录中的 preview_id：").strip()
                if not identity:
                    continue
                items = execute("records")["requests"]
                item = next((r for r in items if r["preview"]["preview_id"] == identity), None)
                valid(item is not None, "Unknown preview")
                show(item)
                if action == "confirm-rollback":
                    valid(item["phase"] == "preserved", "No preserved rollback")
                    print("核对保全包、增量和试恢复位置。退回后新增内容需从保全包找回。")
                    confirmation = item["preservation_confirmation"]
                else:
                    confirmation = item["preview"]["confirmation"]
            code = confirmation[-10:]
            if input(f"确认以上范围和影响请输入 {code}，留空取消：") == code:
                print("正在核验并处理。可在另一窗口运行 GuLuNote.Cli.exe maintenance records 查看进度。")
                result = execute(action, identity=identity, confirmation=confirmation)
                show(result)
                if result["phase"] == "preserved":
                    print("保全及试恢复已完成，尚未切换。请从 5 找回资料，核对后选 8。")
        except (Exception, SystemExit) as error:
            if isinstance(error, EOFError):
                return
            print("操作未完成。", explain(error), "选 5 查记录，存在维护意图时选 6 核验。")


def main(argv):
    parser = argparse.ArgumentParser(description="GuLuNote 离线维护（不启动业务服务）")
    commands = parser.add_subparsers(dest="action")
    for action in ("upgrade", "rollback", "recover", "records", "demo-import", "demo-clean"):
        commands.add_parser(action)
    for action in ("retrieve", "release"):
        command = commands.add_parser(action)
        command.add_argument("--preview-id", dest="identity", required=True)
        command.add_argument("--confirm", dest="confirmation")
    commands.add_parser("restore").add_argument("--input", dest="source", required=True)
    commands.add_parser("initialize").add_argument("--confirm", dest="confirmation", required=True)
    for action in ("prepare", "resume", "confirm-rollback"):
        command = commands.add_parser(action)
        command.add_argument("--preview-id", dest="identity", required=True)
        command.add_argument("--confirm", dest="confirmation", required=True)
    if not argv:
        return menu()
    args = parser.parse_args(argv)
    try:
        show(execute(**vars(args)))
    except (Exception, SystemExit) as error:
        raise SystemExit(explain(error) + " 请使用 maintenance records 核对原套及保全记录。") from None
