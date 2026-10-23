#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -f .env ]]; then set -a; source .env; set +a; fi
"${GULUNOTE_PYTHON:-.venv/bin/python}" -c 'from app.core.config import Config; from app.infrastructure.db import Database; from sqlalchemy import text; d=Database(Config.load()); c=d.engine.connect(); print("MySQL:",c.scalar(text("SELECT VERSION()"))); print("schema:",c.scalar(text("SELECT version_num FROM alembic_version"))); print("data:", d.config.root)'
