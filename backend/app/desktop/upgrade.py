"""启动前只读检查。旧日志不证明零写入，不能自动切回。"""

import json

from app.infrastructure.runtime_gate import RuntimeGate


def recover(config):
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
