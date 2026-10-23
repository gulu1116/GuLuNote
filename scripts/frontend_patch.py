"""Generate or verify the cumulative patch against an immutable original front/."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED = {"node_modules", "dist", ".git", ".pytest_cache", ".ruff_cache", "__pycache__"}


def source_files(root):
    return {
        p.relative_to(root): p
        for p in root.rglob("*")
        if p.is_file()
        and not any(part in EXCLUDED for part in p.relative_to(root).parts)
        and p.suffix != ".tsbuildinfo"
        and not (p.name.startswith(".env") and p.name != ".env.example")
    }


def copy_source(source, target):
    for rel, path in source_files(source).items():
        if path.is_symlink():
            raise ValueError(f"不支持符号链接：{rel}")
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)


def git(directory, *args):
    return subprocess.check_output(["git", *args], cwd=directory, stderr=subprocess.PIPE)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, default=ROOT.parent / "frontend-baseline")
    parser.add_argument("--check", action="store_true", help="Only verify the existing patch")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    baseline = args.baseline.resolve()
    if not (baseline / "package.json").is_file() or baseline == (ROOT / "front").resolve():
        parser.error("--baseline 必须指向未应用补丁的原始 front 目录，不能使用当前 front")
    patch = ROOT / "frontend-patches/integration.patch"
    with tempfile.TemporaryDirectory(prefix="gulunote-patch-") as directory:
        work = Path(directory)
        copy_source(baseline, work)
        git(work, "init", "-q")
        git(work, "add", "--force", ".")
        tree = git(work, "write-tree").decode().strip()
        if not args.check:
            for child in work.iterdir():
                if child.name == ".git":
                    continue
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()
            copy_source(ROOT / "front", work)
            git(work, "add", "--all", "--force", ".")
            content = git(work, "diff", "--cached", "--binary", tree)
            patch.write_bytes(content)
        else:
            content = patch.read_bytes()
        with tempfile.TemporaryDirectory(prefix="gulunote-patch-check-") as check_dir:
            check = Path(check_dir)
            copy_source(baseline, check)
            git(check, "init", "-q")
            git(check, "apply", "--check", str(patch))
            git(check, "apply", str(patch))
            actual, expected = source_files(check), source_files(ROOT / "front")
            if set(actual) != set(expected) or any(
                actual[p].read_bytes() != expected[p].read_bytes() for p in expected
            ):
                raise SystemExit("补丁应用结果与当前前端不一致")
        report = {
            "patch_sha256": hashlib.sha256(content).hexdigest(),
            "bytes": len(content),
            "apply_check": "passed",
            "byte_match": "passed",
        }
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
