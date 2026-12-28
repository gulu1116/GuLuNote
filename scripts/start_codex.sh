#!/usr/bin/env bash
set -euo pipefail
project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd -- "$project_root"
source scripts/common.sh --mode native
task_data_root="${GULUNOTE_DATA_ROOT:-$project_root/data}"
auth_dir="${GULUNOTE_CODEX_AUTH:-$task_data_root/secrets/codex}"
ipc_dir="${GULUNOTE_CODEX_IPC:-$task_data_root/runtime/codex}"
if [[ -n ${GULUNOTE_CODEX_SOCKET:-} &&
      $(realpath -m -- "$GULUNOTE_CODEX_SOCKET") != "$(realpath -m -- "$ipc_dir")/bridge.sock" ]]; then
  echo "GULUNOTE_CODEX_SOCKET 必须指向 Codex 通信目录下的 bridge.sock，请核对 GULUNOTE_CODEX_IPC。" >&2
  exit 2
fi
# 新目录仅对当前用户开放，保留已有专用目录的属主和权限。
(umask 077; mkdir -p -- "$auth_dir" "$ipc_dir")
GULUNOTE_CODEX_AUTH="$(cd -- "$auth_dir" && pwd -P)"
GULUNOTE_CODEX_IPC="$(cd -- "$ipc_dir" && pwd -P)"
export GULUNOTE_CODEX_AUTH GULUNOTE_CODEX_IPC
export GULUNOTE_RUN_UID="${GULUNOTE_RUN_UID:-$(id -u)}"
export GULUNOTE_RUN_GID="${GULUNOTE_RUN_GID:-$(id -g)}"
docker compose -p gulunote-codex-native -f "$project_root/deploy/codex-native.yaml" up -d --build
echo "Codex 授权服务已启动。请在 GuLuNote 本机设置中添加 Codex 配置并授权。"
