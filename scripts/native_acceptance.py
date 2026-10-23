"""Exercise shipped native entry points, restart and duplicate-instance protection."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4
import httpx

assert os.environ.get("GULUNOTE_MODE") == "test"
port = 8011
env = {
    **os.environ,
    "GULUNOTE_PYTHON": sys.executable,
    "GULUNOTE_PORT": str(port),
    "GULUNOTE_ORIGINS": f"http://127.0.0.1:{port}",
}
root = Path(env["GULUNOTE_DATA_ROOT"])
evidence = Path(os.getenv("GULUNOTE_EVIDENCE_DIR", str(root / "evidence")))
evidence.mkdir(parents=True, exist_ok=True)
log = open(root / "logs/native-acceptance.log", "w")
process = None


def start():
    proc = subprocess.Popen(
        ["bash", "scripts/start.sh", "--mode", "native"], env=env, stdout=log, stderr=log
    )
    for _ in range(100):
        try:
            with httpx.Client(trust_env=False) as c:
                r = c.get(f"http://127.0.0.1:{port}/api/v1/bootstrap")
                if r.status_code == 200:
                    return proc
        except httpx.NetworkError:
            pass
        assert proc.poll() is None, "Supervisor exited before readiness"
        time.sleep(0.1)
    proc.terminate()
    raise AssertionError("Supervisor readiness timeout")


def stop(proc):
    subprocess.run(["bash", "scripts/stop.sh", "--mode", "native"], env=env, check=True)
    proc.wait(timeout=30)


try:
    process = start()
    duplicate = subprocess.run(
        ["bash", "scripts/start.sh", "--mode", "native"], env=env, capture_output=True, timeout=10
    )
    assert duplicate.returncode != 0 and "已有运行实例" in duplicate.stderr.decode()
    with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as c:
        b = c.get("/api/v1/bootstrap").json()["data"]
        c.headers["X-CSRF-Token"] = b["csrf_token"]
        payload = {
            "operation_id": str(uuid4()),
            "library_epoch": b["library_epoch"],
            "title": "重启验收",
            "markdown": "持久正文",
        }
        r = c.post("/api/v1/notes", json=payload, headers={"Origin": f"http://127.0.0.1:{port}"})
        assert r.status_code == 200, r.text
        nid = r.json()["data"]["id"]
        assert (
            c.post(
                "/api/v1/notes",
                json={**payload, "operation_id": str(uuid4())},
                headers={"Origin": "https://untrusted.invalid"},
            ).status_code
            == 403
        )
    stop(process)
    process = start()
    with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as c:
        assert c.get("/api/v1/notes/" + nid).json()["data"]["markdown"] == "持久正文"
        assert c.get("/api/v1/bootstrap").json()["data"]["library_epoch"] == b["library_epoch"]
    doctor = subprocess.run(["bash", "scripts/doctor.sh"], env=env, capture_output=True, check=True)
    result = {
        "fresh_schema_migration": "passed",
        "native_start_stop_restart": "passed",
        "duplicate_instance_rejected": "passed",
        "data_and_epoch_preserved": "passed",
        "origin_validation": "passed",
        "doctor": json.loads(doctor.stdout),
        "clean_os_dependency_install": "not_verified",
        "compose_runtime": "not_verified",
    }
    (evidence / "native.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps(result, ensure_ascii=False, indent=2))
finally:
    if process and process.poll() is None:
        stop(process)
    log.close()
