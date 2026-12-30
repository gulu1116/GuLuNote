"""Non-sensitive connection state, independent from optional model capability tests."""

from sqlalchemy import select
from fastapi import Request
from app.core.errors import Problem
from app.http import response
from app.modules import features
from . import codex
from .schema import providers


def register(app):
    @app.get("/api/v1/ai/connections")
    def summary(request: Request):
        db = app.state.db
        with db.read_library() as (conn, library):
            if not features.visibility(conn, library)["ai_enabled"]:
                return response(request, dict(known=True, connected=False,
                                              codex_authenticated=False, api_configured=0))
            c = providers.c
            configured, accounts = 0, []
            query = select(c.id, c.kind, c.endpoint, c.secret_ref).where(c.library_id == library["id"])
            for id, kind, endpoint, secret_ref in conn.execute(query):
                if kind == "mock" or (
                    kind == "openai_compatible_chat_completions" and endpoint and secret_ref
                ):
                    configured += 1
                elif kind == "codex":
                    accounts.append(id)
        authenticated, known = False, True
        for id in accounts:
            try:
                status = codex.call(
                    db.config,
                    library["id"],
                    id,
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
