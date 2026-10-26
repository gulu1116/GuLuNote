#!/usr/bin/env bash
set -euo pipefail
project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd -- "$project_root"
source scripts/common.sh --mode native
task_data_root="${GULUNOTE_DATA_ROOT:-$project_root/data}"
mkdir -p -- "$task_data_root/secrets/codex" "$task_data_root/runtime/codex"
export GULUNOTE_CODEX_AUTH="$(cd -- "$task_data_root/secrets/codex" && pwd)"
export GULUNOTE_CODEX_IPC="$(cd -- "$task_data_root/runtime/codex" && pwd)"
chmod 700 -- "$GULUNOTE_CODEX_AUTH" "$GULUNOTE_CODEX_IPC"
export GULUNOTE_RUN_UID="$(id -u)"
export GULUNOTE_RUN_GID="$(id -g)"
docker compose -p gulunote-codex-native -f "$project_root/deploy/codex-native.yaml" up -d --build
echo "Codex 授权服务已启动。请在 GuLuNote 本机设置中添加 Codex 配置并授权。"
