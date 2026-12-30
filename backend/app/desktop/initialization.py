"""Explicit new-library intent. Only complete the config for a proven initialized suite."""

from pathlib import Path
from sqlalchemy import inspect

from app import __version__
from app.core.types import digest, uid
from app.infrastructure.db import Database
from app.infrastructure.runtime_gate import atomic_json
from app.supervisor.cutover import current, read
from app.supervisor.inventory import HEAD, inventory
from app.supervisor.validation import valid
from .lifecycle import exclusive
from .roles import migrate


def journal(config):
    return config.root / "runtime/new-library.json"


def target(config):
    values = config.values
    valid(read(config.path) == values, "Desktop configuration changed")
    return dict(
        installation=values["installation_id"], database=values["mysql_schema"],
        port=values["mysql_port"], version=__version__, schema=HEAD,
        library=str(config.library), private=str(config.root / "mysql"),
        payload=digest(read(config.bundle / "payload-manifest.json")),
    )


def begin(config, mysql):
    path = journal(config)
    expected = target(config)
    if path.exists():
        record = read(path)
        valid(record["phase"] == "initialized" and record["target"] == expected
              and config.values.get("active_version") in (None, __version__),
              "Unknown or completed initialization. Keep all files.")
        return False
    valid(not config.values.get("active_version") and not any(config.library.iterdir())
          and not any(mysql.root.iterdir()) and not (config.root / "secrets/database.dpapi").exists(),
          "New installation requires empty directories")
    atomic_json(path, dict(id=uid(), phase="creating", target=expected))
    return True


def location(db, config, mysql):
    valid(db.config.root == config.library and not db.gate.active.exists()
          and not db.gate.intent.exists() and not db.gate.journal.exists(),
          "Unexpected maintenance history")
    with db.engine.connect() as conn:
        server, name, directory = conn.exec_driver_sql(
            "SELECT @@server_uuid, DATABASE(), @@datadir"
        ).one()
    valid(name == config.values["mysql_schema"] and mysql.data.samefile(directory),
          "Unexpected private server")
    return dict(server=server, database=name, directory=str(Path(directory).resolve()),
                folders=[[p.stat().st_dev, p.stat().st_ino] for p in (mysql.data, config.library)])


def complete(config, cfg, mysql, creating):
    path = journal(config)
    record = read(path)
    valid(record["target"] == target(config), "Initialization target changed")
    db = Database(cfg)
    try:
        if creating:
            valid(record["phase"] == "creating" and not inspect(db.engine).get_table_names(),
                  "Unexpected initial database")
            record["location"] = location(db, config, mysql)
            atomic_json(path, record)
            migrate(initialize_empty=True, cfg=cfg)
        with (exclusive(cfg.root / "runtime/instance.lock"), exclusive(cfg.root / "runtime/write.lock")):
            valid(record == read(path) and record["location"] == location(db, config, mysql),
                  "Initialization location changed")
            db.verify()
            revision, tables, files = current(db)
            library = tables["libraries"][0]
            valid(revision == HEAD and not any(db.asset_root.iterdir())
                  and {s["code"] for s in tables["sections"]} == {"work", "study", "life", "inbox"},
                  "Incomplete initial schema")
            proof = dict(library=library["id"], epoch=library["epoch"],
                         baseline=digest(inventory(tables, files)))
            if creating:
                record.update(phase="initialized", proof=proof)
                atomic_json(path, record)
            valid(record["phase"] == "initialized" and record["proof"] == proof
                  and target(config) == record["target"], "Initial library changed")
            if not config.values.get("active_version"):
                config.values["active_version"] = __version__
                config.values["active_build"] = config.bundle.parent.name
                config.save()
            valid(read(config.path) == config.values, "Configuration not durable")
            atomic_json(path, {**record, "phase": "completed"})
            return {"phase": "initialized", "version": __version__, "schema": revision}
    finally:
        db.engine.dispose()
