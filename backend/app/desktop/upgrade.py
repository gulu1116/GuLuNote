"""启动前只读检查。旧日志不证明零写入，不能自动切回。"""

import json
import re

from app.infrastructure.runtime_gate import RuntimeGate


def recover(config, *, initializing=False):
    creation = config.root / "runtime/new-library.json"
    if creation.exists() and not initializing:
        if json.loads(creation.read_text(encoding="utf-8")).get("phase") != "completed":
            raise RuntimeError("新建未完成，请从维护菜单选择 1，输入 NEW 核对并继续。")
    journal = config.root / "runtime/upgrade-journal.json"
    if not journal.exists():
        return
    record = json.loads(journal.read_text(encoding="utf-8"))
    if record.get("phase") not in {"completed", "rolled_back"}:
        raise RuntimeError("旧升级尚未确认。请保留当前套件及旧快照，在离线维护中核对增量。")


def confirm(config, *, version=None):
    recover(config)
    gate = RuntimeGate(config.library)
    gate.check()
    if gate.original.get("cutover") and gate.original.get("version") != (
        version or config.values.get("active_version")
    ):
        raise RuntimeError("活动库与程序版本不符，请先核对维护日志。")


def rollback(config):
    """禁止旧入口绕过停写、增量试恢复与二次确认。"""
    confirm(config)
    gate = RuntimeGate(config.library)
    if not gate.original.get("cutover"):
        raise RuntimeError("没有已核验的回退记录，当前知识库未改变。")
    raise RuntimeError("请退出应用，在离线维护中预览 rollback，保全并试恢复当前库，再确认回退。")


def check_previous(config, target):
    old = config.values.get("active_version")
    if not old or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?", old):
        raise RuntimeError("缺少有效旧版本。新用户请先在 GuLuNote Maintenance 明确新建。")
    versions = config.bundle.parent.parent
    if old != target and not any((p / "GuLuNote.Cli.exe").is_file()
                                 for p in [versions / old, *versions.glob(old + "-b*")]):
        raise RuntimeError("旧版本程序缺失，无法验证回退能力，请先修复安装。")


def connection_config(config):
    from app.core.config import Config

    env = config.environment()
    return Config(env["GULUNOTE_DB_URL"], config.library, "real", (), (), config.bundle / "front/dist")


def needs_upgrade(config, target):
    from app.infrastructure.db import Database
    from app.supervisor.inventory import HEAD, OLD, SAFETY, schema
    from app.supervisor.validation import valid
    from app.modules import models

    models()

    check_previous(config, target)
    gate = RuntimeGate(config.library)
    gate.check()
    if gate.original.get("build") and gate.original["build"] != config.bundle.parent.name:
        raise RuntimeError("活动构建不匹配，请使用离线维护。")
    if config.values["active_version"] != target and not gate.original.get("cutover"):
        return True
    db = Database(connection_config(config))
    try:
        with db.engine.connect() as connection:
            revision = schema(connection)
            db.identity(connection, identity_only=True)
            valid(revision in (HEAD, SAFETY, OLD), "Unsupported schema")
            return revision != HEAD
    finally:
        db.engine.dispose()
