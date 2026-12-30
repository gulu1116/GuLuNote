"""Storage keys, verified original reads and bounded download snapshots."""

import os
from pathlib import Path

from app.core.errors import Problem, require
from app.platform.files import stream_fingerprint


def original_key(aid):
    return aid + "/original"


def original_path(root, asset):
    path = root / asset["storage_key"]
    if asset["storage_key"] == original_key(asset["id"]) and path.resolve() == path and path.is_file():
        return path
    return None


def file_stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def original_stat(path: Path):
    # Windows Python 3.12 的 stat 和 fstat 对 ctime 含义不同。
    # 重新打开当前路径，既核对是否换件，也与读原件时的句柄使用同一时间来源。
    if os.name == "nt":
        with path.open("rb") as current:
            return os.fstat(current.fileno())
    return path.stat()


def verify_original(root, asset, write=None):
    path = original_path(root, asset)
    require(path, "ASSET_CHANGED", "Check the original path")
    # 复制和摘要使用同一批字节。原件在核验中发生变化时，不发布本次结果。
    with path.open("rb") as stream:
        info = os.fstat(stream.fileno())
        require(
            asset.get("bytes", info.st_size) == info.st_size,
            "ASSET_CHANGED", "Original size changed",
        )
        stamp = file_stamp(info)
        result = stream_fingerprint(stream, size_hint=info.st_size, write=write)
        require(
            result.sha256 == asset["sha256"] and file_stamp(os.fstat(stream.fileno())) == stamp,
            "ASSET_CHANGED", "Recheck the original image",
        )
    return stamp


def intact_original(root, asset):
    try:
        verify_original(root, asset)
        return True
    except (OSError, Problem):
        return False


def copy_download(root, asset, snapshot):
    def write(chunk):
        # 即使原件在读取时增长，暂存也不超过登记大小。
        if snapshot.tell() + len(chunk) > asset["bytes"]:
            raise OSError("Original exceeds registered size")
        if snapshot.write(chunk) != len(chunk):
            raise OSError("Incomplete snapshot")

    try:
        stamp = verify_original(root, asset, write)
    except Problem as exc:
        if exc.code != "ASSET_CHANGED":
            raise
        raise OSError("Original unavailable") from None
    info = original_stat(root / asset["storage_key"])
    if file_stamp(info) != stamp or snapshot.tell() != asset["bytes"]:
        raise OSError("Original changed")
    snapshot.seek(0)
    return info
