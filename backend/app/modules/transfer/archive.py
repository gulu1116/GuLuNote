"""Strict archive boundary shared by import and restore."""

from app.platform.files import FileFingerprint, durable_replace, stream_fingerprint

import hashlib
import json
import stat
import time
import zipfile
import re
import os
from io import BytesIO
from pathlib import PurePosixPath
from uuid import uuid4
from app.core.errors import require

MAX_MEMBERS = 10000
MAX_BYTES = 2 * 1024**3


def sha(data):
    return hashlib.sha256(data).hexdigest()


def unpack(path, max_bytes=MAX_BYTES, *, fingerprint=None):
    """Keep bytes by default. Read verification-only members to EOF without retaining them."""
    try:
        return _unpack(path, max_bytes, fingerprint)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError):
        require(False, "INVALID_ARCHIVE", "压缩包损坏或使用了不支持的编码", 422)


def _unpack(path, max_bytes, fingerprint):
    files = {}
    total = 0

    def count(chunk):
        nonlocal total
        total += len(chunk)
        require(total <= max_bytes, "INVALID_ARCHIVE", "解压总大小超限", 422)

    with zipfile.ZipFile(path) as z:
        require(len(z.infolist()) <= MAX_MEMBERS, "INVALID_ARCHIVE", "文件数量超限", 422)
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
            require(
                entry.orig_filename == name
                and not entry.is_dir()
                and stat.S_IFMT(mode) in (0, stat.S_IFREG),
                "INVALID_ARCHIVE",
                "Invalid member",
                422,
            )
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
            with z.open(entry) as f:
                # Tiny members cost less to keep than a separate digest and file record.
                if entry.file_size > 256 and fingerprint and fingerprint(name):
                    files[name] = stream_fingerprint(f, size_hint=entry.file_size, write=count)
                    continue
                content = BytesIO()
                while chunk := f.read(1024 * 1024):
                    count(chunk)
                    if len(chunk) == entry.file_size:
                        files[name] = chunk
                        break
                    content.write(chunk)
                else:
                    files[name] = content.getvalue()
    return files


def check_original(stream, expected, *, write=None, size=256 * 1024):
    result = stream_fingerprint(stream, size_hint=size, write=write)
    require(result.sha256 == expected, "FILE_CORRUPT", "附件完整性校验失败", 422)
    return result


def _write_members(z, files, manifest, originals):
    entries = [{"path": name, "bytes": len(data), "sha256": sha(data)} for name, data in files.items()]
    remaining = MAX_BYTES - sum(map(len, files.values()))

    def write(chunk):
        nonlocal remaining
        remaining -= len(chunk)
        # Complete the original check even if the package will be rejected for size.
        if remaining >= 0:
            dest.write(chunk)

    for name, source, checksum in originals:
        with source.open("rb") as stream:
            info = zipfile.ZipInfo(name, time.localtime()[:6])
            info.file_size = os.fstat(stream.fileno()).st_size
            with z.open(info, "w") as dest:
                result = check_original(stream, checksum, write=write, size=info.file_size)
        entries.append({"path": name, "bytes": result.size, "sha256": result.sha256})
    entries.sort(key=lambda entry: entry["path"])
    encoded = json.dumps({
        **manifest, "format_version": 1, "files": entries, "complete": True,
    }, ensure_ascii=False, indent=2).encode()
    require(len(entries) < MAX_MEMBERS and remaining >= len(encoded),
            "INVALID_ARCHIVE", "Package exceeds restore limits", 422)
    for name, data in files.items():
        z.writestr(name, data)
    z.writestr("manifest.json", encoded)


def pack(path, files, manifest, *, validate=None, originals=()):
    tmp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        with tmp.open("xb") as stream:
            from app.platform.files import restrict_private_path

            restrict_private_path(tmp)
            with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as z:
                _write_members(z, files, manifest, originals)
            stream.flush()
            os.fsync(stream.fileno())
        if validate:
            validate(tmp)
        else:
            written = unpack(tmp, fingerprint=lambda name: name != "manifest.json")
            verify(written, manifest["format"])
        durable_replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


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
    for f in entries:
        data = files[f["path"]]
        if isinstance(data, FileFingerprint):
            matches = data == (f["bytes"], f["sha256"])
        else:
            matches = len(data) == f["bytes"] and sha(data) == f["sha256"]
        require(matches, "INVALID_ARCHIVE", "文件完整性校验失败", 422)
    return m
