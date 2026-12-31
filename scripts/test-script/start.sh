#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")/../.."
exec .venv/bin/python scripts/test-script/manual.py start
