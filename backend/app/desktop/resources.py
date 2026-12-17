"""Fail early for incomplete/corrupt installation payloads."""

import hashlib
import json

from app.infrastructure.runtime_gate import atomic_json


def verify(config, *, fresh=False):
    path = config.bundle / "payload-manifest.json"
    raw = path.read_bytes()
    manifest = json.loads(raw)
    identity = hashlib.sha256(raw).hexdigest()
    marker = config.root / "runtime/verified-payload.json"
    if not fresh and marker.exists() and json.loads(marker.read_text(encoding="utf-8")).get("sha256") == identity:
        return manifest
    for entry in manifest["files"]:
        from pathlib import PurePosixPath

        relative = PurePosixPath(entry["path"])
        if relative.is_absolute() or ".." in relative.parts or "\\" in entry["path"] or ":" in entry["path"]:
            raise ValueError("Invalid installation manifest path")
        source = config.bundle.joinpath(*relative.parts)
        if not source.is_file() or source.stat().st_size != entry["size_bytes"]:
            raise RuntimeError(f"安装内容缺失或损坏：{relative}，请使用完整安装包修复")
        with source.open("rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        if digest != entry["sha256"]:
            raise RuntimeError(f"安装内容校验失败：{relative}，请使用完整安装包修复")
    if not fresh:
        atomic_json(marker, {"sha256": identity, "version": manifest["version"]})
    return manifest
