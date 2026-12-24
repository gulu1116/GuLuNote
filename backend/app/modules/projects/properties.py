"""类型化自定义字段。值按 JSON 原生类型保存，不用真假性判断有无。"""

from math import isfinite
from sqlalchemy import select, update, delete
from app.core.errors import require
from app.core.types import uid, name_parts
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
        field = (
            tx.conn.execute(select(fields).where(fields.c.library_id == tx.lid, fields.c.id == id))
            .mappings()
            .first()
        )
        require(field and field["kind"] == cmd.kind, "NOT_FOUND", "Unknown field", 404)
        revision = field["revision"] + 1
        where = (values.c.library_id == tx.lid) & (values.c.field_id == id)
        if cmd.action == "value":
            val = convert(cmd.value, field["type"])
            tx.conn.execute(delete(values).where(where, values.c.target_id == cmd.target_id))
            tx.conn.execute(
                values.insert().values(
                    library_id=tx.lid, field_id=id, target_id=cmd.target_id, value=val
                )
            )
        elif field["type"] != cmd.field_type:
            rows = tx.conn.execute(select(values).where(where)).mappings().all()
            converted = [(row["target_id"], convert(row["value"], cmd.field_type)) for row in rows]
            for key, value in converted:
                tx.conn.execute(
                    update(values).where(where, values.c.target_id == key).values(value=value)
                )
        tx.conn.execute(
            update(fields)
            .where(fields.c.id == id)
            .values(
                revision=revision,
                **(
                    dict(title=name_parts(cmd.title, 128)[0], type=cmd.field_type)
                    if cmd.action == "field"
                    else {}
                ),
            )
        )
    else:
        require(cmd.action == "field", "INVALID_INPUT", "Missing field", 422)
        tx.conn.execute(
            fields.insert().values(
                library_id=tx.lid,
                id=id,
                revision=1,
                title=name_parts(cmd.title, 128)[0],
                kind=cmd.kind,
                type=cmd.field_type,
            )
        )
    tx.change("object_field", id, revision)
    tx.event("object_field", id, cmd.action, revision - 1 or None, revision)
    return {"id": id}
