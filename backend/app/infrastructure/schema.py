from sqlalchemy import (
    MetaData,
    column,
    select,
    table as sql_table,
    Date,
    Table,
    Column as C,
    String,
    Integer,
    Boolean,
    JSON,
    UniqueConstraint,
    Index,
)
from sqlalchemy.dialects.mysql import CHAR, BIGINT, DATETIME, LONGTEXT

# Only Alembic owns this table. Do not include it in library snapshots.
alembic_version = sql_table("alembic_version", column("version_num"))
metadata = MetaData()
ID = CHAR(36, charset="ascii", collation="ascii_bin")
COUNT = BIGINT(unsigned=True)
TIME = DATETIME(fsp=6)
TEXT = LONGTEXT(charset="utf8mb4", collation="utf8mb4_0900_bin")


def row_dicts(rows, *, encode=None):
    """Copy a SQL result into mutable records without rebuilding the column map for each row."""
    # Normalize SQLAlchemy quoted_name keys once per result, before JSON encoding.
    keys = tuple(map(str, rows.keys()))
    for row in rows:
        if encode is not None:
            row = map(encode, row)
        yield dict(zip(keys, row, strict=True))


def stream_dicts(conn, query, size=128, *, encode=None):
    """Read mutable rows in bounded batches. Finish the stream before using conn again."""
    with conn.execute(query.execution_options(yield_per=size)) as rows:
        yield from row_dicts(rows, encode=encode)


def contains_pattern(text):
    """Literal substring for a LIKE argument bound at execution with ESCAPE '/'."""
    return "%" + text.replace("/", "//").replace("%", "/%").replace("_", "/_") + "%"


def id_key(value):
    """Match returned CHAR(36) IDs to caller keys using ascii_bin's PAD SPACE rule."""
    return value.rstrip(" ") if isinstance(value, str) else value


def table(name, *cols):
    return Table(
        name,
        metadata,
        *cols,
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_0900_bin",
    )


def library_entity(name, *columns):
    return table(
        name,
        C("id", ID, primary_key=True),
        C("library_id", ID, nullable=False),
        *columns,
    )


def epoch_entity(name, *columns):
    return library_entity(name, C("epoch", ID, nullable=False), *columns)


libraries = table(
    "libraries",
    C("id", ID, primary_key=True),
    C("epoch", ID, nullable=False),
    C("timezone", String(64), nullable=False),
    C("action_defaults", Boolean, nullable=False, server_default="0"),
    C("created_at", TIME, nullable=False),
)
heads = table(
    "library_heads",
    C("library_id", ID, primary_key=True),
    C("last_change_seq", COUNT, nullable=False),
    C("write_seq", COUNT, nullable=False, server_default="0"),
    C("first_write_seq", COUNT),
    C("authorization_version", COUNT, nullable=False, server_default="1"),
    C("tree_revision", COUNT, nullable=False),
    C("search_revision", COUNT, nullable=False),
)
settings = table(
    "app_settings",
    C("library_id", ID, primary_key=True),
    C("key", String(128), primary_key=True),
    C("value_json", JSON, nullable=False),
    C("revision", COUNT, nullable=False),
)
receipts = table(
    "operation_receipts",
    C("library_id", ID, primary_key=True),
    C("epoch", ID, primary_key=True),
    C("operation_id", ID, primary_key=True),
    C("request_hash", CHAR(64), nullable=False),
    C("route", String(512)),
    C("local_only", Boolean, nullable=False, server_default="1"),
    C("http_status", Integer, nullable=False),
    C("response_json", JSON, nullable=False),
)
changes = table(
    "changes",
    C("library_id", ID, primary_key=True),
    C("seq", COUNT, primary_key=True),
    C("entity_type", String(32), nullable=False),
    C("entity_id", ID, nullable=False),
    C("action", String(32), nullable=False),
    C("revision", COUNT, nullable=False),
    C("created_at", TIME, nullable=False),
)
tombstones = table(
    "tombstones",
    C("library_id", ID, primary_key=True),
    C("epoch", ID, primary_key=True),
    C("entity_type", String(32), primary_key=True),
    C("entity_id", ID, primary_key=True),
    C("delete_seq", COUNT, nullable=False),
    C("deleted_at", TIME, nullable=False),
)
cursors = table(
    "client_note_cursors",
    C("library_id", ID, primary_key=True),
    C("epoch", ID, primary_key=True),
    C("writer_id", ID, primary_key=True),
    C("note_id", ID, primary_key=True),
    C("last_seq", COUNT, nullable=False),
)
jobs = epoch_entity(
    "jobs",
    C("type", String(64), nullable=False),
    C("payload_version", Integer, nullable=False),
    C("payload_json", JSON, nullable=False),
    C("dedupe_key", String(255), nullable=False),
    C("state", String(32), nullable=False),
    C("phase", String(64), nullable=False),
    C("attempt", Integer, nullable=False),
    C("max_attempts", Integer, nullable=False),
    C("run_after", TIME, nullable=False),
    C("lease_token", ID),
    C("lease_until", TIME),
    C("heartbeat_at", TIME),
    C("cancel_requested", Boolean, nullable=False),
    C("progress_current", COUNT, nullable=False),
    C("progress_total", COUNT, nullable=False),
    C("last_error", String(128)),
    C("result_json", JSON),
    C("created_at", TIME, nullable=False),
    UniqueConstraint("library_id", "epoch", "dedupe_key"),
    Index("ix_jobs_claim", "state", "run_after", "id"),
)
job_events = table(
    "job_events",
    C("job_id", ID, primary_key=True),
    C("event_seq", COUNT, primary_key=True),
    C("phase", String(64), nullable=False),
    C("message_code", String(128), nullable=False),
    C("safe_details", JSON),
    C("created_at", TIME, nullable=False),
)

events = table(
    "business_events",
    C("library_id", ID, primary_key=True),
    C("id", ID, primary_key=True),
    C("epoch", ID, nullable=False),
    C("operation_id", ID, nullable=False),
    C("entity_type", String(32), nullable=False),
    C("entity_id", ID, nullable=False),
    C("action", String(64), nullable=False),
    C("item", Integer, nullable=False),
    C("source", String(32), nullable=False),
    C("before_revision", COUNT),
    C("after_revision", COUNT),
    C("occurred_at", TIME),
    C("timezone", String(64)),
    C("effective_at", TIME, nullable=False),
    C("library_day", Date, nullable=False),
    C("due_date", Date),
    C("delta", JSON, nullable=False),
    Index("ix_object_events", "library_id", "entity_type", "entity_id", "effective_at", "id"),
    UniqueConstraint("library_id", "epoch", "operation_id", "entity_type", "entity_id", "action", "item"),
)
history_epochs = table(
    "library_history_epochs",
    C("library_id", ID, primary_key=True),
    C("epoch", ID, primary_key=True),
)


def readable_epoch(table, library):
    """Read current or restored history only. Commands still require the live epoch."""
    known = select(history_epochs.c.epoch).where(history_epochs.c.library_id == library["id"])
    return (table.c.library_id == library["id"]) & (
        (table.c.epoch == library["epoch"]) | table.c.epoch.in_(known)
    )
