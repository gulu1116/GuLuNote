"""Build and verify a content-addressed installation manifest."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

REQUIRED = [
    "front/dist/index.html", "front/dist/sw.js", "mysql/bin/mysqld.exe",
    "playwright/chromium-1148/chrome-win/chrome.exe", "codex/codex.exe",
    "backend/migrations/env.py",
]


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def migration_head(directory):
    revisions = []
    parents = set()
    import ast

    for path in directory.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        values = {}
        for node in tree.body:
            target = (node.targets[0] if isinstance(node, ast.Assign)
                      else node.target if isinstance(node, ast.AnnAssign) else None)
            if isinstance(target, ast.Name) and target.id in {"revision", "down_revision"}:
                values[target.id] = ast.literal_eval(node.value)
        if values.get("revision"):
            revisions.append(values["revision"])
            down = values.get("down_revision")
            parents.update(down if isinstance(down, tuple) else [down])
    heads = set(revisions) - parents
    if len(heads) != 1:
        raise ValueError("Expected one migration head")
    return heads.pop()


def create(root, repo, version, dirty, trial_builds=()):
    import sys

    sys.path.insert(0, str(repo / "backend"))
    from app.desktop.build_identity import fingerprint

    source_info = repo / "source-manifest.json"
    commit = (json.loads(source_info.read_text(encoding="utf-8"))["source_commit"] if source_info.exists()
              else subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip())
    value = dict(
        trial_builds=[fingerprint(path) for path in trial_builds],
        format_version=1, version=version, schema_revision=migration_head(repo / "backend/migrations/versions"), dirty=dirty,
        source_commit=commit,
        dependency_lock_sha256=digest(repo / "packaging/windows/dependencies.lock.json"),
        files=[{"path": str(path.relative_to(root)).replace("\\", "/"), "size_bytes": path.stat().st_size, "sha256": digest(path)}
               for path in sorted(root.rglob("*")) if path.is_file() and path.name != "payload-manifest.json"],
    )
    (root / "payload-manifest.json").write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def verify(root):
    value = json.loads((root / "payload-manifest.json").read_text(encoding="utf-8"))
    for name in REQUIRED:
        if not (root / name).is_file():
            raise ValueError("Missing installation component: " + name)
    for entry in value["files"]:
        relative = Path(entry["path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Unsafe manifest path")
        path = root / relative
        if path.stat().st_size != entry["size_bytes"] or digest(path) != entry["sha256"]:
            raise ValueError("Installation checksum failed: " + str(relative))
    return value


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["create", "verify"])
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--repo", type=Path)
    parser.add_argument("--version")
    parser.add_argument("--trial-build", type=Path, action="append", default=[])
    parser.add_argument("--dirty", action="store_true")
    args = parser.parse_args()
    if args.action == "create":
        if not args.version or not re.fullmatch(r"\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?", args.version):
            parser.error("A semantic version is required")
        create(args.root, args.repo, args.version, args.dirty, args.trial_build)
    else:
        value = verify(args.root)
        print(json.dumps({"version": value["version"], "verified_files": len(value["files"])}, ensure_ascii=False))
