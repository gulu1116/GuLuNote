"""Hash a complete, previously approved frozen distribution, including its executable."""

import hashlib
import json
from pathlib import Path
import re
import stat


def _bundle(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def _inspect(directory):
    directory = Path(directory).absolute()
    if directory.resolve() != directory or not (directory / "GuLuNote.Cli.exe").is_file():
        raise ValueError("Missing original build")
    files = {}
    for path in sorted(directory.rglob("*")):
        if path.resolve() != path:
            raise ValueError("Unexpected build link")
        if path.is_file():
            with path.open("rb") as stream:
                files[path.relative_to(directory).as_posix()] = hashlib.file_digest(
                    stream, "sha256"
                ).hexdigest()
    manifest = directory / "_internal/payload-manifest.json"
    info = json.loads(manifest.read_text(encoding="utf-8"))
    if info["dirty"] is not False or not re.fullmatch("[a-f0-9]{40}", info["source_commit"]):
        raise ValueError("Unverified source revision")
    identity = dict(version=info["version"], schema=info["schema_revision"], commit=info["source_commit"],
                    cli=files["GuLuNote.Cli.exe"], bundle=_bundle(files))
    return identity, files


def fingerprint(directory):
    return _inspect(directory)[0]


def trial_identity(directory: Path, pins):
    """始终返回实际完整身份。仅对已知旧版的 Playwright 运行标记另核原批准目录。"""
    identity, files = _inspect(directory)
    if identity in pins:
        return identity, True
    marker = "_internal/playwright/chromium-1148/DEPENDENCIES_VALIDATED"
    if not (directory.name == identity["version"] == "0.4.1"
            and identity["schema"] == "0016_knowledge"
            and identity["commit"] == "377c7d78525538f39a483de94f93af3a9777d2c7"
            and files.get(marker) == hashlib.sha256(b"").hexdigest()):
        return identity, False
    info = (directory / marker).lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size != 0 or info.st_nlink != 1:
        return identity, False
    # 使用同一遍清点的所有其余文件复算，预览和后续重核仍使用含标记的 bundle。
    del files[marker]
    return identity, {**identity, "bundle": _bundle(files)} in pins
