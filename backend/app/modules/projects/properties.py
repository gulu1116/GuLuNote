"""类型化自定义字段。值按 JSON 原生类型保存，不用真假性判断有无。"""

from itertools import batched
from math import isfinite
from sqlalchemy import select, update
from sqlalchemy.dialects.mysql import insert
from app.core.errors import require
from app.core.types import uid, name_parts
from app.infrastructure.db import library_row
from .schema import fields, values


def convert(value, kind):
    if value is None or (isinstance(value, str) and value == "" and kind != "text"):
        return None
    if kind == "text":
        return str(value)
    if kind == "boolean":
        require(
            type(value) is bool or (isinstance(value, str) and value in ("True", "False")),
            "CONVERSION_FAILED",
            "Not a boolean",
            422,
        )
        return value is True or value == "True"
    require(type(value) is not bool, "CONVERSION_FAILED", "Not a number", 422)
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        require(False, "CONVERSION_FAILED", "Not a number", 422)
    require(isfinite(result) and abs(result) <= 2**53 - 1, "CONVERSION_FAILED", "Out of range", 422)
    return result


def apply(tx, cmd):
    id = cmd.id or uid()
    revision = 1
    if cmd.id:
        field = library_row(
            tx.conn, tx.lid, fields, id, columns=(fields.c.kind, fields.c.type, fields.c.revision)
        )
        require(field and field["kind"] == cmd.kind, "NOT_FOUND", "Unknown field", 404)
        revision = field["revision"] + 1
        where = (values.c.library_id == tx.lid) & (values.c.field_id == id)
        if cmd.action == "value":
            value = convert(cmd.value, field["type"])
            matched = tx.conn.execute(
                update(values).where(where, values.c.target_id == cmd.target_id).values(value=value)
            )
            if not matched.rowcount:
                tx.conn.execute(values.insert().values(
                    library_id=tx.lid, field_id=id, target_id=cmd.target_id, value=value
                ))
        elif field["type"] != cmd.field_type:
            # Validate the whole field first. Only update keys read under this library lock.
            rows = tx.conn.execute(select(values.c.target_id, values.c.value).where(where))
            converted = [(key, convert(value, cmd.field_type)) for key, value in rows]
            for batch in batched(converted, 64):
                stmt = insert(values).values([
                    dict(library_id=tx.lid, field_id=id, target_id=key, value=value)
                    for key, value in batch
                ])
                tx.conn.execute(stmt.on_duplicate_key_update(value=stmt.inserted.value))
        write = update(fields).where(fields.c.id == id)
    else:
        require(cmd.action == "field", "INVALID_INPUT", "Missing field", 422)
        write = fields.insert().values(library_id=tx.lid, id=id, kind=cmd.kind)
    if cmd.action == "field":
        write = write.values(title=name_parts(cmd.title, 128)[0], type=cmd.field_type)
    tx.conn.execute(write.values(revision=revision))
    tx.change("object_field", id, revision)
    tx.event("object_field", id, cmd.action, revision - 1 or None, revision)
    return {"id": id}
