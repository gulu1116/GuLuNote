"""Strict archive boundary shared by import and restore."""

import hashlib
import json
import stat
import zipfile
import re
import os
from pathlib import PurePosixPath
from app.core.errors import require


def sha(data):
    return hashlib.sha256(data).hexdigest()


def unpack(path, max_bytes=2 * 1024**3):
    try:
        return _unpack(path, max_bytes)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError):
        require(False, "INVALID_ARCHIVE", "压缩包损坏或使用了不支持的编码", 422)


def _unpack(path, max_bytes):
    files = {}
    total = 0
    with zipfile.ZipFile(path) as z:
        require(len(z.infolist()) <= 10000, "INVALID_ARCHIVE", "文件数量超限", 422)
        for entry in z.infolist():
            name = entry.filename
            p = PurePosixPath(name)
            mode = entry.external_attr >> 16
            require(
                not p.is_absolute()
                and ".." not in p.parts
                and "\\" not in name
                and "\x00" not in name
                and not re.match(r"^[A-Za-z]:", name)
                and not stat.S_ISLNK(mode),
                "INVALID_ARCHIVE",
                "压缩包包含不安全路径",
                422,
            )
            if entry.is_dir():
                continue
            require(
                str(p) == name and name not in files, "INVALID_ARCHIVE", "包内路径重复或不规范", 422
            )
            require(
                entry.file_size <= max_bytes
                and entry.file_size / max(1, entry.compress_size) <= 100,
                "INVALID_ARCHIVE",
                "解压资源限制超出",
                422,
            )
            chunks = []
            with z.open(entry) as f:
                while chunk := f.read(1024 * 1024):
                    total += len(chunk)
                    require(total <= max_bytes, "INVALID_ARCHIVE", "解压总大小超限", 422)
                    chunks.append(chunk)
            files[name] = b"".join(chunks)
    return files


def pack(path, files, manifest):
    manifest = {
        **manifest,
        "format_version": 1,
        "files": [{"path": p, "bytes": len(b), "sha256": sha(b)} for p, b in sorted(files.items())],
        "complete": True,
    }
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED) as z:
        for name, data in files.items():
            z.writestr(name, data)
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    with open(tmp, "rb") as f:
        os.fsync(f.fileno())
    tmp.replace(path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def verify(files, format):
    try:
        m = json.loads(files["manifest.json"])
    except (KeyError, ValueError):
        require(False, "INVALID_ARCHIVE", "缺失或无效的清单", 422)
    require(
        isinstance(m, dict)
        and m.get("format") == format
        and m.get("format_version") == 1
        and m.get("complete") is True,
        "INVALID_ARCHIVE",
        "包格式不支持或未完成",
        422,
    )
    entries = m.get("files")
    require(
        isinstance(entries, list)
        and all(
            isinstance(f, dict)
            and isinstance(f.get("path"), str)
            and type(f.get("bytes")) is int
            and f["bytes"] >= 0
            and isinstance(f.get("sha256"), str)
            and re.fullmatch(r"[a-f0-9]{64}", f["sha256"])
            for f in entries
        ),
        "INVALID_ARCHIVE",
        "清单条目无效",
        422,
    )
    expected = {f["path"] for f in entries}
    require(
        len(expected) == len(entries) and expected == set(files) - {"manifest.json"},
        "INVALID_ARCHIVE",
        "包内文件与清单不一致",
        422,
    )
    for f in m["files"]:
        require(
            len(files[f["path"]]) == f["bytes"] and sha(files[f["path"]]) == f["sha256"],
            "INVALID_ARCHIVE",
            "文件完整性校验失败",
            422,
        )
    return m
