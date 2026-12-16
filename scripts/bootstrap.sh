#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/common.sh "$@"
if [[ ! -f front/src/data/server.ts ]]; then
  echo '缺少前端源码 front/src/data/server.ts，请使用完整项目源码后重新运行。' >&2
  exit 1
fi
if [[ $MODE == compose ]]; then
  python3 deploy/run.py build
  python3 deploy/run.py run --rm migrate python scripts/migrate.py --initialize-empty
  exit
fi
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.lock
.venv/bin/pip install --no-deps -e .
if [[ -f front/package-lock.json ]]; then (cd front && npm ci && npm run build); else
  echo '缺少 front/package-lock.json，未构建前端界面；请补齐项目源码后重新运行。' >&2
fi
.venv/bin/python -m playwright install chromium
.venv/bin/python scripts/migrate.py --initialize-empty
