from datetime import datetime, timezone
from hashlib import sha256
from itertools import islice
from typing import Annotated
from uuid import UUID, uuid4
import json
import unicodedata
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator


def uint64(value):
    if int(value) > 18446744073709551615:
        raise ValueError("计数器超出uint64范围")
    return value


Counter = Annotated[str, Field(pattern=r"^(0|[1-9][0-9]{0,19})$"), AfterValidator(uint64)]


def uuid_v4(value: str, *, message="Expected UUIDv4"):
    parsed = UUID(value)
    if str(parsed) != value or parsed.version != 4:
        raise ValueError(message)
    return value


Id = Annotated[str, AfterValidator(uuid_v4)]


def uid():
    return str(uuid4())


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def iso(value):
    return value.isoformat(timespec="microseconds") + "Z" if value else None


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def digest_items(items):
    """Hash the same canonical JSON as digest(list(items)), one batch at a time."""
    size = 128
    rows = iter(items)
    batch = list(islice(rows, size))
    if len(batch) < size:
        return digest(batch)
    # Keep one pair of array brackets across all the canonical batches.
    checksum = sha256(canonical(batch)[:-1].encode())
    while batch := list(islice(rows, size)):
        checksum.update(b",")
        checksum.update(canonical(batch)[1:-1].encode())
    checksum.update(b"]")
    return checksum.hexdigest()


def content_hash(title, markdown):
    checksum = sha256(b"\x01")
    for value in (title, markdown):
        data = value.encode("utf-8")
        checksum.update(len(data).to_bytes(8, "big"))
        checksum.update(data)
    return checksum.hexdigest()


def name_parts(value, limit=255):
    name = unicodedata.normalize("NFC", value.strip())
    if not name or len(name) > limit or "\x00" in name:
        from .errors import Problem

        raise Problem("INVALID_INPUT", "名称为空、过长或含无效字符", 422)
    key = name.casefold()
    return name, key, sha256(key.encode()).hexdigest()


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Command(Input):
    operation_id: str
    library_epoch: str
    library_id: str | None = None
    authorization_version: Counter | None = None
    edit_token: str | None = None

    @field_validator("operation_id", "library_epoch", "library_id")
    @classmethod
    def uuid_string(cls, value):
        if value is None:
            raise ValueError("UUID required")
        return uuid_v4(value, message="必须使用小写标准 UUIDv4")


class Write(Command):
    library_id: str
    authorization_version: Counter


class Expected(Command):
    expected_revision: Counter


class Empty(Command):
    pass
