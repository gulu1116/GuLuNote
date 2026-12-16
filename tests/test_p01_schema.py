from sqlalchemy import inspect

from app.infrastructure.schema import metadata
from app.supervisor.backup_compat import upgrade_snapshot


def test_registered_schema(db):
    schema = inspect(db.engine)
    assert set(schema.get_table_names()) == set(metadata.tables) | {"alembic_version"}
    for name, table in metadata.tables.items():
        assert set(table.c.keys()) == {column["name"] for column in schema.get_columns(name)}
    rows = {"library_heads": [{}], "operation_receipts": [{}]}
    data, manifest = upgrade_snapshot(
        rows, {"counts": dict.fromkeys(rows, 1), "schema_revision": "0016_knowledge"},
        "0017_library_safety",
    )
    assert data["library_heads"] == [
        {"write_seq": 0, "first_write_seq": None, "authorization_version": 1}
    ]
    assert data["operation_receipts"] == [{"route": None, "local_only": True}]
    assert data["business_events"] == data["library_history_epochs"] == []
    assert manifest["counts"]["business_events"] == 0
