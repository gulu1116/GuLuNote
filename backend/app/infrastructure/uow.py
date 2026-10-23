from dataclasses import dataclass
from sqlalchemy import select, update
from app.core.errors import require
from app.core.types import digest, now
from .schema import heads, receipts, changes


class Tx:
    def __init__(self, conn, library, head):
        self.conn, self.library = conn, dict(library)
        self.head = dict(head)
        self.lid, self.epoch = library["id"], library["epoch"]

    def change(self, kind, id, revision, action="upsert"):
        self.head["last_change_seq"] += 1
        self.conn.execute(
            changes.insert().values(
                library_id=self.lid,
                seq=self.head["last_change_seq"],
                entity_type=kind,
                entity_id=id,
                action=action,
                revision=revision,
                created_at=now(),
            )
        )

    def bump_tree(self):
        self.head["tree_revision"] += 1
        self.head["search_revision"] += 1

    def flush_head(self):
        self.conn.execute(
            update(heads)
            .where(heads.c.library_id == self.lid)
            .values(
                **{k: self.head[k] for k in ["last_change_seq", "tree_revision", "search_revision"]}
            )
        )


@dataclass
class Ack:
    data: dict
    epoch: str
    status: int = 200
    replayed: bool = False


def transact(db, command, route, action, *, status=200, guard=None):
    payload = command.model_dump(mode="json") if hasattr(command, "model_dump") else command
    request_hash = digest({"route": route, "payload": payload})
    with db.gate.shared():
        with db.engine.begin() as conn:
            lib = db.identity(conn)
            head = (
                conn.execute(select(heads).where(heads.c.library_id == lib["id"]).with_for_update())
                .mappings()
                .one()
            )
            # Refresh identity after waiting for the serialization lock.
            lib = db.identity(conn)
            require(
                payload["library_epoch"] == lib["epoch"],
                "LIBRARY_EPOCH_CHANGED",
                "知识库已恢复或切换，旧操作已暂停",
            )
            tx = Tx(conn, lib, head)
            if guard:
                guard(tx)
            key = (
                (receipts.c.library_id == tx.lid)
                & (receipts.c.epoch == tx.epoch)
                & (receipts.c.operation_id == payload["operation_id"])
            )
            receipt = conn.execute(select(receipts).where(key)).mappings().first()
            if receipt:
                require(
                    receipt["request_hash"] == request_hash,
                    "IDEMPOTENCY_PAYLOAD_MISMATCH",
                    "同一操作不能更换提交内容",
                )
                ack = Ack(receipt["response_json"], tx.epoch, receipt["http_status"], True)
            else:
                result = action(tx)
                tx.flush_head()
                conn.execute(
                    receipts.insert().values(
                        library_id=tx.lid,
                        epoch=tx.epoch,
                        operation_id=payload["operation_id"],
                        request_hash=request_hash,
                        http_status=status,
                        response_json=result,
                    )
                )
                ack = Ack(result, tx.epoch, status)
    return ack


def internal(db, epoch, action):
    with db.gate.shared():
        with db.engine.begin() as conn:
            lib = db.identity(conn)
            head = (
                conn.execute(select(heads).where(heads.c.library_id == lib["id"]).with_for_update())
                .mappings()
                .one()
            )
            require(lib["epoch"] == epoch, "LIBRARY_EPOCH_CHANGED", "任务知识库已过期")
            tx = Tx(conn, lib, head)
            result = action(tx)
            tx.flush_head()
    return result
