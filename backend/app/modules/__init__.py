"""Installed domains, in registration order. Sync reads the other modules' tables."""

from importlib import import_module

MODULES = (
    "catalog", "notes", "assets", "search", "tasks", "projects", "resources", "templates",
    "reminders", "routines", "writing", "occasions", "captures", "sync", "ai", "transfer",
)


def models():
    """Load the same domain tables for migrations, offline maintenance and the running app."""
    for name in MODULES:
        if name != "sync":
            import_module(f"app.modules.{name}.schema")
