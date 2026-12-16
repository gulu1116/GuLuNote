"""Hash a complete, previously approved frozen distribution, including its executable."""

import hashlib
import json
from pathlib import Path
import re


def fingerprint(directory):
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
    return dict(version=info["version"], schema=info["schema_revision"], commit=info["source_commit"],
                cli=files["GuLuNote.Cli.exe"],
                bundle=hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest())
