"""Five-minute dependency previews bound to the requesting library and epoch."""

from datetime import timedelta

from sqlalchemy import delete, select

from app.core.types import now, uid
from .schema import previews


def issue(tx, kind, target, signature):
    token, expires = uid(), now() + timedelta(minutes=5)
    tx.conn.execute(previews.insert().values(
        id=token, library_id=tx.lid, epoch=tx.epoch, target_type=kind, target_id=target,
        dependency_hash=signature, expires_at=expires,
    ))
    return token, expires


def matches(tx, token, kind, target, signature, *, consume=False):
    conditions = (
        previews.c.id == token, previews.c.library_id == tx.lid, previews.c.epoch == tx.epoch,
        previews.c.target_type == kind, previews.c.target_id == target,
        previews.c.dependency_hash == signature, previews.c.expires_at > now(),
    )
    if consume:
        return tx.conn.execute(delete(previews).where(*conditions)).rowcount == 1
    return tx.conn.scalar(select(previews.c.id).where(*conditions)) is not None
