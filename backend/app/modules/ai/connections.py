"""Non-sensitive connection state, independent from optional model capability tests."""

from sqlalchemy import select
from fastapi import Request
from app.core.errors import Problem
from app.main import response
from app.modules import features
from . import codex
from .schema import providers


def register(app):
    @app.get("/api/v1/ai/connections")
    def summary(request: Request):
        db = app.state.db
        with db.engine.connect() as conn:
            library = db.identity(conn)
            if not features.read(conn, library)[1]["ai"]:
                return response(request, dict(known=True, connected=False,
                                              codex_authenticated=False, api_configured=0))
            items = list(
                conn.execute(
                    select(providers).where(providers.c.library_id == library["id"])
                ).mappings()
            )
        configured = sum(
            bool(p["endpoint"] and p["secret_ref"])
            for p in items
            if p["kind"] == "openai_compatible_chat_completions"
        )
        authenticated, known = False, True
        for p in items:
            if p["kind"] == "mock":
                configured += 1
            if p["kind"] != "codex":
                continue
            try:
                status = codex.call(
                    db.config,
                    library["id"],
                    p["id"],
                    "status",
                    library_epoch=library["epoch"],
                    _timeout=3,
                )
                authenticated |= bool(status.get("authenticated"))
            except Problem:
                known = False
        return response(
            request,
            {
                "known": known,
                "codex_authenticated": authenticated,
                "api_configured": configured,
                "connected": authenticated or bool(configured),
            },
        )
