"""Build a text patch against the supplied immutable front archive."""

from pathlib import Path
import subprocess
import zipfile
import shutil

root = Path(__file__).resolve().parents[1]
baseline = root.parent / "frontend-baseline"
if not baseline.exists():
    baseline.mkdir()
    with zipfile.ZipFile(root.parent / "project_sources/14-GuLuNote_-_-.zip") as z:
        for name in z.namelist():
            if "/front/" not in name or name.endswith("/"):
                continue
            rel = name.split("/front/", 1)[1]
            if rel.startswith(("node_modules/", "dist/")):
                continue
            dest = baseline / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(z.read(name))
    for args in [
        ["init"],
        ["config", "user.email", "development@gulunote.local"],
        ["config", "user.name", "GuLuNote Development"],
        ["add", "."],
        ["commit", "-m", "uploaded frontend baseline"],
    ]:
        subprocess.run(["git", *args], cwd=baseline, check=True, stdout=subprocess.DEVNULL)
for path in (root / "front").rglob("*"):
    rel = path.relative_to(root / "front")
    if (
        any(p in {"node_modules", "dist", ".git"} for p in rel.parts)
        or not path.is_file()
        or path.suffix in {".tsbuildinfo"}
    ):
        continue
    dest = baseline / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, dest)
subprocess.run(["git", "add", "."], cwd=baseline, check=True)
patch = subprocess.check_output(["git", "diff", "--cached", "--binary", "HEAD"], cwd=baseline)
(root / "frontend-patches/integration.patch").write_bytes(patch)
print("Frontend patch:", len(patch), "bytes")
