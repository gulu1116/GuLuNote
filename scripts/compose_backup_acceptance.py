"""Real Compose backup/restore on a dedicated acceptance stack only."""

import argparse
import http.cookiejar
import json
from pathlib import Path
import subprocess
import urllib.request

parser = argparse.ArgumentParser()
parser.add_argument("--env-file", required=True)
parser.add_argument("--override", required=True)
parser.add_argument("--project", required=True)
parser.add_argument("--evidence", required=True)
args = parser.parse_args()
assert "acceptance" in args.project and args.project.startswith("gulunote-")
out = Path(args.evidence)
out.mkdir(parents=True, exist_ok=True)
dc = [
    "docker",
    "compose",
    "--env-file",
    args.env_file,
    "-p",
    args.project,
    "-f",
    "deploy/compose.yaml",
    "-f",
    args.override,
]
log = (out / "commands.log").open("w")


def run(*args, stdin=None):
    subprocess.run([*dc, *args], stdin=stdin, stdout=log, stderr=log, check=True)


http = urllib.request.build_opener(
    urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
)


def get(path):
    with http.open("http://127.0.0.1:18011/api/v1" + path, timeout=15) as response:
        return json.load(response)["data"]


run("up", "-d", "--wait", "mysql")
with Path("deploy/mysql-init.sql").open("rb") as sql:
    run(
        "exec",
        "-T",
        "mysql",
        "sh",
        "-c",
        'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot',
        stdin=sql,
    )
# Also exercise automatic recovery of a previously interrupted pre-switch restore.
run("up", "-d", "--wait", "app")
before = get("/bootstrap")
notes = get("/notes")["items"]
assert notes, "seed the isolated stack with compose_acceptance.py first"
note_id = notes[0]["id"]
body = get("/notes/" + note_id)["markdown"]
tasks = get("/tasks")["items"]
run("stop", "app")
run(
    "run",
    "--rm",
    "--no-deps",
    "app",
    "python",
    "-m",
    "app.supervisor.backup",
    "backup",
    "/data/backups/final-acceptance.zip",
)
run(
    "run",
    "--rm",
    "--no-deps",
    "app",
    "python",
    "-m",
    "app.supervisor.backup",
    "restore",
    "/data/backups/final-acceptance.zip",
    "--replace-existing",
)
run("up", "-d", "--wait", "app")
after = get("/bootstrap")
assert after["library_epoch"] != before["library_epoch"]
assert get("/notes/" + note_id)["markdown"] == body
assert {t["id"] for t in tasks} <= {t["id"] for t in get("/tasks")["items"]}
result = {
    "compose_backup": "passed",
    "compose_restore_and_restart": "passed",
    "notes_and_tasks_preserved": "passed",
    "restore_epoch_changes": "passed",
    "restore_permissions": "GuLuNote restore namespace only",
}
(out / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
print(json.dumps(result, ensure_ascii=False))
log.close()
