"""Export an exact Git commit for an offline Windows builder without Git."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import zipfile


def export(repo, destination, commit="HEAD", working_tree=False):
    resolved = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "--verify", commit + "^{commit}"], text=True).strip()
    archive = subprocess.check_output(["git", "-C", str(repo), "archive", "--format=zip", resolved])
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(".tmp")
    records = []
    with zipfile.ZipFile(io.BytesIO(archive)) as source, zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as target:
        if working_tree:
            names = subprocess.check_output(["git", "-C", str(repo), "ls-files", "-z", "--cached", "--others", "--exclude-standard"]).decode().split("\0")
            content_items = ((name, (repo / name).read_bytes()) for name in sorted(set(names)) if name and (repo / name).is_file())
        else:
            content_items = ((entry.filename, source.read(entry)) for entry in source.infolist() if not entry.is_dir())
        for name, content in content_items:
            target.writestr(name, content)
            records.append({"path": name, "sha256": hashlib.sha256(content).hexdigest()})
        target.writestr("source-manifest.json", json.dumps({"source_commit": resolved, "dirty": working_tree, "files": records}, ensure_ascii=False, indent=2))
    temporary.replace(destination)
    return resolved


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--working-tree", action="store_true", help="Internal dirty-source candidate only")
    args = parser.parse_args()
    print(export(Path(__file__).resolve().parents[2], args.output, args.commit, args.working_tree))
